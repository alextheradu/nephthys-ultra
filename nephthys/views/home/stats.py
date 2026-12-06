from datetime import datetime
from datetime import timedelta
from datetime import UTC

from nephthys.database.enums import TicketStatus
from nephthys.database.tables import Ticket
from nephthys.database.tables import User
from nephthys.utils.env import env
from nephthys.views.home import AppHomeView
from nephthys.views.home.components.header import get_header
from nephthys.views.home.macros import section


async def get_stats_view(user: User | None):
    closed = closed_week = assigned = opened = 0
    if user:
        week_ago = datetime.now(UTC) - timedelta(days=7)
        closed = await Ticket.count().where(Ticket.closed_by == user.id)
        closed_week = await Ticket.count().where(
            (Ticket.closed_by == user.id) & (Ticket.closed_at >= week_ago)
        )
        assigned = await Ticket.count().where(
            (Ticket.assigned_to == user.id) & (Ticket.status != TicketStatus.CLOSED)
        )
        opened = await Ticket.count().where(Ticket.opened_by == user.id)

    text = env.transcript.home_stats.format(
        closed=closed, closed_week=closed_week, assigned=assigned, opened=opened
    )
    return {
        "type": "home",
        "blocks": [
            *get_header(user, AppHomeView.MY_STATS),
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": str(env.transcript.home_stats_heading)[:150],
                    "emoji": True,
                },
            },
            section(str(text)),
        ],
    }
