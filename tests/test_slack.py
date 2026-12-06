import asyncio
import json
import time
from typing import Any
from urllib.parse import urlencode

import pytest
from slack_sdk.signature import SignatureVerifier
from starlette.requests import Request

from nephthys.actions import message_shortcuts as shortcuts
from nephthys.config.store import settings
from nephthys.slack_manifest import build_manifest
from nephthys.slack_manifest import deep_merge
from nephthys.slack_manifest import diff_lines
from nephthys.slack_manifest import extras_of
from nephthys.slack_manifest import manifest_hash
from nephthys.slack_manifest import ManifestError
from nephthys.slack_manifest import merge_into_existing
from nephthys.slack_manifest import parse_pasted_manifest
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


EXISTING_APP = {
    "display_information": {
        "name": "Old Name",
        "description": "My own description",
        "long_description": "Kept as it is",
    },
    "features": {
        "bot_user": {"display_name": "Old Name", "always_online": True},
        "slash_commands": [{"command": "/mine", "url": "https://mine.example/cmd"}],
        "shortcuts": [
            {
                "name": "My shortcut",
                "type": "global",
                "callback_id": "mine",
                "description": "Does my thing",
            },
            {
                "name": "Renamed edit",
                "type": "message",
                "callback_id": shortcuts.EDIT_SHORTCUT,
                "description": "Mine",
            },
        ],
    },
    "oauth_config": {
        "redirect_urls": ["https://mine.example/oauth"],
        "scopes": {"bot": ["pins:read", "chat:write"]},
    },
    "settings": {
        "event_subscriptions": {
            "request_url": "https://mine.example/events",
            "bot_events": ["reaction_added", "message.channels"],
        },
        "org_deploy_enabled": True,
        "socket_mode_enabled": True,
    },
}


def test_existing_manifest_gains_what_the_bot_needs_and_loses_nothing():
    required = build_manifest("https://bot.example.com", "Bot")
    merged = merge_into_existing(EXISTING_APP, required)

    # Everything of theirs is still there
    assert merged["display_information"]["long_description"] == "Kept as it is"
    assert merged["display_information"]["description"] == "My own description"
    assert merged["features"]["bot_user"]["always_online"] is True
    assert merged["settings"]["org_deploy_enabled"] is True
    assert (
        merged["features"]["slash_commands"]
        == EXISTING_APP["features"]["slash_commands"]
    )
    scopes = merged["oauth_config"]["scopes"]
    assert scopes["bot"][:2] == ["pins:read", "chat:write"]
    assert "https://mine.example/oauth" in merged["oauth_config"]["redirect_urls"]
    events = merged["settings"]["event_subscriptions"]
    assert "reaction_added" in events["bot_events"]

    # And everything the bot needs was added, once
    assert set(required["oauth_config"]["scopes"]["bot"]) <= set(scopes["bot"])
    assert scopes["bot"].count("chat:write") == 1
    assert scopes["user"] == required["oauth_config"]["scopes"]["user"]
    assert events["request_url"] == "https://bot.example.com/slack/events"
    assert events["bot_events"].count("message.channels") == 1
    assert merged["settings"]["socket_mode_enabled"] is False
    assert merged["settings"]["interactivity"]["is_enabled"] is True
    callbacks = [s["callback_id"] for s in merged["features"]["shortcuts"]]
    assert sorted(callbacks) == sorted(
        ["mine", shortcuts.EDIT_SHORTCUT, shortcuts.DELETE_SHORTCUT]
    )
    assert merged["features"]["shortcuts"][1]["name"] == "Renamed edit"
    # The input is not touched
    assert EXISTING_APP["settings"]["socket_mode_enabled"] is True

    # Merging again changes nothing
    assert merge_into_existing(merged, required) == merged
    assert diff_lines(merged, merged)[1] == []


def test_diff_lines_mark_exactly_what_changed():
    required = build_manifest("https://bot.example.com", "Bot")
    merged = merge_into_existing(EXISTING_APP, required)
    lines, summary = diff_lines(EXISTING_APP, merged)
    assert "\n".join(line["text"] for line in lines) == json.dumps(merged, indent=2)

    def mark_of(fragment: str) -> dict:
        found = [line for line in lines if fragment in line["text"]]
        assert len(found) == 1, fragment
        return found[0]

    assert mark_of('"pins:read"')["mark"] == ""
    assert mark_of('"/mine"')["mark"] == ""
    assert mark_of('"long_description"')["mark"] == ""
    assert mark_of('"files:write"')["mark"] == "added"
    assert mark_of('"interactivity"')["mark"] == "added"
    assert mark_of('"message_menu_options_url"')["mark"] == "added"
    replaced = mark_of('"socket_mode_enabled"')
    assert replaced["mark"] == "replaced" and replaced["old"] == "true"
    urls = [line for line in lines if '"request_url"' in line["text"]]
    assert [u["mark"] for u in urls] == ["replaced", "added"]
    assert urls[0]["old"] == '"https://mine.example/events"'
    assert mark_of('"Renamed edit"')["mark"] == ""
    assert mark_of('"Delete bot message"')["mark"] == "added"

    assert "Added settings.interactivity" in summary
    assert any(
        s.startswith("Added to oauth_config.scopes.bot: ") and "files:write" in s
        for s in summary
    )
    assert "Changed settings.socket_mode_enabled from true to false" in summary
    assert not any("message_menu_options_url" in s for s in summary)
    assert not any("slash_commands" in s for s in summary)


def test_extras_of_a_merged_manifest_rebuild_it():
    plain = build_manifest("https://bot.example.com", "Bot")
    merged = merge_into_existing(EXISTING_APP, plain)
    extras = extras_of(merged, plain)
    assert extras["features"]["slash_commands"][0]["command"] == "/mine"
    assert extras["oauth_config"]["scopes"] == {"bot": ["pins:read"]}
    assert extras["settings"]["org_deploy_enabled"] is True
    assert "socket_mode_enabled" not in extras["settings"]
    assert "name" not in extras["display_information"]
    rebuilt = build_manifest("https://bot.example.com", "Bot", extras)
    # Same content; only the order within lists may differ
    assert merge_into_existing(rebuilt, merged) == rebuilt
    assert merge_into_existing(merged, rebuilt) == merged
    assert extras_of(plain, plain) == {}


def test_pasted_manifest_is_read_as_json_or_yaml():
    as_json = parse_pasted_manifest('  {"display_information": {"name": "A"}} ')
    as_yaml = parse_pasted_manifest("display_information:\n  name: A\n")
    assert as_json == as_yaml == {"display_information": {"name": "A"}}
    for bad in (
        "",
        "   ",
        "[1, 2]",
        "just words",
        "{not: [valid",
        "a: !!python/object:os.x {}",
    ):
        with pytest.raises(ManifestError):
            parse_pasted_manifest(bad)
    with pytest.raises(ManifestError):
        parse_pasted_manifest("x" * 300_000)


# -- importing past tickets ---------------------------------------------------
def _plan(message, replies=(), **kwargs) -> Any:
    from datetime import datetime
    from datetime import UTC

    from nephthys.utils.backfill import plan_ticket

    options = {
        "backend_ts": None,
        "bot_user_id": "U0BOT",
        "helpers": {"U0HELPER"},
        "now": datetime.fromtimestamp(1700100000, UTC),
        "quiet_days": 7,
    }
    options.update(kwargs)
    return plan_ticket(message, list(replies), **options)


def test_past_messages_that_are_not_questions_are_not_imported():
    assert (
        _plan({"ts": "1700000000.000100", "subtype": "channel_join", "user": "U1"})
        is None
    )
    assert _plan({"ts": "1700000000.000100", "bot_id": "B1", "user": "U0BOT"}) is None
    broadcast = {
        "ts": "1700000000.000200",
        "thread_ts": "1700000000.000100",
        "subtype": "thread_broadcast",
        "user": "U1",
    }
    assert _plan(broadcast) is None
    forwarded = {
        "ts": "1700000000.000100",
        "bot_id": "B1",
        "metadata": {
            "event_type": "nephthys_plus_forward",
            "event_payload": {"ticket": True, "source_user_id": "U0ASKER"},
        },
    }
    assert _plan(forwarded)["author"] == "U0ASKER"


def test_a_resolved_past_thread_becomes_a_closed_ticket_with_its_history():
    from nephthys.database.enums import TicketStatus
    from nephthys.database.enums import UserType

    question = {
        "ts": "1700000000.000100",
        "user": "U0ASKER",
        "text": "How do I ship?",
        "reactions": [{"name": "white_check_mark", "users": ["U0BOT"], "count": 1}],
    }
    replies = [
        question,
        {"ts": "1700000010.000000", "user": "U0BOT", "bot_id": "B1", "text": "hi"},
        {"ts": "1700000020.000000", "user": "U0OTHER", "text": "try this"},
        {"ts": "1700000030.000000", "user": "U0HELPER", "text": "do that"},
        {"ts": "1700000040.000000", "user": "U0ASKER", "text": "thanks"},
        {"ts": "1700000050.000000", "user": "U0BOT", "bot_id": "B1", "text": "done"},
    ]
    plan = _plan(question, replies)
    assert plan["status"] == TicketStatus.CLOSED
    assert plan["author"] == "U0ASKER" and plan["description"] == "How do I ship?"
    assert plan["first_reply_at"].timestamp() == 1700000020
    assert plan["assigned_to"] == plan["closed_by"] == "U0HELPER"
    assert plan["assigned_at"].timestamp() == 1700000030
    assert plan["last_msg_at"].timestamp() == 1700000040
    assert plan["last_msg_by"] == UserType.AUTHOR
    assert plan["closed_at"].timestamp() == 1700000050
    assert plan["bot_messages"] == ["1700000010.000000", "1700000050.000000"]
    assert plan["ticket_ts"] == plan["msg_ts"] == "1700000000.000100"


def test_unresolved_past_threads_are_open_only_while_still_fresh():
    from nephthys.database.enums import TicketStatus

    thinking = [{"name": "thinking_face", "users": ["U0BOT"], "count": 1}]
    fresh = {"ts": "1700090000.000100", "user": "U0ASKER", "reactions": thinking}
    assert _plan(fresh)["status"] == TicketStatus.OPEN
    assert _plan(fresh)["closed_at"] is None
    answered = _plan(fresh, [{"ts": "1700090100.000000", "user": "U0HELPER"}])
    assert answered["status"] == TicketStatus.IN_PROGRESS
    assert answered["closed_by"] is None

    # A backend message in the tickets channel also means it is open
    tracked = _plan(
        {"ts": "1700090000.000100", "user": "U0ASKER"},
        backend_ts="1700090001.000000",
    )
    assert tracked["status"] == TicketStatus.OPEN
    assert tracked["ticket_ts"] == "1700090001.000000"

    # Nothing marks it as a ticket at all: it is history, not work to do
    assert (
        _plan({"ts": "1700090000.000100", "user": "U0ASKER"})["status"]
        == TicketStatus.CLOSED
    )

    # Open on paper, but silent for longer than the stale limit: importing it
    # as open would have the stale closer post in a long-dead thread
    old = {"ts": "1690000000.000100", "user": "U0ASKER", "reactions": thinking}
    abandoned = _plan(old, [{"ts": "1690000100.000000", "user": "U0HELPER"}])
    assert abandoned["status"] == TicketStatus.CLOSED
    assert abandoned["closed_by"] is None
    assert abandoned["closed_at"].timestamp() == 1690000100


def test_backend_messages_are_matched_to_their_thread_by_link():
    from nephthys.utils.backfill import backend_links

    message = {
        "text": "New question from <@U1>: hi",
        "blocks": [
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": "Submitted by <@U1>. <https://x.slack.com/archives/C0HELP0001/p1700000000000100|View thread>.",
                    }
                ],
            }
        ],
    }
    assert backend_links(message, "C0HELP0001") == ["1700000000.000100"]
    assert backend_links(message, "C0OTHER") == []
    assert backend_links({"text": "nothing"}, "C0HELP0001") == []


def test_a_deleted_question_is_only_cleaned_up_when_nobody_else_spoke():
    from nephthys.events.message_deletion import someone_else_replied

    def spoke(*replies):
        return someone_else_replied(list(replies), "U0ASKER", "U0BOT", "B0BOT")

    bot = {"ts": "1.1", "user": "U0BOT"}
    with_logo = {"ts": "1.2", "bot_id": "B0BOT", "subtype": "bot_message"}
    asker = {"ts": "1.3", "user": "U0ASKER"}
    assert not spoke()
    assert not spoke(bot, with_logo, asker, bot, bot)
    assert spoke(bot, {"ts": "1.4", "user": "U0HELPER"})
    # another app, and a macro the bot posted in a helper's name
    assert spoke(bot, {"ts": "1.5", "bot_id": "B0OTHER"})
    assert spoke(bot, {**with_logo, "username": "A Helper"})
