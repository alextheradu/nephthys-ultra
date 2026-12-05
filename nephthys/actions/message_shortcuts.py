# Message shortcuts that let helpers edit or delete a message the bot posted.
import json
import logging
from typing import Any

from slack_bolt.context.ack.async_ack import AsyncAck
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from nephthys.config.audit import record_change
from nephthys.config.store import settings
from nephthys.database.tables import BotMessage
from nephthys.database.tables import User
from nephthys.utils.env import env
from nephthys.utils.permissions import can_use_web

EDIT_SHORTCUT = "nephthys_edit_message"
DELETE_SHORTCUT = "nephthys_delete_message"
EDIT_VIEW = "nephthys_edit_message_view"
DELETE_VIEW = "nephthys_delete_message_view"
# Slack rejects section text longer than this
MAX_TEXT = 3000


def is_own_message(
    message: dict[str, Any], bot_user_id: str | None, bot_id: str | None
) -> bool:
    return bool(
        (bot_id and message.get("bot_id") == bot_id)
        or (bot_user_id and message.get("user") == bot_user_id)
    )


def editable_text(message: dict[str, Any]) -> str:
    """The text a helper edits: the first section block if there is one."""
    for block in message.get("blocks") or []:
        if block.get("type") == "section" and isinstance(block.get("text"), dict):
            return block["text"].get("text", "")
    return message.get("text", "")


def with_new_text(message: dict[str, Any], text: str) -> list[dict[str, Any]] | None:
    """The message's blocks with the first section's text replaced.

    Buttons and other blocks are kept. Returns None for a plain-text message."""
    blocks = message.get("blocks") or []
    if not any(b.get("type") in ("section", "actions", "context") for b in blocks):
        return None  # only the automatic rich_text block Slack adds to plain messages
    replaced = False
    result = []
    for block in blocks:
        if (
            not replaced
            and block.get("type") == "section"
            and isinstance(block.get("text"), dict)
        ):
            block = {**block, "text": {**block["text"], "text": text}}
            replaced = True
        result.append(block)
    if not replaced:
        result.insert(0, {"type": "section", "text": {"type": "mrkdwn", "text": text}})
    return result


async def _fetch_message(
    client: AsyncWebClient, channel: str, ts: str, thread_ts: str | None
) -> dict[str, Any] | None:
    res = await client.conversations_replies(
        channel=channel,
        ts=thread_ts or ts,
        latest=ts,
        oldest=ts,
        inclusive=True,
        limit=1,
    )
    return next((m for m in res.get("messages", []) if m.get("ts") == ts), None)


async def _refuse(client: AsyncWebClient, body: dict[str, Any], text: str) -> None:
    channel = body["channel"]["id"]
    message = body["message"]
    try:
        await client.chat_postEphemeral(
            channel=channel,
            user=body["user"]["id"],
            text=text,
            thread_ts=message.get("thread_ts"),
        )
    except SlackApiError as e:
        logging.info(f"Could not send shortcut refusal: {e}")


async def _check(
    body: dict[str, Any], client: AsyncWebClient, context: dict[str, Any]
) -> User | None:
    """Returns the acting user if they may change this message, else tells them why not."""
    if not settings.get("feature.shortcuts"):
        return None
    user = await User.objects().where(User.slack_id == body["user"]["id"]).first()
    if not can_use_web(user):
        await _refuse(client, body, env.transcript.error_shortcut_denied)
        return None
    if not is_own_message(
        body["message"], context.get("bot_user_id"), context.get("bot_id")
    ):
        await _refuse(client, body, env.transcript.error_shortcut_not_mine)
        return None
    return user


def _metadata(body: dict[str, Any]) -> str:
    message = body["message"]
    return json.dumps(
        {
            "channel": body["channel"]["id"],
            "ts": message["ts"],
            "thread_ts": message.get("thread_ts"),
        }
    )


async def edit_shortcut(
    ack: AsyncAck, body: dict[str, Any], client: AsyncWebClient, context
):
    await ack()
    if not await _check(body, client, context):
        return
    await client.views_open(
        trigger_id=body["trigger_id"],
        view={
            "type": "modal",
            "callback_id": EDIT_VIEW,
            "private_metadata": _metadata(body),
            "title": {"type": "plain_text", "text": "Edit message"},
            "submit": {"type": "plain_text", "text": "Save"},
            "close": {"type": "plain_text", "text": "Cancel"},
            "blocks": [
                {
                    "type": "input",
                    "block_id": "text",
                    "label": {"type": "plain_text", "text": "Message"},
                    "element": {
                        "type": "plain_text_input",
                        "action_id": "text",
                        "multiline": True,
                        "max_length": MAX_TEXT,
                        "initial_value": editable_text(body["message"])[:MAX_TEXT],
                    },
                }
            ],
        },
    )


async def edit_view(ack: AsyncAck, body: dict[str, Any], client: AsyncWebClient):
    meta = json.loads(body["view"]["private_metadata"])
    text = body["view"]["state"]["values"]["text"]["text"]["value"] or ""
    user = await User.objects().where(User.slack_id == body["user"]["id"]).first()
    if not can_use_web(user):
        await ack(
            response_action="errors", errors={"text": "Only helpers can do this."}
        )
        return
    if not text.strip():
        await ack(
            response_action="errors", errors={"text": "The message can't be empty."}
        )
        return
    try:
        message = await _fetch_message(
            client, meta["channel"], meta["ts"], meta["thread_ts"]
        )
        if not message:
            await ack(
                response_action="errors",
                errors={"text": "That message no longer exists."},
            )
            return
        old = editable_text(message)
        await client.chat_update(
            channel=meta["channel"],
            ts=meta["ts"],
            text=text,
            blocks=with_new_text(message, text),
        )
    except SlackApiError as e:
        error = e.response.get("error", "unknown error")
        logging.warning(f"Editing message {meta['ts']} failed: {error}")
        await ack(
            response_action="errors",
            errors={"text": f"Slack would not change the message ({error})."},
        )
        return
    await ack()
    await record_change(
        f"message:{meta['channel']}:{meta['ts']}",
        old,
        text,
        user_id=user.id if user else None,
        source="slack",
    )


async def delete_shortcut(
    ack: AsyncAck, body: dict[str, Any], client: AsyncWebClient, context
):
    await ack()
    if not await _check(body, client, context):
        return
    preview = editable_text(body["message"])[:300] or "(no text)"
    await client.views_open(
        trigger_id=body["trigger_id"],
        view={
            "type": "modal",
            "callback_id": DELETE_VIEW,
            "private_metadata": _metadata(body),
            "title": {"type": "plain_text", "text": "Delete message"},
            "submit": {"type": "plain_text", "text": "Delete"},
            "close": {"type": "plain_text", "text": "Cancel"},
            "blocks": [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": "Delete this message? This can't be undone.",
                    },
                },
                {
                    "type": "context",
                    "elements": [{"type": "plain_text", "text": preview}],
                },
            ],
        },
    )


async def delete_view(ack: AsyncAck, body: dict[str, Any], client: AsyncWebClient):
    meta = json.loads(body["view"]["private_metadata"])
    user = await User.objects().where(User.slack_id == body["user"]["id"]).first()
    await ack()
    if not can_use_web(user):
        return
    old = None
    try:
        message = await _fetch_message(
            client, meta["channel"], meta["ts"], meta["thread_ts"]
        )
        old = editable_text(message) if message else None
        await client.chat_delete(channel=meta["channel"], ts=meta["ts"])
    except SlackApiError as e:
        if e.response.get("error") != "message_not_found":
            logging.warning(
                f"Deleting message {meta['ts']} failed: {e.response.get('error')}"
            )
            return
    await BotMessage.delete().where(
        (BotMessage.ts == meta["ts"]) & (BotMessage.channel_id == meta["channel"])
    )
    await record_change(
        f"message:{meta['channel']}:{meta['ts']}",
        old,
        None,
        user_id=user.id if user else None,
        source="slack",
    )
