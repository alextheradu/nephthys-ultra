import logging

from nephthys.database.tables import TeamTag
from nephthys.database.tables import User
from nephthys.database.tables import UserTagSubscription
from nephthys.utils.env import env
from nephthys.utils.permissions import can_edit_tags
from nephthys.views.home import AppHomeView
from nephthys.views.home.components.header import get_header


async def get_team_tags_view(user: User | None) -> dict:
    header = get_header(user, AppHomeView.TEAM_TAGS)
    is_admin = can_edit_tags(user)
    is_helper = bool(user and user.helper)
    tags = await TeamTag.objects()
    blocks = []

    if not tags:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": str(env.transcript.home_team_tags_empty),
                },
            }
        )

    for tag in tags:
        logging.info(f"Tag {tag.name} with id {tag.id} found in the database")
        subscriptions = await UserTagSubscription.objects().where(
            UserTagSubscription.tag == tag.id
        )
        logging.info(f"Tag {tag.name} has {len(subscriptions)} subscriptions")
        if subscriptions:
            sub_user_ids = [sub.user for sub in subscriptions]
            # FIXME: Get rid of this n+1 query here
            sub_users = await User.objects().where(User.id.is_in(sub_user_ids))
            subs = [u.slack_id for u in sub_users]
        else:
            subs = []
        stringified_subs = [f"<@{s}>" for s in subs]
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*{tag.name}* - {' '.join(stringified_subs) if stringified_subs else '_nobody subscribed_'}",
                },
                "accessory": (
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": str(
                                env.transcript.home_subscribe_button
                                if user.slack_id not in subs
                                else env.transcript.home_unsubscribe_button
                            )[:75],
                            "emoji": True,
                        },
                        "action_id": "tag-subscribe",
                        "value": f"{tag.id};{tag.name}",
                        "style": "primary" if user.slack_id not in subs else "danger",
                    }
                    if user and is_helper
                    else {}
                ),
            }
        )

    view = {
        "type": "home",
        "blocks": [
            *header,
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": str(env.transcript.home_team_tags_heading)[:150],
                    "emoji": True,
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": str(env.transcript.home_team_tags_intro),
                },
            },
            {"type": "section", "text": {"type": "plain_text", "text": " "}},
            *blocks,
        ],
    }

    if is_admin:
        view["blocks"].append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "Add a tag",
                            "emoji": True,
                        },
                        "action_id": "create-team-tag",
                        "style": "primary",
                    }
                ],
            }
        )

    return view
