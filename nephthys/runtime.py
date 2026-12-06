# Everything that has to be started, stopped or restarted while the process
# runs: the Slack connection, scheduled jobs and logging. Reacts to settings
# changes so nothing in the web UI needs a restart.
import asyncio
import collections
import logging
import time
from datetime import datetime
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

from nephthys.config.store import settings
from nephthys.utils.env import env

scheduler: AsyncIOScheduler | None = None
socket_handler: AsyncSocketModeHandler | None = None
_delete_task: asyncio.Task | None = None
_connect_lock = asyncio.Lock()

# Shown on the Status page
state: dict[str, Any] = {
    "mode": "starting",  # how settings were loaded: legacy, migrated, database
    "slack": "not connected",
    "slack_error": None,
    "team": None,
    "bot_user_id": None,
    "connected_at": None,
    "scopes": [],
    # What Slack has been sending, to tell "Slack is not calling us" apart from
    # "we are ignoring it". Counted since the last restart.
    "events": {
        "received": 0,
        "acted_on": 0,
        "ignored": 0,
        "last_at": None,
        "last_type": None,
        "last_channel": None,
        "last_ignored_channel": None,
    },
}


def note_event(kind: str, identifier: str, channel: str | None, acted: bool) -> None:
    events = state["events"]
    events["received"] += 1
    events["acted_on" if acted else "ignored"] += 1
    events["last_at"] = time.time()
    events["last_type"] = f"{kind}:{identifier}"
    events["last_channel"] = channel
    if not acted and identifier == "message" and channel:
        events["last_ignored_channel"] = channel


class RecentLogs(logging.Handler):
    """Keeps the last few hundred log lines in memory for the Status page."""

    def __init__(self, capacity: int = 400):
        super().__init__(logging.INFO)
        self.records: collections.deque[dict[str, Any]] = collections.deque(
            maxlen=capacity
        )

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        if record.exc_info:
            message += "\n" + logging.Formatter().formatException(record.exc_info)
        self.records.append(
            {
                "time": record.created,
                "level": record.levelname,
                "name": record.name,
                "message": message[:4000],
            }
        )


recent_logs = RecentLogs()
_stderr_handler: logging.Handler | None = None


def setup_logging() -> None:
    from nephthys.utils.logging import SlackHandler

    global _stderr_handler
    logging.basicConfig(level=logging.NOTSET)
    logging.root.setLevel(logging.NOTSET)
    _stderr_handler = logging.StreamHandler()
    _stderr_handler.setFormatter(logging.Formatter(logging.BASIC_FORMAT))
    logging.getLogger().handlers = [_stderr_handler, SlackHandler(), recent_logs]
    apply_log_level()


def apply_log_level() -> None:
    from nephthys.utils.logging import parse_level_name

    if _stderr_handler:
        _stderr_handler.setLevel(parse_level_name(settings.get("logging.level")))


SCHEDULE_KEYS = {
    "feature.daily_summary",
    "summary.hour",
    "summary.timezone",
    "feature.stale_autoclose",
    "stale.days",
    "feature.faq_matching",
    "faq.canvas_id",
    "faq.source_url",
    "faq.refresh_minutes",
    "setup.complete",
}
CONNECTION_KEYS = {
    "slack.bot_token",
    "slack.app_token",
    "slack.socket_mode",
    "channels.help",
    "channels.team",
    "channels.tickets",
    "channels.heartbeat",
    "setup.complete",
}


def schedule_jobs() -> None:
    """(Re)create the scheduled jobs from the current settings."""
    from nephthys.tasks.close_stale import close_stale_tickets
    from nephthys.tasks.daily_stats import send_daily_stats
    from nephthys.tasks.update_helpers import update_helpers
    from nephthys.utils.faq import refresh_faq_entries

    if scheduler is None:
        return
    scheduler.remove_all_jobs()
    if not env.configured:
        return
    timezone = settings.get("summary.timezone")
    if env.daily_summary:
        scheduler.add_job(
            send_daily_stats,
            "cron",
            hour=settings.get("summary.hour"),
            minute=0,
            timezone=timezone,
            id="daily_summary",
        )
    if env.stale_ticket_days:
        scheduler.add_job(
            close_stale_tickets,
            "interval",
            hours=1,
            max_instances=1,
            next_run_time=datetime.now().astimezone(),
            id="close_stale",
        )
    if env.transcript.faq_canvas_id or env.transcript.faq_source_url:
        scheduler.add_job(
            refresh_faq_entries,
            "interval",
            minutes=settings.get("faq.refresh_minutes"),
            max_instances=1,
            id="faq_refresh",
        )
    # Keeps helpers and admins in step with the team channel
    scheduler.add_job(
        update_helpers, "interval", minutes=10, max_instances=1, id="helper_sync"
    )


def jobs() -> list[dict[str, Any]]:
    if scheduler is None:
        return []
    return [
        {"id": job.id, "next_run": job.next_run_time} for job in scheduler.get_jobs()
    ]


def describe_slack_error(error: Exception) -> str:
    """A short reason fit for the Status page, without the request dump."""
    code = None
    response = getattr(error, "response", None)
    if response is not None:
        try:
            code = response.get("error")
        except Exception:
            code = None
    known = {
        "invalid_auth": "Slack rejected the bot token (invalid_auth). Enter a new one on the Slack app page.",
        "token_revoked": "The bot token was revoked. Reinstall the Slack app and enter the new token.",
        "account_inactive": "The Slack app was uninstalled or its token deactivated.",
        "not_authed": "No bot token is set.",
        "ratelimited": "Slack is rate limiting the bot. It will retry.",
    }
    if code:
        return known.get(code, f"Slack said: {code}")
    return str(error) or type(error).__name__


async def _stop_socket() -> None:
    global socket_handler
    if socket_handler:
        try:
            await socket_handler.close_async()
        except Exception:
            logging.exception("Failed to close the Socket Mode connection")
        socket_handler = None


async def connect(announce: bool = True) -> None:
    """Connect to Slack with the current settings. Never raises: the result is
    in `state`, so a wrong token leaves the web UI usable to fix it."""
    from nephthys.macros import seed_default_macros
    from nephthys.tasks.update_helpers import update_helpers
    from nephthys.utils.faq import refresh_faq_entries
    from nephthys.utils.logging import send_heartbeat
    from nephthys.utils.slack import app as slack_app
    from nephthys.utils.slack import authorize

    async with _connect_lock:
        await _stop_socket()
        if not env.configured:
            state.update(slack="not set up", slack_error=None)
            schedule_jobs()
            return
        try:
            identity = await authorize()
            if identity is None:
                raise RuntimeError("No bot token")
            response = await env.slack_client.auth_test()
            state.update(
                slack="connected",
                slack_error=None,
                team=response.get("team"),
                team_id=response.get("team_id"),
                bot_user_id=response.get("user_id"),
                connected_at=time.time(),
                scopes=sorted(
                    (response.headers.get("x-oauth-scopes") or "").split(",")
                ),
            )
            url = (response.get("url") or "").rstrip("/")
            if (
                url
                and not settings.get("slack.workspace_url")
                and not settings.read_only
            ):
                await settings.set_many({"slack.workspace_url": url}, source="setup")
            elif url and settings.read_only:
                settings._values.setdefault("slack.workspace_url", url)
        except Exception as e:
            reason = describe_slack_error(e)
            logging.error(f"Could not connect to Slack: {reason}")
            state.update(slack="error", slack_error=reason)
            schedule_jobs()
            return

        for step in (
            join_channels,
            update_helpers,
            seed_default_macros,
            refresh_faq_entries,
        ):
            try:
                await step()
            except Exception:
                logging.exception(f"Startup step {step.__name__} failed")

        if env.slack_app_token:
            try:
                global socket_handler
                socket_handler = AsyncSocketModeHandler(slack_app, env.slack_app_token)
                await socket_handler.connect_async()
                logging.info("Connected to Slack in Socket Mode")
            except Exception as e:
                logging.error(f"Socket Mode connection failed: {e}")
                state.update(slack="error", slack_error=f"Socket Mode: {e}")
                socket_handler = None
        schedule_jobs()
        from nephthys.utils import backfill

        backfill.start_if_due()
        if announce:
            try:
                await send_heartbeat(env.transcript.heartbeat_online)
            except Exception as e:
                logging.warning(f"Could not post to the heartbeat channel: {e}")


CHANNEL_KEYS = (
    "channels.help",
    "channels.tickets",
    "channels.team",
    "channels.heartbeat",
)
# Channels the bot is configured for but not in, and why: shown on the Status page
state["channel_problems"] = {}


async def join_channels() -> None:
    """Join the configured channels the bot is not in yet.

    A bot can join public channels by itself. Private ones need someone to
    invite it, so those are recorded as problems instead."""
    problems: dict[str, str] = {}
    for key in CHANNEL_KEYS:
        channel = settings.get(key)
        if not channel:
            continue
        try:
            info = (await env.slack_client.conversations_info(channel=channel)).get(
                "channel"
            ) or {}
            if info.get("is_member"):
                continue
            name = "#" + (info.get("name") or channel)
            if info.get("is_private"):
                problems[key] = (
                    f"The bot is not in {name}. It is private: invite the bot there."
                )
                continue
            await env.slack_client.conversations_join(channel=channel)
            logging.info(f"Joined {name} ({channel})")
        except Exception as e:
            problems[key] = (
                f"The bot could not join {channel}: {describe_slack_error(e)}"
            )
            logging.warning(problems[key])
    state["channel_problems"] = problems


async def team_id() -> str | None:
    """The workspace the bot token belongs to, asking Slack if not known yet."""
    if state.get("team_id"):
        return state["team_id"]
    if not settings.get("slack.bot_token"):
        return None
    try:
        response = await env.slack_client.auth_test()
    except Exception:
        return None
    state["team_id"] = response.get("team_id")
    return state["team_id"]


async def on_settings_changed(keys: set[str]) -> None:
    if "logging.level" in keys:
        apply_log_level()
    if "slack.bot_token" in keys:
        state["team_id"] = None
    if keys & CONNECTION_KEYS:
        # In the background: saving a setting must not wait on Slack
        asyncio.get_running_loop().create_task(connect(announce=False))
    elif keys & SCHEDULE_KEYS:
        schedule_jobs()
        if keys & {"faq.canvas_id", "faq.source_url", "feature.faq_matching"}:
            from nephthys.utils.faq import refresh_faq_entries

            asyncio.get_running_loop().create_task(refresh_faq_entries())


async def start(mode: str) -> None:
    from nephthys.utils.delete_thread import process_queue

    global scheduler, _delete_task
    state["mode"] = mode
    apply_log_level()
    if settings.get("logging.otel_endpoint"):
        from nephthys.utils.logging import setup_otel_logging

        setup_otel_logging()
    scheduler = AsyncIOScheduler(timezone=settings.get("summary.timezone"))
    scheduler.start()
    _delete_task = asyncio.create_task(process_queue())
    settings.on_change(on_settings_changed)
    await connect()


async def stop() -> None:
    if scheduler:
        scheduler.shutdown(wait=False)
    if _delete_task:
        _delete_task.cancel()
    await _stop_socket()
