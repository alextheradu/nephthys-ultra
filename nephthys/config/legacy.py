# Reading the old environment variables.
#
# Used in two cases:
# * legacy mode: no SECRET_KEY is set, so the instance keeps running from its
#   environment variables exactly as before, and the web UI is off;
# * migration: SECRET_KEY was just added to an existing instance, so its
#   environment variables are copied into the database once.
import logging
import os
from typing import Any
from typing import Mapping

from nephthys.config.registry import coerce
from nephthys.config.registry import REGISTRY
from nephthys.config.registry import SettingError
from nephthys.config.store import secret_key
from nephthys.config.store import settings
from nephthys.config.store import SettingsInvalid
from nephthys.config.store import SettingsStore

# Variables that still mean something once an instance runs from the database
STILL_USED = {"DATABASE_URL", "SECRET_KEY", "SETUP_PASSWORD", "PORT", "ENVIRONMENT"}


def legacy_mode() -> bool:
    return secret_key() is None


def has_legacy_env(environ: Mapping[str, str] | None = None) -> bool:
    environ = os.environ if environ is None else environ
    return bool(environ.get("SLACK_BOT_TOKEN"))


def collect_from_env(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The settings an old-style environment describes."""
    environ = os.environ if environ is None else environ
    values: dict[str, Any] = {}
    for key, defn in REGISTRY.items():
        raw = next((environ[name] for name in defn.env_vars if environ.get(name)), None)
        if raw is None:
            continue
        try:
            values[key] = coerce(defn, raw)
        except SettingError as e:
            logging.warning(
                f"Ignoring environment variable {defn.env_vars[0]} for {key}: {e}"
            )

    # Variables whose meaning does not map one-to-one onto a setting
    stale = environ.get("STALE_TICKET_DAYS")
    if stale:
        try:
            days = int(stale)
        except ValueError:
            days = 0
        values["feature.stale_autoclose"] = days > 0
        if days <= 0:
            values.pop("stale.days", None)
    min_tickets = environ.get("AI_HELP_MIN_TICKETS")
    if min_tickets:
        try:
            number = int(min_tickets)
        except ValueError:
            number = 4
        values["feature.ask_ai"] = number >= 0
        if number >= 0:
            values["ai.help_min_tickets"] = min(number, 10000)
    if environ.get("FAQ_CANVAS_ID"):
        values["faq.canvas_id"] = environ["FAQ_CANVAS_ID"].strip()
    if not environ.get("AI_FAQ_MODEL") and "ai.category_model" in values:
        values["ai.faq_model"] = values["ai.category_model"]
    # Behaviour older instances always had, which is now optional
    values["feature.flaron"] = True
    values["feature.promote_guests"] = True
    values["permissions.tag_editors"] = "admins"
    values["home.manage_in_slack"] = True
    if environ.get("SLACK_APP_TOKEN"):
        values["slack.socket_mode"] = True
    return values


def unused_env_vars(environ: Mapping[str, str] | None = None) -> list[str]:
    """Old variables that are still set but no longer read."""
    environ = os.environ if environ is None else environ
    known = {name for defn in REGISTRY.values() for name in defn.env_vars} | {
        "STALE_TICKET_DAYS",
        "AI_HELP_MIN_TICKETS",
        "HCA_CLIENT_ID",
        "HCA_CLIENT_SECRET",
        "HCA_BASE_URL",
        "SESSION_SECRET",
    }
    return sorted(name for name in known if environ.get(name))


async def _disable_other_programs_macros() -> None:
    """Macros used to be scoped to the PROGRAM variable. Switch off any that
    belonged to another program, so they do not start answering."""
    program = os.environ.get("PROGRAM")
    if not program:
        return
    from nephthys.database.tables import Macro

    await Macro.update({Macro.enabled: False}).where(
        Macro.program.is_not_null() & (Macro.program != "") & (Macro.program != program)
    )


async def load_settings(store: SettingsStore = settings) -> str:
    """Load settings at startup. Returns the mode: "legacy", "migrated", "database"."""
    if legacy_mode():
        store.load_values(
            {**collect_from_env(), "setup.complete": has_legacy_env()}, read_only=True
        )
        logging.warning(
            "SECRET_KEY is not set: running from environment variables with the web UI "
            "off. Set SECRET_KEY and SETUP_PASSWORD to manage this instance from the web UI."
        )
        return "legacy"

    from nephthys.config.store import DatabaseBackend

    await store.load(DatabaseBackend())
    if not await store.backend.fetch_all() and has_legacy_env():
        values = collect_from_env()
        values["setup.complete"] = True
        try:
            await store.set_many(values, source="env migration")
        except SettingsInvalid as e:
            # One odd old value must not stop the instance from starting
            logging.error(f"Skipping environment values that are not valid: {e}")
            for key in e.errors:
                values.pop(key, None)
            await store.set_many(values, source="env migration")
        await _disable_other_programs_macros()
        logging.warning(
            "Copied this instance's environment variables into the database. "
            "The old variables can now be removed; see the Status page."
        )
        return "migrated"
    return "database"
