from nephthys.database.tables import Macro
from nephthys.database.tables import User
from nephthys.utils.env import env
from nephthys.views.home import AppHomeView
from nephthys.views.home import manage_in_slack
from nephthys.views.home import settings_url
from nephthys.views.home.components.header import get_header


def manage_link_block() -> dict | None:
    """A note pointing at the web UI, for things that are edited there."""
    url = settings_url()
    if not url:
        return None
    text = env.transcript.home_manage_on_site.format(settings_url=url)
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": str(text)}]}


def section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:3000]}}


async def get_macros_view(user: User | None) -> dict:
    header = get_header(user, AppHomeView.MACROS)
    is_team = bool(user and (user.helper or user.admin))
    can_manage = is_team and manage_in_slack()

    macros = await Macro.objects().order_by(Macro.sort_order).order_by(Macro.name)

    blocks: list[dict] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": str(env.transcript.home_macros_heading)[:150],
                "emoji": True,
            },
        },
        section(str(env.transcript.home_macros_intro)),
    ]
    link = manage_link_block()
    if is_team and not can_manage and link:
        blocks.append(link)
    blocks.append({"type": "divider"})

    if not macros:
        blocks.append(section(str(env.transcript.home_macros_empty)))

    # Slack allows 100 blocks in a view; each macro takes up to three
    for macro in macros[:28]:
        flags = []
        if not macro.enabled:
            flags.append("off")
        if not macro.resolve_ticket:
            flags.append("no-resolve")
        if macro.can_run_on_closed:
            flags.append("can-run-on-closed")
        if macro.post_as_helper:
            flags.append("post-as-helper")
        names = " ".join(f"?{name}" for name in [macro.name, *macro.aliases.split()])
        flag_str = f" `[{', '.join(flags)}]`" if flags else ""
        preview = macro.message[:200] + ("..." if len(macro.message) > 200 else "")
        blocks.append(section(f"*{names}*{flag_str}\n{preview}"))
        if can_manage:
            blocks.append(
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": ":pencil2: edit"},
                            "action_id": "edit-macro",
                            "value": str(macro.id),
                        },
                        {
                            "type": "button",
                            "text": {
                                "type": "plain_text",
                                "text": ":wastebasket: delete",
                            },
                            "action_id": "delete-macro",
                            "value": str(macro.id),
                            "style": "danger",
                            "confirm": {
                                "title": {
                                    "type": "plain_text",
                                    "text": "Delete macro?",
                                },
                                "text": {
                                    "type": "plain_text",
                                    "text": f"This will permanently delete ?{macro.name}.",
                                },
                                "confirm": {"type": "plain_text", "text": "Delete"},
                                "deny": {"type": "plain_text", "text": "Cancel"},
                            },
                        },
                    ],
                }
            )
        blocks.append({"type": "divider"})

    if can_manage:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Add a macro"},
                        "action_id": "add-macro",
                        "style": "primary",
                    }
                ],
            }
        )

    return {"type": "home", "blocks": [*header, *blocks]}
