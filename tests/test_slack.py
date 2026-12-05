import asyncio
import json
import time
from urllib.parse import urlencode

import pytest
from slack_sdk.signature import SignatureVerifier
from starlette.requests import Request

from nephthys.actions import message_shortcuts as shortcuts
from nephthys.config.store import settings
from nephthys.slack_manifest import build_manifest
from nephthys.slack_manifest import deep_merge
from nephthys.slack_manifest import manifest_hash
from nephthys.utils.env import env
from nephthys.web import slack_endpoint
from nephthys.web.slack_endpoint import classify

SECRET = "signing-secret"


def interaction(payload: dict) -> tuple[bytes, str]:
    return urlencode(
        {"payload": json.dumps(payload)}
    ).encode(), "application/x-www-form-urlencoded"


def event(inner: dict) -> tuple[bytes, str]:
    return json.dumps(
        {"type": "event_callback", "team_id": "T0TEAM", "event": inner}
    ).encode(), "application/json"


def signed_request(
    body: bytes, content_type: str, secret: str = SECRET, timestamp: int | None = None
) -> Request:
    ts = str(timestamp or int(time.time()))
    headers = {
        "content-type": content_type,
        "x-slack-request-timestamp": ts,
        "x-slack-signature": SignatureVerifier(secret).generate_signature(
            timestamp=ts, body=body
        ),
    }

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/slack/events",
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
    }
    return Request(scope, receive)


class FakeUpstream:
    """Stands in for aiohttp's session: the owner's server behind passthrough."""

    def __init__(self, status=200, body=b'{"ok":true}', delay=0.0, error=None):
        self.status, self.body, self.delay, self.error = status, body, delay, error
        self.requests: list[dict] = []

    def post(self, url, data=None, headers=None, timeout=None, allow_redirects=True):
        upstream = self

        class Call:
            async def __aenter__(self):
                upstream.requests.append({"url": url, "data": data, "headers": headers})
                if upstream.error:
                    raise upstream.error
                if upstream.delay:
                    await asyncio.wait_for(
                        asyncio.sleep(upstream.delay),
                        timeout.total if timeout else None,
                    )
                return self

            async def __aexit__(self, *exc):
                return False

            status = upstream.status
            headers = {"content-type": "application/json"}

            async def read(self):
                return upstream.body

        return Call()


@pytest.fixture()
def configured(monkeypatch, slack):
    values = {
        "setup.complete": True,
        "slack.bot_token": "xoxb-good",
        "slack.signing_secret": SECRET,
        "channels.help": "C0HELP0001",
        "channels.team": "C0TEAM0001",
        "channels.tickets": "C0TICKETS1",
        "system.base_url": "https://bot.example.com",
    }
    monkeypatch.setattr(settings, "_values", values)
    monkeypatch.setattr(settings, "read_only", True)  # no database in these tests
    return values


# -- classify -----------------------------------------------------------------
def test_classify_recognises_each_kind():
    assert classify(*event({"type": "message"}))[:2] == ("event", "message")
    assert classify(
        *interaction({"type": "block_actions", "actions": [{"action_id": "my_button"}]})
    )[:2] == ("interaction", "my_button")
    assert classify(
        *interaction(
            {
                "type": "view_submission",
                "view": {"type": "modal", "callback_id": "my_modal"},
            }
        )
    )[:2] == ("interaction", "my_modal")
    assert classify(
        *interaction({"type": "message_action", "callback_id": "my_shortcut"})
    )[:2] == ("interaction", "my_shortcut")
    assert classify(*interaction({"type": "block_suggestion", "action_id": "my_menu"}))[
        :2
    ] == ("interaction", "my_menu")
    assert classify(
        urlencode({"command": "/mine", "text": "x"}).encode(),
        "application/x-www-form-urlencoded",
    )[:2] == ("command", "/mine")
    assert (
        classify(b'{"type":"url_verification","challenge":"c"}', "application/json")[0]
        == "system"
    )
    assert classify(b"ssl_check=1", "application/x-www-form-urlencoded")[0] == "system"


@pytest.mark.parametrize(
    "body", [b"", b"not json", b"[1,2]", b"payload=%7Bbroken", b"\xff\xfe"]
)
def test_classify_survives_garbage(body):
    assert classify(body, "application/json")[0] == "unknown"
    assert classify(body, "application/x-www-form-urlencoded")[0] in (
        "unknown",
        "system",
    )


# -- which requests are Nephthys's --------------------------------------------
async def test_nephthys_claims_her_own_interactions():
    for action in (
        "mark_resolved",
        "ask_ai",
        "reopen-button",
        "feedback-button",
        "team-tag-list",
        "add-macro",
    ):
        body, ct = interaction(
            {
                "type": "block_actions",
                "actions": [{"action_id": action, "type": "button"}],
            }
        )
        assert await slack_endpoint.has_listener(body, {"content-type": ct}), action
    for callback in (shortcuts.EDIT_SHORTCUT, shortcuts.DELETE_SHORTCUT):
        body, ct = interaction({"type": "message_action", "callback_id": callback})
        assert await slack_endpoint.has_listener(body, {"content-type": ct}), callback
    for view in (
        "submit-feedback",
        "macro_form",
        shortcuts.EDIT_VIEW,
        shortcuts.DELETE_VIEW,
    ):
        body, ct = interaction(
            {"type": "view_submission", "view": {"type": "modal", "callback_id": view}}
        )
        assert await slack_endpoint.has_listener(body, {"content-type": ct}), view


async def test_nephthys_does_not_claim_other_peoples_requests():
    cases = [
        interaction(
            {
                "type": "block_actions",
                "actions": [{"action_id": "my_button", "type": "button"}],
            }
        ),
        interaction(
            {
                "type": "view_submission",
                "view": {"type": "modal", "callback_id": "my_modal"},
            }
        ),
        interaction({"type": "shortcut", "callback_id": "my_global_shortcut"}),
        (urlencode({"command": "/mine"}).encode(), "application/x-www-form-urlencoded"),
        event({"type": "reaction_added"}),
    ]
    for body, ct in cases:
        assert not await slack_endpoint.has_listener(body, {"content-type": ct}), body


def test_acts_only_on_events_in_her_channels(configured):
    acts = slack_endpoint.acts_on_event
    assert acts({"event": {"type": "message", "channel": "C0HELP0001"}})
    assert not acts({"event": {"type": "message", "channel": "C0OTHER001"}})
    assert acts({"event": {"type": "member_joined_channel", "channel": "C0TEAM0001"}})
    assert not acts(
        {"event": {"type": "member_joined_channel", "channel": "C0OTHER001"}}
    )
    assert acts({"event": {"type": "app_home_opened"}})


# -- the endpoint -------------------------------------------------------------
async def test_rejects_unsigned_and_wrongly_signed_requests(configured):
    body, ct = event({"type": "reaction_added"})
    assert (
        await slack_endpoint.slack_events(signed_request(body, ct, secret="wrong"))
    ).status_code == 401
    old = int(time.time()) - 3600
    assert (
        await slack_endpoint.slack_events(signed_request(body, ct, timestamp=old))
    ).status_code == 401


async def test_not_set_up_answers_503(monkeypatch):
    monkeypatch.setattr(settings, "_values", {})
    body, ct = event({"type": "message"})
    assert (
        await slack_endpoint.slack_events(signed_request(body, ct))
    ).status_code == 503


async def test_passthrough_off_quietly_accepts_unhandled_events(
    configured, monkeypatch
):
    upstream = FakeUpstream()
    monkeypatch.setattr(env, "session", upstream, raising=False)
    body, ct = event({"type": "reaction_added"})
    response = await slack_endpoint.slack_events(signed_request(body, ct))
    assert response.status_code == 200 and upstream.requests == []


async def test_passthrough_relays_interactions_with_slack_headers(
    configured, monkeypatch
):
    configured.update(
        {
            "feature.passthrough": True,
            "passthrough.url": "https://mine.example.com/slack",
        }
    )
    upstream = FakeUpstream(status=200, body=b'{"response_action":"clear"}')
    monkeypatch.setattr(env, "session", upstream, raising=False)
    body, ct = interaction(
        {
            "type": "view_submission",
            "view": {"type": "modal", "callback_id": "my_modal"},
        }
    )
    request = signed_request(body, ct)
    response = await slack_endpoint.slack_events(request)
    assert (
        response.status_code == 200 and response.body == b'{"response_action":"clear"}'
    )
    sent = upstream.requests[0]
    assert sent["url"] == "https://mine.example.com/slack" and sent["data"] == body
    # the owner's server can verify the request with the same signing secret
    assert SignatureVerifier(SECRET).is_valid_request(sent["data"], sent["headers"])


async def test_passthrough_keeps_nephthys_requests_to_herself(configured, monkeypatch):
    configured.update(
        {
            "feature.passthrough": True,
            "passthrough.url": "https://mine.example.com/slack",
        }
    )
    upstream = FakeUpstream()
    monkeypatch.setattr(env, "session", upstream, raising=False)

    async def bolt(req):
        from starlette.responses import Response

        return Response("handled by bolt")

    monkeypatch.setattr(slack_endpoint.req_handler, "handle", bolt)
    body, ct = interaction(
        {
            "type": "block_actions",
            "actions": [{"action_id": "mark_resolved", "type": "button"}],
        }
    )
    response = await slack_endpoint.slack_events(signed_request(body, ct))
    assert response.body == b"handled by bolt" and upstream.requests == []


async def test_passthrough_forwards_ignored_events_without_waiting(
    configured, monkeypatch
):
    configured.update(
        {
            "feature.passthrough": True,
            "passthrough.url": "https://mine.example.com/slack",
        }
    )
    upstream = FakeUpstream(delay=0.05)
    monkeypatch.setattr(env, "session", upstream, raising=False)
    body, ct = event({"type": "message", "channel": "C0OTHER001", "text": "hi"})
    response = await slack_endpoint.slack_events(signed_request(body, ct))
    assert response.status_code == 200
    await asyncio.gather(*slack_endpoint._background)
    assert len(upstream.requests) == 1


async def test_passthrough_slow_or_broken_server_still_answers_slack(
    configured, monkeypatch
):
    configured.update(
        {
            "feature.passthrough": True,
            "passthrough.url": "https://mine.example.com/slack",
            "passthrough.timeout": 0.2,
        }
    )
    body, ct = interaction(
        {
            "type": "block_actions",
            "actions": [{"action_id": "my_button", "type": "button"}],
        }
    )
    for upstream in (
        FakeUpstream(delay=5),
        FakeUpstream(error=ConnectionError("refused")),
    ):
        monkeypatch.setattr(env, "session", upstream, raising=False)
        started = time.monotonic()
        response = await slack_endpoint.slack_events(signed_request(body, ct))
        assert response.status_code == 200 and response.body == b""
        assert time.monotonic() - started < 1.5


def test_passthrough_never_targets_itself_or_socket_mode(configured):
    configured.update(
        {
            "feature.passthrough": True,
            "passthrough.url": "https://bot.example.com/slack/events",
        }
    )
    assert slack_endpoint.passthrough_target() is None
    configured.update(
        {"passthrough.url": "https://mine.example.com/slack", "slack.socket_mode": True}
    )
    assert slack_endpoint.passthrough_target() is None
    configured.update({"slack.socket_mode": False})
    assert slack_endpoint.passthrough_target() == "https://mine.example.com/slack"


# -- message shortcuts ---------------------------------------------------------
def test_own_message_detection():
    assert shortcuts.is_own_message({"bot_id": "B1"}, "U1", "B1")
    assert shortcuts.is_own_message({"user": "U1"}, "U1", None)
    assert not shortcuts.is_own_message({"user": "U2", "bot_id": "B2"}, "U1", "B1")
    assert not shortcuts.is_own_message({"user": "U2"}, None, None)


def test_editing_keeps_buttons():
    message = {
        "text": "fallback",
        "blocks": [
            {"type": "section", "text": {"type": "mrkdwn", "text": "old text"}},
            {
                "type": "actions",
                "elements": [{"type": "button", "action_id": "mark_resolved"}],
            },
        ],
    }
    assert shortcuts.editable_text(message) == "old text"
    blocks = shortcuts.with_new_text(message, "new text")
    assert blocks is not None
    assert blocks[0]["text"]["text"] == "new text"
    assert blocks[1] == message["blocks"][1]
    assert message["blocks"][0]["text"]["text"] == "old text"  # original untouched


def test_editing_plain_messages_sends_no_blocks():
    plain = {"text": "hello", "blocks": [{"type": "rich_text", "elements": []}]}
    assert shortcuts.editable_text(plain) == "hello"
    assert shortcuts.with_new_text(plain, "new") is None
    assert shortcuts.with_new_text({"text": "hello"}, "new") is None


# -- manifest -----------------------------------------------------------------
def test_manifest_has_what_the_bot_needs():
    manifest = build_manifest("https://bot.example.com/", "My Bot")
    assert (
        manifest["settings"]["event_subscriptions"]["request_url"]
        == "https://bot.example.com/slack/events"
    )
    assert (
        "https://bot.example.com/oauth/callback"
        in manifest["oauth_config"]["redirect_urls"]
    )
    callbacks = {s["callback_id"] for s in manifest["features"]["shortcuts"]}
    assert callbacks == {shortcuts.EDIT_SHORTCUT, shortcuts.DELETE_SHORTCUT}
    assert "commands" in manifest["oauth_config"]["scopes"]["bot"]
    # Slack rejects message_metadata_posted without a metadata subscription
    from nephthys.macros.forward import FORWARD_EVENT_TYPE

    events = manifest["settings"]["event_subscriptions"]
    assert "message_metadata_posted" in events["bot_events"]
    assert events["metadata_subscriptions"] == [
        {"app_id": "*", "event_type": FORWARD_EVENT_TYPE}
    ]


def test_extra_manifest_is_merged_not_replaced():
    extra = {
        "features": {
            "slash_commands": [
                {"command": "/mine", "url": "https://bot.example.com/slack/events"}
            ]
        },
        "oauth_config": {"scopes": {"bot": ["reactions:read", "pins:read"]}},
        "settings": {"event_subscriptions": {"bot_events": ["reaction_added"]}},
    }
    base = build_manifest("https://bot.example.com", "Bot")
    merged = build_manifest("https://bot.example.com", "Bot", extra)
    scopes = merged["oauth_config"]["scopes"]["bot"]
    assert (
        "pins:read" in scopes
        and "chat:write" in scopes
        and scopes.count("reactions:read") == 1
    )
    assert "reaction_added" in merged["settings"]["event_subscriptions"]["bot_events"]
    assert "message.channels" in merged["settings"]["event_subscriptions"]["bot_events"]
    assert merged["features"]["slash_commands"][0]["command"] == "/mine"
    assert manifest_hash(base) != manifest_hash(merged)
    assert deep_merge({"a": [1]}, {"a": [1, 2], "b": {"c": 1}}) == {
        "a": [1, 2],
        "b": {"c": 1},
    }
