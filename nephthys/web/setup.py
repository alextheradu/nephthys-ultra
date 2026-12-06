# The setup wizard, and the password-protected repair page that stays
# available afterwards for fixing credentials or regaining admin access.
import asyncio
import functools
import hmac
import json
import logging
import re
import secrets
import time
from typing import Any
from typing import Awaitable
from typing import Callable

from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import RedirectResponse
from starlette.responses import Response

from nephthys import runtime
from nephthys.config import portable
from nephthys.config.audit import record_change
from nephthys.config.legacy import legacy_mode
from nephthys.config.store import settings
from nephthys.config.store import SettingsInvalid
from nephthys.database.tables import User
from nephthys.slack_manifest import current_manifest
from nephthys.slack_manifest import manifest_hash
from nephthys.slack_manifest import ManifestError
from nephthys.slack_manifest import update_existing_manifest
from nephthys.utils.env import env
from nephthys.web import slack_provision
from nephthys.web.auth import public_url
from nephthys.web.core import csrf_ok
from nephthys.web.core import render

SLACK_ID = re.compile(r"^[UW][A-Z0-9]{2,}$")
CREDENTIAL_KEYS = (
    "slack.bot_token",
    "slack.user_token",
    "slack.signing_secret",
    "slack.client_id",
    "slack.client_secret",
)

# Wrong-password attempts per client address: (count, window start). The
# address comes from proxy headers, which a client can forge, so there is also
# a limit across all addresses under the key "*".
_attempts: dict[str, tuple[int, float]] = {}
MAX_ATTEMPTS = 8
# Past this many failures overall, every attempt is slowed down rather than
# refused: refusing would let anyone lock the owner out of the repair page.
MAX_ATTEMPTS_OVERALL = 40
SLOW_DOWN_SECONDS = 2.0
MIN_PASSWORD_LENGTH = 12
ATTEMPT_WINDOW = 300
# How long the setup password unlocks the wizard and repair page in a browser
UNLOCK_SECONDS = 2 * 3600


def _client(req: Request) -> str:
    return req.client.host if req.client else "unknown"


def _count(key: str) -> int:
    count, started = _attempts.get(key, (0, 0.0))
    if time.monotonic() - started > ATTEMPT_WINDOW:
        _attempts.pop(key, None)
        return 0
    return count


def _locked_out(req: Request) -> bool:
    return _count(_client(req)) >= MAX_ATTEMPTS


def _under_attack() -> bool:
    return _count("*") >= MAX_ATTEMPTS_OVERALL


def _note_failure(req: Request) -> None:
    if len(_attempts) > 10000:
        overall = _attempts.get("*")
        _attempts.clear()
        if overall:
            _attempts["*"] = overall
    for key in (_client(req), "*"):
        count = _count(key)
        started = _attempts[key][1] if key in _attempts else time.monotonic()
        _attempts[key] = (count + 1, started)


def unlocked(req: Request) -> bool:
    """Whether this browser entered the setup password recently."""
    when = req.session.get("setup_ok")
    return isinstance(when, (int, float)) and 0 <= time.time() - when < UNLOCK_SECONDS


Handler = Callable[[Request], Awaitable[Response]]


def setup_page(handler: Handler) -> Handler:
    """Requires the setup password (once per browser session) and a CSRF token."""

    @functools.wraps(handler)
    async def wrapped(req: Request) -> Response:
        if legacy_mode():
            return Response(
                "The web UI is off: set SECRET_KEY and SETUP_PASSWORD, then restart.",
                status_code=404,
            )
        if not unlocked(req):
            return RedirectResponse("/setup", status_code=303)
        if req.method != "GET" and not await csrf_ok(req):
            return render(
                req,
                "web/error.jinja",
                status_code=403,
                title="Session expired",
                message="Go back, reload the page and try again.",
            )
        return await handler(req)

    return wrapped


def wizard_step() -> str:
    """Where in the wizard this instance is."""
    if not settings.get("slack.bot_token") or not settings.get("slack.signing_secret"):
        return "/setup/slack"
    if not settings.get("channels.help") or not settings.get("channels.team"):
        return "/setup/channels"
    return "/setup/finish"


async def unlock(req: Request) -> Response:
    """The first page: asks for the setup password."""
    if legacy_mode():
        return Response(
            "The web UI is off: set SECRET_KEY and SETUP_PASSWORD, then restart.",
            status_code=404,
        )
    target = "/setup/repair" if settings.get("setup.complete") else None
    if req.query_params.get("to") == "repair":
        target = "/setup/repair"
    if unlocked(req):
        return RedirectResponse(target or wizard_step(), status_code=303)
    error = None
    status = 200
    if not env.setup_password:
        error = "SETUP_PASSWORD is not set on this deployment. Set it and restart."
    elif len(env.setup_password) < MIN_PASSWORD_LENGTH:
        error = (
            f"SETUP_PASSWORD is too short to be safe. Set one of at least "
            f"{MIN_PASSWORD_LENGTH} characters on the deployment and restart."
        )
    elif req.method == "POST":
        if not await csrf_ok(req):
            error, status = "Reload the page and try again.", 403
        elif _locked_out(req):
            error, status = "Too many wrong passwords. Wait a few minutes.", 429
        else:
            if _under_attack():
                await asyncio.sleep(SLOW_DOWN_SECONDS)
            form = await req.form()
            given = form.get("password")
            if isinstance(given, str) and hmac.compare_digest(
                given.encode(), env.setup_password.encode()
            ):
                req.session["setup_ok"] = time.time()
                return RedirectResponse(target or wizard_step(), status_code=303)
            _note_failure(req)
            logging.info(f"Wrong setup password from {_client(req)}")
            error, status = "That is not the setup password.", 403
    return render(
        req,
        "web/setup_unlock.jinja",
        status_code=status,
        error=error,
        repair=bool(target),
    )


async def _remember_base_url(req: Request) -> None:
    if not settings.get("system.base_url"):
        await settings.set_many(
            {"system.base_url": str(req.base_url).rstrip("/")}, source="setup"
        )


async def _check_bot_token(token: str) -> str | None:
    """Returns an error message if Slack rejects the token."""
    if not token.startswith("xoxb-"):
        return "The bot token should start with xoxb-."
    try:
        await AsyncWebClient(token=token).auth_test()
    except SlackApiError as e:
        return f"Slack did not accept the bot token ({e.response.get('error')})."
    except Exception as e:
        return f"Could not reach Slack to check the bot token: {e}"
    return None


async def _save_credentials(form: Any, *, require_all: bool, source: str) -> str | None:
    """Store whichever credentials were filled in. Returns an error message, if any."""
    values = {}
    for key in CREDENTIAL_KEYS:
        value = form.get(key)
        if isinstance(value, str) and value.strip():
            values[key] = value.strip()
    if require_all:
        missing = [
            k for k in ("slack.bot_token", "slack.signing_secret") if k not in values
        ]
        if missing:
            return "The bot token and signing secret are both needed."
    if "slack.bot_token" in values:
        problem = await _check_bot_token(values["slack.bot_token"])
        if problem:
            return problem
    user_token = values.get("slack.user_token")
    if user_token and not user_token.startswith("xoxp-"):
        return "The user token should start with xoxp-."
    if not values:
        return "Nothing was filled in."
    try:
        await settings.set_many(values, source=source)
    except SettingsInvalid as e:
        return "; ".join(e.errors.values())
    return None


@setup_page
async def slack_step(req: Request) -> Response:
    if settings.get("setup.complete"):
        return RedirectResponse("/setup/repair", status_code=303)
    await _remember_base_url(req)
    error = None
    if req.method == "POST":
        form = await req.form()
        title = form.get("app_title")
        if isinstance(title, str) and title.strip():
            await settings.set_many(
                {"general.app_title": title.strip()[:35]}, source="setup"
            )
        action = form.get("action")
        if action == "create":
            token = form.get("config_token")
            if not isinstance(token, str) or not token.strip():
                error = "Paste an app configuration token."
            else:
                try:
                    manifest = current_manifest()
                    created = await slack_provision.create_app(token.strip(), manifest)
                    values = {
                        "slack.client_id": created.client_id,
                        "slack.client_secret": created.client_secret,
                        "slack.signing_secret": created.signing_secret,
                        "system.slack_app_id": created.app_id,
                        "system.manifest_hash": manifest_hash(manifest),
                    }
                    refresh = form.get("config_refresh_token")
                    if isinstance(refresh, str) and refresh.strip():
                        values["slack.config_refresh_token"] = refresh.strip()
                    await settings.set_many(values, source="setup")
                    state = secrets.token_urlsafe(24)
                    req.session["install_state"] = state
                    return RedirectResponse(
                        slack_provision.install_url(
                            public_url(req, "/setup/slack/callback"), state
                        ),
                        status_code=303,
                    )
                except slack_provision.SlackSetupError as e:
                    error = str(e)
        elif action == "install":
            if not settings.get("slack.client_id"):
                error = "Create the Slack app first."
            else:
                state = secrets.token_urlsafe(24)
                req.session["install_state"] = state
                return RedirectResponse(
                    slack_provision.install_url(
                        public_url(req, "/setup/slack/callback"), state
                    ),
                    status_code=303,
                )
        else:
            error = await _save_credentials(form, require_all=True, source="setup")
            if not error:
                await settings.set_many(
                    {"system.manifest_hash": manifest_hash(current_manifest())},
                    source="setup",
                )
                return RedirectResponse("/setup/channels", status_code=303)
    return render(
        req,
        "web/setup_slack.jinja",
        error=error,
        step=1,
        manifest=json.dumps(current_manifest(), indent=2),
        app_title=settings.get("general.app_title"),
        app_created=bool(settings.get("slack.client_id")),
        status_code=400 if error else 200,
    )


@setup_page
async def slack_callback(req: Request) -> Response:
    """Slack sends the installer back here with a code for the bot and user tokens."""
    expected = req.session.pop("install_state", None)
    state = req.query_params.get("state")
    code = req.query_params.get("code")
    error = None
    if req.query_params.get("error"):
        error = "The install was cancelled in Slack."
    elif (
        not code
        or not expected
        or not state
        or not secrets.compare_digest(state, expected)
    ):
        error = "That install link expired. Start the install again."
    else:
        try:
            tokens = await slack_provision.exchange_install_code(
                code, public_url(req, "/setup/slack/callback")
            )
            values = {"slack.bot_token": tokens["bot_token"]}
            if tokens["user_token"]:
                values["slack.user_token"] = tokens["user_token"]
            await settings.set_many(values, source="setup")
            if tokens["user_id"]:
                req.session["installer"] = tokens["user_id"]
            target = (
                "/setup/repair" if settings.get("setup.complete") else "/setup/channels"
            )
            return RedirectResponse(target, status_code=303)
        except slack_provision.SlackSetupError as e:
            error = str(e)
    return render(
        req,
        "web/setup_slack.jinja",
        error=error,
        step=1,
        manifest=json.dumps(current_manifest(), indent=2),
        app_title=settings.get("general.app_title"),
        app_created=bool(settings.get("slack.client_id")),
        status_code=400,
    )


CHANNEL_FIELDS = (
    (
        "channels.help",
        "Help channel",
        "The public channel where people ask questions.",
        True,
    ),
    (
        "channels.tickets",
        "Tickets channel",
        "A private channel where open questions are tracked.",
        True,
    ),
    (
        "channels.team",
        "Team channel",
        "Its members are helpers and can use this site.",
        True,
    ),
    (
        "channels.heartbeat",
        "Heartbeat channel",
        "Where the bot posts that it is online, and errors. Optional.",
        False,
    ),
)


def parse_channel(value: str) -> str:
    """Accepts a channel ID, a <#C123|name> mention or a link to the channel."""
    value = value.strip()
    match = re.search(r"\b([CG][A-Z0-9]{6,})\b", value)
    return match.group(1) if match else value


async def _check_channel(
    client: AsyncWebClient, channel: str
) -> tuple[str | None, str | None]:
    """Returns (name, problem) for a channel, joining it when the bot can."""
    try:
        info = (await client.conversations_info(channel=channel)).get("channel") or {}
    except SlackApiError as e:
        if e.response.get("error") == "channel_not_found":
            return (
                None,
                "The bot cannot see this channel. If it is private, invite the bot to it first.",
            )
        return None, f"Slack said: {e.response.get('error')}"
    name = info.get("name")
    if not info.get("is_member"):
        if info.get("is_private"):
            return (
                name,
                "The bot is not in this private channel. Invite it, then save again.",
            )
        try:
            await client.conversations_join(channel=channel)
        except SlackApiError as e:
            return (
                name,
                f"The bot could not join (Slack said: {e.response.get('error')}). Invite it by hand.",
            )
    return name, None


@setup_page
async def channels_step(req: Request) -> Response:
    if settings.get("setup.complete"):
        return RedirectResponse("/admin/s/channels", status_code=303)
    if not settings.get("slack.bot_token"):
        return RedirectResponse("/setup/slack", status_code=303)
    errors: dict[str, str] = {}
    values = {key: settings.get(key) for key, *_ in CHANNEL_FIELDS}
    values["people.maintainer"] = settings.get("people.maintainer") or req.session.get(
        "installer", ""
    )
    if req.method == "POST":
        form = await req.form()
        client = env.slack_client
        for key, label, _help, required in CHANNEL_FIELDS:
            raw = form.get(key)
            channel = parse_channel(raw) if isinstance(raw, str) else ""
            values[key] = channel
            if not channel:
                if required:
                    errors[key] = "Needed."
                continue
            if not re.match(r"^[CG][A-Z0-9]{6,}$", channel):
                errors[key] = (
                    "That does not look like a channel ID (they start with C)."
                )
                continue
            _name, problem = await _check_channel(client, channel)
            if problem:
                errors[key] = problem
        maintainer = form.get("people.maintainer")
        maintainer = maintainer.strip() if isinstance(maintainer, str) else ""
        values["people.maintainer"] = maintainer
        if maintainer and not SLACK_ID.match(maintainer):
            errors["people.maintainer"] = (
                "That does not look like a Slack member ID (they start with U)."
            )
        if not errors:
            try:
                await settings.set_many(values, source="setup")
                return RedirectResponse("/setup/finish", status_code=303)
            except SettingsInvalid as e:
                errors.update(e.errors)
    return render(
        req,
        "web/setup_channels.jinja",
        step=2,
        fields=CHANNEL_FIELDS,
        values=values,
        errors=errors,
        status_code=400 if errors else 200,
    )


async def complete_setup(slack_id: str) -> None:
    """Mark setup as finished and make this person the first admin."""
    user = await User.objects().get_or_create(User.slack_id == slack_id)
    await User.update({User.admin: True, User.admin_source: "setup"}).where(
        User.id == user.id
    )
    values: dict[str, Any] = {"setup.complete": True, "system.setup_user": slack_id}
    if not settings.get("people.maintainer"):
        values["people.maintainer"] = slack_id
    await settings.set_many(values, user_id=user.id, source="setup")
    logging.warning(f"Setup finished by slack_id={slack_id}")
    # The help channel may already be full of questions from before this
    # database existed. Without tickets for them, their buttons fail.
    from nephthys.utils import backfill

    backfill.start()


@setup_page
async def finish_step(req: Request) -> Response:
    if settings.get("setup.complete"):
        return RedirectResponse("/admin", status_code=303)
    if wizard_step() != "/setup/finish":
        return RedirectResponse(wizard_step(), status_code=303)
    error = None
    notice = None
    if req.method == "POST":
        form = await req.form()
        action = form.get("action")
        if action == "import":
            upload = form.get("file")
            try:
                if upload is None or isinstance(upload, str):
                    raise portable.ImportError_("Choose a file first.")
                data = portable.parse_export(await upload.read())
                groups = [
                    g
                    for g in data["groups"]
                    if g in portable.GROUP_IDS and g not in ("channels", "credentials")
                ]
                plan = await portable.plan_import(data, groups)
                await portable.apply_import(plan, user_id=None)
                notice = (
                    f"Imported {len(plan.settings)} settings, {len(plan.macros_upsert)} macros "
                    f"and {len(plan.team_tags_add) + len(plan.category_tags_upsert)} tags."
                )
            except portable.ImportError_ as e:
                error = str(e)
            except SettingsInvalid as e:
                error = "The file has values this version rejects: " + "; ".join(
                    e.errors.values()
                )
        elif action == "manual":
            slack_id = form.get("slack_id")
            slack_id = slack_id.strip() if isinstance(slack_id, str) else ""
            if not SLACK_ID.match(slack_id):
                error = "That does not look like a Slack member ID (they start with U)."
            else:
                try:
                    await env.slack_client.users_info(user=slack_id)
                except SlackApiError:
                    error = "Slack does not know a member with that ID."
                if not error:
                    await complete_setup(slack_id)
                    user = await User.objects().get(User.slack_id == slack_id)
                    req.session["user_id"] = user.id if user else None
                    req.session["slack_id"] = slack_id
                    return RedirectResponse("/admin", status_code=303)
    # Say the channels back by name: an ID pasted for the wrong channel looks
    # just as valid as the right one
    chosen = []
    for key, label, _help, _required in CHANNEL_FIELDS:
        channel = settings.get(key)
        if not channel:
            continue
        try:
            info = await env.slack_client.conversations_info(channel=channel)
            name = "#" + ((info.get("channel") or {}).get("name") or channel)
        except Exception:
            name = channel
        chosen.append((label, name))
    return render(
        req,
        "web/setup_finish.jinja",
        step=3,
        error=error,
        notice=notice,
        chosen=chosen,
        sign_in_ready=bool(
            settings.get("slack.client_id") and settings.get("slack.client_secret")
        ),
        installer=req.session.get("installer", ""),
        status_code=400 if error else 200,
    )


@setup_page
async def manifest_merge(req: Request) -> Response:
    """Update a pasted manifest of an existing Slack app with what the bot needs.
    Only shows the result: nothing is saved from the wizard or repair page."""
    try:
        body = json.loads(await req.body())
        text = body.get("manifest") if isinstance(body, dict) else None
        result = update_existing_manifest(text if isinstance(text, str) else "")
    except ManifestError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Bad request."}, status_code=400)
    return JSONResponse(
        {
            "ok": True,
            "text": result["text"],
            "lines": result["lines"],
            "summary": result["summary"],
        }
    )


@setup_page
async def repair(req: Request) -> Response:
    """Fix credentials or regain admin access, at any time, with the setup password."""
    await _remember_base_url(req)
    error = None
    notice = None
    if req.method == "POST":
        form = await req.form()
        action = form.get("action")
        if action == "credentials":
            error = await _save_credentials(form, require_all=False, source="repair")
            if not error:
                notice = "Saved. The bot is reconnecting to Slack."
                if (
                    not settings.get("setup.complete")
                    and wizard_step() == "/setup/finish"
                ):
                    pass
        elif action == "install":
            if not settings.get("slack.client_id"):
                error = "Save the client ID and secret first."
            else:
                state = secrets.token_urlsafe(24)
                req.session["install_state"] = state
                return RedirectResponse(
                    slack_provision.install_url(
                        public_url(req, "/setup/slack/callback"), state
                    ),
                    status_code=303,
                )
        elif action == "admin":
            slack_id = form.get("slack_id")
            slack_id = slack_id.strip() if isinstance(slack_id, str) else ""
            if not SLACK_ID.match(slack_id):
                error = "That does not look like a Slack member ID (they start with U)."
            else:
                user = await User.objects().get_or_create(User.slack_id == slack_id)
                await User.update(
                    {User.admin: True, User.admin_source: "promoted"}
                ).where(User.id == user.id)
                await record_change(
                    f"user:{slack_id}",
                    "not admin",
                    "admin",
                    user_id=None,
                    source="repair",
                )
                logging.warning(
                    f"Admin granted to slack_id={slack_id} from the repair page"
                )
                notice = f"{slack_id} is now an admin."
        elif action == "base_url":
            try:
                await settings.set_many(
                    {"system.base_url": str(req.base_url).rstrip("/")}, source="repair"
                )
                notice = "The public URL was updated to this address."
            except SettingsInvalid as e:
                error = "; ".join(e.errors.values())
    return render(
        req,
        "web/setup_repair.jinja",
        error=error,
        notice=notice,
        manifest=json.dumps(current_manifest(), indent=2),
        base_url=settings.get("system.base_url"),
        here=str(req.base_url).rstrip("/"),
        has={key: bool(settings.get(key)) for key in CREDENTIAL_KEYS},
        undecryptable=sorted(settings.undecryptable),
        slack_state=runtime.state,
        setup_complete=settings.get("setup.complete"),
        status_code=400 if error else 200,
    )
