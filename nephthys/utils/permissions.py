from nephthys.config.store import settings
from nephthys.database.tables import Ticket
from nephthys.database.tables import User
from nephthys.utils.env import env


async def can_resolve(slack_id: str, user_id: int, ts: str) -> bool:
    """
    Check if the user has permission to resolve tickets.

    Args:
        user_id (str): The Slack ID of the user to check permissions for.
        ts (str): The timestamp of the ticket message to check.

    Returns:
        bool: True if the user can resolve tickets, False otherwise.
    """
    res = await env.slack_client.conversations_members(channel=env.slack_bts_channel)
    team = res.get("members", [])

    if slack_id in team:
        return True

    tkt = await Ticket.objects().where(Ticket.msg_ts == ts).first()

    if not tkt or tkt.opened_by != user_id:
        return False

    return True


def can_edit_tags(user: User | None) -> bool:
    """Whether the user may create and edit team and category tags."""
    if not user:
        return False
    if user.admin:
        return True
    return bool(user.helper) and settings.get("permissions.tag_editors") == "helpers"


def can_use_web(user: User | None) -> bool:
    """Whether the user may open the settings UI at all."""
    return bool(user and (user.helper or user.admin))
