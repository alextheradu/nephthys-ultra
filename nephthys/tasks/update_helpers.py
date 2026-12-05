import logging

from slack_sdk.errors import SlackApiError

from nephthys.database.tables import User
from nephthys.utils.env import env


async def update_helpers():
    if not env.configured or not env.slack_bts_channel:
        return
    res = await env.slack_client.conversations_members(channel=env.slack_bts_channel)
    team_ids = res.get("members", [])

    # Get bot user ID to exclude from helpers
    bot_info = await env.slack_client.auth_test()
    bot_user_id = bot_info.get("user_id")

    # Filter out bot user from team_ids
    if bot_user_id and bot_user_id in team_ids:
        team_ids = [user_id for user_id in team_ids if user_id != bot_user_id]

    if not team_ids:
        # if this happens then something concerning has happened :p
        await env.slack_client.chat_postMessage(
            channel=env.slack_bts_channel,
            text=env.transcript.no_team_members,
        )
        return

    # unset helpers not in the team
    await User.update({User.helper: False}).where(
        (User.helper.eq(True)) & User.slack_id.not_in(team_ids)
    )

    # update existing users in the db
    await User.update({User.helper: True}).where(User.slack_id.is_in(team_ids))

    # create new users not in the db
    existing_users_in_db = await User.objects().where(User.slack_id.is_in(team_ids))
    existing_user_ids_in_db = {user.slack_id for user in existing_users_in_db}

    new_users = []
    for member_id in team_ids:
        if member_id not in existing_user_ids_in_db:
            user_info = await env.slack_client.users_info(user=member_id)
            logging.info(
                f"Creating new helper user {member_id} with info {user_info.get('name')}"
            )
            logging.info(f"User info for {member_id}: {user_info}")
            new_users.append(
                User(
                    slack_id=member_id,
                    helper=True,
                    username=user_info.get("user", {}).get("name"),
                )
            )

    if new_users:
        await User.insert(*new_users)

    await sync_admins()


async def automatic_admins() -> tuple[dict[str, str], bool]:
    """People who are admins because of their role in Slack: {slack id: reason}.

    The second value is False when Slack could not be asked, so the answer may
    be missing people."""
    wanted: dict[str, str] = {}
    complete = True
    try:
        info = await env.slack_client.conversations_info(channel=env.slack_bts_channel)
        creator = (info.get("channel") or {}).get("creator")
        if creator:
            wanted[creator] = "channel creator"
    except Exception as e:
        complete = False
        logging.info(f"Could not read the team channel's creator: {e}")
    for slack_id in await channel_managers():
        wanted[slack_id] = "channel manager"
    if env.slack_maintainer_id:
        wanted[env.slack_maintainer_id] = "maintainer"
    return wanted, complete


async def sync_admins() -> None:
    """Make sure the people who should be admins are, and record why.

    Whoever ran setup, and anyone promoted by hand, stay admins until an admin
    removes them: they are not re-granted here."""
    wanted, complete = await automatic_admins()

    for slack_id, source in wanted.items():
        await User.objects().get_or_create(User.slack_id == slack_id)
        # Never overwrite a reason someone set by hand ("promoted", "setup", "existing")
        await User.update({User.admin: True, User.admin_source: source}).where(
            (User.slack_id == slack_id)
            & (
                User.admin.eq(False)
                | User.admin_source.is_null()
                | User.admin_source.is_in(list(AUTOMATIC_SOURCES))
            )
        )

    if complete:
        # Someone who was only an admin because of a channel role loses it with the role
        await User.update({User.admin: False, User.admin_source: None}).where(
            User.admin.eq(True)
            & User.admin_source.is_in(list(AUTOMATIC_SOURCES))
            & User.slack_id.not_in(list(wanted) or [""])
        )
    await remove_departed_admins()


async def remove_departed_admins() -> None:
    """Admins who are not in the team channel are not re-checked by the helper
    sync, so make sure they at least still exist in the workspace."""
    outside = await User.objects().where(User.admin.eq(True) & User.helper.eq(False))
    for user in outside:
        gone = False
        try:
            info = await env.slack_client.users_info(user=user.slack_id)
            gone = bool((info.get("user") or {}).get("deleted"))
        except SlackApiError as e:
            gone = e.response.get("error") == "user_not_found"
        except Exception:
            continue
        if gone:
            if await User.count().where(User.admin.eq(True)) <= 1:
                return  # never remove the last admin automatically
            logging.warning(
                f"Removing admin from slack_id={user.slack_id}: no longer in the workspace"
            )
            await User.update({User.admin: False, User.admin_source: None}).where(
                User.id == user.id
            )


# Admin reasons that are recomputed on every sync. "promoted", "setup" via the
# recovery page and "existing" are kept until someone changes them by hand.
AUTOMATIC_SOURCES = {"channel creator", "channel manager", "maintainer"}

# Whether Slack let us read channel managers last time: None until tried
channel_manager_sync: bool | None = None
CHANNEL_MANAGER_ROLE = "Rl0A"


async def channel_managers() -> list[str]:
    """Channel managers of the team channel.

    Slack only exposes these through the admin API, which needs a user token
    from an organisation admin on Enterprise Grid. Anywhere else this returns
    nothing and admins are managed by hand."""
    global channel_manager_sync
    token = env.slack_user_token
    if not token or not env.slack_bts_channel:
        channel_manager_sync = False
        return []
    try:
        res = await env.slack_client.api_call(
            "admin.roles.listAssignments",
            params={
                "token": token,
                "entity_ids": env.slack_bts_channel,
                "role_ids": CHANNEL_MANAGER_ROLE,
                "limit": 100,
            },
        )
        channel_manager_sync = True
        return [
            a["user_id"] for a in res.get("role_assignments", []) if a.get("user_id")
        ]
    except Exception as e:
        if channel_manager_sync is not False:
            logging.info(f"Channel managers cannot be read from Slack: {e}")
        channel_manager_sync = False
        return []
