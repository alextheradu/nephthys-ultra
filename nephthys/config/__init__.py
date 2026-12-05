# Database-backed configuration: one registry of settings, stored in Postgres,
# cached in memory, and edited through the web UI.
from nephthys.config.store import settings

__all__ = ["settings"]
