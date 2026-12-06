# End-to-end tests of the web UI against a real database, with Slack faked.
#
# They run in order within this file: setup first, then the pages it unlocks.
import io
import json
import re
import time
from urllib.parse import parse_qs
from urllib.parse import urlparse

import pytest
from slack_sdk.signature import SignatureVerifier
from starlette.testclient import TestClient

from nephthys.config.registry import REGISTRY
from nephthys.config.store import settings

pytestmark = pytest.mark.db

TABLES = (
    '"Setting", "ConfigChange", "PassthroughLog", "Macro", "Feedback", "BotMessage", '
    '"tags_on_tickets", "user_tag_subscriptions", "Ticket", "Tag", "CategoryTag", "api_key", "Asset", "User"'
)


@pytest.fixture(scope="module")
def app_client():
    """One running app for the whole module, starting from an empty database."""
    import asyncio

    import asyncpg

    async def wipe():
        import os

        conn = await asyncpg.connect(os.environ["DATABASE_URL"])
        await conn.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
        await conn.close()

    asyncio.run(wipe())
    from nephthys.utils.starlette import app

    with TestClient(
        app, base_url="https://testserver", follow_redirects=False
    ) as client:
        yield client


@pytest.fixture()
def client(app_client, slack):
    """The shared app with a fresh, signed-out browser."""
    app_client.cookies.clear()
    return app_client


def csrf_of(response) -> str:
    match = re.search(r'name="csrf" content="([^"]+)"', response.text)
    assert match, "page has no CSRF token"
    return match.group(1)


def run(client, coroutine_function, *args):
    """Run database code on the app's own event loop."""
    return client.portal.call(coroutine_function, *args)


def sign_in(
    client, slack, slack_id: str, expect: int = 303, keep_session: bool = False
):
    """Go through Sign in with Slack as the given person."""
    if not keep_session:
        client.get("/logout")
    slack.signin_user = slack_id
    start = client.get("/login?go=1&next=/admin")
    assert start.status_code == 303, start.text
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    done = client.get(f"/oauth/callback?code=good-code&state={state}")
    assert done.status_code == expect, done.text
    return done


def api(client, path: str, body: dict, token: str | None = None):
    if token is None:
        token = csrf_of(client.get("/admin/history"))
    return client.post(
        path, json=body, headers={"X-CSRF-Token": token, "Accept": "application/json"}
    )


async def make_user(slack_id: str, helper: bool = False, admin: bool = False):
    from nephthys.database.tables import User

    user = await User.objects().get_or_create(User.slack_id == slack_id)
    await User.update(
        {User.helper: helper, User.admin: admin, User.username: slack_id.lower()}
    ).where(User.id == user.id)


# ---------------------------------------------------------------------------
# Before setup
# ---------------------------------------------------------------------------
def test_fresh_instance_is_healthy_and_sends_everyone_to_setup(client):
    assert client.get("/health").json()["healthy"] is True
    assert client.get("/").headers["location"] == "/setup"
    assert client.get("/admin").headers["location"] == "/setup"
    assert client.get("/admin/s/messages").headers["location"] == "/setup"
    # the wizard's later steps need the password first
    for path in ("/setup/slack", "/setup/channels", "/setup/finish", "/setup/repair"):
        assert client.get(path).headers["location"] == "/setup", path


def test_slack_requests_are_refused_until_set_up(client):
    assert (
        client.post(
            "/slack/events", content=b"{}", headers={"content-type": "application/json"}
        ).status_code
        == 503
    )


def test_setup_password_is_required_and_checked(client):
    page = client.get("/setup")
    token = csrf_of(page)
    wrong = client.post("/setup", data={"_csrf": token, "password": "guess"})
    assert wrong.status_code == 403 and "not the setup password" in wrong.text
    no_csrf = client.post("/setup", data={"password": "test-setup-password"})
    assert no_csrf.status_code == 403
    right = client.post(
        "/setup", data={"_csrf": token, "password": "test-setup-password"}
    )
    assert right.status_code == 303 and right.headers["location"] == "/setup/slack"


def unlock(client) -> str:
    token = csrf_of(client.get("/setup"))
    client.post("/setup", data={"_csrf": token, "password": "test-setup-password"})
    return token


def test_wizard_slack_step_shows_manifest_for_this_address(client):
    unlock(client)
    page = client.get("/setup/slack")
    assert page.status_code == 200
    assert "https://testserver/slack/events" in page.text
    assert "https://testserver/oauth/callback" in page.text


def test_wizard_updates_a_pasted_manifest_without_saving(client):
    token = unlock(client)
    headers = {"X-CSRF-Token": token, "Accept": "application/json"}
    pasted = {
        "display_information": {"name": "Mine"},
        "features": {"slash_commands": [{"command": "/mine", "url": "https://x.y"}]},
        "oauth_config": {"scopes": {"bot": ["pins:read"]}},
    }
    done = client.post(
        "/setup/manifest/merge", json={"manifest": json.dumps(pasted)}, headers=headers
    )
    assert done.status_code == 200, done.text
    merged = json.loads(done.json()["text"])
    assert merged["features"]["slash_commands"] == pasted["features"]["slash_commands"]
    assert {"pins:read", "chat:write"} <= set(merged["oauth_config"]["scopes"]["bot"])
    assert (
        merged["settings"]["event_subscriptions"]["request_url"]
        == "https://testserver/slack/events"
    )
    marks = {line["text"].strip(): line["mark"] for line in done.json()["lines"]}
    assert marks['"pins:read",'] == "" and marks['"chat:write",'] == "added"
    assert done.json()["summary"]
    assert settings.get("slack.extra_manifest") == {}

    bad = client.post(
        "/setup/manifest/merge", json={"manifest": "nope"}, headers=headers
    )
    assert bad.status_code == 400 and "manifest" in bad.json()["error"]
    no_csrf = client.post("/setup/manifest/merge", json={"manifest": "{}"})
    assert no_csrf.status_code == 403
    client.cookies.clear()
    locked = client.post(
        "/setup/manifest/merge", json={"manifest": "{}"}, headers=headers
    )
    assert locked.status_code == 303


def test_wizard_rejects_a_bad_bot_token(client, slack):
    token = unlock(client)
    bad = client.post(
        "/setup/slack",
        data={
            "_csrf": token,
            "action": "manual",
            "app_title": "Test Bot",
            "slack.bot_token": "xoxb-wrong",
            "slack.signing_secret": "s",
        },
    )
    assert bad.status_code == 400 and "did not accept the bot token" in bad.text
    missing = client.post(
        "/setup/slack",
        data={"_csrf": token, "action": "manual", "slack.bot_token": "xoxb-good"},
    )
    assert missing.status_code == 400
    assert settings.get("slack.bot_token") == ""


def test_wizard_can_create_the_slack_app_and_install_it(client, slack):
    token = unlock(client)
    created = client.post(
        "/setup/slack",
        data={
            "_csrf": token,
            "action": "create",
            "app_title": "Test Bot",
            "config_token": "xoxe.xoxp-1",
        },
    )
    assert created.status_code == 303
    target = urlparse(created.headers["location"])
    assert target.netloc == "slack.com" and target.path == "/oauth/v2/authorize"
    query = parse_qs(target.query)
    assert query["client_id"] == ["111.222"]
    assert query["redirect_uri"] == ["https://testserver/setup/slack/callback"]
    sent_manifest = json.loads(slack.called("apps.manifest.create")[0]["manifest"])
    assert sent_manifest["display_information"]["name"] == "Test Bot"

    forged = client.get("/setup/slack/callback?code=install-code&state=forged")
    assert forged.status_code == 400
    assert settings.get("slack.bot_token") == ""

    created = client.post("/setup/slack", data={"_csrf": token, "action": "install"})
    state = parse_qs(urlparse(created.headers["location"]).query)["state"][0]
    done = client.get(f"/setup/slack/callback?code=install-code&state={state}")
    assert done.status_code == 303 and done.headers["location"] == "/setup/channels"
    assert settings.get("slack.bot_token") == "xoxb-good"
    assert settings.get("slack.user_token") == "xoxp-installer"
    assert settings.get("slack.signing_secret") == "created-signing"
    assert settings.get("slack.client_secret") == "created-secret"


def test_wizard_checks_channels_and_joins_public_ones(client, slack):
    token = unlock(client)
    bad = client.post(
        "/setup/channels",
        data={
            "_csrf": token,
            "channels.help": "C0PRIVATE1",
            "channels.tickets": "C0MISSING1",
            "channels.team": "general",
            "people.maintainer": "sam",
        },
    )
    assert bad.status_code == 400
    assert "not in this private channel" in bad.text
    assert "cannot see this channel" in bad.text
    assert "does not look like a channel ID" in bad.text
    assert "does not look like a Slack member ID" in bad.text
    assert settings.get("channels.help") == ""

    good = client.post(
        "/setup/channels",
        data={
            "_csrf": token,
            "channels.help": "https://test.slack.com/archives/C0PUBLIC01",
            "channels.tickets": "C0TICKETS1",
            "channels.team": "C0TEAM0001",
            "channels.heartbeat": "",
            "people.maintainer": "",
        },
    )
    assert good.status_code == 303 and good.headers["location"] == "/setup/finish"
    assert settings.get("channels.help") == "C0PUBLIC01"
    assert slack.called("conversations.join") == [{"channel": "C0PUBLIC01"}]


def test_signing_in_before_the_wizard_is_done_does_not_finish_setup(client, slack):
    unlock(client)
    from nephthys.web import setup

    async def clear_channel():
        await settings.reset(["channels.team"])

    async def restore_channel():
        await settings.set_many({"channels.team": "C0TEAM0001"})

    run(client, clear_channel)
    assert setup.wizard_step() == "/setup/channels"
    try:
        # they are let in as an ordinary member, but setup must not complete
        done = sign_in(client, slack, "U0SETUP", keep_session=True)
        assert done.headers["location"] == "/lobby"
        assert settings.get("setup.complete") is False
    finally:
        run(client, restore_channel)


def test_signing_in_from_another_workspace_is_refused(client, slack):
    unlock(client)
    slack.signin_team = "T0ELSEWHERE"
    refused = sign_in(client, slack, "U0SETUP", expect=403, keep_session=True)
    assert "different workspace" in refused.text
    assert settings.get("setup.complete") is False


def test_finishing_setup_makes_the_first_admin_and_starts_the_bot(client, slack):
    unlock(client)
    page = client.get("/setup/finish")
    assert page.status_code == 200 and "Sign in with Slack and finish" in page.text
    assert (
        "Help channel: <strong>#random</strong>" in page.text
    )  # named back, to catch a wrong ID
    done = sign_in(client, slack, "U0SETUP", keep_session=True)
    assert done.headers["location"] == "/admin"
    assert settings.get("setup.complete") is True
    assert settings.get("system.setup_user") == "U0SETUP"
    assert settings.get("people.maintainer") == "U0SETUP"
    overview = client.get("/admin")
    assert overview.status_code == 200 and "Overview" in overview.text

    # the bot connects in the background once setup is complete
    from nephthys import runtime

    for _ in range(50):
        if runtime.state["slack"] == "connected" and runtime.jobs():
            break
        time.sleep(0.1)
    assert runtime.state["slack"] == "connected"
    assert settings.get("slack.workspace_url") == "https://test.slack.com"
    assert {j["id"] for j in runtime.jobs()} >= {"daily_summary", "helper_sync"}
    assert client.get("/setup/slack").headers["location"] in ("/setup", "/setup/repair")


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------
def test_team_channel_members_become_helpers_and_channel_creator_admin(client, slack):
    async def roles():
        from nephthys.database.tables import User

        from nephthys.database.rows import named

        return {
            u["slack_id"]: (u["helper"], u["admin"], u["admin_source"])
            for u in named(User, await User.select())
        }

    found = run(client, roles)
    assert found["U0HELPER"][:2] == (True, False)
    assert found["U0CREATOR"][1:] == (True, "channel creator")
    assert found["U0SETUP"][1:] == (True, "setup")
    assert "U0BOT" not in found or found["U0BOT"][0] is False


def test_signed_out_people_are_sent_to_sign_in(client):
    response = client.get("/admin/s/messages")
    assert response.status_code == 303 and response.headers["location"].startswith(
        "/login?next="
    )
    assert (
        api(client, "/admin/save", {"values": {"stale.days": 3}}, token="x").status_code
        == 401
    )


def test_people_outside_the_team_only_get_the_lobby(client, slack):
    done = sign_in(client, slack, "U0OUTSIDER")
    assert done.headers["location"] == "/lobby"
    assert client.get("/admin").status_code == 403
    assert client.get("/admin/s/slack").status_code == 403
    assert client.get("/lobby/api_keys").status_code == 200
    token = csrf_of(client.get("/lobby/api_keys"))
    assert (
        api(
            client,
            "/admin/save",
            {"values": {"msg.ticket_create": "hacked"}},
            token=token,
        ).status_code
        == 403
    )


def test_helper_sees_helper_pages_only(client, slack):
    sign_in(client, slack, "U0HELPER")
    for path in (
        "/admin",
        "/admin/s/messages",
        "/admin/macros",
        "/admin/tags",
        "/admin/history",
    ):
        assert client.get(path).status_code == 200, path
    for path in (
        "/admin/s/slack",
        "/admin/s/features",
        "/admin/s/ai",
        "/admin/s/channels",
        "/admin/s/passthrough",
        "/admin/users",
        "/admin/export",
        "/admin/import",
        "/admin/status",
    ):
        assert client.get(path).status_code == 403, path
    nav = client.get("/admin").text
    assert "/admin/s/slack" not in nav and "/admin/users" not in nav


def test_helper_can_edit_messages_but_not_admin_settings(client, slack):
    sign_in(client, slack, "U0HELPER")
    saved = api(
        client,
        "/admin/save",
        {"values": {"msg.ticket_create": "hello {user}, see <#{help_channel}>"}},
    )
    assert saved.json() == {"ok": True, "changed": ["msg.ticket_create"]}
    for values in (
        {"feature.feedback": True},
        {"slack.bot_token": "xoxb-other"},
        {"setup.complete": False},
        {"system.base_url": "https://evil.example"},
        {"no.such.key": 1},
    ):
        refused = api(client, "/admin/save", {"values": values})
        assert refused.status_code == 403, values
    mixed = api(
        client,
        "/admin/save",
        {"values": {"msg.ticket_create": "x", "bot.paused": True}},
    )
    assert mixed.status_code == 403 and settings.get("msg.ticket_create").startswith(
        "hello"
    )
    assert api(client, "/admin/reset", {"keys": ["slack.bot_token"]}).status_code == 403
    assert (
        api(
            client, "/admin/users/role", {"slack_id": "U0HELPER", "admin": True}
        ).status_code
        == 403
    )
    assert settings.get("slack.bot_token") == "xoxb-good"


def test_state_changes_need_the_csrf_token(client, slack):
    sign_in(client, slack, "U0SETUP")
    assert (
        client.post("/admin/save", json={"values": {"stale.days": 3}}).status_code
        == 403
    )
    assert (
        api(
            client, "/admin/save", {"values": {"stale.days": 3}}, token="wrong"
        ).status_code
        == 403
    )
    assert settings.get("stale.days") == 7


# ---------------------------------------------------------------------------
# Admin pages
# ---------------------------------------------------------------------------
def admin(client, slack):
    sign_in(client, slack, "U0SETUP")


def test_every_page_renders_for_an_admin(client, slack):
    admin(client, slack)
    from nephthys.web.core import NAV

    for path, _label, _role in NAV:
        response = client.get(path)
        assert response.status_code == 200, f"{path}: {response.text[:300]}"
        assert "Traceback" not in response.text
    assert client.get("/admin/s/nope").status_code == 404
    assert client.get("/lobby").status_code == 200


def test_every_visible_setting_is_on_some_page(client, slack):
    admin(client, slack)
    from nephthys.config.registry import SECTIONS
    from nephthys.web.core import NAV

    html = "".join(client.get(path).text for path, *_ in NAV)
    for key, defn in REGISTRY.items():
        if not SECTIONS[defn.section].hidden:
            assert f'data-key="{key}"' in html, key


def test_secrets_never_appear_in_any_page(client, slack):
    admin(client, slack)
    from nephthys.web.core import NAV

    api(client, "/admin/save", {"values": {"ai.api_key": "sk-super-secret-value-123"}})
    for path, *_ in NAV:
        text = client.get(path).text
        for secret in (
            "xoxb-good",
            "xoxp-installer",
            "created-signing",
            "created-secret",
            "sk-super-secret-value-123",
            "test-setup-password",
        ):
            assert secret not in text, f"{secret} leaked on {path}"
    assert "ends in -123" in client.get("/admin/s/ai").text


def test_saving_validates_and_reports_per_field(client, slack):
    admin(client, slack)
    bad = api(
        client,
        "/admin/save",
        {
            "values": {
                "stale.days": "0",
                "summary.timezone": "Mars/Olympus",
                "feature.feedback": True,
            }
        },
    )
    body = bad.json()
    assert bad.status_code == 400 and set(body["errors"]) == {
        "stale.days",
        "summary.timezone",
    }
    assert (
        settings.get("feature.feedback") is False
    )  # nothing saved when anything is wrong
    bad_message = api(
        client, "/admin/save", {"values": {"msg.ticket_resolve": "closed by {nobody}"}}
    )
    assert "Unknown placeholder" in bad_message.json()["errors"]["msg.ticket_resolve"]
    bad_json = api(
        client, "/admin/save", {"values": {"slack.extra_manifest": "{not json"}}
    )
    assert "Not valid JSON" in bad_json.json()["errors"]["slack.extra_manifest"]
    assert api(client, "/admin/save", {"values": {}}).status_code == 400
    assert (
        client.post(
            "/admin/save",
            content=b"\xff not json",
            headers={
                "X-CSRF-Token": csrf_of(client.get("/admin")),
                "content-type": "application/json",
            },
        ).status_code
        == 400
    )


def test_empty_secret_box_keeps_the_secret_and_remove_clears_it(client, slack):
    admin(client, slack)
    api(client, "/admin/save", {"values": {"ai.api_key": "", "stale.days": 8}})
    assert (
        settings.get("ai.api_key") == "sk-super-secret-value-123"
        and settings.get("stale.days") == 8
    )
    api(client, "/admin/save", {"values": {}, "clear": ["ai.api_key"]})
    assert settings.get("ai.api_key") == ""
    assert (
        api(client, "/admin/save", {"values": {}, "clear": ["stale.days"]}).status_code
        == 403
    )


def test_changes_apply_live_reschedule_jobs_and_survive_reload(client, slack):
    admin(client, slack)
    from nephthys import runtime
    from nephthys.utils.env import env

    api(
        client,
        "/admin/save",
        {
            "values": {
                "feature.daily_summary": False,
                "feature.stale_autoclose": True,
                "stale.days": 3,
                "msg.ticket_resolve": "done by <@{user_id}> in <#{help_channel}>",
            }
        },
    )
    ids = {j["id"] for j in runtime.jobs()}
    assert "daily_summary" not in ids and "close_stale" in ids
    assert env.stale_ticket_days == 3
    assert (
        env.transcript.ticket_resolve.format(user_id="U1")
        == "done by <@U1> in <#C0PUBLIC01>"
    )

    async def reload():
        from nephthys.config.store import DatabaseBackend
        from nephthys.config.store import SettingsStore

        fresh = SettingsStore()
        await fresh.load(DatabaseBackend())
        return (
            fresh.get("stale.days"),
            fresh.get("slack.bot_token"),
            fresh.get("msg.ticket_resolve"),
        )

    assert run(client, reload) == (
        3,
        "xoxb-good",
        "done by <@{user_id}> in <#{help_channel}>",
    )
    api(
        client,
        "/admin/save",
        {"values": {"feature.daily_summary": True, "feature.stale_autoclose": False}},
    )


def test_a_bad_bot_token_does_not_take_the_ui_down(client, slack):
    admin(client, slack)
    from nephthys import runtime

    api(client, "/admin/save", {"values": {"slack.bot_token": "xoxb-revoked"}})
    for _ in range(50):
        if runtime.state["slack"] == "error":
            break
        time.sleep(0.1)
    assert runtime.state["slack"] == "error"
    assert client.get("/admin").status_code == 200
    assert client.get("/health").status_code == 200
    assert "not connected" in client.get("/admin").text
    api(client, "/admin/save", {"values": {"slack.bot_token": "xoxb-good"}})
    assert api(client, "/admin/status/reconnect", {}).json()["ok"] is True
    assert runtime.state["slack"] == "connected"


def test_admin_updates_a_pasted_manifest_and_can_remember_the_extras(client, slack):
    admin(client, slack)
    assert "Already have a Slack app?" in client.get("/admin/s/slack").text
    pasted = {
        "display_information": {"name": "Mine", "description": "My words"},
        "features": {"slash_commands": [{"command": "/mine", "url": "https://x.y"}]},
        "oauth_config": {"scopes": {"bot": ["pins:read", "chat:write"]}},
    }
    text = json.dumps(pasted)
    preview = api(client, "/admin/slack/manifest/merge", {"manifest": text})
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert data["saved"] is False and data["has_extras"] is True
    assert "extras" not in data
    assert settings.get("slack.extra_manifest") == {}
    merged = json.loads(data["text"])
    assert merged["features"]["slash_commands"] == pasted["features"]["slash_commands"]
    assert merged["display_information"]["description"] == "My words"
    assert "\n".join(line["text"] for line in data["lines"]) == data["text"]

    saved = api(
        client, "/admin/slack/manifest/merge", {"manifest": text, "save": True}
    ).json()
    assert saved["saved"] is True
    extra = settings.get("slack.extra_manifest")
    assert extra["oauth_config"]["scopes"]["bot"] == ["pins:read"]
    assert extra["features"]["slash_commands"][0]["command"] == "/mine"
    assert extra["display_information"] == {"description": "My words"}
    current = json.loads(saved["current"])
    assert "pins:read" in current["oauth_config"]["scopes"]["bot"]
    assert current["features"]["slash_commands"][0]["command"] == "/mine"
    # Pasting the result back finds nothing left to do
    again = api(
        client,
        "/admin/slack/manifest/merge",
        {"manifest": saved["text"], "save": True},
    ).json()
    assert again["summary"] == [] and again["saved"] is False

    bad = api(client, "/admin/slack/manifest/merge", {"manifest": "[1]"})
    assert bad.status_code == 400
    api(client, "/admin/reset", {"keys": ["slack.extra_manifest"]})
    assert settings.get("slack.extra_manifest") == {}

    sign_in(client, slack, "U0HELPER")
    refused = api(client, "/admin/slack/manifest/merge", {"manifest": text})
    assert refused.status_code == 403


def test_reset_puts_back_the_default(client, slack):
    admin(client, slack)
    api(client, "/admin/save", {"values": {"msg.reopen_button": "Open again"}})
    reset = api(client, "/admin/reset", {"keys": ["msg.reopen_button"]})
    assert (
        reset.json()["values"]["msg.reopen_button"]
        == REGISTRY["msg.reopen_button"].default
    )
    assert settings.is_default("msg.reopen_button")


def test_history_records_who_and_rolls_back(client, slack):
    admin(client, slack)
    api(client, "/admin/save", {"values": {"msg.feedback_button": "Rate this"}})
    page = client.get("/admin/history")
    assert "Rate this" in page.text and "u0setup" in page.text
    assert "xoxb-good" not in page.text and "xoxb-revoked" not in page.text
    assert "(secret set)" in page.text
    found = re.search(r'data-rollback="(\d+)"', page.text)
    assert found
    change_id = int(found.group(1))
    assert (
        api(client, "/admin/history/rollback", {"id": change_id}).json()["ok"] is True
    )
    assert settings.get("msg.feedback_button") == "Give feedback"
    assert api(client, "/admin/history/rollback", {"id": 999999}).status_code == 404
    assert client.get("/admin/history?q=feedback_button&page=abc").status_code == 200


def test_test_message_goes_to_the_person_as_a_dm(client, slack):
    admin(client, slack)
    sent = api(
        client,
        "/admin/test-message",
        {"text": "hi {user}, wait {wait} in <#{help_channel}> {"},
    )
    assert sent.json()["ok"] is True
    message = slack.messages[-1]
    assert message["channel"] == "U0SETUP"
    assert message["text"] == "hi u0setup, wait 25 minutes in <#C0PUBLIC01> {"
    assert api(client, "/admin/test-message", {"text": "  "}).status_code == 400


def test_pickers_resolve_names(client, slack):
    admin(client, slack)
    assert client.get("/admin/api/lookup?type=channel&id=C0HELP0001").json() == {
        "ok": True,
        "name": "#help",
    }
    assert (
        client.get("/admin/api/lookup?type=channel&id=C0NOPE00001").status_code == 404
    )
    assert client.get("/admin/api/lookup?type=channel&id=<script>").status_code == 400
    names = [
        i["name"] for i in client.get("/admin/api/suggest?type=channel").json()["items"]
    ]
    assert "#help" in names and "#secret" not in names
    assert client.get("/admin/api/suggest?type=user").json()["ok"] is True


# ---------------------------------------------------------------------------
# Macros, tags, users
# ---------------------------------------------------------------------------
def test_default_macros_exist_and_no_program_specific_ones(client, slack):
    admin(client, slack)
    page = client.get("/admin/macros").text
    assert "?faq" in page and "?hii" in page
    for gone in ("shipwrights", "hackatime", "fraud", "identity"):
        assert f"?{gone}" not in page


def test_macro_create_edit_clash_reorder_delete(client, slack):
    sign_in(client, slack, "U0HELPER")
    created = api(
        client,
        "/admin/macros/save",
        {
            "name": "?Ship",
            "aliases": "shipping, sh",
            "message": "ask in <#{help_channel}> (user)",
            "resolve_ticket": True,
            "enabled": True,
        },
    )
    assert created.status_code == 200, created.text
    macro_id = created.json()["id"]
    for body, field in (
        ({"name": "ship", "message": "dup"}, "name"),
        ({"name": "other", "aliases": "sh", "message": "dup"}, "name"),
        ({"name": "resolve", "message": "clashes with built-in"}, "name"),
        ({"name": "close", "message": "clashes with built-in alias"}, "name"),
        ({"name": "bad name!", "message": "x"}, "name"),
        ({"name": "empty", "message": "   "}, "message"),
        ({"name": "long", "message": "x" * 3001}, "message"),
    ):
        refused = api(client, "/admin/macros/save", body)
        assert refused.status_code == 400 and field in refused.json()["errors"], body
    edited = api(
        client,
        "/admin/macros/save",
        {
            "id": macro_id,
            "name": "ship",
            "aliases": "sh",
            "message": "new text",
            "enabled": False,
        },
    )
    assert edited.status_code == 200

    async def rows():
        from nephthys.database.tables import Macro

        from nephthys.database.rows import named

        return {m["name"]: m for m in named(Macro, await Macro.select())}

    found = run(client, rows)
    assert (
        found["ship"]["message"] == "new text"
        and found["ship"]["enabled"] is False
        and found["ship"]["aliases"] == "sh"
    )
    order = [found["ship"]["id"], found["hii"]["id"], found["faq"]["id"]]
    assert (
        api(client, "/admin/macros/reorder", {"order": order + ["junk", 10**9]}).json()[
            "ok"
        ]
        is True
    )
    assert [
        m["name"]
        for m in sorted(run(client, rows).values(), key=lambda m: m["sort_order"])
    ] == ["ship", "hii", "faq"]
    assert api(client, "/admin/macros/delete", {"id": macro_id}).json()["ok"] is True
    assert api(client, "/admin/macros/delete", {"id": macro_id}).status_code == 404
    assert (
        api(
            client,
            "/admin/macros/save",
            {"id": macro_id, "name": "ship", "message": "x"},
        ).status_code
        == 404
    )


def test_macros_run_with_aliases_and_respect_switches(client, slack):
    admin(client, slack)
    api(
        client,
        "/admin/macros/save",
        {
            "name": "docs",
            "aliases": "doc",
            "message": "read {faq_link} (user)",
            "enabled": True,
        },
    )
    api(
        client,
        "/admin/save",
        {
            "values": {
                "msg.faq_link": "https://faq.example",
                "macro.thread.enabled": False,
                "macro.resolve.aliases": "done fixed",
            }
        },
    )

    async def lookups():
        from nephthys.macros import builtin_enabled
        from nephthys.macros import builtin_names
        from nephthys.macros import find_db_macro
        from nephthys.macros import macros

        by_name = {m.name: m for m in macros}
        doc = await find_db_macro("DOC")
        return (
            doc.name if doc else None,
            await find_db_macro("nothing"),
            builtin_enabled(by_name["thread"]),
            builtin_names(by_name["resolve"]),
        )

    name, missing, thread_on, resolve_names = run(client, lookups)
    assert name == "docs" and missing is None and thread_on is False
    assert resolve_names == {"resolve", "close", "done", "fixed"}


def test_tags_follow_the_tag_editors_setting(client, slack):
    admin(client, slack)
    api(client, "/admin/save", {"values": {"permissions.tag_editors": "admins"}})
    sign_in(client, slack, "U0HELPER")
    assert (
        api(
            client, "/admin/tags/save", {"kind": "team", "name": "Fulfilment"}
        ).status_code
        == 403
    )
    admin(client, slack)
    api(client, "/admin/save", {"values": {"permissions.tag_editors": "helpers"}})
    sign_in(client, slack, "U0HELPER")
    team = api(client, "/admin/tags/save", {"kind": "team", "name": "Fulfilment"})
    assert team.status_code == 200
    assert (
        "name"
        in api(
            client, "/admin/tags/save", {"kind": "team", "name": "Fulfilment"}
        ).json()["errors"]
    )
    assert (
        "name"
        in api(client, "/admin/tags/save", {"kind": "team", "name": ""}).json()[
            "errors"
        ]
    )
    category = api(
        client,
        "/admin/tags/save",
        {
            "kind": "category",
            "name": "Shipping",
            "slug": "shipping",
            "description": "Parcels",
        },
    )
    assert category.status_code == 200
    assert (
        "slug"
        in api(
            client,
            "/admin/tags/save",
            {"kind": "category", "name": "Other", "slug": "Not A Slug"},
        ).json()["errors"]
    )
    assert (
        "slug"
        in api(
            client,
            "/admin/tags/save",
            {"kind": "category", "name": "Other", "slug": "shipping"},
        ).json()["errors"]
    )
    renamed = api(
        client,
        "/admin/tags/save",
        {
            "kind": "category",
            "id": category.json()["id"],
            "name": "Shipping!",
            "slug": "shipping",
            "description": "",
        },
    )
    assert renamed.status_code == 200
    page = client.get("/admin/tags").text
    assert "Fulfilment" in page and "Shipping!" in page
    assert (
        api(
            client, "/admin/tags/delete", {"kind": "team", "id": team.json()["id"]}
        ).json()["ok"]
        is True
    )
    assert (
        api(client, "/admin/tags/delete", {"kind": "team", "id": "x"}).status_code
        == 404
    )


def test_promoting_and_demoting_admins(client, slack):
    admin(client, slack)
    assert (
        api(
            client, "/admin/users/role", {"slack_id": "U0HELPER", "admin": True}
        ).json()["ok"]
        is True
    )
    assert (
        api(
            client, "/admin/users/role", {"slack_id": "U0NOBODY", "admin": True}
        ).status_code
        == 400
    )
    assert (
        api(
            client, "/admin/users/role", {"slack_id": "'; drop", "admin": True}
        ).status_code
        == 400
    )
    automatic = api(
        client, "/admin/users/role", {"slack_id": "U0CREATOR", "admin": False}
    )
    assert (
        automatic.status_code == 400 and "channel creator" in automatic.json()["error"]
    )
    assert (
        api(
            client, "/admin/users/role", {"slack_id": "U0HELPER", "admin": False}
        ).json()["ok"]
        is True
    )
    page = client.get("/admin/users").text
    assert "u0helper" in page and "channel creator" in page
    assert api(client, "/admin/users/sync", {}).json()["ok"] is True


def test_the_last_admin_cannot_be_removed(client, slack):
    admin(client, slack)

    async def only_setup_admin():
        from nephthys.database.tables import User

        await User.update({User.admin: False, User.admin_source: None}).where(
            User.slack_id != "U0SETUP"
        )

    run(client, only_setup_admin)
    refused = api(client, "/admin/users/role", {"slack_id": "U0SETUP", "admin": False})
    assert refused.status_code == 400 and "last admin" in refused.json()["error"]
    api(client, "/admin/users/sync", {})


def test_leaving_the_team_channel_removes_access(client, slack):
    sign_in(client, slack, "U0HELPER")
    assert client.get("/admin").status_code == 200
    slack.team_members = ["U0ADMIN", "U0BOT"]

    async def sync():
        from nephthys.tasks.update_helpers import update_helpers

        await update_helpers()

    run(client, sync)
    assert client.get("/admin").status_code == 403
    slack.team_members = ["U0HELPER", "U0ADMIN", "U0BOT"]
    run(client, sync)
    assert client.get("/admin").status_code == 200


# ---------------------------------------------------------------------------
# Export and import
# ---------------------------------------------------------------------------
def export(client, groups: list[str], passphrase: str = ""):
    token = csrf_of(client.get("/admin/export"))
    data = {
        "_csrf": token,
        "passphrase": passphrase,
        **{f"group_{g}": "1" for g in groups},
    }
    return client.post("/admin/export", data=data)


def upload(client, content: bytes, passphrase: str = ""):
    token = csrf_of(client.get("/admin/import"))
    return token, client.post(
        "/admin/import",
        data={"_csrf": token, "action": "upload", "passphrase": passphrase},
        files={"file": ("export.json", io.BytesIO(content), "application/json")},
    )


def test_export_contains_what_was_ticked_and_never_plain_secrets(client, slack):
    admin(client, slack)
    api(
        client,
        "/admin/save",
        {
            "values": {
                "msg.ticket_create": "exported welcome",
                "ai.api_key": "sk-export-me-123456",
            }
        },
    )
    assert export(client, []).status_code == 400
    assert export(client, ["credentials"], "short").status_code == 400
    response = export(
        client,
        ["messages", "macros", "category_tags", "ai", "channels", "credentials"],
        "a good passphrase",
    )
    assert (
        response.status_code == 200
        and "attachment" in response.headers["content-disposition"]
    )
    data = response.json()
    assert data["nephthys_export"] == 1
    assert (
        data["groups"]["messages"]["settings"]["msg.ticket_create"]
        == "exported welcome"
    )
    assert {m["name"] for m in data["groups"]["macros"]["macros"]} >= {
        "faq",
        "hii",
        "docs",
    }
    assert data["groups"]["channels"]["settings"]["channels.help"] == "C0PUBLIC01"
    assert "ai.api_key" not in data["groups"]["ai"]["settings"]
    assert "features" not in data["groups"]
    for secret in ("sk-export-me-123456", "xoxb-good", "created-signing"):
        assert secret not in response.text
    assert all(
        not key.startswith(("setup.", "system."))
        for group in data["groups"].values()
        for key in group.get("settings", {})
    )


def test_import_shows_a_diff_then_applies_and_is_in_history(client, slack):
    admin(client, slack)
    exported = export(
        client,
        ["messages", "macros", "category_tags", "channels", "credentials"],
        "a good passphrase",
    ).content
    # change things, so that importing the file changes them back
    api(
        client,
        "/admin/save",
        {
            "values": {
                "msg.ticket_create": "changed since export",
                "ai.api_key": "sk-different",
                "channels.help": "C0HELP0001",
            }
        },
    )
    api(
        client,
        "/admin/macros/save",
        {"name": "extra", "message": "not in the file", "enabled": True},
    )

    token, read = upload(client, exported, "a good passphrase")
    assert read.status_code == 200 and "What to import" in read.text
    assert 'name="group_messages" value="1" checked' in read.text
    assert (
        'name="group_channels" value="1" checked' not in read.text
    )  # differs per instance: off by default

    preview = client.post(
        "/admin/import",
        data={
            "_csrf": token,
            "action": "preview",
            "group_messages": "1",
            "group_macros": "1",
            "group_credentials": "1",
            "mode": "replace",
        },
    )
    assert preview.status_code == 200
    assert "changed since export" in preview.text and "exported welcome" in preview.text
    assert "?extra" in preview.text and "Macros deleted" in preview.text
    assert "sk-export-me-123456" not in preview.text and "(secret set)" in preview.text
    assert (
        settings.get("msg.ticket_create") == "changed since export"
    )  # a preview changes nothing

    applied = client.post(
        "/admin/import",
        data={
            "_csrf": token,
            "action": "apply",
            "group_messages": "1",
            "group_macros": "1",
            "group_credentials": "1",
            "mode": "replace",
        },
    )
    assert applied.status_code == 303
    assert settings.get("msg.ticket_create") == "exported welcome"
    assert settings.get("ai.api_key") == "sk-export-me-123456"
    assert settings.get("channels.help") == "C0HELP0001"  # channels were not ticked
    assert "?extra" not in client.get("/admin/macros").text
    assert "import" in client.get("/admin/history").text
    api(client, "/admin/save", {"values": {"channels.help": "C0PUBLIC01"}})


def test_import_rejects_bad_files_and_wrong_passphrase(client, slack):
    admin(client, slack)
    for content, message in (
        (b"not json at all", "not valid JSON"),
        (b"[1, 2, 3]", "not a Nephthys export"),
        (b'{"hello": "world"}', "not a Nephthys export"),
        (b'{"nephthys_export": 99, "groups": {}}', "newer version"),
        (b'{"nephthys_export": 1}', "no settings in it"),
        (b"x" * (2 * 1024 * 1024 + 10), "too big"),
    ):
        _token, response = upload(client, content)
        assert response.status_code == 400 and message in response.text, message
    exported = export(client, ["credentials"], "a good passphrase").content
    token, _read = upload(client, exported, "the wrong passphrase")
    wrong = client.post(
        "/admin/import",
        data={"_csrf": token, "action": "preview", "group_credentials": "1"},
    )
    assert wrong.status_code == 400 and "Wrong passphrase" in wrong.text
    nothing = client.post("/admin/import", data={"_csrf": token, "action": "preview"})
    assert nothing.status_code == 400 and "Tick at least one" in nothing.text


def test_import_skips_unknown_and_invalid_settings_without_failing(client, slack):
    admin(client, slack)
    content = json.dumps(
        {
            "nephthys_export": 1,
            "groups": {
                "messages": {
                    "settings": {
                        "msg.ticket_create": "from a hand-edited file",
                        "msg.from_the_future": "x",
                        "msg.ticket_resolve": "bad {placeholder}",
                        "slack.bot_token": "xoxb-smuggled",
                    }
                },
                "features": {
                    "settings": {"stale.days": "not a number", "setup.complete": False}
                },
                "macros": {
                    "macros": [
                        {"name": "ok", "message": "fine"},
                        {"name": "", "message": "no name"},
                        "junk",
                    ]
                },
            },
        }
    ).encode()
    token, _read = upload(client, content)
    preview = client.post(
        "/admin/import",
        data={
            "_csrf": token,
            "action": "preview",
            "group_messages": "1",
            "group_features": "1",
            "group_macros": "1",
        },
    )
    assert preview.status_code == 200 and "Skipped (" in preview.text
    applied = client.post(
        "/admin/import",
        data={
            "_csrf": token,
            "action": "apply",
            "group_messages": "1",
            "group_features": "1",
            "group_macros": "1",
        },
    )
    assert applied.status_code == 303
    assert settings.get("msg.ticket_create") == "from a hand-edited file"
    assert (
        settings.get("slack.bot_token") == "xoxb-good"
    )  # a secret outside the encrypted part is ignored
    assert settings.get("setup.complete") is True
    assert "?ok" in client.get("/admin/macros").text
    # the pending upload is gone once applied
    again = client.post(
        "/admin/import", data={"_csrf": token, "action": "apply", "group_messages": "1"}
    )
    assert again.status_code == 400 and "Upload the file again" in again.text


# ---------------------------------------------------------------------------
# Slack requests, passthrough, repair, lobby
# ---------------------------------------------------------------------------
def slack_post(client, body: bytes, content_type: str, secret: str = "created-signing"):
    ts = str(int(time.time()))
    return client.post(
        "/slack/events",
        content=body,
        headers={
            "content-type": content_type,
            "x-slack-request-timestamp": ts,
            "x-slack-signature": SignatureVerifier(secret).generate_signature(
                timestamp=ts, body=body
            ),
        },
    )


def test_slack_endpoint_checks_signatures_and_answers_the_url_check(client, slack):
    challenge = json.dumps({"type": "url_verification", "challenge": "abc123"}).encode()
    assert (
        slack_post(client, challenge, "application/json", secret="wrong").status_code
        == 401
    )
    answered = slack_post(client, challenge, "application/json")
    assert answered.status_code == 200 and "abc123" in answered.text
    other_channel = json.dumps(
        {
            "type": "event_callback",
            "team_id": "T0TEAM",
            "event": {
                "type": "message",
                "channel": "C0ELSE00001",
                "text": "hi",
                "ts": "1.1",
            },
        }
    ).encode()
    assert slack_post(client, other_channel, "application/json").status_code == 200


def test_passthrough_page_test_button_and_log(client, slack, monkeypatch):
    admin(client, slack)
    from nephthys.utils.env import env
    from tests.test_slack import FakeUpstream

    assert api(client, "/admin/passthrough/test", {}).status_code == 400  # no URL yet
    api(
        client,
        "/admin/save",
        {
            "values": {
                "feature.passthrough": True,
                "passthrough.url": "https://mine.example.com/slack",
            }
        },
    )
    upstream = FakeUpstream(status=204, body=b"")
    monkeypatch.setattr(env, "session", upstream)
    assert api(client, "/admin/passthrough/test", {}).json() == {
        "ok": True,
        "status": 204,
    }
    sent = upstream.requests[0]
    assert SignatureVerifier("created-signing").is_valid_request(
        sent["data"], sent["headers"]
    )

    # a button Nephthys knows nothing about goes to the owner's server
    upstream.status, upstream.body = 200, b'{"text":"from my server"}'
    from urllib.parse import urlencode

    body = urlencode(
        {
            "payload": json.dumps(
                {
                    "type": "block_actions",
                    "actions": [{"action_id": "my_button", "type": "button"}],
                }
            )
        }
    ).encode()
    relayed = slack_post(client, body, "application/x-www-form-urlencoded")
    assert relayed.status_code == 200 and relayed.json() == {"text": "from my server"}
    page = client.get("/admin/s/passthrough").text
    assert "my_button" in page and "nephthys_passthrough_test" in page
    api(client, "/admin/save", {"values": {"feature.passthrough": False}})


def test_repair_page_needs_the_password_and_can_fix_things(client, slack):
    assert client.get("/setup/repair").headers["location"] == "/setup"
    token = csrf_of(client.get("/setup?to=repair"))
    unlocked = client.post(
        "/setup?to=repair", data={"_csrf": token, "password": "test-setup-password"}
    )
    assert unlocked.headers["location"] == "/setup/repair"
    page = client.get("/setup/repair")
    assert (
        page.status_code == 200
        and "Grant admin access" in page.text
        and "xoxb-good" not in page.text
    )

    bad = client.post(
        "/setup/repair",
        data={"_csrf": token, "action": "credentials", "slack.bot_token": "xoxb-wrong"},
    )
    assert bad.status_code == 400 and settings.get("slack.bot_token") == "xoxb-good"
    fixed = client.post(
        "/setup/repair",
        data={
            "_csrf": token,
            "action": "credentials",
            "slack.client_secret": "rotated-secret",
        },
    )
    assert (
        fixed.status_code == 200
        and settings.get("slack.client_secret") == "rotated-secret"
    )
    assert settings.get("slack.bot_token") == "xoxb-good"  # empty boxes are left alone

    granted = client.post(
        "/setup/repair",
        data={"_csrf": token, "action": "admin", "slack_id": "U0OUTSIDER"},
    )
    assert granted.status_code == 200 and "is now an admin" in granted.text
    assert (
        client.post(
            "/setup/repair",
            data={"_csrf": token, "action": "admin", "slack_id": "nope"},
        ).status_code
        == 400
    )
    sign_in(client, slack, "U0OUTSIDER")
    assert client.get("/admin/status").status_code == 200


def test_setup_password_attempts_are_limited(client):
    token = csrf_of(client.get("/setup"))
    statuses = [
        client.post(
            "/setup", data={"_csrf": token, "password": f"guess-{i}"}
        ).status_code
        for i in range(10)
    ]
    assert statuses[0] == 403 and statuses[-1] == 429
    locked = client.post(
        "/setup", data={"_csrf": token, "password": "test-setup-password"}
    )
    assert locked.status_code == 429
    from nephthys.web import setup

    setup._attempts.clear()


def test_lobby_api_keys_work_for_any_member(client, slack):
    sign_in(client, slack, "U0ADMIN")
    page = client.get("/lobby/api_keys")
    token = csrf_of(page)
    assert (
        client.post("/lobby/api_keys/create", data={"label": "no csrf"}).status_code
        == 400
    )
    created = client.post(
        "/lobby/api_keys/create", data={"_csrf": token, "label": "my script"}
    )
    assert created.status_code == 201
    found = re.search(r"sk_neph_[A-Za-z0-9_\-]+", created.text)
    assert found
    key = found.group(0)
    assert (
        client.get(
            "/api/tickets?status=open", headers={"Authorization": f"Bearer {key}"}
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/tickets?status=open",
            headers={"Authorization": "Bearer sk_neph_wrong"},
        ).status_code
        == 401
    )
    assert (
        "my script" in client.get("/lobby/api_keys").text
        and key not in client.get("/lobby/api_keys").text
    )


def test_features_can_switch_the_api_and_lobby_off(client, slack):
    admin(client, slack)
    assert client.get("/api/stats").status_code == 200
    api(
        client,
        "/admin/save",
        {"values": {"feature.public_api": False, "feature.lobby": False}},
    )
    assert client.get("/api/stats").status_code == 404
    assert client.get("/lobby").status_code == 404
    api(
        client,
        "/admin/save",
        {"values": {"feature.public_api": True, "feature.lobby": True}},
    )


def test_pausing_shows_a_banner_and_signing_out_ends_the_session(client, slack):
    admin(client, slack)
    api(client, "/admin/save", {"values": {"bot.paused": True}})
    assert "The bot is paused" in client.get("/admin").text
    api(client, "/admin/save", {"values": {"bot.paused": False}})
    assert client.get("/logout").status_code == 303
    assert client.get("/admin").status_code == 303


def test_pages_carry_security_headers(client, slack):
    response = client.get("/login")
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert (
        "script-src" not in response.headers["content-security-policy"]
        or "'unsafe-inline'"
        not in response.headers["content-security-policy"]
        .split("script-src")[1]
        .split(";")[0]
    )
    cookie = response.headers.get("set-cookie", "")
    assert "httponly" in cookie.lower() and "secure" in cookie.lower()
    assert client.get("/login?next=//evil.example").status_code == 200


# ---------------------------------------------------------------------------
# The bot itself, driven by Slack events, using what was configured above
# ---------------------------------------------------------------------------
HELP = "C0PUBLIC01"


def slack_event(client, inner: dict):
    body = json.dumps(
        {
            "token": "x",
            "team_id": "T0TEAM",
            "api_app_id": "A0APP",
            "type": "event_callback",
            "event_id": f"Ev{time.time_ns()}",
            "event_time": int(time.time()),
            "authorizations": [
                {"team_id": "T0TEAM", "user_id": "U0BOT", "is_bot": True}
            ],
            "event": inner,
        }
    ).encode()
    response = slack_post(client, body, "application/json")
    assert response.status_code == 200, response.text
    return response


def wait_for(client, coroutine_function, *args, timeout: float = 5.0):
    """Poll the database until the bot's background work shows up."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = run(client, coroutine_function, *args)
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("the bot did not get there in time")


async def ticket_for(ts: str):
    from nephthys.database.tables import Ticket

    return await Ticket.objects().where(Ticket.msg_ts == ts).first()


async def closed_ticket_for(ts: str):
    from nephthys.database.enums import TicketStatus

    ticket = await ticket_for(ts)
    return ticket if ticket and ticket.status == TicketStatus.CLOSED else None


def test_a_question_becomes_a_ticket_with_the_configured_messages(client, slack):
    admin(client, slack)
    # no AI key: these tests must never reach a real AI provider
    api(client, "/admin/save", {"values": {}, "clear": ["ai.api_key"]})
    api(
        client,
        "/admin/save",
        {
            "values": {
                "msg.first_ticket_create": "welcome (user), ask away in <#{help_channel}>",
                "msg.resolve_ticket_button": "All sorted",
                "feature.wait_time": False,
            }
        },
    )
    slack.users.add("U0ASKER")
    slack_event(
        client,
        {
            "type": "message",
            "channel": HELP,
            "user": "U0ASKER",
            "text": "how do I ship?",
            "ts": "1700000100.000100",
            "channel_type": "channel",
        },
    )
    ticket = wait_for(client, ticket_for, "1700000100.000100")
    assert ticket.description == "how do I ship?"
    in_thread = [
        m
        for m in slack.messages
        if m.get("channel") == HELP and m.get("thread_ts") == "1700000100.000100"
    ]
    assert in_thread, slack.messages
    assert "welcome u0asker, ask away in <#C0PUBLIC01>" in json.dumps(in_thread[0])
    assert "All sorted" in json.dumps(in_thread[0])
    assert any(m.get("channel") == "C0TICKETS1" for m in slack.messages)


def test_messages_outside_the_help_channel_and_while_paused_are_ignored(client, slack):
    admin(client, slack)
    slack_event(
        client,
        {
            "type": "message",
            "channel": "C0ELSE00001",
            "user": "U0ASKER",
            "text": "elsewhere",
            "ts": "1700000200.000100",
        },
    )
    api(client, "/admin/save", {"values": {"bot.paused": True}})
    slack_event(
        client,
        {
            "type": "message",
            "channel": HELP,
            "user": "U0ASKER",
            "text": "while paused",
            "ts": "1700000300.000100",
        },
    )
    time.sleep(0.4)
    assert run(client, ticket_for, "1700000200.000100") is None
    assert run(client, ticket_for, "1700000300.000100") is None
    api(client, "/admin/save", {"values": {"bot.paused": False}})


def test_deleting_an_unanswered_question_removes_the_bots_messages(client, slack):
    admin(client, slack)
    from nephthys.database.tables import BotMessage

    async def recorded_replies(ticket_id: int):
        return await BotMessage.objects().where(BotMessage.ticket == ticket_id)

    def ask(ts: str):
        slack_event(
            client,
            {
                "type": "message",
                "channel": HELP,
                "user": "U0ASKER",
                "text": "never mind",
                "ts": ts,
                "channel_type": "channel",
            },
        )
        return wait_for(client, ticket_for, ts)

    def delete(ts: str):
        slack_event(
            client,
            {
                "type": "message",
                "subtype": "message_changed",
                "channel": HELP,
                "message": {"subtype": "tombstone", "ts": ts, "thread_ts": ts},
                "previous_message": {"user": "U0ASKER", "ts": ts, "thread_ts": ts},
            },
        )

    def gone(ts: str):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if run(client, ticket_for, ts) is None:
                return True
            time.sleep(0.05)
        return False

    # Only the bot answered: its replies and the tickets-channel message go
    alone = "1700000410.000100"
    ticket = ask(alone)
    first_reply = "1700000410.000200"
    slack.threads[alone] = [
        {"ts": alone, "subtype": "tombstone"},
        # Sent with the logo on it, so Slack gives no `user`
        {"ts": first_reply, "bot_id": "B0BOT", "subtype": "bot_message"},
        {"ts": "1700000410.000300", "user": "U0ASKER", "text": "found it"},
    ]
    recorded = {m.ts for m in run(client, recorded_replies, ticket.id)}
    delete(alone)
    assert gone(alone)
    deleted = {(c["channel"], c["ts"]) for c in slack.called("chat.delete")}
    assert (HELP, first_reply) in deleted
    assert {(HELP, ts) for ts in recorded} <= deleted
    assert ("C0TICKETS1", ticket.ticket_ts) in deleted
    assert (HELP, "1700000410.000300") not in deleted

    # A helper replied: everything stays
    answered = "1700000420.000100"
    ask(answered)
    slack.threads[answered] = [
        {"ts": answered, "subtype": "tombstone"},
        {"ts": "1700000420.000200", "user": "U0BOT", "bot_id": "B0BOT"},
        {"ts": "1700000420.000300", "user": "U0HELPER", "text": "try this"},
    ]
    before = len(slack.called("chat.delete"))
    delete(answered)
    time.sleep(0.4)
    assert run(client, ticket_for, answered) is not None
    assert len(slack.called("chat.delete")) == before
    run(client, forget_ticket, answered)


async def forget_ticket(ts: str):
    from nephthys.database.tables import BotMessage, Ticket

    ticket = await ticket_for(ts)
    assert ticket is not None
    await BotMessage.delete().where(BotMessage.ticket == ticket.id)
    await Ticket.delete().where(Ticket.id == ticket.id)


def test_helpers_run_macros_from_the_web_ui_in_threads(client, slack):
    admin(client, slack)
    thread = "1700000100.000100"
    slack_event(
        client,
        {
            "type": "message",
            "channel": HELP,
            "user": "U0HELPER",
            "text": "?doc",
            "ts": "1700000101.000100",
            "thread_ts": thread,
        },
    )
    for _ in range(100):
        if any(
            "read https://faq.example u0asker" in str(m.get("text"))
            for m in slack.messages
        ):
            break
        time.sleep(0.05)
    assert any(
        "read https://faq.example u0asker" in str(m.get("text")) for m in slack.messages
    ), slack.messages

    slack.messages.clear()
    api(
        client,
        "/admin/save",
        {"values": {"msg.error_macro_unknown": "no macro called {name}, sorry"}},
    )
    slack_event(
        client,
        {
            "type": "message",
            "channel": HELP,
            "user": "U0HELPER",
            "text": "?nonsense",
            "ts": "1700000102.000100",
            "thread_ts": thread,
        },
    )
    for _ in range(100):
        if slack.messages:
            break
        time.sleep(0.05)
    assert slack.messages[-1]["text"] == "no macro called nonsense, sorry"
    assert slack.messages[-1]["user"] == "U0HELPER"  # only the helper sees it

    # a switched-off built-in macro is as good as unknown
    slack.messages.clear()
    slack_event(
        client,
        {
            "type": "message",
            "channel": HELP,
            "user": "U0HELPER",
            "text": "?thread",
            "ts": "1700000103.000100",
            "thread_ts": thread,
        },
    )
    for _ in range(100):
        if slack.messages:
            break
        time.sleep(0.05)
    assert slack.messages[-1]["text"] == "no macro called thread, sorry"


def test_resolving_uses_the_configured_alias_and_message(client, slack):
    admin(client, slack)
    thread = "1700000100.000100"
    api(
        client,
        "/admin/save",
        {
            "values": {
                "msg.ticket_resolve": "sorted by <@{user_id}>, new questions go in <#{help_channel}>"
            }
        },
    )
    slack.overrides["conversations.replies"] = {
        "ok": True,
        "messages": [{"ts": thread, "user": "U0ASKER", "text": "how do I ship?"}],
    }
    slack.messages.clear()
    # "fixed" was added as another name for ?resolve in an earlier test
    slack_event(
        client,
        {
            "type": "message",
            "channel": HELP,
            "user": "U0HELPER",
            "text": "?fixed",
            "ts": "1700000104.000100",
            "thread_ts": thread,
        },
    )
    ticket = wait_for(client, closed_ticket_for, thread)
    assert ticket.closed_at is not None
    assert any(
        "sorted by <@U0HELPER>, new questions go in <#C0PUBLIC01>" in json.dumps(m)
        for m in slack.messages
    ), slack.messages


def test_message_shortcuts_edit_and_delete_bot_messages(client, slack):
    admin(client, slack)
    from urllib.parse import urlencode

    def shortcut(callback: str, user: str, message: dict):
        payload = {
            "type": "message_action",
            "callback_id": callback,
            "trigger_id": "trig",
            "team": {"id": "T0TEAM"},
            "user": {"id": user},
            "channel": {"id": HELP},
            "message": message,
        }
        return slack_post(
            client,
            urlencode({"payload": json.dumps(payload)}).encode(),
            "application/x-www-form-urlencoded",
        )

    def submit(callback: str, user: str, state: dict):
        payload = {
            "type": "view_submission",
            "team": {"id": "T0TEAM"},
            "user": {"id": user},
            "view": {
                "type": "modal",
                "callback_id": callback,
                "private_metadata": json.dumps(
                    {"channel": HELP, "ts": "1700000500.000100", "thread_ts": None}
                ),
                "state": {"values": state},
            },
        }
        return slack_post(
            client,
            urlencode({"payload": json.dumps(payload)}).encode(),
            "application/x-www-form-urlencoded",
        )

    bot_message = {
        "ts": "1700000500.000100",
        "bot_id": "B0BOT",
        "text": "old text",
        "blocks": [
            {"type": "section", "text": {"type": "mrkdwn", "text": "old text"}},
            {"type": "actions", "elements": []},
        ],
    }

    # someone outside the team is refused, and so is editing a human's message
    slack.messages.clear()
    assert (
        shortcut("nephthys_edit_message", "U0OUTSIDER2", bot_message).status_code == 200
    )
    assert slack.messages[-1]["text"] == "Only helpers can edit or delete my messages."
    assert (
        shortcut(
            "nephthys_edit_message",
            "U0HELPER",
            {"ts": "1.2", "user": "U0ASKER", "text": "mine"},
        ).status_code
        == 200
    )
    assert (
        slack.messages[-1]["text"]
        == "That message wasn't posted by me, so I can't change it."
    )
    assert slack.called("views.open") == []

    assert shortcut("nephthys_edit_message", "U0HELPER", bot_message).status_code == 200
    opened = slack.called("views.open")[-1]["view"]
    opened = json.loads(opened) if isinstance(opened, str) else opened
    assert opened["blocks"][0]["element"]["initial_value"] == "old text"

    slack.overrides["conversations.replies"] = {"ok": True, "messages": [bot_message]}
    empty = submit(
        "nephthys_edit_message_view", "U0HELPER", {"text": {"text": {"value": "   "}}}
    )
    assert "can't be empty" in empty.text and slack.called("chat.update") == []
    saved = submit(
        "nephthys_edit_message_view",
        "U0HELPER",
        {"text": {"text": {"value": "new text"}}},
    )
    assert saved.status_code == 200
    update = slack.called("chat.update")[-1]
    assert update["ts"] == "1700000500.000100" and update["text"] == "new text"
    blocks = (
        json.loads(update["blocks"])
        if isinstance(update["blocks"], str)
        else update["blocks"]
    )
    assert blocks[0]["text"]["text"] == "new text" and blocks[1]["type"] == "actions"

    assert submit("nephthys_delete_message_view", "U0HELPER", {}).status_code == 200
    assert slack.called("chat.delete")[-1]["ts"] == "1700000500.000100"
    history = client.get("/admin/history?q=message:").text
    assert "old text" in history and "new text" in history

    # switched off, the shortcuts do nothing
    api(client, "/admin/save", {"values": {"feature.shortcuts": False}})
    before = len(slack.called("views.open"))
    shortcut("nephthys_delete_message", "U0HELPER", bot_message)
    assert len(slack.called("views.open")) == before
    api(client, "/admin/save", {"values": {"feature.shortcuts": True}})


def test_helpers_do_not_see_admin_settings_in_history(client, slack):
    admin(client, slack)
    api(
        client,
        "/admin/save",
        {
            "values": {
                "passthrough.url": "https://example.com/hook-7f3a",
                "msg.feedback_thanks": "thanks a lot!",
            }
        },
    )
    assert "hook-7f3a" in client.get("/admin/history").text
    sign_in(client, slack, "U0HELPER")
    for path in ("/admin/history", "/admin/history?q=passthrough", "/admin"):
        text = client.get(path).text
        assert "hook-7f3a" not in text, path
    assert "thanks a lot!" in client.get("/admin/history").text


def test_setup_unlock_expires(client, slack, monkeypatch):
    token = csrf_of(client.get("/setup?to=repair"))
    client.post(
        "/setup?to=repair", data={"_csrf": token, "password": "test-setup-password"}
    )
    assert client.get("/setup/repair").status_code == 200
    from nephthys.web import setup

    monkeypatch.setattr(setup, "UNLOCK_SECONDS", -1)
    assert client.get("/setup/repair").headers["location"] == "/setup"


def test_many_wrong_guesses_slow_everyone_down_but_never_lock_the_owner_out(
    client, monkeypatch
):
    from nephthys.web import setup

    naps = []

    async def nap(seconds):
        naps.append(seconds)

    monkeypatch.setattr(setup, "MAX_ATTEMPTS_OVERALL", 12)
    monkeypatch.setattr(setup.asyncio, "sleep", nap)
    # in production uvicorn turns the proxy header into the client address
    monkeypatch.setattr(
        setup, "_client", lambda req: req.headers.get("x-forwarded-for", "direct")
    )
    token = csrf_of(client.get("/setup"))
    # forged addresses get past the per-address limit...
    statuses = [
        client.post(
            "/setup",
            data={"_csrf": token, "password": "guess"},
            headers={"X-Forwarded-For": f"10.0.0.{i}"},
        ).status_code
        for i in range(16)
    ]
    assert set(statuses) == {403}
    # ...so past the overall limit every attempt is slowed down
    assert naps and set(naps) == {setup.SLOW_DOWN_SECONDS}
    # and the owner, from their own address, still gets in with the right password
    right = client.post(
        "/setup",
        data={"_csrf": token, "password": "test-setup-password"},
        headers={"X-Forwarded-For": "192.0.2.7"},
    )
    assert right.status_code == 303
    setup._attempts.clear()


def test_the_person_who_ran_setup_can_be_demoted_for_good(client, slack):
    admin(client, slack)
    api(client, "/admin/save", {"values": {"people.maintainer": "U0CREATOR"}})
    sign_in(client, slack, "U0OUTSIDER")  # made admin on the repair page earlier
    assert (
        api(
            client, "/admin/users/role", {"slack_id": "U0SETUP", "admin": False}
        ).json()["ok"]
        is True
    )
    assert api(client, "/admin/users/sync", {}).json()["ok"] is True

    async def is_admin(slack_id):
        from nephthys.database.tables import User

        user = await User.objects().where(User.slack_id == slack_id).first()
        return bool(user and user.admin)

    assert run(client, is_admin, "U0SETUP") is False
    assert run(client, is_admin, "U0OUTSIDER") is True


def test_admins_who_left_the_workspace_lose_access_at_the_next_sync(client, slack):
    sign_in(client, slack, "U0OUTSIDER")
    assert client.get("/admin/status").status_code == 200
    slack.users.discard("U0OUTSIDER")  # Slack now answers user_not_found
    assert api(client, "/admin/users/sync", {}).status_code == 200
    assert client.get("/admin/status").status_code == 403


def test_reply_macros_cannot_shadow_enabled_built_ins(client, slack):
    async def shadow():
        from nephthys.database.tables import Macro
        from nephthys.macros import builtin_enabled
        from nephthys.macros import builtin_names
        from nephthys.macros import macros

        # as the Slack App Home or an import could create it
        await Macro(name="reopen", message="not the real reopen").save()
        claimed = [
            m.name
            for m in macros
            if builtin_enabled(m) and "reopen" in builtin_names(m)
        ]
        await Macro.delete().where(Macro.name == "reopen")
        return claimed

    assert run(client, shadow) == ["reopen"]


# ---------------------------------------------------------------------------
# The bot's logo
# ---------------------------------------------------------------------------
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def upload_logo(client, content: bytes, name: str = "logo.png", **data):
    token = csrf_of(client.get("/admin/s/features"))
    return client.post(
        "/admin/logo",
        data={"_csrf": token, **data},
        files={"file": (name, io.BytesIO(content), "image/png")},
    )


def test_logo_upload_rejects_what_is_not_a_small_image(client, slack):
    sign_in(client, slack, "U0CREATOR")  # an admin at this point in the file
    assert client.get("/assets/logo").status_code == 404
    for content, message in (
        (b"<svg onload=alert(1)>", "PNG, JPEG or GIF"),
        (b"<html><script>alert(1)</script>", "PNG, JPEG or GIF"),
        (PNG + b"\x00" * (1024 * 1024), "too big"),
    ):
        refused = upload_logo(client, content)
        assert (
            refused.status_code == 303 and "logo_error" in refused.headers["location"]
        )
        assert message in client.get(refused.headers["location"]).text
    assert client.get("/assets/logo").status_code == 404
    assert settings.get("system.logo_version") == ""
    # helpers and outsiders cannot upload, and it needs the CSRF token
    assert (
        client.post(
            "/admin/logo", files={"file": ("l.png", io.BytesIO(PNG), "image/png")}
        ).status_code
        == 403
    )
    sign_in(client, slack, "U0HELPER")
    token = csrf_of(client.get("/admin"))
    assert (
        client.post(
            "/admin/logo",
            data={"_csrf": token},
            files={"file": ("l.png", io.BytesIO(PNG), "image/png")},
        ).status_code
        == 403
    )


def test_logo_is_served_shown_and_put_on_the_bots_messages(client, slack):
    sign_in(client, slack, "U0CREATOR")  # an admin at this point in the file
    # the file name and declared type are ignored: the content decides
    assert (
        upload_logo(client, PNG, name="logo.exe").headers["location"]
        == "/admin/s/features#logo"
    )
    version = settings.get("system.logo_version")
    assert version

    client.cookies.clear()  # Slack fetches it without signing in
    served = client.get(f"/assets/logo?v={version}")
    assert served.status_code == 200 and served.content == PNG
    assert served.headers["content-type"] == "image/png"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert (
        "attachment"
        in client.get("/assets/logo?download=1").headers["content-disposition"]
    )
    assert f"/assets/logo?v={version}" in client.get("/login").text

    sign_in(client, slack, "U0CREATOR")  # an admin at this point in the file
    assert f"/assets/logo?v={version}" in client.get("/admin").text

    async def post(**kwargs):
        from nephthys.utils.env import env

        await env.slack_client.chat_postMessage(
            channel="C0PUBLIC01", text="hi", **kwargs
        )

    slack.messages.clear()
    run(client, post)
    assert (
        slack.messages[-1]["icon_url"] == f"https://testserver/assets/logo?v={version}"
    )
    # a message that picks its own name or picture keeps it
    run(
        client,
        lambda: post(username="A Helper", icon_url="https://example.com/helper.png"),
    )
    assert slack.messages[-1]["icon_url"] == "https://example.com/helper.png"
    api(client, "/admin/save", {"values": {"general.logo_on_messages": False}})
    run(client, post)
    assert "icon_url" not in slack.messages[-1]
    api(client, "/admin/save", {"values": {"general.logo_on_messages": True}})


def test_tickets_use_the_logo_and_removing_it_goes_back_to_normal(client, slack):
    sign_in(client, slack, "U0CREATOR")  # an admin at this point in the file
    version = settings.get("system.logo_version")
    slack_event(
        client,
        {
            "type": "message",
            "channel": HELP,
            "user": "U0ASKER",
            "text": "logo question",
            "ts": "1700009000.000100",
            "channel_type": "channel",
        },
    )
    wait_for(client, ticket_for, "1700009000.000100")
    in_thread = [m for m in slack.messages if m.get("thread_ts") == "1700009000.000100"]
    assert in_thread and in_thread[0]["icon_url"].endswith(f"/assets/logo?v={version}")

    token = csrf_of(client.get("/admin/s/features"))
    assert (
        client.post(
            "/admin/logo", data={"_csrf": token, "action": "remove"}
        ).status_code
        == 303
    )
    assert settings.get("system.logo_version") == ""
    assert client.get("/assets/logo").status_code == 404
    assert "/assets/logo" not in client.get("/admin").text


# ---------------------------------------------------------------------------
# The App Home in Slack
# ---------------------------------------------------------------------------
def open_home(client, slack, user: str, tab: str | None = None) -> dict:
    """Open the App Home as `user` (optionally clicking a tab) and return the
    last view the bot published for them."""
    slack.calls.clear()
    if tab is None:
        slack_event(
            client,
            {
                "type": "app_home_opened",
                "user": user,
                "tab": "home",
                "channel": "D0HOME",
            },
        )
    else:
        from urllib.parse import urlencode

        payload = {
            "type": "block_actions",
            "team": {"id": "T0TEAM"},
            "user": {"id": user},
            "actions": [{"action_id": tab, "type": "button"}],
        }
        slack_post(
            client,
            urlencode({"payload": json.dumps(payload)}).encode(),
            "application/x-www-form-urlencoded",
        )

    def loaded():
        views = [
            p["view"] for p in slack.called("views.publish") if p.get("user_id") == user
        ]
        views = [json.loads(v) if isinstance(v, str) else v for v in views]
        return next(
            (v for v in reversed(views) if "loading" not in json.dumps(v)), None
        )

    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        view = loaded()
        if view:
            return view
        time.sleep(0.05)
    raise AssertionError("the App Home was not published")


def tab_buttons(view: dict) -> list[dict]:
    actions = next(b for b in view["blocks"] if b["type"] == "actions")
    return actions["elements"]


def test_app_home_tabs_follow_the_settings(client, slack):
    sign_in(client, slack, "U0CREATOR")
    page = client.get("/admin/s/home")
    assert page.status_code == 200 and 'id="tab-list"' in page.text

    default = open_home(client, slack, "U0HELPER", "team-tags")
    labels = [b["text"]["text"] for b in tab_buttons(default)]
    assert labels[:6] == [
        "Dashboard",
        "Assigned Tickets",
        "Team Tags",
        "Category Tags",
        "My Stats",
        "Macros",
    ]
    assert (
        "rac_" not in json.dumps(default) and "heidi" not in json.dumps(default).lower()
    )

    saved = api(
        client,
        "/admin/save",
        {
            "values": {
                "home.tab_order": "macros team-tags my-stats dashboard assigned-tickets category-tags",
                "home.tab.dashboard.enabled": False,
                "home.tab.category-tags.enabled": False,
                "home.tab.macros.label": "Quick replies",
                "msg.home_title": ":wave: {app_title} help desk",
            }
        },
    )
    assert saved.status_code == 200, saved.text
    view = open_home(client, slack, "U0HELPER", "team-tags")
    labels = [b["text"]["text"] for b in tab_buttons(view)]
    assert labels[:4] == ["Quick replies", "Team Tags", "My Stats", "Assigned Tickets"]
    assert view["blocks"][0]["text"]["text"] == ":wave: Test Bot help desk"

    # a tab that was switched off cannot be opened, even from an old button
    fallback = open_home(client, slack, "U0HELPER", "dashboard")
    assert "Quick replies" in json.dumps(fallback) and "Leaderboard" not in json.dumps(
        fallback
    )

    for bad in (
        "dashboard macros",
        "dashboard dashboard macros team-tags my-stats assigned-tickets category-tags",
        "nope",
    ):
        refused = api(client, "/admin/save", {"values": {"home.tab_order": bad}})
        assert refused.status_code == 400, bad
    assert (
        api(
            client, "/admin/save", {"values": {"home.tab.macros.label": " "}}
        ).status_code
        == 400
    )


def test_app_home_links_helpers_to_the_site_and_nobody_else(client, slack):
    helper = tab_buttons(open_home(client, slack, "U0HELPER", "team-tags"))
    link = [b for b in helper if b.get("url")]
    assert (
        link
        and link[0]["url"] == "https://testserver/admin"
        and link[0]["text"]["text"] == "Open settings"
    )
    outsider = tab_buttons(open_home(client, slack, "U0ASKER", "team-tags"))
    assert not [b for b in outsider if b.get("url")]

    sign_in(client, slack, "U0CREATOR")
    api(client, "/admin/save", {"values": {"home.settings_link": False}})
    assert not [
        b
        for b in tab_buttons(open_home(client, slack, "U0HELPER", "team-tags"))
        if b.get("url")
    ]
    api(client, "/admin/save", {"values": {"home.settings_link": True}})


def test_app_home_macros_are_read_only_unless_slack_editing_is_on(client, slack):
    view = json.dumps(open_home(client, slack, "U0HELPER", "macros"))
    assert "?faq" in view and "https://testserver/admin" in view
    assert "edit-macro" not in view and "add-macro" not in view
    sign_in(client, slack, "U0CREATOR")
    api(client, "/admin/save", {"values": {"home.manage_in_slack": True}})
    view = json.dumps(open_home(client, slack, "U0HELPER", "macros"))
    assert "edit-macro" in view and "add-macro" in view
    # people outside the team never get the buttons
    assert "edit-macro" not in json.dumps(open_home(client, slack, "U0ASKER", "macros"))
    api(client, "/admin/save", {"values": {"home.manage_in_slack": False}})


def test_app_home_my_stats_shows_real_numbers_in_configured_words(client, slack):
    sign_in(client, slack, "U0CREATOR")
    api(
        client,
        "/admin/save",
        {
            "values": {
                "msg.home_stats": "closed {closed}, week {closed_week}, open {assigned}, asked {opened}"
            }
        },
    )
    helper = json.dumps(open_home(client, slack, "U0HELPER", "my-stats"))
    # credit goes to whoever actually answered; nobody did in these tests
    assert "closed 0, week 0, open 0, asked 0" in helper

    async def credit_helper():
        from nephthys.database.tables import Ticket
        from nephthys.database.tables import User

        helper_row = await User.objects().where(User.slack_id == "U0HELPER").first()
        assert helper_row
        await Ticket.update({Ticket.closed_by: helper_row.id}).where(
            Ticket.msg_ts == "1700000100.000100"
        )

    run(client, credit_helper)
    helper = json.dumps(open_home(client, slack, "U0HELPER", "my-stats"))
    assert "closed 1, week 1, open 0, asked 0" in helper
    asker = json.dumps(open_home(client, slack, "U0ASKER", "my-stats"))
    assert "closed 0, week 0, open 0, asked 2" in asker
    assert (
        api(client, "/admin/save", {"values": {"msg.home_stats": "{nope}"}}).status_code
        == 400
    )


def test_app_home_wording_is_editable_by_helpers_but_tabs_are_not(client, slack):
    sign_in(client, slack, "U0HELPER")
    page = client.get("/admin/s/home")
    assert (
        page.status_code == 200
        and "App Home wording" in page.text
        and 'id="tab-list"' not in page.text
    )
    assert (
        api(
            client,
            "/admin/save",
            {"values": {"msg.home_team_tags_intro": "pick your tags"}},
        ).status_code
        == 200
    )
    assert (
        api(
            client, "/admin/save", {"values": {"home.tab.macros.enabled": False}}
        ).status_code
        == 403
    )
    assert "pick your tags" in json.dumps(
        open_home(client, slack, "U0HELPER", "team-tags")
    )


def test_faq_check_button_reports_what_it_found(client, slack, monkeypatch):
    sign_in(client, slack, "U0CREATOR")
    from nephthys.utils import faq
    from tests.test_faq import PAGE
    from tests.test_faq import FakeResponse
    from tests.test_faq import FakeSession
    from nephthys.utils.env import env

    assert (
        "Set an FAQ canvas or web page"
        in api(client, "/admin/faq/check", {}).json()["error"]
    )
    assert (
        api(
            client, "/admin/save", {"values": {"faq.source_url": "not a url"}}
        ).status_code
        == 400
    )

    async def public(url):
        return None

    monkeypatch.setattr(faq, "_check_public", public)
    monkeypatch.setattr(
        env,
        "session",
        FakeSession({"https://example.com/faq": FakeResponse(200, PAGE.encode())}),
    )
    api(
        client, "/admin/save", {"values": {"faq.source_url": "https://example.com/faq"}}
    )
    found = api(client, "/admin/faq/check", {}).json()
    assert found["ok"] is True and found["count"] == 6
    assert "How long does shipping take?" in found["sample"]

    getattr(env.session, "pages")["https://example.com/faq"] = FakeResponse(404)
    broken = api(client, "/admin/faq/check", {})
    assert (
        broken.status_code == 400 and "Could not read the FAQ" in broken.json()["error"]
    )
    assert "Check the FAQ" in client.get("/admin/s/features").text
    api(client, "/admin/reset", {"keys": ["faq.source_url"]})


# ---------------------------------------------------------------------------
# Debug access (MCP)
# ---------------------------------------------------------------------------
def rpc(
    client,
    token: str | None,
    method: str,
    params: dict | None = None,
    request_id: int | None = 1,
):
    message: dict = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    if request_id is not None:
        message["id"] = request_id
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", json=message, headers=headers)


def call_tool(client, token: str, name: str, **arguments):
    response = rpc(client, token, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def test_debug_access_is_off_until_an_admin_creates_a_token(client, slack):
    assert rpc(client, "anything", "tools/list").status_code == 404
    sign_in(client, slack, "U0HELPER")
    assert api(client, "/admin/mcp/token", {"action": "create"}).status_code == 403
    sign_in(client, slack, "U0CREATOR")
    assert "Debug access for AI tools" in client.get("/admin/status").text
    created = api(client, "/admin/mcp/token", {"action": "create"}).json()
    token = created["token"]
    assert token.startswith("neph_mcp_") and token in created["command"]
    assert "https://testserver/mcp" in created["command"]
    assert settings.get("feature.mcp") is True
    # only a hash is kept, and it is in no page
    assert token not in str(settings.snapshot())
    assert token not in client.get("/admin/status").text

    client.cookies.clear()  # the token is all that matters from here
    assert rpc(client, None, "tools/list").status_code == 401
    assert rpc(client, "neph_mcp_wrong", "tools/list").status_code == 401
    assert rpc(client, token, "tools/list").status_code == 200
    assert (
        client.get("/mcp", headers={"Authorization": f"Bearer {token}"}).status_code
        == 405
    )


def fresh_token(client, slack) -> str:
    sign_in(client, slack, "U0CREATOR")
    token = api(client, "/admin/mcp/token", {"action": "create"}).json()["token"]
    client.cookies.clear()
    return token


def test_mcp_handshake_and_tool_list(client, slack):
    token = fresh_token(client, slack)
    hello = rpc(
        client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    ).json()
    assert hello["result"]["protocolVersion"] == "2025-06-18"
    assert hello["result"]["capabilities"] == {"tools": {}}
    assert (
        rpc(client, token, "initialize", {"protocolVersion": "1999-01-01"}).json()[
            "result"
        ]["protocolVersion"]
        == "2025-06-18"
    )
    assert (
        rpc(client, token, "notifications/initialized", request_id=None).status_code
        == 202
    )
    assert rpc(client, token, "ping").json()["result"] == {}
    tools = {
        t["name"]: t for t in rpc(client, token, "tools/list").json()["result"]["tools"]
    }
    assert set(tools) >= {
        "status",
        "logs",
        "settings",
        "history",
        "slack_check",
        "recent_tickets",
        "faq",
        "passthrough_log",
        "reconnect_slack",
    }
    assert all(
        t["inputSchema"]["type"] == "object" and t["description"]
        for t in tools.values()
    )
    assert rpc(client, token, "no/such/method").json()["error"]["code"] == -32601
    assert (
        rpc(client, token, "tools/call", {"name": "delete_everything"}).json()["error"][
            "code"
        ]
        == -32602
    )
    bad = client.post(
        "/mcp",
        content=b"{not json",
        headers={
            "Authorization": f"Bearer {token}",
            "content-type": "application/json",
        },
    )
    assert bad.status_code == 400 and bad.json()["error"]["code"] == -32700
    batch = client.post(
        "/mcp",
        json=[
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ],
        headers={"Authorization": f"Bearer {token}"},
    )
    assert [a["id"] for a in batch.json()] == [1]


def test_mcp_tools_show_the_instance_and_never_a_secret(client, slack):
    token = fresh_token(client, slack)
    status = call_tool(client, token, "status")
    assert status["slack"]["state"] == "connected" and status["configured"] is True
    assert status["tickets"]["total"] >= 2
    assert status["slack_requests_since_restart"]["received"] > 0
    assert status["slack_requests_since_restart"][
        "last_ignored_channel"
    ]  # a message elsewhere was ignored earlier

    everything = call_tool(client, token, "settings")
    assert (
        everything["slack.bot_token"] == "(set)"
        and everything["channels.help"] == "C0PUBLIC01"
    )
    assert "system.mcp_token_hash" not in everything
    assert set(call_tool(client, token, "settings", prefix="channels.")) <= {
        k for k in everything if k.startswith("channels.")
    }
    assert (
        "stale.days" not in call_tool(client, token, "settings", changed_only=True)
        or settings.get("stale.days") != 7
    )

    history = call_tool(client, token, "history", limit=200)
    assert history and {"key", "old", "new", "by", "when"} <= set(history[0])
    assert call_tool(client, token, "history", key_contains="msg.ticket_create")

    logs = call_tool(client, token, "logs", limit=400)
    assert (
        logs
        and call_tool(client, token, "logs", contains="no line says this zzz") == []
    )
    assert all(
        line["level"] in ("WARNING", "ERROR", "CRITICAL")
        for line in call_tool(client, token, "logs", level="problems")
    )

    slack.channels["C0PUBLIC01"]["is_member"] = True  # the bot joined it during setup
    check = call_tool(client, token, "slack_check")
    assert (
        check["token"] == "valid"
        and check["channels"]["channels.help"]["bot_is_member"] is True
    )
    assert call_tool(client, token, "recent_tickets", limit=1)[0]["status"]
    assert "questions_loaded" in call_tool(client, token, "faq")
    assert "requests" in call_tool(client, token, "passthrough_log")
    assert call_tool(client, token, "reconnect_slack")["state"] == "connected"

    seen = json.dumps([status, everything, history, logs, check])
    for secret in (
        "xoxb-good",
        "xoxp-installer",
        "created-signing",
        "created-secret",
        "rotated-secret",
        "test-setup-password",
        "test-secret-key",
        token,
    ):
        assert secret not in seen, secret


def test_mcp_changes_settings_only_when_an_admin_allows_it(client, slack):
    token = fresh_token(client, slack)
    before = settings.get("stale.days")
    refused = call_tool(client, token, "set_settings", values={"stale.days": 11})
    assert refused["ok"] is False and "switched off" in refused["error"]
    assert (
        call_tool(client, token, "reset_settings", keys=["stale.days"])["ok"] is False
    )
    assert settings.get("stale.days") == before
    hello = rpc(client, token, "initialize", {}).json()["result"]["instructions"]
    assert "not changed" in hello

    sign_in(client, slack, "U0CREATOR")
    api(client, "/admin/save", {"values": {"feature.mcp_write": True}})
    client.cookies.clear()
    hello = rpc(client, token, "initialize", {}).json()["result"]["instructions"]
    assert "set_settings" in hello

    done = call_tool(client, token, "set_settings", values={"stale.days": 11})
    assert done == {"ok": True, "changed": {"stale.days": 11}}
    assert settings.get("stale.days") == 11
    latest = call_tool(client, token, "history", key_contains="stale.days")[0]
    assert latest["source"] == "mcp" and latest["new"] == "11"

    # all or nothing, with the reason for each rejected key
    bad = call_tool(
        client,
        token,
        "set_settings",
        values={"stale.days": "soon", "feature.faq_matching": False},
    )
    assert bad["ok"] is False and "stale.days" in bad["errors"]
    assert settings.get("stale.days") == 11
    for key, value in (
        ("slack.bot_token", "xoxb-stolen"),
        ("system.mcp_token_hash", "x"),
        ("system.base_url", "https://evil.example"),
        ("no.such.setting", 1),
    ):
        bad = call_tool(client, token, "set_settings", values={key: value})
        assert bad["ok"] is False and key in bad["errors"], key
        bad = call_tool(client, token, "reset_settings", keys=[key])
        assert bad["ok"] is False and key in bad["errors"], key
    assert settings.get("slack.bot_token") != "xoxb-stolen"

    reset = call_tool(client, token, "reset_settings", keys=["stale.days"])
    assert reset["ok"] is True and "stale.days" in reset["reset"]
    assert settings.get("stale.days") == REGISTRY["stale.days"].default


def test_mcp_token_can_be_replaced_revoked_and_switched_off(client, slack):
    first = fresh_token(client, slack)
    second = fresh_token(client, slack)
    assert rpc(client, first, "ping").status_code == 401  # replaced
    assert rpc(client, second, "ping").status_code == 200
    sign_in(client, slack, "U0CREATOR")
    api(client, "/admin/save", {"values": {"feature.mcp": False}})
    assert rpc(client, second, "ping").status_code == 404
    api(client, "/admin/save", {"values": {"feature.mcp": True}})
    assert api(client, "/admin/mcp/token", {"action": "revoke"}).json()["ok"] is True
    assert rpc(client, second, "ping").status_code == 401
    # helpers cannot read or set the token through the ordinary settings API
    sign_in(client, slack, "U0HELPER")
    assert (
        api(
            client, "/admin/save", {"values": {"system.mcp_token_hash": "x"}}
        ).status_code
        == 403
    )


def test_past_tickets_are_imported_from_the_help_channel(client, slack):
    from nephthys.database.enums import TicketStatus
    from nephthys.database.tables import BotMessage
    from nephthys.database.tables import Ticket
    from nephthys.utils import backfill
    from nephthys.utils.slack import ticket_for_button

    sign_in(client, slack, "U0CREATOR")
    # Finishing setup ran it once already, on a channel with no history
    run(client, backfill.wait)
    assert settings.get("system.backfill_at")
    assert settings.get("system.backfill_version") == backfill.VERSION
    assert settings.get("feature.delete_cleanup") is True
    page = client.get("/admin/s/channels")
    assert "Import past tickets" in page.text and "Last finished" in page.text

    now = time.time()
    fresh, resolved, plain = (
        f"{now - 600:.6f}",
        "1650000000.000100",
        "1640000000.000100",
    )
    backend = f"{now - 590:.6f}"
    existing = "1700000100.000100"
    abandoned, answered = "1630000000.000100", "1620000000.000100"
    assert run(client, ticket_for, existing) is not None
    question = {
        "ts": resolved,
        "user": "U0PASTASKER",
        "text": "an old question",
        "reply_count": 3,
        "reactions": [{"name": "white_check_mark", "users": ["U0BOT"], "count": 1}],
    }
    slack.history[HELP] = [
        {
            "ts": fresh,
            "user": "U0ASKER",
            "text": "still waiting",
            "reactions": [{"name": "thinking_face", "users": ["U0BOT"], "count": 1}],
        },
        {"ts": existing, "user": "U0ASKER", "text": "how do I ship?"},
        {"ts": "1660000000.000100", "user": "U0X", "subtype": "channel_join"},
        question,
        {"ts": plain, "user": "U0PASTASKER", "text": "from before any bot"},
        # Questions deleted long ago: one only the bot answered, one a helper did
        {"ts": abandoned, "subtype": "tombstone", "user": "USLACKBOT"},
        {"ts": answered, "subtype": "tombstone", "user": "USLACKBOT"},
    ]
    slack.threads[abandoned] = [
        {"ts": abandoned, "subtype": "tombstone", "user": "USLACKBOT"},
        {"ts": "1630000010.000000", "bot_id": "B0BOT", "subtype": "bot_message"},
    ]
    slack.threads[answered] = [
        {"ts": answered, "subtype": "tombstone", "user": "USLACKBOT"},
        {"ts": "1620000010.000000", "user": "U0BOT", "bot_id": "B0BOT"},
        {"ts": "1620000020.000000", "user": "U0HELPER", "text": "here you go"},
    ]
    slack.threads[resolved] = [
        question,
        {"ts": "1650000010.000000", "user": "U0BOT", "bot_id": "B0BOT", "text": "hi"},
        {"ts": "1650000020.000000", "user": "U0HELPER", "text": "like this"},
        {"ts": "1650000030.000000", "user": "U0PASTASKER", "text": "thanks"},
    ]
    slack.history["C0TICKETS1"] = [
        {
            "ts": backend,
            "bot_id": "B0BOT",
            "text": "New question",
            "blocks": [
                {
                    "type": "context",
                    "elements": [
                        {
                            "type": "mrkdwn",
                            "text": f"<https://test.slack.com/archives/{HELP}/p{fresh.replace('.', '')}|View thread>",
                        }
                    ],
                }
            ],
        }
    ]
    slack.calls.clear()
    slack.messages.clear()

    assert api(client, "/admin/backfill", {"days": "7"}).status_code == 400
    started = api(client, "/admin/backfill", {})
    assert started.status_code == 200, started.text
    run(client, backfill.wait)
    status = client.get(
        "/admin/backfill/status", headers={"Accept": "application/json"}
    ).json()
    assert status["running"] is False and status["error"] is None, status
    assert status["scanned"] == 7
    assert status["imported"] == 3 and status["imported_open"] == 1
    assert status["already"] == 1 and status["skipped"] == 2 and status["failed"] == 0
    assert status["cleaned"] == 1

    # It posted nothing, and deleted only the bot's reply to a deleted question
    assert slack.messages == []
    assert {name for name, _ in slack.calls} <= {
        "conversations.history",
        "conversations.replies",
        "auth.test",
        "chat.delete",
    }
    assert [(c["channel"], c["ts"]) for c in slack.called("chat.delete")] == [
        (HELP, "1630000010.000000")
    ]

    async def imported(ts):
        ticket = await Ticket.objects(Ticket.opened_by, Ticket.closed_by).get(
            Ticket.msg_ts == ts
        )
        assert ticket is not None, ts
        bot_messages = await BotMessage.select(BotMessage.ts).where(
            BotMessage.ticket == ticket.id
        )
        return ticket, [row["ts"] for row in bot_messages]

    ticket, bot_messages = run(client, imported, resolved)
    assert ticket.status == TicketStatus.CLOSED
    assert ticket.description == "an old question"
    assert ticket.opened_by.slack_id == "U0PASTASKER"
    assert ticket.closed_by.slack_id == "U0HELPER"
    assert ticket.created_at.timestamp() == pytest.approx(1650000000.0001)
    assert ticket.closed_at.timestamp() == pytest.approx(1650000030)
    assert ticket.first_reply_at.timestamp() == pytest.approx(1650000020)
    assert bot_messages == ["1650000010.000000"]

    open_ticket, _ = run(client, imported, fresh)
    assert open_ticket.status == TicketStatus.OPEN
    assert open_ticket.ticket_ts == backend
    old_ticket, _ = run(client, imported, plain)
    assert old_ticket.status == TicketStatus.CLOSED and old_ticket.closed_by.id is None

    # A button from the old database carries an ID that is now someone else's
    # ticket. The thread it sits in decides.
    stale_button = {
        "actions": [{"value": str(open_ticket.id)}],
        "message": {"ts": "1650000040.000000", "thread_ts": resolved},
    }
    found = run(client, ticket_for_button, stale_button)
    assert found is not None and found.id == ticket.id
    lost_button = {
        "actions": [{"value": str(ticket.id)}],
        "container": {"thread_ts": "1600000000.000100"},
    }
    assert run(client, ticket_for_button, lost_button) is None
    no_thread = {"actions": [{"value": str(ticket.id)}]}
    found = run(client, ticket_for_button, no_thread)
    assert found is not None and found.id == ticket.id

    # Running it again changes nothing, and a limit in days leaves old ones out
    api(client, "/admin/backfill", {})
    run(client, backfill.wait)
    assert backfill.progress["imported"] == 0 and backfill.progress["already"] == 4
    api(client, "/admin/backfill", {"days": 1})
    run(client, backfill.wait)
    assert backfill.progress["scanned"] == 1

    # A channel the bot cannot read is reported in words
    slack.fail("conversations.history", "not_in_channel")
    api(client, "/admin/backfill", {})
    run(client, backfill.wait)
    assert "not a member" in backfill.progress["error"]
    del slack.overrides["conversations.history"]

    sign_in(client, slack, "U0HELPER")
    assert api(client, "/admin/backfill", {}).status_code == 403

    async def clean_up():
        await Ticket.delete().where(Ticket.msg_ts.is_in([fresh, resolved, plain]))

    run(client, clean_up)


def test_changing_a_channel_makes_the_bot_join_it(client, slack):
    sign_in(client, slack, "U0CREATOR")
    from nephthys import runtime

    slack.channels["C0NEWHELP1"] = {"name": "new-help", "is_member": False}
    api(client, "/admin/save", {"values": {"channels.help": "C0NEWHELP1"}})
    for _ in range(60):
        if slack.called("conversations.join"):
            break
        time.sleep(0.05)
    assert {"channel": "C0NEWHELP1"} in slack.called("conversations.join")

    # a private channel cannot be joined: say so instead
    slack.calls.clear()
    api(client, "/admin/save", {"values": {"channels.help": "C0PRIVATE1"}})
    for _ in range(60):
        if runtime.state["channel_problems"]:
            break
        time.sleep(0.05)
    assert "invite the bot" in runtime.state["channel_problems"]["channels.help"]
    assert slack.called("conversations.join") == []
    assert "invite the bot" in client.get("/admin").text
    slack.channels["C0PUBLIC01"]["is_member"] = True
    api(client, "/admin/save", {"values": {"channels.help": "C0PUBLIC01"}})
