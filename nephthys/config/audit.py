# Recording changes that are not plain settings (macros, tags, users, edited
# messages) in the same history as settings changes.
import json
import logging
from typing import Any

from nephthys.config.store import settings


async def record_change(
    key: str, old: Any, new: Any, *, user_id: int | None, source: str = "ui"
) -> None:
    if settings.read_only:
        return
    from nephthys.database.tables import ConfigChange

    try:
        await ConfigChange(
            key=key,
            old_value=json.dumps(old),
            new_value=json.dumps(new),
            user=user_id,
            source=source,
        ).save()
    except Exception:
        # History is a record, not a gate: never fail the action over it
        logging.exception(f"Could not record a change to {key}")
