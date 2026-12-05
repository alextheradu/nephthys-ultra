# Exporting settings to a file and importing them into another instance.
import json
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import UTC
from typing import Any

from nephthys.config import crypto
from nephthys.config.audit import record_change
from nephthys.config.registry import coerce
from nephthys.config.registry import REGISTRY
from nephthys.config.registry import SECTIONS
from nephthys.config.registry import SettingError
from nephthys.config.store import settings
from nephthys.database.rows import named

FORMAT_VERSION = 1
MAX_FILE_BYTES = 2 * 1024 * 1024

# Export groups, in the order shown. (id, title, description, ticked by default)
GROUPS: list[tuple[str, str, str, bool]] = [
    ("messages", "Messages", "Every message the bot sends.", True),
    ("macros", "Macros", "Reply macros and the built-in macro switches.", True),
    ("team_tags", "Team tags", "Tag names. Subscriptions are not included.", True),
    ("category_tags", "Category tags", "Names, slugs and descriptions.", True),
    ("features", "Features", "Feature switches, numbers and names.", True),
    ("ai", "AI settings", "Provider URL, models and prompts. Not the API key.", True),
    ("integrations", "Integrations", "URLs and logging. Not API keys.", True),
    ("passthrough", "Passthrough", "Where unhandled Slack requests are sent.", False),
    (
        "channels",
        "Channels and people",
        "Channel and user IDs. These differ between instances.",
        False,
    ),
    (
        "credentials",
        "Credentials",
        "Slack tokens and API keys, encrypted with a passphrase you choose.",
        False,
    ),
]
GROUP_IDS = [g[0] for g in GROUPS]
MACRO_FIELDS = (
    "name",
    "message",
    "resolve_ticket",
    "can_run_on_closed",
    "post_as_helper",
    "enabled",
    "aliases",
    "sort_order",
)


class ImportError_(Exception):
    """The file cannot be imported. The message is shown to the user."""


def group_of(key: str) -> str:
    """Which export group a setting belongs to. Secrets always travel encrypted."""
    defn = REGISTRY[key]
    if defn.secret:
        return "credentials"
    return SECTIONS[defn.section].export_group


def _settings_for(group: str) -> dict[str, Any]:
    return {
        key: settings.get(key)
        for key in REGISTRY
        if group_of(key) == group and not settings.is_default(key)
    }


async def export_config(groups: list[str], passphrase: str | None = None) -> dict:
    from nephthys.database.tables import CategoryTag
    from nephthys.database.tables import Macro
    from nephthys.database.tables import TeamTag

    out: dict[str, Any] = {}
    for group in groups:
        if group not in GROUP_IDS:
            continue
        if group == "credentials":
            if not passphrase or len(passphrase) < 8:
                raise ImportError_(
                    "Choose a passphrase of at least 8 characters to export credentials"
                )
            blob = json.dumps(_settings_for("credentials"))
            out[group] = {"encrypted": crypto.encrypt_with_passphrase(blob, passphrase)}
        elif group == "team_tags":
            rows = await TeamTag.select(TeamTag.name).order_by(TeamTag.name)
            out[group] = {"tags": [{"name": r["name"]} for r in rows]}
        elif group == "category_tags":
            rows = await CategoryTag.select(
                CategoryTag.name, CategoryTag.slug, CategoryTag.description
            ).order_by(CategoryTag.name)
            out[group] = {"tags": rows}
        else:
            out[group] = {"settings": _settings_for(group)}
            if group == "macros":
                rows = named(Macro, await Macro.select().order_by(Macro.sort_order))
                out[group]["macros"] = [{f: r[f] for f in MACRO_FIELDS} for r in rows]
    return {
        "nephthys_export": FORMAT_VERSION,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "from": settings.get("general.app_title"),
        "groups": out,
    }


def parse_export(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_FILE_BYTES:
        raise ImportError_("That file is too big to be a Nephthys export")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ImportError_("That file is not valid JSON")
    if not isinstance(data, dict) or "nephthys_export" not in data:
        raise ImportError_("That file is not a Nephthys export")
    version = data["nephthys_export"]
    if not isinstance(version, int) or version > FORMAT_VERSION:
        raise ImportError_(
            "That file was made by a newer version of Nephthys. Update this instance first."
        )
    if not isinstance(data.get("groups"), dict):
        raise ImportError_("That file has no settings in it")
    return data


@dataclass
class ImportPlan:
    """Exactly what an import would change. Shown as a diff before applying."""

    settings: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    macros_upsert: list[dict[str, Any]] = field(default_factory=list)
    macros_delete: list[str] = field(default_factory=list)
    team_tags_add: list[str] = field(default_factory=list)
    team_tags_delete: list[str] = field(default_factory=list)
    category_tags_upsert: list[dict[str, Any]] = field(default_factory=list)
    category_tags_delete: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (
            self.settings
            or self.macros_upsert
            or self.macros_delete
            or self.team_tags_add
            or self.team_tags_delete
            or self.category_tags_upsert
            or self.category_tags_delete
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "settings": {k: v[1] for k, v in self.settings.items()},
            "macros_upsert": self.macros_upsert,
            "macros_delete": self.macros_delete,
            "team_tags_add": self.team_tags_add,
            "team_tags_delete": self.team_tags_delete,
            "category_tags_upsert": self.category_tags_upsert,
            "category_tags_delete": self.category_tags_delete,
        }


def _plan_settings(plan: ImportPlan, values: Any, group: str) -> None:
    if not isinstance(values, dict):
        return
    for key, raw in values.items():
        defn = REGISTRY.get(key)
        if defn is None:
            plan.skipped.append((str(key), "This version has no such setting"))
            continue
        if group_of(key) != group:
            plan.skipped.append((key, "Found in the wrong part of the file"))
            continue
        try:
            value = coerce(defn, raw)
        except SettingError as e:
            plan.skipped.append((key, str(e)))
            continue
        if value != settings.get(key):
            plan.settings[key] = (settings.get(key), value)


def _clean_macro(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name", "")).strip().lower().lstrip("?")
    message = raw.get("message")
    if not name or not isinstance(message, str) or not message.strip():
        return None
    return {
        "name": name[:50],
        "message": message[:3000],
        "resolve_ticket": bool(raw.get("resolve_ticket", True)),
        "can_run_on_closed": bool(raw.get("can_run_on_closed", False)),
        "post_as_helper": bool(raw.get("post_as_helper", False)),
        "enabled": bool(raw.get("enabled", True)),
        "aliases": str(raw.get("aliases", ""))[:200],
        "sort_order": int(raw.get("sort_order", 0))
        if isinstance(raw.get("sort_order", 0), int)
        else 0,
    }


async def plan_import(
    data: dict[str, Any],
    groups: list[str],
    *,
    replace: bool = False,
    passphrase: str | None = None,
) -> ImportPlan:
    """Work out what importing `groups` from `data` would change.

    With `replace`, macros and tags missing from the file are deleted;
    otherwise the file is merged into what is already there."""
    from nephthys.database.tables import CategoryTag
    from nephthys.database.tables import Macro
    from nephthys.database.tables import TeamTag

    plan = ImportPlan()
    file_groups = data["groups"]
    for group in groups:
        content = file_groups.get(group)
        if not isinstance(content, dict):
            continue
        if group == "credentials":
            blob = content.get("encrypted")
            if not isinstance(blob, dict):
                continue
            if not passphrase:
                raise ImportError_(
                    "Enter the passphrase the credentials were exported with"
                )
            try:
                values = json.loads(crypto.decrypt_with_passphrase(blob, passphrase))
            except crypto.DecryptionError as e:
                raise ImportError_(str(e))
            _plan_settings(plan, values, group)
        elif group == "team_tags":
            names = [
                str(t.get("name", "")).strip()[:100]
                for t in content.get("tags") or []
                if isinstance(t, dict)
            ]
            names = [n for n in dict.fromkeys(names) if n]
            existing = {r["name"] for r in await TeamTag.select(TeamTag.name)}
            plan.team_tags_add = [n for n in names if n not in existing]
            if replace:
                plan.team_tags_delete = sorted(existing - set(names))
        elif group == "category_tags":
            existing_rows = {
                r["slug"]: r
                for r in await CategoryTag.select(
                    CategoryTag.name, CategoryTag.slug, CategoryTag.description
                )
            }
            existing_names = {r["name"]: r["slug"] for r in existing_rows.values()}
            seen: set[str] = set()
            for tag in content.get("tags") or []:
                if not isinstance(tag, dict):
                    continue
                name = str(tag.get("name", "")).strip()[:100]
                slug = str(tag.get("slug", "")).strip()[:100]
                if not name or not slug or slug in seen:
                    continue
                if existing_names.get(name, slug) != slug:
                    plan.skipped.append(
                        (f"category tag {name}", "A tag with this name already exists")
                    )
                    continue
                seen.add(slug)
                cleaned = {
                    "name": name,
                    "slug": slug,
                    "description": tag.get("description") or None,
                }
                if existing_rows.get(slug) != cleaned:
                    plan.category_tags_upsert.append(cleaned)
            if replace:
                plan.category_tags_delete = sorted(set(existing_rows) - seen)
        else:
            _plan_settings(plan, content.get("settings"), group)
            if group == "macros":
                existing_macros = {
                    r["name"]: {f: r[f] for f in MACRO_FIELDS}
                    for r in named(Macro, await Macro.select())
                }
                names_in_file: set[str] = set()
                for raw in content.get("macros") or []:
                    macro = _clean_macro(raw)
                    if macro is None:
                        plan.skipped.append(
                            ("macro", "A macro needs a name and a message")
                        )
                        continue
                    if macro["name"] in names_in_file:
                        continue
                    names_in_file.add(macro["name"])
                    if existing_macros.get(macro["name"]) != macro:
                        plan.macros_upsert.append(macro)
                if replace:
                    plan.macros_delete = sorted(set(existing_macros) - names_in_file)
    return plan


async def apply_import(plan: ImportPlan, *, user_id: int | None) -> None:
    """Apply a plan. Settings are validated as a whole before anything is written."""
    from nephthys.database.tables import CategoryTag
    from nephthys.database.tables import Macro
    from nephthys.database.tables import TeamTag

    if plan.settings:
        await settings.set_many(
            {k: v[1] for k, v in plan.settings.items()},
            user_id=user_id,
            source="import",
        )
    for macro in plan.macros_upsert:
        existing = await Macro.objects().where(Macro.name == macro["name"]).first()
        if existing:
            await Macro.update(
                {getattr(Macro, f): macro[f] for f in MACRO_FIELDS if f != "name"}
            ).where(Macro.id == existing.id)
            old: Any = existing.message
        else:
            await Macro(**macro).save()
            old = None
        await record_change(
            f"macro:{macro['name']}",
            old,
            macro["message"],
            user_id=user_id,
            source="import",
        )
    for name in plan.macros_delete:
        await Macro.delete().where(Macro.name == name)
        await record_change(
            f"macro:{name}", "(macro)", None, user_id=user_id, source="import"
        )
    for name in plan.team_tags_add:
        await TeamTag(name=name).save()
        await record_change(f"tag:{name}", None, name, user_id=user_id, source="import")
    for name in plan.team_tags_delete:
        await TeamTag.delete().where(TeamTag.name == name)
        await record_change(f"tag:{name}", name, None, user_id=user_id, source="import")
    for tag in plan.category_tags_upsert:
        existing_tag = (
            await CategoryTag.objects().where(CategoryTag.slug == tag["slug"]).first()
        )
        if existing_tag:
            await CategoryTag.update(
                {
                    CategoryTag.name: tag["name"],
                    CategoryTag.description: tag["description"],
                }
            ).where(CategoryTag.id == existing_tag.id)
        else:
            await CategoryTag(created_by=user_id, **tag).save()
        await record_change(
            f"category:{tag['slug']}",
            None,
            tag["name"],
            user_id=user_id,
            source="import",
        )
    for slug in plan.category_tags_delete:
        await CategoryTag.delete().where(CategoryTag.slug == slug)
        await record_change(
            f"category:{slug}", slug, None, user_id=user_id, source="import"
        )
