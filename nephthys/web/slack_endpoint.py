# The one URL Slack sends everything to.
#
# Checks the request really comes from Slack, then either lets Nephthys handle
# it or, when passthrough is on, forwards requests Nephthys has no use for to the
# owner's own server.
import asyncio
import json
import logging
import time
from typing import Any
from typing import Mapping
from typing import Sequence
from urllib.parse import parse_qs
from urllib.parse import urlparse

from aiohttp import ClientTimeout
from slack_bolt.adapter.starlette.async_handler import AsyncSlackRequestHandler
from slack_bolt.request.async_request import AsyncBoltRequest
from slack_bolt.response import BoltResponse
from slack_sdk.signature import SignatureVerifier
from starlette.requests import Request
from starlette.responses import Response

from nephthys import runtime
from nephthys.config.store import settings
from nephthys.utils.env import env
from nephthys.utils.slack import app as slack_app
from nephthys.utils.slack import wants_message_event

req_handler = AsyncSlackRequestHandler(slack_app)
_background: set[asyncio.Task] = set()

FORWARDED_HEADERS = (
    "content-type",
    "x-slack-signature",
    "x-slack-request-timestamp",
    "x-slack-retry-num",
    "x-slack-retry-reason",
)
LOG_KEEP = 200


def classify(body: bytes, content_type: str) -> tuple[str, str, dict[str, Any]]:
    """What kind of Slack request this is: (kind, identifier, payload).

    kind is one of: event, interaction, command, system, unknown."""
    text = body.decode("utf-8", errors="replace")
    try:
        if "application/json" in content_type:
            payload = json.loads(text)
        else:
            form = parse_qs(text, keep_blank_values=True)
            if "payload" in form:
                payload = json.loads(form["payload"][0])
            elif "command" in form:
                return "command", form["command"][0], {k: v[0] for k, v in form.items()}
            elif "ssl_check" in form:
                return "system", "ssl_check", {}
            else:
                return "unknown", "", {}
    except (ValueError, IndexError):
        return "unknown", "", {}
    if not isinstance(payload, dict):
        return "unknown", "", {}

    kind = payload.get("type", "")
    if kind == "url_verification":
        return "system", kind, payload
    if kind == "event_callback":
        event = payload.get("event") or {}
        return "event", str(event.get("type", "")), payload
    if kind in ("block_actions", "interactive_message"):
        actions = payload.get("actions") or [{}]
        return (
            "interaction",
            str(actions[0].get("action_id") or payload.get("callback_id", "")),
            payload,
        )
    if kind in ("view_submission", "view_closed"):
        return (
            "interaction",
            str((payload.get("view") or {}).get("callback_id", "")),
            payload,
        )
    if kind in ("shortcut", "message_action", "workflow_step_edit"):
        return "interaction", str(payload.get("callback_id", "")), payload
    if kind == "block_suggestion":
        return "interaction", str(payload.get("action_id", "")), payload
    return "unknown", str(kind), payload


async def has_listener(body: bytes, headers: Mapping[str, str | Sequence[str]]) -> bool:
    """Whether any of Nephthys's Bolt listeners matches this request."""
    bolt_request = AsyncBoltRequest(
        body=body.decode("utf-8", errors="replace"), headers=dict(headers)
    )
    response = BoltResponse(status=404)
    for listener in getattr(slack_app, "_async_listeners", []):
        try:
            if await listener.async_matches(req=bolt_request, resp=response):
                return True
        except Exception:
            logging.debug("Listener match check failed", exc_info=True)
    return False


def acts_on_event(payload: dict[str, Any]) -> bool:
    """Whether Nephthys does anything with this event, beyond having a listener."""
    event = payload.get("event") or {}
    event_type = event.get("type")
    if event_type == "message":
        return wants_message_event(event)
    if event_type in ("member_joined_channel", "member_left_channel"):
        return event.get("channel") in (env.slack_bts_channel, env.slack_ticket_channel)
    return True


def passthrough_target() -> str | None:
    """Where to forward to, or None when passthrough is off or unusable."""
    if not settings.get("feature.passthrough") or settings.get("slack.socket_mode"):
        return None
    url = settings.get("passthrough.url")
    if not url:
        return None
    own = urlparse(settings.get("system.base_url")).netloc
    if own and urlparse(url).netloc == own:
        return None  # forwarding to ourselves would loop forever
    return url


async def _log(
    kind: str, identifier: str, status: int | None, error: str | None, started: float
) -> None:
    if settings.read_only:
        return
    from nephthys.database.tables import PassthroughLog

    try:
        await PassthroughLog(
            kind=kind,
            identifier=identifier[:200],
            status=status,
            error=error[:500] if error else None,
            duration_ms=int((time.monotonic() - started) * 1000),
        ).save()
        await PassthroughLog.raw(
            'DELETE FROM "PassthroughLog" WHERE "id" <= '
            '(SELECT "id" FROM "PassthroughLog" ORDER BY "id" DESC OFFSET {} LIMIT 1)',
            LOG_KEEP,
        )
    except Exception:
        logging.debug("Could not record a passthrough request", exc_info=True)


async def forward(
    url: str,
    body: bytes,
    headers: dict[str, str],
    kind: str,
    identifier: str,
    timeout: float,
) -> tuple[int, bytes, str] | None:
    """Send the request on. Returns (status, body, content type), or None on failure."""
    started = time.monotonic()
    out_headers = {k: headers[k] for k in FORWARDED_HEADERS if k in headers}
    out_headers["user-agent"] = "Nephthys-Passthrough"
    try:
        async with env.session.post(
            url,
            data=body,
            headers=out_headers,
            timeout=ClientTimeout(total=timeout),
            allow_redirects=False,
        ) as res:
            content = await res.read()
            await _log(kind, identifier, res.status, None, started)
            return res.status, content, res.headers.get("content-type", "text/plain")
    except Exception as e:
        reason = (
            "timed out"
            if isinstance(e, asyncio.TimeoutError)
            else (str(e) or type(e).__name__)
        )
        logging.warning(f"Passthrough of {kind} {identifier!r} failed: {reason}")
        await _log(kind, identifier, None, reason, started)
        return None


def _forward_in_background(*args: Any) -> None:
    task = asyncio.get_running_loop().create_task(forward(*args))
    _background.add(task)
    task.add_done_callback(_background.discard)


async def slack_events(req: Request) -> Response:
    body = await req.body()
    headers = {k.lower(): v for k, v in req.headers.items()}
    secret = settings.get("slack.signing_secret")
    if not secret:
        # While the Slack app is being created its signing secret is not known
        # yet, but Slack already checks this URL. Echoing the challenge gives
        # nothing away and lets that check pass.
        kind, identifier, payload = classify(body, headers.get("content-type", ""))
        challenge = payload.get("challenge")
        if identifier == "url_verification" and isinstance(challenge, str):
            return Response(challenge[:200], media_type="text/plain")
        return Response("Slack is not set up on this instance yet", status_code=503)
    if not SignatureVerifier(secret).is_valid_request(body, headers):
        return Response("Invalid Slack signature", status_code=401)

    kind, identifier, payload = classify(body, headers.get("content-type", ""))
    if kind == "system":
        return await req_handler.handle(req)

    target = passthrough_target()
    handled = await has_listener(body, headers)
    if handled and kind == "event":
        handled = acts_on_event(payload)
    raw_event = payload.get("event")
    event: dict[str, Any] = raw_event if isinstance(raw_event, dict) else {}
    runtime.note_event(kind, identifier, event.get("channel"), handled)
    if not handled and identifier == "message":
        logging.debug(
            f"Ignoring a message in {event.get('channel')}: not the help channel "
            f"({env.slack_help_channel})"
        )

    if handled:
        if target and kind == "event" and settings.get("passthrough.copy_all_events"):
            _forward_in_background(target, body, headers, kind, identifier, 10.0)
        return await req_handler.handle(req)

    if not target:
        if kind == "event":
            return Response("", status_code=200)  # nothing to do; stop Slack retrying
        return await req_handler.handle(req)

    if kind == "event":
        # Slack only needs a quick 200 for events, so don't make it wait
        _forward_in_background(target, body, headers, kind, identifier, 10.0)
        return Response("", status_code=200)

    result = await forward(
        target, body, headers, kind, identifier, settings.get("passthrough.timeout")
    )
    if result is None:
        return Response("", status_code=200)
    status, content, content_type = result
    return Response(content, status_code=status, media_type=content_type)
