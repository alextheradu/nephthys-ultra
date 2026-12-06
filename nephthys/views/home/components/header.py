from blockkit import Actions
from blockkit import Button
from blockkit import Divider
from blockkit import Header
from blockkit.core import ModalBlock

from nephthys.config.store import settings
from nephthys.database.tables import User
from nephthys.utils.env import env
from nephthys.views.home import AppHomeView
from nephthys.views.home import enabled_views
from nephthys.views.home import settings_url
from nephthys.views.home import view_label


def header_buttons(current_view: AppHomeView, user: User | None = None):
    buttons = Actions()

    for view in enabled_views():
        style = Button.PRIMARY if view is current_view else None
        buttons.add_element(
            Button(
                text=view_label(view),
                action_id=view.id,
                style=style,
            )
        )

    url = settings_url()
    if (
        url
        and settings.get("home.settings_link")
        and user
        and (user.helper or user.admin)
    ):
        buttons.add_element(
            Button(
                text=str(env.transcript.home_settings_button),
                action_id="open-settings",
                url=url,
            )
        )

    return buttons


def title_line():
    return Header(str(env.transcript.home_title)[:150])


def get_header(
    user: User | None, current: AppHomeView = AppHomeView.DASHBOARD
) -> list[dict]:
    """Returns the app home header in Slack API JSON format

    Deprecated over using blockkit and `get_header_components()`
    """
    blocks = [title_line().build()]
    buttons = header_buttons(current, user)
    if buttons.elements:
        blocks.append(buttons.build())
    blocks.append({"type": "divider"})
    return blocks


def get_header_components(
    user: User | None, current: AppHomeView = AppHomeView.DASHBOARD
) -> list[ModalBlock]:
    """Returns the app home header as blockkit components"""
    buttons = header_buttons(current, user)
    return [
        title_line(),
        *([buttons] if buttons.elements else []),
        Divider(),
    ]
