# Test setup.
#
# Unit tests need nothing. Tests marked `db` drive the whole web app against a
# real Postgres (set TEST_DATABASE_URL) with Slack replaced by `FakeSlack`.
import os
import time

# Must be set before anything from nephthys is imported
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["SETUP_PASSWORD"] = "test-setup-password"
os.environ["ENVIRONMENT"] = "production"
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/nephthys_test"
)
for _name in ("SLACK_BOT_TOKEN", "SLACK_USER_TOKEN", "SLACK_SIGNING_SECRET", "PROGRAM"):
    os.environ.pop(_name, None)

import pytest  # noqa: E402
from slack_sdk.errors import SlackApiError  # noqa: E402
from slack_sdk.web.async_client import AsyncWebClient  # noqa: E402

TEAM = "T0TEAM"
BOT_USER = "U0BOT"


class FakeResponse(dict):
    """Stands in for slack_sdk's response object."""

    def __init__(self, data, headers=None):
        super().__init__(data)
        self.data = dict(data)
        self.headers = headers or {}
        self.status_code = 200


class FakeSlack:
    """Answers Slack Web API calls from memory and records them."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.channels = {
            "C0HELP0001": {"name": "help", "is_member": True},
            "C0TICKETS1": {"name": "tickets", "is_member": True, "is_private": True},
            "C0TEAM0001": {"name": "team", "is_member": True, "creator": "U0CREATOR"},
            "C0PUBLIC01": {"name": "random", "is_member": False},
            "C0PRIVATE1": {"name": "secret", "is_member": False, "is_private": True},
        }
        self.team_members = ["U0HELPER", "U0ADMIN", BOT_USER]
        self.users = {
            "U0HELPER",
            "U0ADMIN",
            "U0CREATOR",
            "U0OUTSIDER",
            "U0SETUP",
            "U0ASKER",
            BOT_USER,
        }
        self.signin_user = "U0ADMIN"
        self.signin_team = TEAM
        self.valid_bot_tokens = {"xoxb-good", "xoxb-other"}
        self.overrides: dict[str, object] = {}
        self.messages: list[dict] = []
        # channel -> messages, newest first; thread ts -> parent and replies
        self.history: dict[str, list[dict]] = {}
        self.threads: dict[str, list[dict]] = {}
        self.sent = int(time.time() * 1000) % 100000

    def fail(self, method: str, error: str):
        self.overrides[method] = error

    def called(self, method: str) -> list[dict]:
        return [params for name, params in self.calls if name == method]

    def handle(self, method: str, token: str | None, p: dict) -> dict:
        if method in self.overrides:
            override = self.overrides[method]
            if isinstance(override, str):
                return {"ok": False, "error": override}
            return override  # type: ignore[return-value]
        token = p.get("token") or token
        if method == "auth.test":
            if token and token.startswith("xoxp-"):
                return {"ok": True, "user_id": "U0ADMIN", "team_id": TEAM}
            if token not in self.valid_bot_tokens:
                return {"ok": False, "error": "invalid_auth"}
            return {
                "ok": True,
                "team": "Test Team",
                "team_id": TEAM,
                "user_id": BOT_USER,
                "bot_id": "B0BOT",
                "url": "https://test.slack.com/",
            }
        if method == "conversations.info":
            channel = self.channels.get(p.get("channel", ""))
            if not channel:
                return {"ok": False, "error": "channel_not_found"}
            return {"ok": True, "channel": {"id": p["channel"], **channel}}
        if method == "conversations.join":
            self.channels[p["channel"]]["is_member"] = True
            return {"ok": True}
        if method == "conversations.members":
            return {"ok": True, "members": list(self.team_members)}
        if method == "users.conversations":
            return {
                "ok": True,
                "channels": [
                    {"id": k, "name": v["name"]}
                    for k, v in self.channels.items()
                    if v["is_member"]
                ],
            }
        if method == "users.info":
            if p.get("user") not in self.users:
                return {"ok": False, "error": "user_not_found"}
            return {
                "ok": True,
                "user": {
                    "id": p["user"],
                    "name": p["user"].lower(),
                    "is_admin": False,
                    "profile": {"display_name": p["user"].lower()},
                },
            }
        if method == "admin.roles.listAssignments":
            return {"ok": False, "error": "not_allowed_token_type"}
        if method == "openid.connect.token":
            if p.get("code") != "good-code":
                return {"ok": False, "error": "invalid_code"}
            return {"ok": True, "access_token": "xoxp-signin"}
        if method == "openid.connect.userInfo":
            return {
                "ok": True,
                "sub": self.signin_user,
                "https://slack.com/user_id": self.signin_user,
                "https://slack.com/team_id": self.signin_team,
                "name": self.signin_user.lower(),
            }
        if method == "apps.manifest.create":
            return {
                "ok": True,
                "app_id": "A0APP",
                "credentials": {
                    "client_id": "111.222",
                    "client_secret": "created-secret",
                    "signing_secret": "created-signing",
                },
            }
        if method == "oauth.v2.access":
            if p.get("code") != "install-code":
                return {"ok": False, "error": "invalid_code"}
            return {
                "ok": True,
                "access_token": "xoxb-good",
                "authed_user": {"id": "U0SETUP", "access_token": "xoxp-installer"},
            }
        if method == "conversations.history":
            messages = self.history.get(p.get("channel", ""), [])
            oldest = float(p.get("oldest") or 0)
            messages = [m for m in messages if float(m["ts"]) >= oldest]
            # Two per page, so paging is exercised
            start = int(p.get("cursor") or 0)
            page = messages[start : start + 2]
            more = start + 2 < len(messages)
            return {
                "ok": True,
                "messages": page,
                "response_metadata": {"next_cursor": str(start + 2) if more else ""},
            }
        if method == "conversations.replies":
            if p.get("ts") not in self.threads:
                return {"ok": True}
            return {"ok": True, "messages": self.threads[p["ts"]]}
        if method in ("chat.postMessage", "chat.postEphemeral"):
            self.messages.append(p)
            self.sent += 1
            ts = f"1800000000.{self.sent:06d}"
            return {
                "ok": True,
                "ts": ts,
                "message": {"ts": ts, "thread_ts": p.get("thread_ts")},
            }
        return {"ok": True}


@pytest.fixture()
def slack(monkeypatch):
    fake = FakeSlack()

    async def api_call(
        self,
        api_method,
        *,
        http_verb="POST",
        files=None,
        data=None,
        params=None,
        json=None,
        headers=None,
        auth=None,
    ):
        merged = {**(params or {}), **(data or {}), **(json or {})}
        fake.calls.append((api_method, merged))
        result = fake.handle(api_method, self.token, merged)
        response = FakeResponse(result, {"x-oauth-scopes": "chat:write,channels:read"})
        if not result.get("ok"):
            raise SlackApiError(
                f"The request to the Slack API failed. ({result.get('error')})",
                response,
            )
        return response

    monkeypatch.setattr(AsyncWebClient, "api_call", api_call)
    return fake


def pytest_collection_modifyitems(config, items):
    if os.environ.get("TEST_DATABASE_URL"):
        return
    skip = pytest.mark.skip(reason="set TEST_DATABASE_URL to run database tests")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)
