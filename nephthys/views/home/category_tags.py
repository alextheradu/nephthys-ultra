from nephthys.database.tables import CategoryTag
from nephthys.database.tables import User
from nephthys.utils.env import env
from nephthys.utils.permissions import can_edit_tags
from nephthys.views.home import AppHomeView
from nephthys.views.home import manage_in_slack
from nephthys.views.home.components.header import get_header
from nephthys.views.home.macros import manage_link_block
from nephthys.views.home.macros import section


async def get_category_tags_view(user: User | None) -> dict:
    may_edit = can_edit_tags(user)
    can_manage = may_edit and manage_in_slack()
    header = get_header(user, AppHomeView.CATEGORY_TAGS)

    blocks: list[dict] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": str(env.transcript.home_category_tags_heading)[:150],
                "emoji": True,
            },
        },
        section(str(env.transcript.home_category_tags_intro)),
    ]
    link = manage_link_block()
    if may_edit and not can_manage and link:
        blocks.append(link)
    blocks.append({"type": "divider"})

    category_tags = await CategoryTag.objects().order_by(CategoryTag.name)
    if not category_tags:
        blocks.append(section(str(env.transcript.home_category_tags_empty)))
    # Slack allows 100 blocks in a view
    for tag in category_tags[:85]:
        text = f"*{tag.name}*"
        if tag.description:
            text += f"\n{tag.description}"
        block = section(text)
        if can_manage:
            block["accessory"] = {
                "type": "button",
                "text": {"type": "plain_text", "text": "Edit"},
                "action_id": "edit-category-tag",
                "value": str(tag.id),
            }
        blocks.append(block)

    if can_manage:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Add a category"},
                        "action_id": "create-category-tag",
                        "style": "primary",
                    }
                ],
            }
        )

    return {"type": "home", "blocks": [*header, *blocks]}
