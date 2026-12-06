import pytz
from blockkit import Actions
from blockkit import Button
from blockkit import Divider
from blockkit import Header
from blockkit import Home
from blockkit import Section

from nephthys.config.store import settings
from nephthys.database.enums import TicketStatus
from nephthys.database.tables import Ticket
from nephthys.database.tables import User
from nephthys.utils.env import env
from nephthys.utils.ticket_methods import get_question_message_link
from nephthys.views.home import AppHomeView
from nephthys.views.home.components.error_screen import error_screen
from nephthys.views.home.components.header import get_header_components

# Each ticket needs 2 blocks, and the heading takes up 5 blocks (I think)
# Maximum Slack blocks per view is 100.
TICKETS_PER_PAGE = 47


def pagination_buttons(page: int, total_pages: int) -> Actions:
    buttons = Actions()
    for p in range(1, total_pages + 1):
        buttons.add_element(
            Button(
                text=f"Page {p}",
                action_id=f"assigned-tickets-page-{p}",
                style=Button.PRIMARY if p == page else None,
            )
        )
    return buttons


async def get_assigned_tickets_view(user: User | None, page: int = 1):
    header = get_header_components(user, AppHomeView.ASSIGNED_TICKETS)

    if not user or not user.helper:
        return error_screen(
            header,
            str(env.transcript.home_not_helper_title)[:150],
            str(env.transcript.home_not_helper),
        )

    total = await Ticket.count().where(
        (Ticket.assigned_to == user) & (Ticket.status != TicketStatus.CLOSED)
    )

    if total == 0:
        return error_screen(
            header,
            str(env.transcript.home_assigned_empty_title)[:150],
            str(env.transcript.home_assigned_empty),
        )

    total_pages = (total + TICKETS_PER_PAGE - 1) // TICKETS_PER_PAGE
    page = max(1, min(page, total_pages))

    tickets = (
        await Ticket.objects(Ticket.opened_by)
        .where((Ticket.assigned_to == user) & (Ticket.status != TicketStatus.CLOSED))
        .order_by(Ticket.created_at, ascending=True)
        .limit(TICKETS_PER_PAGE)
        .offset((page - 1) * TICKETS_PER_PAGE)
    )

    ticket_blocks = []
    for ticket in tickets:
        unix_ts = int(ticket.created_at.timestamp())
        time_ago_str = f"<!date^{unix_ts}^opened {{ago}}|at {ticket.created_at.astimezone(pytz.timezone(settings.get('summary.timezone'))).strftime('%H:%M %Z')}>"
        opened_by_str = (
            f"<@{ticket.opened_by.slack_id}>" if ticket.opened_by else "unknown user"
        )
        ticket_blocks.append(
            Section(
                text=f"*{ticket.title or ''}*\n _from {opened_by_str}. {time_ago_str}_",
                accessory=Button(
                    text=str(env.transcript.home_view_ticket_button)[:75],
                    action_id=f"view-ticket-{ticket.msg_ts}",
                    url=get_question_message_link(ticket),
                    value=ticket.msg_ts,
                ),
            )
        )
        ticket_blocks.append(Divider())

    if total_pages > 1:
        ticket_blocks.append(pagination_buttons(page, total_pages))

    return Home(
        [
            *header,
            Header(str(env.transcript.home_assigned_heading)[:150]),
            *ticket_blocks,
        ]
    ).build()
