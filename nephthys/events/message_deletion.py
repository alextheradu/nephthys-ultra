import logging
from typing import Any
from typing import Dict

import slack_sdk.errors
from slack_sdk.web.async_client import AsyncWebClient

from nephthys.config import settings
from nephthys.database.tables import Ticket
from nephthys.utils.env import env
from nephthys.utils.ticket_methods import delete_and_clean_up_ticket
from nephthys.utils.ticket_methods import delete_message


def someone_else_replied(
    replies: list[Dict[str, Any]],
    asker: str | None,
    bot_user_id: str | None,
    bot_id: str | None,
) -> bool:
    """Whether anyone but the asker and this bot has said something in the thread.

    A macro posted in a helper's name comes from the bot but is the helper talking."""
    for msg in replies:
        if is_own_message(msg, bot_user_id, bot_id):
            if msg.get("username"):
                return True
        elif not asker or msg.get("user") != asker:
            return True
    return False


def is_own_message(
    msg: Dict[str, Any], bot_user_id: str | None, bot_id: str | None
) -> bool:
    # Messages with their own picture or name can come back without `user`
    return bool(
        (bot_user_id and msg.get("user") == bot_user_id)
        or (bot_id and msg.get("bot_id") == bot_id)
    )


async def thread_replies(
    client: AsyncWebClient, channel: str, ts: str
) -> list[Dict[str, Any]]:
    """Everything under a message, without the message itself."""
    replies: list[Dict[str, Any]] = []
    cursor = None
    while True:
        try:
            page = await client.conversations_replies(
                channel=channel, ts=ts, limit=200, cursor=cursor
            )
        except slack_sdk.errors.SlackApiError as e:
            if e.response.get("error") == "thread_not_found":
                break
            raise
        replies += [m for m in page.get("messages") or [] if m.get("ts") != ts]
        cursor = (page.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    return replies


async def clean_up_deleted_question(
    client: AsyncWebClient,
    channel: str,
    ts: str,
    asker: str | None = None,
    replies: list[Dict[str, Any]] | None = None,
) -> bool:
    """Tidy the thread under a deleted top-level question. True if it was removed.

    If nobody but the asker and the bot is in the thread, and no helper has picked
    the ticket up, the bot's messages are deleted (so Slack drops the leftover
    "This message was deleted" stub) and the ticket is removed from the DB.
    Otherwise the thread is someone's work and is left alone.
    """
    if not settings.get("feature.delete_cleanup"):
        return False
    if replies is None:
        replies = await thread_replies(client, channel, ts)
    bot_info = await env.slack_client.auth_test()
    bot_user_id = bot_info.get("user_id")
    bot_id = bot_info.get("bot_id")

    ticket = await Ticket.objects(Ticket.opened_by).where(Ticket.msg_ts == ts).first()
    if ticket and not asker:
        # Slack does not say who wrote a message it has already removed
        asker = ticket.opened_by.slack_id
    if someone_else_replied(replies, asker, bot_user_id, bot_id):
        return False
    # Helpers' macro commands are deleted once run, so the thread alone can look
    # untouched after a helper has answered through the bot
    if ticket and (ticket.assigned_to or ticket.closed_by):
        return False

    if ticket:
        await delete_and_clean_up_ticket(ticket)
    else:
        logging.warning(f"Deleted question has no ticket in DB, ts={ts}")
    # Whatever the bot said that it has no record of (the first reply, or a
    # thread from before the ticket was imported)
    mine = [m for m in replies if is_own_message(m, bot_user_id, bot_id)]
    for msg in mine:
        await delete_message(channel, msg["ts"])
    return bool(ticket or mine)


async def on_message_deletion(event: Dict[str, Any], client: AsyncWebClient) -> None:
    """Handles the two types of message deletion events
    (i.e. a message being turned into a tombstone, and a message being fully deleted)."""
    deleted_msg = event.get("previous_message")
    if not deleted_msg:
        logging.warning("No previous_message found in message deletion event")
        return
    is_in_thread = (
        "thread_ts" in deleted_msg and deleted_msg["ts"] != deleted_msg["thread_ts"]
    )
    if is_in_thread:
        return
    if event.get("subtype") == "message_deleted":
        # This means the message has been completely deleted with out leaving a "tombstone"
        # No thread means no replies to delete, but the ticket and its message in the tickets channel go
        ticket = (
            await Ticket.objects().where(Ticket.msg_ts == deleted_msg["ts"]).first()
        )
        if ticket and settings.get("feature.delete_cleanup"):
            await delete_and_clean_up_ticket(ticket)
        elif ticket:
            await Ticket.delete().where(Ticket.id == ticket.id)
    else:
        # A parent message (i.e. top-level message in help channel) has been deleted
        await clean_up_deleted_question(
            client, event["channel"], deleted_msg["ts"], deleted_msg.get("user")
        )
