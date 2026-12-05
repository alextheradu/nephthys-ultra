# Holds the current value of every setting in memory, backed by Postgres.
#
# Code reads settings with `settings.get(key)`, which never touches the
# database. Writes go through `set_many`, which validates, stores, records the
# change and tells listeners (so the Slack connection, scheduler and so on can
# react without a restart).
import asyncio
import inspect
import json
import logging
import os
from dataclasses import dataclass
from typing import Any
from typing import Awaitable
from typing import Callable
from typing import Protocol

from nephthys.config import crypto
from nephthys.config import definitions  # noqa: F401  (registers every setting)
from nephthys.config.registry import coerce
from nephthys.config.registry import REGISTRY
from nephthys.config.registry import SettingError

REDACTED_SET = "(secret set)"
REDACTED_EMPTY = "(empty)"

Listener = Callable[[set[str]], Awaitable[None] | None]


class SettingsInvalid(Exception):
    """One or more values were rejected. `errors` maps setting key to message."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


class ReadOnlySettings(Exception):
    """Settings cannot be changed: the instance runs from environment variables."""


@dataclass
class Change:
    key: str
    old: Any
    new: Any
    user_id: int | None
    source: str


class Backend(Protocol):
    async def fetch_all(self) -> dict[str, Any]: ...
    async def write(
        self, values: dict[str, Any], removed: list[str], changes: list[Change]
    ) -> None: ...


class MemoryBackend:
    """Keeps settings in memory only. Used by tests and by legacy mode."""

    def __init__(self, initial: dict[str, Any] | None = None):
        self.rows: dict[str, Any] = dict(initial or {})
        self.changes: list[Change] = []

    async def fetch_all(self) -> dict[str, Any]:
        return dict(self.rows)

    async def write(
        self, values: dict[str, Any], removed: list[str], changes: list[Change]
    ) -> None:
        self.rows.update(values)
        for key in removed:
            self.rows.pop(key, None)
        self.changes.extend(changes)


class DatabaseBackend:
    async def fetch_all(self) -> dict[str, Any]:
        from nephthys.database.tables import Setting

        rows = await Setting.select(Setting.key, Setting.value)
        return {row["key"]: json.loads(row["value"]) for row in rows}

    async def write(
        self, values: dict[str, Any], removed: list[str], changes: list[Change]
    ) -> None:
        from nephthys.database.tables import ConfigChange
        from nephthys.database.tables import Setting

        async with Setting._meta.db.transaction():
            for key, value in values.items():
                user_id = next((c.user_id for c in changes if c.key == key), None)
                await Setting.raw(
                    'INSERT INTO "Setting" ("key", "value", "updatedAt", "updatedById") '
                    "VALUES ({}, {}, now(), {}) "
                    'ON CONFLICT ("key") DO UPDATE SET "value" = EXCLUDED."value", '
                    '"updatedAt" = now(), "updatedById" = EXCLUDED."updatedById"',
                    key,
                    json.dumps(value),
                    user_id,
                )
            if removed:
                await Setting.delete().where(Setting.key.is_in(removed))
            if changes:
                await ConfigChange.insert(
                    *[
                        ConfigChange(
                            key=c.key,
                            old_value=json.dumps(c.old),
                            new_value=json.dumps(c.new),
                            user=c.user_id,
                            source=c.source,
                        )
                        for c in changes
                    ]
                )


def secret_key() -> str | None:
    return os.environ.get("SECRET_KEY") or None


def redact(key: str, value: Any) -> Any:
    """What the change history may record for a value."""
    if REGISTRY[key].secret:
        return REDACTED_SET if value else REDACTED_EMPTY
    return value


class SettingsStore:
    def __init__(self) -> None:
        self._values: dict[str, Any] = {}
        self._listeners: list[Listener] = []
        self._lock = asyncio.Lock()
        self.backend: Backend = MemoryBackend()
        self.read_only = False
        self.loaded = False
        # Secrets found in the database that this SECRET_KEY cannot decrypt
        self.undecryptable: set[str] = set()

    # -- reading ----------------------------------------------------------
    def get(self, key: str) -> Any:
        if key in self._values:
            return self._values[key]
        return REGISTRY[key].default

    def is_default(self, key: str) -> bool:
        return key not in self._values

    def snapshot(self) -> dict[str, Any]:
        return {key: self.get(key) for key in REGISTRY}

    # -- loading ----------------------------------------------------------
    async def load(self, backend: Backend | None = None) -> None:
        if backend is not None:
            self.backend = backend
        stored = await self.backend.fetch_all()
        values: dict[str, Any] = {}
        self.undecryptable = set()
        for key, raw in stored.items():
            defn = REGISTRY.get(key)
            if defn is None:
                continue  # a setting from a newer or older version
            if defn.secret and raw:
                try:
                    raw = crypto.decrypt(raw, secret_key() or "")
                except crypto.DecryptionError:
                    logging.error(
                        f"Cannot decrypt stored secret {key}: was SECRET_KEY changed? "
                        "Enter it again on the Slack repair page."
                    )
                    self.undecryptable.add(key)
                    continue
            values[key] = raw
        self._values = values
        self.loaded = True

    def load_values(self, values: dict[str, Any], *, read_only: bool) -> None:
        """Use these values directly, with nothing stored (legacy mode and tests)."""
        self._values = dict(values)
        self.read_only = read_only
        self.loaded = True

    # -- writing ----------------------------------------------------------
    def on_change(self, listener: Listener) -> None:
        self._listeners.append(listener)

    async def set_many(
        self,
        changes: dict[str, Any],
        *,
        user_id: int | None = None,
        source: str = "ui",
    ) -> set[str]:
        """Validate and store several settings at once. Either all are stored or none.

        Returns the keys whose value actually changed."""
        if self.read_only:
            raise ReadOnlySettings()
        errors: dict[str, str] = {}
        coerced: dict[str, Any] = {}
        for key, raw in changes.items():
            defn = REGISTRY.get(key)
            if defn is None:
                errors[key] = "Unknown setting"
                continue
            try:
                coerced[key] = coerce(defn, raw)
            except SettingError as e:
                errors[key] = str(e)
        if errors:
            raise SettingsInvalid(errors)

        async with self._lock:
            to_store: dict[str, Any] = {}
            log: list[Change] = []
            changed: dict[str, Any] = {}
            for key, value in coerced.items():
                old = self.get(key)
                if value == old and key in self._values:
                    continue
                if value == old and value == REGISTRY[key].default:
                    continue
                changed[key] = value
                if REGISTRY[key].secret and value:
                    key_material = secret_key()
                    if not key_material:
                        raise ReadOnlySettings()
                    to_store[key] = crypto.encrypt(value, key_material)
                else:
                    to_store[key] = value
                log.append(
                    Change(key, redact(key, old), redact(key, value), user_id, source)
                )
            if not changed:
                return set()
            await self.backend.write(to_store, [], log)
            self._values.update(changed)
            self.undecryptable -= set(changed)
        await self._notify(set(changed))
        return set(changed)

    async def reset(
        self, keys: list[str], *, user_id: int | None = None, source: str = "ui"
    ) -> set[str]:
        """Put settings back to their defaults."""
        if self.read_only:
            raise ReadOnlySettings()
        async with self._lock:
            removed = [k for k in keys if k in self._values and k in REGISTRY]
            log = [
                Change(
                    k,
                    redact(k, self._values[k]),
                    redact(k, REGISTRY[k].default),
                    user_id,
                    source,
                )
                for k in removed
                if self._values[k] != REGISTRY[k].default
            ]
            if not removed:
                return set()
            await self.backend.write({}, removed, log)
            for key in removed:
                del self._values[key]
        await self._notify(set(removed))
        return set(removed)

    async def _notify(self, keys: set[str]) -> None:
        for listener in self._listeners:
            try:
                result = listener(keys)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                # A setting was saved; a listener failing must not undo or hide that
                logging.exception("A settings listener failed")


settings = SettingsStore()
