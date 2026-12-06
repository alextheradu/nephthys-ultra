# The `env` object: how the rest of the bot reads its configuration.
#
# Almost everything now lives in the database and is edited in the web UI (see
# nephthys/config). `env` is a thin view over those settings that keeps the
# attribute names the code has always used. Only a few things still come from
# real environment variables: DATABASE_URL, SECRET_KEY, SETUP_PASSWORD and PORT.
import logging
import os
import re
from pathlib import Path
from typing import Any
from typing import Literal

from aiohttp import ClientSession
from dotenv import load_dotenv
from slack_sdk.web.async_client import AsyncWebClient

from nephthys.config.logo import BrandedWebClient
from nephthys.config.registry import key_for_attr
from nephthys.config.render import message
from nephthys.config.store import settings

# Static paths
STATIC_DIR = Path(Path.cwd() / "nephthys" / "public")
TEMPLATES_DIR = Path(Path.cwd() / "nephthys" / "templates")

load_dotenv(override=True)


class Transcript:
    """The bot's messages, read from settings with placeholders filled in.

    Kept for the many call sites that say `env.transcript.<message>`."""

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name == "program_name":
            return settings.get("general.program_name")
        if name == "program_owner":
            return settings.get("people.maintainer")
        if name == "faq_link":
            return settings.get("msg.faq_link")
        if name == "faq_canvas_id":
            if not settings.get("feature.faq_matching"):
                return None
            return settings.get("faq.canvas_id") or None
        if name == "faq_source_url":
            if not settings.get("feature.faq_matching"):
                return None
            return settings.get("faq.source_url") or None
        if name == "faq_events_question":
            if not settings.get("feature.event_suggestion"):
                return None
            return settings.get("faq.events_question") or None
        if name == "wait_time_estimate" and not settings.get("feature.wait_time"):
            return ""
        if name == "first_ticket_create" and not settings.get(
            "feature.first_time_welcome"
        ):
            name = "ticket_create"
        try:
            return message(name)
        except KeyError:
            raise AttributeError(f"No message called {name}") from None


class Environment:
    def __init__(self) -> None:
        self.transcript = Transcript()
        self.session: ClientSession
        self._slack_client: AsyncWebClient | None = None
        self._slack_client_token: str | None = None
        # Cache whether the user token has workspace admin privileges
        self._workspace_admin_available: bool | Literal["unchecked"] = "unchecked"
        self._workspace_admin_token: str | None = None

    # -- things that still come from the real environment ------------------
    @property
    def environment(self) -> str:
        return os.environ.get("ENVIRONMENT", "production")

    @property
    def port(self) -> int:
        return int(os.environ.get("PORT", 3000))

    @property
    def setup_password(self) -> str | None:
        return os.environ.get("SETUP_PASSWORD") or None

    # -- settings with a little logic --------------------------------------
    @property
    def configured(self) -> bool:
        """Whether setup is finished and the bot can talk to Slack."""
        return bool(
            settings.get("setup.complete")
            and settings.get("slack.bot_token")
            and settings.get("channels.help")
        )

    @property
    def program(self) -> str:
        name = settings.get("general.program_name")
        return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")

    @property
    def slack_client(self) -> AsyncWebClient:
        token = settings.get("slack.bot_token")
        if self._slack_client is None or self._slack_client_token != token:
            self._slack_client = BrandedWebClient(token=token)
            self._slack_client_token = token
        return self._slack_client

    @property
    def slack_app_token(self) -> str | None:
        if not settings.get("slack.socket_mode"):
            return None
        return settings.get("slack.app_token") or None

    @property
    def slack_heartbeat_channel(self) -> str | None:
        if not settings.get("feature.heartbeat"):
            return None
        return settings.get("channels.heartbeat") or None

    @property
    def stale_ticket_days(self) -> int | None:
        if not settings.get("feature.stale_autoclose"):
            return None
        return settings.get("stale.days")

    @property
    def ai_help_min_tickets(self) -> int:
        if not settings.get("feature.ask_ai"):
            return -1
        return settings.get("ai.help_min_tickets")

    @property
    def log_level_stderr(self) -> str:
        return settings.get("logging.level")

    @property
    def workspace_url(self) -> str:
        return settings.get("slack.workspace_url") or "https://slack.com"

    def message_link(self, channel: str, ts: str) -> str:
        return f"{self.workspace_url}/archives/{channel}/p{ts.replace('.', '')}"

    def __getattr__(self, name: str) -> Any:
        # Only reached for attributes not defined above
        key = key_for_attr(name)
        if key is None:
            raise AttributeError(name)
        return settings.get(key)

    async def workspace_admin_available(self) -> bool:
        """Check if the provided user token has workspace admin privileges."""
        token = settings.get("slack.user_token")
        if (
            self._workspace_admin_available != "unchecked"
            and self._workspace_admin_token == token
        ):
            return self._workspace_admin_available
        self._workspace_admin_token = token
        if not token:
            self._workspace_admin_available = False
            return False
        user_token_identity = await self.slack_client.auth_test(token=token)
        user_id = user_token_identity.get("user_id")
        if not user_id:
            # e.g. an app-level (xapp-) token was given instead of a user token
            logging.error(
                f"The Slack user token doesn't belong to a user, so workspace admin features are disabled: {user_token_identity}"
            )
            self._workspace_admin_available = False
            return False
        user_info_response = await self.slack_client.users_info(user=user_id)
        user_info = user_info_response["user"]
        if not user_info:
            raise ValueError("Failed to get user info from Slack API.")
        self._workspace_admin_available = bool(user_info["is_admin"])
        return self._workspace_admin_available


env = Environment()
