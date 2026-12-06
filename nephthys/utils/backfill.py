# Importing past tickets from Slack.
#
# A fresh database knows nothing about the threads already in the help channel,
# so their buttons, macros and deletions fail. This reads the help channel's
# history (and the tickets channel, to find each thread's backend message) and
# creates a ticket for every question that has none. It only reads from Slack:
# nothing is posted, edited or reacted to.
import asyncio
import logging
import re
import time
from datetime import datetime
from datetime import timedelta
from datetime import UTC
from typing import Any
from typing import AsyncIterator

from asyncpg.exceptions import UniqueViolationError
from slack_sdk.errors import SlackApiError

from nephthys.config.store import settings
from nephthys.database.enums import TicketStatus
from nephthys.database.enums import UserType
from nephthys.database.rows import named
from nephthys.database.tables import BotMessage
from nephthys.database.tables import Ticket
from nephthys.database.tables import User
from nephthys.utils.env import env

# Same as ALLOWED_SUBTYPES in events/message_creation.py, minus thread
# broadcasts, which are replies
QUESTION_SUBTYPES = {None, "file_share", "me_message"}
RESOLVED_REACTION = "white_check_mark"
OPEN_REACTION = "thinking_face"
# An unresolved thread nobody has written in for this long is imported as
# closed when stale closing is off. Otherwise the stale setting is used.
DEFAULT_QUIET_DAYS = 30
MAX_REPLY_PAGES = 10
MAX_RATE_LIMIT_WAITS = 20
# Raise when the rules change in a way old instances should be re-run for
VERSION = 2

FATAL_ERRORS = {
    "not_in_channel": "The bot is not a member of {channel}. Invite it, then try again.",
    "channel_not_found": "The bot cannot see {channel}. Invite it, then try again.",
    "missing_scope": "The bot token is missing a permission Slack needs for this "
    "({needed}). Update the Slack app's manifest and reinstall it.",
    "invalid_auth": "Slack did not accept the bot token.",
    "not_authed": "No bot token is set.",
}


def _fresh() -> dict[str, Any]:
    return {
        "running": False,
        "stopping": False,
        "phase": "",
        "waiting": False,
        "scanned": 0,
        "imported": 0,
        "imported_open": 0,
        "already": 0,
        "skipped": 0,
        "failed": 0,
        "cleaned": 0,  # threads tidied because their question had been deleted
        "error": None,
        "reached": None,  # timestamp of the oldest message looked at so far
        "started_at": None,
        "finished_at": None,
    }


progress: dict[str, Any] = _fresh()
_task: asyncio.Task | None = None


class ImportStopped(Exception):
    pass


def status() -> dict[str, Any]:
    return {**progress, "last_completed": settings.get("system.backfill_at")}


def start(days: int | None = None) -> bool:
    """Start importing in the background. False if an import is already running."""
    global _task
    if _task and not _task.done():
        return False
    progress.clear()
    progress.update(_fresh())
    progress.update(running=True, phase="starting", started_at=time.time())
    _task = asyncio.get_running_loop().create_task(_run(days))
    return True


def start_if_due() -> bool:
    """Run by itself after connecting to Slack, until one run with the current
    rules has finished. Safe to repeat: existing tickets are skipped."""
    if settings.read_only or not env.slack_help_channel:
        return False
    if settings.get("system.backfill_version") >= VERSION:
        return False
    return start()


async def _clean_deleted(help_channel: str, ts: str) -> bool:
    """Tidy the thread of a question deleted before this run."""
    from nephthys.events.message_deletion import clean_up_deleted_question

    replies = [r for r in await _replies(help_channel, ts) if r.get("ts") != ts]
    for _ in range(MAX_RATE_LIMIT_WAITS):
        if progress["stopping"]:
            raise ImportStopped()
        try:
            return await clean_up_deleted_question(
                env.slack_client, help_channel, ts, replies=replies
            )
        except SlackApiError as e:
            # Deleting is rate limited too. What is already gone is skipped.
            if e.response.get("error") != "ratelimited":
                raise
            try:
                delay = int(e.response.headers.get("Retry-After", 30))
            except (TypeError, ValueError):
                delay = 30
            progress["waiting"] = True
            try:
                await asyncio.sleep(min(max(delay, 1), 120))
            finally:
                progress["waiting"] = False
    raise RuntimeError("Slack kept rate limiting the import. Try again later.")


def stop() -> None:
    if progress["running"]:
        progress["stopping"] = True


async def wait() -> None:
    """Wait for the running import, if any. For tests."""
    if _task:
        await _task


def _when(ts: str) -> datetime:
    return datetime.fromtimestamp(float(ts), UTC)


def forwarded_author(message: dict[str, Any]) -> str | None:
    """The person a question was forwarded for by the ?forward macro."""
    metadata = message.get("metadata")
    if not isinstance(metadata, dict):
        return None
    if metadata.get("event_type") != "nephthys_plus_forward":
        return None
    payload = metadata.get("event_payload")
    if not isinstance(payload, dict) or payload.get("ticket") is not True:
        return None
    user = payload.get("source_user_id")
    return user if isinstance(user, str) else None


def question_author(message: dict[str, Any]) -> str | None:
    """Who asked, if this help channel message is a question: a top-level
    message from a person. None for replies, bot posts and channel notices."""
    thread_ts = message.get("thread_ts")
    if thread_ts and thread_ts != message.get("ts"):
        return None
    forwarded = forwarded_author(message)
    if forwarded:
        return forwarded
    if message.get("subtype") not in QUESTION_SUBTYPES or message.get("bot_id"):
        return None
    user = message.get("user")
    return user if isinstance(user, str) else None


def reply_author(reply: dict[str, Any]) -> str | None:
    """The person behind a reply. Macro replies are posted by the bot for a helper."""
    metadata = reply.get("metadata")
    if (
        isinstance(metadata, dict)
        and metadata.get("event_type") == "nephthys_macro_reply"
    ):
        payload = metadata.get("event_payload")
        user = payload.get("source_user_id") if isinstance(payload, dict) else None
        if isinstance(user, str):
            return user
    if reply.get("bot_id"):
        return None
    user = reply.get("user")
    return user if isinstance(user, str) else None


def plan_ticket(
    message: dict[str, Any],
    replies: list[dict[str, Any]],
    *,
    backend_ts: str | None,
    bot_user_id: str | None,
    helpers: set[str],
    now: datetime,
    quiet_days: int,
) -> dict[str, Any] | None:
    """Work out the ticket a past question should become, from what Slack still
    shows of it. Returns None when the message is not a question."""
    author = question_author(message)
    if not author:
        return None
    msg_ts: str = message["ts"]
    created = _when(msg_ts)
    replies = sorted(
        (r for r in replies if r.get("ts") and r["ts"] != msg_ts),
        key=lambda r: float(r["ts"]),
    )

    first_reply_at = None
    assigned_to = None
    assigned_at = None
    last_msg_at = created
    last_msg_by = UserType.AUTHOR
    for reply in replies:
        who = reply_author(reply)
        if not who:
            continue
        at = _when(reply["ts"])
        last_msg_at = at
        if who == author:
            last_msg_by = UserType.AUTHOR
            continue
        if first_reply_at is None:
            first_reply_at = at
        if who in helpers:
            last_msg_by = UserType.HELPER
            assigned_to = who
            assigned_at = assigned_at or at
        else:
            last_msg_by = UserType.OTHER

    reactions = {
        r.get("name") for r in message.get("reactions") or [] if isinstance(r, dict)
    }
    last_activity = _when(replies[-1]["ts"]) if replies else created
    resolved = RESOLVED_REACTION in reactions
    marked_open = OPEN_REACTION in reactions or bool(backend_ts)
    quiet = now - last_activity > timedelta(days=quiet_days)
    if resolved or not marked_open or quiet:
        status = TicketStatus.CLOSED
    elif assigned_to:
        status = TicketStatus.IN_PROGRESS
    else:
        status = TicketStatus.OPEN
    closed = status == TicketStatus.CLOSED

    return {
        "msg_ts": msg_ts,
        # A ticket needs a unique backend message. When Slack no longer has one
        # (it is deleted on resolve), the question's own timestamp stands in:
        # nothing in the tickets channel has it, which the bot already copes with.
        "ticket_ts": backend_ts or msg_ts,
        "description": message.get("text") or "",
        "author": author,
        "status": status,
        "created_at": created,
        "first_reply_at": first_reply_at,
        "last_msg_at": last_msg_at,
        "last_msg_by": last_msg_by,
        "assigned_to": assigned_to,
        "assigned_at": assigned_at,
        "closed_at": last_activity if closed else None,
        # Credit goes to the last helper in the thread, but only when the
        # thread was really marked as resolved
        "closed_by": assigned_to if resolved else None,
        "bot_messages": [
            r["ts"] for r in replies if bot_user_id and r.get("user") == bot_user_id
        ],
    }


def backend_links(message: dict[str, Any], help_channel: str) -> list[str]:
    """Help channel thread timestamps that a tickets channel message links to."""
    haystack = " ".join(
        str(message.get(part) or "") for part in ("text", "blocks", "attachments")
    )
    found = re.findall(
        rf"/archives/{re.escape(help_channel)}/p(\d{{10}})(\d{{6}})", haystack
    )
    return [f"{seconds}.{micros}" for seconds, micros in found]


async def _call(method: Any, **params: Any) -> Any:
    """A Slack API call that waits out rate limits and can be stopped."""
    params = {k: v for k, v in params.items() if v is not None}
    for _ in range(MAX_RATE_LIMIT_WAITS):
        if progress["stopping"]:
            raise ImportStopped()
        try:
            return await method(**params)
        except SlackApiError as e:
            if e.response.get("error") != "ratelimited":
                raise
            try:
                delay = int(e.response.headers.get("Retry-After", 30))
            except (TypeError, ValueError):
                delay = 30
            progress["waiting"] = True
            try:
                await asyncio.sleep(min(max(delay, 1), 120))
            finally:
                progress["waiting"] = False
    raise RuntimeError("Slack kept rate limiting the import. Try again later.")


async def _history(channel: str, oldest: str | None) -> AsyncIterator[dict[str, Any]]:
    cursor = None
    while True:
        page = await _call(
            env.slack_client.conversations_history,
            channel=channel,
            limit=200,
            cursor=cursor,
            oldest=oldest,
            include_all_metadata=True,
        )
        for message in page.get("messages") or []:
            yield message
        cursor = (page.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return


async def _replies(channel: str, ts: str) -> list[dict[str, Any]]:
    replies: list[dict[str, Any]] = []
    cursor = None
    for _ in range(MAX_REPLY_PAGES):
        try:
            page = await _call(
                env.slack_client.conversations_replies,
                channel=channel,
                ts=ts,
                limit=200,
                cursor=cursor,
                include_all_metadata=True,
            )
        except SlackApiError as e:
            if e.response.get("error") == "thread_not_found":
                break
            raise
        replies.extend(page.get("messages") or [])
        cursor = (page.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    return replies


class _Users:
    """Slack ID to database user, creating users for people not seen before."""

    def __init__(self) -> None:
        self.ids: dict[str, int] = {}
        self.helpers: set[str] = set()

    async def load(self) -> None:
        for row in named(User, await User.select(User.id, User.slack_id, User.helper)):
            self.ids[row["slack_id"]] = row["id"]
            if row["helper"]:
                self.helpers.add(row["slack_id"])

    async def id_of(self, slack_id: str | None) -> int | None:
        if not slack_id:
            return None
        if slack_id not in self.ids:
            user = await User.objects().get_or_create(User.slack_id == slack_id)
            self.ids[slack_id] = user.id
        return self.ids[slack_id]


async def _save(plan: dict[str, Any], users: _Users, help_channel: str) -> bool:
    """Create the ticket. False when it exists already (a live message got there first)."""
    ticket = Ticket(
        title=None,
        description=plan["description"],
        status=plan["status"],
        msg_ts=plan["msg_ts"],
        ticket_ts=plan["ticket_ts"],
        opened_by=await users.id_of(plan["author"]),
        assigned_to=await users.id_of(plan["assigned_to"]),
        closed_by=await users.id_of(plan["closed_by"]),
        assigned_at=plan["assigned_at"],
        first_reply_at=plan["first_reply_at"],
        closed_at=plan["closed_at"],
        last_msg_at=plan["last_msg_at"],
        last_msg_by=plan["last_msg_by"],
        created_at=plan["created_at"],
    )
    try:
        await ticket.save()
    except UniqueViolationError:
        return False
    if plan["bot_messages"]:
        await BotMessage.insert(
            *[
                BotMessage(ts=ts, channel_id=help_channel, ticket=ticket.id)
                for ts in plan["bot_messages"]
            ]
        )
    return True


def _explain(error: SlackApiError, channel: str) -> str:
    code = error.response.get("error") or "unknown"
    template = FATAL_ERRORS.get(code)
    if not template:
        return f"Slack refused to show the history of <#{channel}>: {code}."
    return template.format(
        channel=f"<#{channel}>", needed=error.response.get("needed") or "history"
    )


async def _run(days: int | None) -> None:
    help_channel = env.slack_help_channel
    tickets_channel = env.slack_ticket_channel
    channel = help_channel
    try:
        if not help_channel:
            raise RuntimeError("No help channel is set.")
        from nephthys import runtime

        bot_user_id = runtime.state.get("bot_user_id")
        now = datetime.now(UTC)
        oldest = f"{(now - timedelta(days=days)).timestamp():.6f}" if days else None
        quiet_days = env.stale_ticket_days or DEFAULT_QUIET_DAYS

        users = _Users()
        await users.load()
        rows = named(Ticket, await Ticket.select(Ticket.msg_ts, Ticket.ticket_ts))
        existing = {row["msg_ts"] for row in rows}
        used_backend = {row["ticket_ts"] for row in rows}

        # Backend messages still in the tickets channel belong to open tickets
        backend: dict[str, str] = {}
        if tickets_channel:
            progress["phase"] = "tickets channel"
            channel = tickets_channel
            async for message in _history(tickets_channel, oldest):
                ts = message.get("ts")
                if not ts or ts in used_backend:
                    continue
                for thread_ts in backend_links(message, help_channel):
                    # History is newest first: keep the newest message per thread
                    backend.setdefault(thread_ts, ts)

        progress["phase"] = "help channel"
        channel = help_channel
        async for message in _history(help_channel, oldest):
            ts = message.get("ts")
            if not ts:
                continue
            progress["scanned"] += 1
            progress["reached"] = ts
            try:
                if message.get("subtype") == "tombstone":
                    if await _clean_deleted(help_channel, ts):
                        existing.discard(ts)
                        progress["cleaned"] += 1
                    else:
                        progress["skipped"] += 1
                    continue
                if not question_author(message):
                    progress["skipped"] += 1
                    continue
                if ts in existing:
                    progress["already"] += 1
                    continue
                replies = (
                    await _replies(help_channel, ts)
                    if message.get("reply_count") or message.get("thread_ts")
                    else []
                )
                plan = plan_ticket(
                    message,
                    replies,
                    backend_ts=backend.get(ts),
                    bot_user_id=bot_user_id,
                    helpers=users.helpers,
                    now=now,
                    quiet_days=quiet_days,
                )
                if not plan:
                    progress["skipped"] += 1
                elif await _save(plan, users, help_channel):
                    existing.add(ts)
                    progress["imported"] += 1
                    if plan["status"] != TicketStatus.CLOSED:
                        progress["imported_open"] += 1
                else:
                    progress["already"] += 1
            except (ImportStopped, SlackApiError):
                raise
            except Exception:
                progress["failed"] += 1
                if progress["failed"] <= 5:
                    logging.error(
                        f"Could not import the past question ts={ts}", exc_info=True
                    )

        await settings.set_many(
            {
                "system.backfill_at": datetime.now(UTC).isoformat(timespec="seconds"),
                **({} if days else {"system.backfill_version": VERSION}),
            },
            source="import",
        )
        logging.info(
            f"Past tickets imported: imported={progress['imported']} "
            f"already={progress['already']} skipped={progress['skipped']} "
            f"failed={progress['failed']}"
        )
    except ImportStopped:
        progress["error"] = "Stopped. Start it again to carry on where it left off."
    except SlackApiError as e:
        progress["error"] = _explain(e, channel)
        logging.error(f"Importing past tickets failed: {e}")
    except Exception as e:
        progress["error"] = f"The import failed: {e}"
        logging.error("Importing past tickets failed", exc_info=True)
    finally:
        progress.update(
            running=False,
            stopping=False,
            waiting=False,
            phase="",
            finished_at=time.time(),
        )
