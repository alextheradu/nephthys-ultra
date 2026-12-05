import logging
import os
from typing import Any

from nephthys.config.render import render
from nephthys.config.store import settings
from nephthys.database.enums import TicketStatus
from nephthys.database.tables import Macro as MacroTable
from nephthys.database.tables import Ticket
from nephthys.database.tables import User
from nephthys.macros.deleteop import DeleteOP
from nephthys.macros.forward import Forward
from nephthys.macros.reopen import Reopen
from nephthys.macros.resolve import Resolve
from nephthys.macros.stale import Stale
from nephthys.macros.team_tag import TeamTag
from nephthys.macros.thread import Thread
from nephthys.macros.threadrip import ThreadRip
from nephthys.macros.trigger_daily_stats import DailyStats
from nephthys.macros.types import Macro
from nephthys.macros.types import ReplyMacro
from nephthys.utils import prometheus
from nephthys.utils.env import env

macro_list: list[type[Macro]] = [
    Resolve,
    Thread,
    Forward,
    ThreadRip,
    DeleteOP,
    Reopen,
    DailyStats,
    TeamTag,
    Stale,
]

macros = [macro() for macro in macro_list]


# Reply macros created the first time an instance starts. They are ordinary
# rows afterwards: edit, disable or delete them in the web UI.
DEFAULT_MACROS = [
    {
        "name": "faq",
        "message": "hey (user)! this question is answered in the faq, please check it out: {faq_link}",
        "post_as_helper": True,
    },
    {
        "name": "hii",
        "message": "hey (user)! :wave:",
        "resolve_ticket": False,
        "can_run_on_closed": True,
    },
]


def builtin_enabled(macro: Macro) -> bool:
    return settings.get(f"macro.{macro.name}.enabled")


def builtin_names(macro: Macro) -> set[str]:
    extra = settings.get(f"macro.{macro.name}.aliases").lower().split()
    return macro.all_aliases() | set(extra)


async def seed_default_macros() -> None:
    """Create the default reply macros once per instance."""
    if settings.get("system.seeded_macros") or settings.read_only:
        return
    for i, macro in enumerate(DEFAULT_MACROS):
        if not await MacroTable.exists().where(MacroTable.name == macro["name"]):
            await MacroTable(sort_order=i, **macro).save()
    await settings.set_many({"system.seeded_macros": True}, source="setup")


async def find_db_macro(name: str) -> MacroTable | None:
    name = name.lower()
    query = MacroTable.objects().where(MacroTable.enabled.eq(True))
    if settings.read_only and os.environ.get("PROGRAM"):
        # Legacy mode: macros were scoped to the PROGRAM environment variable
        query = query.where(MacroTable.program == os.environ["PROGRAM"])
    for row in await query:
        if row.name == name or name in row.aliases.lower().split():
            return row
    return None


async def run_macro(
    name: str, ticket: Ticket, helper: User, macro_ts: str, text: str, **kwargs: Any
) -> bool:
    """
    Run the macro with the given name and arguments.
    """

    async def error_msg(msg: str):
        return await env.slack_client.chat_postEphemeral(
            channel=env.slack_help_channel,
            thread_ts=ticket.msg_ts,
            user=helper.slack_id,
            text=msg,
        )

    target_macro: Macro | None = None
    # Built-in macros win, so a reply macro can never quietly replace ?resolve.
    # Switch a built-in off to reuse its name.
    for macro in macros:
        if builtin_enabled(macro) and name.lower() in builtin_names(macro):
            target_macro = macro
            break

    if not target_macro:
        db_macro = await find_db_macro(name)
        if db_macro:
            target_macro = ReplyMacro()
            target_macro.name = db_macro.name
            target_macro.message = render(db_macro.message)
            target_macro.resolve_ticket = db_macro.resolve_ticket
            target_macro.can_run_on_closed = db_macro.can_run_on_closed
            target_macro.post_as_helper = db_macro.post_as_helper

    if target_macro:
        if not target_macro.can_run_on_closed and ticket.status == TicketStatus.CLOSED:
            await error_msg(env.transcript.error_macro_closed.format(name=name))
            return False

        new_kwargs = kwargs.copy()
        new_kwargs["text"] = text
        await target_macro.run(ticket, helper, **new_kwargs)
        await prometheus.delete_message(
            ts=macro_ts,
            channel=env.slack_help_channel,
            reason=f"?{name} macro trigger",
        )
        return True

    await error_msg(env.transcript.error_macro_unknown.format(name=name))
    logging.info(
        f"Macro {name} not found from <@{helper.slack_id}>. ticket_id={ticket.id} helper_id={helper.id}"
    )
    return False
