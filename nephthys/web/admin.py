# The pages of the web UI and the actions behind them.
import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime
from datetime import UTC
from typing import Any
from urllib.parse import quote

from slack_sdk.errors import SlackApiError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import RedirectResponse
from starlette.responses import Response

from nephthys import runtime
from nephthys.config import logo
from nephthys.config import portable
from nephthys.config.audit import record_change
from nephthys.config.legacy import unused_env_vars
from nephthys.config.registry import GLOBAL_PLACEHOLDERS
from nephthys.config.registry import is_admin_only
from nephthys.config.registry import REGISTRY
from nephthys.config.registry import SECTIONS
from nephthys.config.render import global_values
from nephthys.config.render import render as render_message
from nephthys.config.store import REDACTED_EMPTY
from nephthys.config.store import REDACTED_SET
from nephthys.config.store import settings
from nephthys.config.store import SettingsInvalid
from nephthys.database.enums import TicketStatus
from nephthys.database.rows import named
from nephthys.database.rows import named_one
from nephthys.database.tables import CategoryTag
from nephthys.database.tables import ConfigChange
from nephthys.database.tables import Macro
from nephthys.database.tables import PassthroughLog
from nephthys.database.tables import TeamTag
from nephthys.database.tables import Ticket
from nephthys.database.tables import User
from nephthys.slack_manifest import BOT_SCOPES
from nephthys.slack_manifest import current_manifest
from nephthys.slack_manifest import deep_merge
from nephthys.slack_manifest import manifest_hash
from nephthys.slack_manifest import ManifestError
from nephthys.slack_manifest import update_existing_manifest
from nephthys.tasks import update_helpers as helper_sync
from nephthys.utils.env import env
from nephthys.utils.permissions import can_edit_tags
from nephthys.web import slack_provision
from nephthys.web.core import fail
from nephthys.web.core import has_role
from nephthys.web.core import json_body
from nephthys.web.core import ok
from nephthys.web.core import page
from nephthys.web.core import render

PAGES = {
    "messages": ("Messages", "Everything the bot says. Changes apply straight away."),
    "features": ("Features", "Switch parts of the bot on and off."),
    "ai": ("AI", "The AI provider, which model does what, and the prompts."),
    "channels": ("Channels", "Where the bot works and who looks after it."),
    "slack": ("Slack app", "The Slack app this bot runs as."),
    "passthrough": ("Passthrough", "Use the same Slack app for your own code."),
    "integrations": ("Integrations", "Other services and logging."),
    "home": (
        "App Home",
        "The bot's home tab in Slack: which tabs it has and what they say.",
    ),
}
MACRO_NAME = re.compile(r"^[a-z0-9_-]{1,50}$")
SLUG = re.compile(r"^[a-z0-9_]{1,100}$")


# -- settings pages ---------------------------------------------------------
def field_view(key: str) -> dict[str, Any]:
    defn = REGISTRY[key]
    value = settings.get(key)
    view: dict[str, Any] = {
        "key": key,
        "type": defn.type,
        "label": defn.label,
        "help": defn.help,
        "choices": defn.choices,
        "advanced": defn.advanced,
        "depends_on": defn.depends_on,
        "is_default": value == defn.default,
        "minimum": defn.minimum,
        "maximum": defn.maximum,
        "placeholders": sorted(
            set(defn.placeholders) | ({"user"} & set(defn.placeholders))
        ),
        "broken": key in settings.undecryptable,
    }
    if defn.secret:
        # Secrets are write-only: the page only learns whether one is set
        view["value"] = ""
        view["is_set"] = bool(value)
        view["hint"] = f"ends in {value[-4:]}" if value and len(value) >= 12 else ""
    elif defn.type == "json":
        view["value"] = json.dumps(value, indent=2) if value else ""
    else:
        view["value"] = value
        view["default"] = defn.default
    return view


def sections_for(page_id: str, admin: bool) -> list[dict[str, Any]]:
    result = []
    for section in SECTIONS.values():
        page_of = "features" if section.page == "settings" else section.page
        if section.hidden or page_of != page_id:
            continue
        if section.admin_only and not admin:
            continue
        fields = [field_view(k) for k, d in REGISTRY.items() if d.section == section.id]
        if fields:
            result.append(
                {
                    "id": section.id,
                    "title": section.title,
                    "description": section.description,
                    "fields": [f for f in fields if not f["advanced"]],
                    "advanced": [f for f in fields if f["advanced"]],
                }
            )
    return result


@page("helper")
async def settings_page(req: Request, user: User) -> Response:
    page_id = req.path_params["page"]
    if page_id not in PAGES:
        return render(
            req,
            "web/error.jinja",
            user,
            404,
            title="Not found",
            message="There is no such page.",
        )
    admin = has_role(user, "admin")
    sections = sections_for(page_id, admin)
    if not sections:
        return render(
            req,
            "web/error.jinja",
            user,
            403,
            title="Not allowed",
            message="Only admins can open this page.",
        )
    title, intro = PAGES[page_id]
    extra: dict[str, Any] = {}
    if page_id == "slack":
        manifest = current_manifest()
        extra = {
            "manifest": json.dumps(manifest, indent=2),
            "manifest_stale": settings.get("system.manifest_hash")
            != manifest_hash(manifest),
            "can_push_manifest": bool(
                settings.get("slack.config_refresh_token")
                and settings.get("system.slack_app_id")
            ),
            "slack_state": runtime.state,
        }
    if page_id == "channels":
        from nephthys.utils import backfill

        extra = {"backfill": backfill.status()}
    if page_id == "features":
        app_id = settings.get("system.slack_app_id")
        extra = {
            "logo_error": (req.query_params.get("logo_error") or "")[:200],
            "slack_app_settings": f"https://api.slack.com/apps/{app_id}/general"
            if app_id
            else "https://api.slack.com/apps",
        }
    if page_id == "home":
        # The tab list is one widget (order, switch and name per tab), not a
        # run of separate fields
        tab_section = next((x for x in sections if x["id"] == "home_tabs"), None)
        if tab_section:
            from nephthys.config.definitions import HOME_TABS

            sections = [x for x in sections if x["id"] != "home_tabs"]
            order = [
                i for i in settings.get("home.tab_order").split() if i in HOME_TABS
            ]
            order += [i for i in HOME_TABS if i not in order]
            extra = {
                "tab_order": " ".join(order),
                "tabs": [
                    {
                        "id": i,
                        "what": HOME_TABS[i][1],
                        "enabled": settings.get(f"home.tab.{i}.enabled"),
                        "label": settings.get(f"home.tab.{i}.label"),
                    }
                    for i in order
                ],
            }
    if page_id == "passthrough":
        extra = {
            "log": named(
                PassthroughLog,
                await PassthroughLog.select()
                .order_by(PassthroughLog.id, ascending=False)
                .limit(50),
            ),
            "socket_mode": settings.get("slack.socket_mode"),
            "signing_secret_set": bool(settings.get("slack.signing_secret")),
        }
    return render(
        req,
        "web/settings.jinja",
        user,
        title=title,
        intro=intro,
        page_id=page_id,
        sections=sections,
        globals=global_values(),
        global_names=sorted(GLOBAL_PLACEHOLDERS),
        **extra,
    )


def _may_edit(user: User, key: str) -> bool:
    defn = REGISTRY.get(key)
    if defn is None or SECTIONS[defn.section].hidden:
        return False
    return has_role(user, "admin") or not is_admin_only(defn)


@page("helper")
async def save_settings(req: Request, user: User) -> Response:
    body = await json_body(req)
    values = body.get("values")
    clear = body.get("clear") or []
    if (
        not isinstance(values, dict)
        or not isinstance(clear, list)
        or not (values or clear)
    ):
        return fail("Nothing to save.")
    changes: dict[str, Any] = {}
    for key, value in values.items():
        if not _may_edit(user, key):
            return fail("You are not allowed to change one of these settings.", 403)
        defn = REGISTRY[key]
        if defn.secret and value == "":
            continue  # an empty secret box means "leave it as it is"
        if defn.type == "json":
            if isinstance(value, str):
                try:
                    value = json.loads(value) if value.strip() else {}
                except ValueError as e:
                    return fail(
                        "Fix the highlighted fields.",
                        errors={key: f"Not valid JSON: {e}"},
                    )
            if not isinstance(value, dict):
                return fail(
                    "Fix the highlighted fields.", errors={key: "Must be a JSON object"}
                )
        changes[key] = value
    for key in clear:
        if (
            not isinstance(key, str)
            or not _may_edit(user, key)
            or not REGISTRY[key].secret
        ):
            return fail("You are not allowed to change one of these settings.", 403)
        changes[key] = ""
    try:
        changed = await settings.set_many(changes, user_id=user.id, source="ui")
    except SettingsInvalid as e:
        return fail("Fix the highlighted fields.", errors=e.errors)
    return ok(changed=sorted(changed))


@page("helper")
async def reset_settings(req: Request, user: User) -> Response:
    body = await json_body(req)
    keys = [k for k in body.get("keys") or [] if isinstance(k, str)]
    if not keys or not all(_may_edit(user, k) for k in keys):
        return fail("You are not allowed to reset one of these settings.", 403)
    await settings.reset(keys, user_id=user.id, source="ui")
    return ok(values={k: settings.get(k) for k in keys if not REGISTRY[k].secret})


@page("helper")
async def test_message(req: Request, user: User) -> Response:
    """Send a message to the signed-in person as a DM, to see it in Slack itself."""
    body = await json_body(req)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return fail("There is nothing to send.")
    sample = {
        "user": user.username or "you",
        "user_id": user.slack_id,
        "helper_slack_id": user.slack_id,
        "assignee": user.slack_id,
        "wait": "25 minutes",
        "name": "example",
        "url": "https://example.com",
        "question": "An example question",
        "program": "Example Event",
        "channel": f"<#{env.slack_help_channel}>",
        "opened": 12,
        "closed_from_today": 9,
        "assigned": 2,
        "still_open": 1,
        "closed": 14,
        "leaderboard": "1. Someone - 5 closed tickets",
        "hire": "",
    }
    try:
        await env.slack_client.chat_postMessage(
            channel=user.slack_id, text=str(render_message(text[:3900], **sample))
        )
    except SlackApiError as e:
        return fail(f"Slack would not send it ({e.response.get('error')}).")
    except Exception as e:
        return fail(f"Could not reach Slack: {e}")
    return ok()


# -- pickers ----------------------------------------------------------------
_lookup_cache: dict[tuple[str, str], tuple[float, str | None]] = {}


async def slack_name(kind: str, slack_id: str) -> str | None:
    cached = _lookup_cache.get((kind, slack_id))
    if cached and time.monotonic() - cached[0] < 600:
        return cached[1]
    name: str | None = None
    try:
        if kind == "channel":
            info = await env.slack_client.conversations_info(channel=slack_id)
            name = "#" + (info.get("channel") or {}).get("name", "")
        else:
            info = await env.slack_client.users_info(user=slack_id)
            person = info.get("user") or {}
            profile = person.get("profile") or {}
            name = "@" + (
                profile.get("display_name")
                or profile.get("real_name")
                or person.get("name", "")
            )
    except Exception:
        name = None
    if len(_lookup_cache) > 2000:
        _lookup_cache.clear()
    _lookup_cache[(kind, slack_id)] = (time.monotonic(), name)
    return name


@page("helper")
async def lookup(req: Request, user: User) -> Response:
    """Names for Slack IDs, so pickers can show what an ID is."""
    kind = req.query_params.get("type")
    slack_id = (req.query_params.get("id") or "").strip()
    if kind not in ("channel", "user") or not re.match(
        r"^[A-Z][A-Z0-9]{2,20}$", slack_id
    ):
        return fail("Not a Slack ID.")
    name = await slack_name(kind, slack_id)
    if name is None:
        return fail(
            "The bot cannot see that." if kind == "channel" else "No such member.", 404
        )
    return ok(name=name)


_suggest_cache: dict[str, tuple[float, list[dict[str, str]]]] = {}


@page("admin")
async def suggest(req: Request, user: User) -> Response:
    """Choices for pickers: channels the bot is in, and known helpers."""
    kind = req.query_params.get("type")
    cached = _suggest_cache.get(kind or "")
    if cached and time.monotonic() - cached[0] < 60:
        return ok(items=cached[1])
    items: list[dict[str, str]] = []
    try:
        if kind == "channel":
            cursor = None
            for _ in range(5):
                res = await env.slack_client.users_conversations(
                    types="public_channel,private_channel",
                    exclude_archived=True,
                    limit=200,
                    cursor=cursor,
                )
                items += [
                    {"id": c["id"], "name": "#" + c["name"]}
                    for c in res.get("channels", [])
                ]
                cursor = (res.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break
        elif kind == "user":
            rows = named(
                User,
                await User.select(User.slack_id, User.username).where(
                    User.helper.eq(True) | User.admin.eq(True)
                ),
            )
            items = [
                {"id": r["slack_id"], "name": "@" + (r["username"] or "?")}
                for r in rows
            ]
        else:
            return fail("Unknown picker.")
    except Exception as e:
        return fail(f"Could not ask Slack: {e}")
    items.sort(key=lambda i: i["name"].lower())
    _suggest_cache[kind] = (time.monotonic(), items)
    return ok(items=items)


# -- overview ---------------------------------------------------------------
@page("helper")
async def overview(req: Request, user: User) -> Response:
    open_tickets = await Ticket.count().where(Ticket.status != TicketStatus.CLOSED)
    total = await Ticket.count()
    attention: list[tuple[str, str, str]] = []
    admin = has_role(user, "admin")
    if runtime.state["slack"] != "connected":
        attention.append(
            (
                "The bot is not connected to Slack.",
                runtime.state.get("slack_error") or "",
                "/admin/status",
            )
        )
    for problem in runtime.state.get("channel_problems", {}).values():
        attention.append((problem, "", "/admin/s/channels"))
    if settings.get("bot.paused"):
        attention.append(
            ("The bot is paused.", "It is ignoring new messages.", "/admin/status")
        )
    if not settings.get("ai.api_key"):
        attention.append(
            (
                "No AI key is set.",
                "Titles, categories, FAQ matching and ask-AI are off.",
                "/admin/s/ai",
            )
        )
    if admin and settings.get("system.manifest_hash") != manifest_hash(
        current_manifest()
    ):
        attention.append(
            ("The Slack app needs an updated manifest.", "", "/admin/s/slack")
        )
    if admin and not settings.get("system.backfill_at"):
        attention.append(
            (
                "Past tickets have not been imported.",
                "Buttons and macros in older help threads will not work until they are.",
                "/admin/s/channels#past-tickets",
            )
        )
    if not settings.get("slack.user_token"):
        attention.append(
            (
                "No user token is set.",
                "Search, canvases and deleting messages are limited.",
                "/admin/s/slack",
            )
        )
    recent_query = ConfigChange.select(
        *ConfigChange.all_columns(),
        ConfigChange.user.username.as_alias("username"),
        ConfigChange.user.slack_id.as_alias("user_slack_id"),
    )
    # Internal bookkeeping is in History, but is noise on the front page
    recent_query = recent_query.where(ConfigChange.key.not_in(_internal_keys()))
    if not admin:
        recent_query = recent_query.where(_helper_visible())
    recent = await recent_query.order_by(ConfigChange.id, ascending=False).limit(6)
    return render(
        req,
        "web/overview.jinja",
        user,
        open_tickets=open_tickets,
        total_tickets=total,
        macros=await Macro.count().where(Macro.enabled.eq(True)),
        helpers=await User.count().where(User.helper.eq(True)),
        attention=attention
        if admin
        else [a for a in attention[:2] if a[2] == "/admin/status"],
        recent=[_change_view(r) for r in named(ConfigChange, recent)],
        slack_state=runtime.state,
    )


# -- macros -----------------------------------------------------------------
def _macro_fields(body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    errors: dict[str, str] = {}
    name = str(body.get("name", "")).strip().lower().lstrip("?")
    message = body.get("message")
    aliases = " ".join(
        str(body.get("aliases", "")).lower().replace(",", " ").replace("?", "").split()
    )
    if not MACRO_NAME.match(name):
        errors["name"] = "Use lowercase letters, numbers, - or _ (50 at most)."
    if not isinstance(message, str) or not message.strip():
        errors["message"] = "A macro needs a message."
    elif len(message) > 3000:
        errors["message"] = "Too long (3,000 characters at most)."
    if any(not MACRO_NAME.match(a) for a in aliases.split()):
        errors["aliases"] = "Other names follow the same rules as the name."
    fields = {
        "name": name,
        "message": (message or "").replace("\r\n", "\n"),
        "aliases": aliases[:200],
        "resolve_ticket": bool(body.get("resolve_ticket")),
        "can_run_on_closed": bool(body.get("can_run_on_closed")),
        "post_as_helper": bool(body.get("post_as_helper")),
        "enabled": bool(body.get("enabled", True)),
    }
    return fields, errors


async def _name_taken(names: set[str], ignore_id: int | None) -> str | None:
    from nephthys.macros import builtin_enabled
    from nephthys.macros import builtin_names
    from nephthys.macros import macros as builtin_macros

    for row in await Macro.select(Macro.id, Macro.name, Macro.aliases):
        if row["id"] == ignore_id:
            continue
        clash = names & ({row["name"]} | set(row["aliases"].split()))
        if clash:
            return f"?{sorted(clash)[0]} is already used by the macro ?{row['name']}."
    for macro in builtin_macros:
        if builtin_enabled(macro):
            clash = names & builtin_names(macro)
            if clash:
                return f"?{sorted(clash)[0]} is a built-in macro. Switch it off below to reuse the name."
    return None


@page("helper")
async def macros_page(req: Request, user: User) -> Response:
    rows = named(
        Macro, await Macro.select().order_by(Macro.sort_order).order_by(Macro.name)
    )
    for row in rows:
        row.pop("created_at", None)  # not JSON, and the page does not show it
    return render(
        req,
        "web/macros.jinja",
        user,
        macros=rows,
        sections=sections_for("macros", has_role(user, "admin")),
        globals=global_values(),
        global_names=sorted(GLOBAL_PLACEHOLDERS),
    )


@page("helper")
async def macro_save(req: Request, user: User) -> Response:
    body = await json_body(req)
    fields, errors = _macro_fields(body)
    macro_id = body.get("id")
    macro_id = macro_id if isinstance(macro_id, int) else None
    if not errors:
        taken = await _name_taken(
            {fields["name"], *fields["aliases"].split()}, macro_id
        )
        if taken:
            errors["name"] = taken
    if errors:
        return fail("Fix the highlighted fields.", errors=errors)
    if macro_id is not None:
        existing = await Macro.objects().where(Macro.id == macro_id).first()
        if not existing:
            return fail("That macro no longer exists.", 404)
        await Macro.update({getattr(Macro, k): v for k, v in fields.items()}).where(
            Macro.id == macro_id
        )
        await record_change(
            f"macro:{fields['name']}",
            existing.message,
            fields["message"],
            user_id=user.id,
        )
    else:
        last = (
            await Macro.select(Macro.sort_order)
            .order_by(Macro.sort_order, ascending=False)
            .first()
        )
        row = Macro(sort_order=(last["sortOrder"] + 1) if last else 0, **fields)
        await row.save()
        macro_id = row.id
        await record_change(
            f"macro:{fields['name']}", None, fields["message"], user_id=user.id
        )
    return ok(id=macro_id)


@page("helper")
async def macro_delete(req: Request, user: User) -> Response:
    body = await json_body(req)
    existing = (
        await Macro.objects().where(Macro.id == body.get("id")).first()
        if isinstance(body.get("id"), int)
        else None
    )
    if not existing:
        return fail("That macro no longer exists.", 404)
    await Macro.delete().where(Macro.id == existing.id)
    await record_change(
        f"macro:{existing.name}", existing.message, None, user_id=user.id
    )
    return ok()


@page("helper")
async def macro_reorder(req: Request, user: User) -> Response:
    body = await json_body(req)
    order = [i for i in body.get("order") or [] if isinstance(i, int)]
    for position, macro_id in enumerate(order[:500]):
        await Macro.update({Macro.sort_order: position}).where(Macro.id == macro_id)
    return ok()


# -- tags -------------------------------------------------------------------
@page("helper")
async def tags_page(req: Request, user: User) -> Response:
    team = await TeamTag.select().order_by(TeamTag.name)
    category = await CategoryTag.select().order_by(CategoryTag.name)
    return render(
        req,
        "web/tags.jinja",
        user,
        team_tags=team,
        category_tags=category,
        can_edit=can_edit_tags(user),
    )


@page("helper")
async def tag_save(req: Request, user: User) -> Response:
    if not can_edit_tags(user):
        return fail("Only admins can change tags on this instance.", 403)
    body = await json_body(req)
    kind = body.get("kind")
    name = str(body.get("name", "")).strip()
    tag_id = body.get("id") if isinstance(body.get("id"), int) else None
    if not name or len(name) > 100:
        return fail(
            "Fix the highlighted fields.",
            errors={"name": "A tag needs a name (100 characters at most)."},
        )
    if kind == "team":
        clash = await TeamTag.objects().where(TeamTag.name == name).first()
        if clash and clash.id != tag_id:
            return fail(
                "Fix the highlighted fields.",
                errors={"name": "There is already a tag with this name."},
            )
        if tag_id is not None:
            old = await TeamTag.objects().where(TeamTag.id == tag_id).first()
            if not old:
                return fail("That tag no longer exists.", 404)
            await TeamTag.update({TeamTag.name: name}).where(TeamTag.id == tag_id)
            await record_change(f"tag:{name}", old.name, name, user_id=user.id)
        else:
            row = TeamTag(name=name)
            await row.save()
            tag_id = row.id
            await record_change(f"tag:{name}", None, name, user_id=user.id)
        return ok(id=tag_id)
    if kind == "category":
        slug = str(body.get("slug", "")).strip()
        description = str(body.get("description", "")).strip() or None
        if not SLUG.match(slug):
            return fail(
                "Fix the highlighted fields.",
                errors={"slug": "Use snake_case: lowercase letters, numbers and _."},
            )
        for column, value, field in (
            (CategoryTag.name, name, "name"),
            (CategoryTag.slug, slug, "slug"),
        ):
            clash = await CategoryTag.objects().where(column == value).first()
            if clash and clash.id != tag_id:
                return fail(
                    "Fix the highlighted fields.",
                    errors={field: f"There is already a category with this {field}."},
                )
        if tag_id is not None:
            old = await CategoryTag.objects().where(CategoryTag.id == tag_id).first()
            if not old:
                return fail("That category no longer exists.", 404)
            await CategoryTag.update(
                {
                    CategoryTag.name: name,
                    CategoryTag.slug: slug,
                    CategoryTag.description: description,
                }
            ).where(CategoryTag.id == tag_id)
            await record_change(
                f"category:{slug}", old.description, description, user_id=user.id
            )
        else:
            row = CategoryTag(
                name=name, slug=slug, description=description, created_by=user.id
            )
            await row.save()
            tag_id = row.id
            await record_change(
                f"category:{slug}", None, description or name, user_id=user.id
            )
        return ok(id=tag_id)
    return fail("Unknown kind of tag.")


@page("helper")
async def tag_delete(req: Request, user: User) -> Response:
    if not can_edit_tags(user):
        return fail("Only admins can change tags on this instance.", 403)
    body = await json_body(req)
    tag_id = body.get("id")
    if not isinstance(tag_id, int):
        return fail("That tag no longer exists.", 404)
    if body.get("kind") == "team":
        old = await TeamTag.objects().where(TeamTag.id == tag_id).first()
        if old:
            await TeamTag.delete().where(TeamTag.id == tag_id)
            await record_change(f"tag:{old.name}", old.name, None, user_id=user.id)
    elif body.get("kind") == "category":
        old_c = await CategoryTag.objects().where(CategoryTag.id == tag_id).first()
        if old_c:
            await CategoryTag.delete().where(CategoryTag.id == tag_id)
            await record_change(
                f"category:{old_c.slug}", old_c.name, None, user_id=user.id
            )
    return ok()


# -- users ------------------------------------------------------------------
@page("admin")
async def users_page(req: Request, user: User) -> Response:
    rows = named(
        User,
        await User.select()
        .where(User.helper.eq(True) | User.admin.eq(True))
        .order_by(User.username),
    )
    return render(
        req,
        "web/users.jinja",
        user,
        users=rows,
        manager_sync=helper_sync.channel_manager_sync,
        me=user.id,
    )


@page("admin")
async def user_role(req: Request, user: User) -> Response:
    body = await json_body(req)
    make_admin = bool(body.get("admin"))
    slack_id = str(body.get("slack_id", "")).strip()
    target = await User.objects().where(User.slack_id == slack_id).first()
    if not target:
        if not make_admin or not re.match(r"^[UW][A-Z0-9]{2,}$", slack_id):
            return fail("No such person. Use their Slack member ID (it starts with U).")
        try:
            info = await env.slack_client.users_info(user=slack_id)
        except SlackApiError:
            return fail("Slack does not know a member with that ID.")
        target = await User.objects().get_or_create(
            User.slack_id == slack_id,
            defaults={User.username: (info.get("user") or {}).get("name")},
        )
    if not make_admin:
        if await User.count().where(User.admin.eq(True)) <= 1 and target.admin:
            return fail("This is the last admin. Make someone else an admin first.")
        automatic, _complete = await helper_sync.automatic_admins()
        reason = automatic.get(target.slack_id) or (
            target.admin_source
            if target.admin_source in helper_sync.AUTOMATIC_SOURCES
            else None
        )
        if reason:
            return fail(
                f"This person is an admin because they are the {reason}; "
                "they would become one again at the next sync. Change that in "
                "Slack or on the Channels page first."
            )
    await User.update(
        {User.admin: make_admin, User.admin_source: "promoted" if make_admin else None}
    ).where(User.id == target.id)
    await record_change(
        f"user:{slack_id}",
        "admin" if target.admin else "not admin",
        "admin" if make_admin else "not admin",
        user_id=user.id,
    )
    return ok()


@page("admin")
async def users_sync(req: Request, user: User) -> Response:
    try:
        await helper_sync.update_helpers()
    except Exception as e:
        return fail(f"Could not read the team channel: {e}")
    return ok()


# -- history ----------------------------------------------------------------
def _loads(text: str | None) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def _change_view(row: dict[str, Any]) -> dict[str, Any]:
    key = row["key"]
    defn = REGISTRY.get(key)
    old, new = _loads(row.get("old_value")), _loads(row.get("new_value"))
    return {
        "id": row["id"],
        "key": key,
        "label": defn.label if defn else key,
        "section": SECTIONS[defn.section].title
        if defn
        else key.split(":")[0].capitalize(),
        "old": old,
        "new": new,
        "source": row["source"],
        "who": row.get("username")
        or row.get("user_slack_id")
        or ("system" if row.get("user") is None else "someone"),
        "when": row["created_at"],
        "can_rollback": bool(
            defn
            and not defn.secret
            and not SECTIONS[defn.section].hidden
            and old not in (REDACTED_SET, REDACTED_EMPTY)
        ),
        "admin_only": bool(defn and is_admin_only(defn)),
    }


def _internal_keys() -> list[str]:
    """Bookkeeping settings (setup state and the like) that nobody edits by hand."""
    return [k for k, d in REGISTRY.items() if SECTIONS[d.section].hidden]


def _helper_visible():
    """Helpers see the history of what they can edit, not of admin settings."""
    hidden = [k for k, d in REGISTRY.items() if is_admin_only(d)]
    return ConfigChange.key.not_in(hidden + ["export"]) & ConfigChange.key.not_like(
        "user:%"
    )


@page("helper")
async def history_page(req: Request, user: User) -> Response:
    try:
        page_number = max(1, int(req.query_params.get("page", "1")))
    except ValueError:
        page_number = 1
    search = (req.query_params.get("q") or "").strip()[:100]
    per_page = 50
    query = ConfigChange.select(
        *ConfigChange.all_columns(),
        ConfigChange.user.username.as_alias("username"),
        ConfigChange.user.slack_id.as_alias("user_slack_id"),
    )
    if search:
        query = query.where(ConfigChange.key.ilike(f"%{search}%"))
    if not has_role(user, "admin"):
        query = query.where(_helper_visible())
    rows = (
        await query.order_by(ConfigChange.id, ascending=False)
        .limit(per_page + 1)
        .offset((page_number - 1) * per_page)
    )
    return render(
        req,
        "web/history.jinja",
        user,
        changes=[_change_view(r) for r in named(ConfigChange, rows[:per_page])],
        page_number=page_number,
        has_more=len(rows) > per_page,
        search=search,
        is_admin=has_role(user, "admin"),
    )


@page("helper")
async def rollback(req: Request, user: User) -> Response:
    body = await json_body(req)
    row = (
        named_one(
            ConfigChange,
            await ConfigChange.select()
            .where(ConfigChange.id == body.get("id"))
            .first(),
        )
        if isinstance(body.get("id"), int)
        else None
    )
    if not row:
        return fail("That change no longer exists.", 404)
    view = _change_view(row)
    if not view["can_rollback"]:
        return fail("This kind of change cannot be rolled back.")
    if not _may_edit(user, view["key"]):
        return fail("Only admins can roll back this setting.", 403)
    try:
        await settings.set_many(
            {view["key"]: view["old"]}, user_id=user.id, source="rollback"
        )
    except SettingsInvalid as e:
        return fail("; ".join(e.errors.values()))
    return ok()


# -- export / import ----------------------------------------------------------
@page("admin")
async def export_page(req: Request, user: User) -> Response:
    if req.method == "POST":
        form = await req.form()
        groups = [g for g in portable.GROUP_IDS if form.get(f"group_{g}")]
        passphrase = form.get("passphrase")
        try:
            if not groups:
                raise portable.ImportError_("Tick at least one thing to export.")
            data = await portable.export_config(
                groups, passphrase if isinstance(passphrase, str) else None
            )
        except portable.ImportError_ as e:
            return render(
                req,
                "web/export.jinja",
                user,
                400,
                groups=portable.GROUPS,
                error=str(e),
                ticked=groups,
            )
        name = (
            re.sub(r"[^a-z0-9]+", "-", settings.get("general.app_title").lower()).strip(
                "-"
            )
            or "nephthys"
        )
        stamp = datetime.now(UTC).strftime("%Y-%m-%d")
        await record_change("export", None, ", ".join(groups), user_id=user.id)
        return Response(
            json.dumps(data, indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{name}-settings-{stamp}.json"'
            },
        )
    return render(
        req, "web/export.jinja", user, groups=portable.GROUPS, error=None, ticked=None
    )


# Uploaded files waiting for confirmation, per user: (time, data, passphrase)
_pending_imports: dict[int, tuple[float, dict[str, Any], str | None]] = {}


def _plan_view(plan: portable.ImportPlan) -> dict[str, Any]:
    return {
        "settings": [
            {
                "key": key,
                "label": REGISTRY[key].label,
                "section": SECTIONS[REGISTRY[key].section].title,
                "old": REDACTED_SET if REGISTRY[key].secret and old else old,
                "new": REDACTED_SET if REGISTRY[key].secret else new,
            }
            for key, (old, new) in plan.settings.items()
        ],
        "macros_upsert": plan.macros_upsert,
        "macros_delete": plan.macros_delete,
        "team_tags_add": plan.team_tags_add,
        "team_tags_delete": plan.team_tags_delete,
        "category_tags_upsert": plan.category_tags_upsert,
        "category_tags_delete": plan.category_tags_delete,
        "skipped": plan.skipped,
        "empty": plan.empty,
    }


@page("admin")
async def import_page(req: Request, user: User) -> Response:
    context: dict[str, Any] = {
        "groups": portable.GROUPS,
        "error": None,
        "plan": None,
        "file_groups": None,
    }
    if req.method != "POST":
        _pending_imports.pop(user.id, None)
        return render(req, "web/import.jinja", user, **context)
    form = await req.form()
    action = form.get("action")
    try:
        if action == "upload":
            upload = form.get("file")
            if upload is None or isinstance(upload, str):
                raise portable.ImportError_("Choose a file first.")
            data = portable.parse_export(await upload.read(portable.MAX_FILE_BYTES + 1))
            passphrase = form.get("passphrase")
            _pending_imports[user.id] = (
                time.monotonic(),
                data,
                passphrase if isinstance(passphrase, str) and passphrase else None,
            )
            context["file_groups"] = [
                g for g in portable.GROUP_IDS if g in data["groups"]
            ]
            context["file_from"] = str(data.get("from", ""))[:100]
            context["file_date"] = str(data.get("exported_at", ""))[:40]
            return render(req, "web/import.jinja", user, **context)

        pending = _pending_imports.get(user.id)
        if not pending or time.monotonic() - pending[0] > 1800:
            _pending_imports.pop(user.id, None)
            raise portable.ImportError_("Upload the file again.")
        _when, data, passphrase = pending
        groups = [
            g
            for g in portable.GROUP_IDS
            if form.get(f"group_{g}") and g in data["groups"]
        ]
        replace = form.get("mode") == "replace"
        if not groups:
            context["file_groups"] = [
                g for g in portable.GROUP_IDS if g in data["groups"]
            ]
            raise portable.ImportError_("Tick at least one thing to import.")
        plan = await portable.plan_import(
            data, groups, replace=replace, passphrase=passphrase
        )
        if action == "apply":
            await portable.apply_import(plan, user_id=user.id)
            _pending_imports.pop(user.id, None)
            return RedirectResponse("/admin/history?imported=1", status_code=303)
        context.update(
            plan=_plan_view(plan),
            file_groups=[g for g in portable.GROUP_IDS if g in data["groups"]],
            chosen=groups,
            replace=replace,
        )
    except portable.ImportError_ as e:
        context["error"] = str(e)
    except SettingsInvalid as e:
        context["error"] = (
            "Nothing was imported. The file has values this version rejects: "
            + "; ".join(
                f"{REGISTRY[k].label if k in REGISTRY else k}: {v}"
                for k, v in e.errors.items()
            )
        )
    return render(
        req, "web/import.jinja", user, 400 if context["error"] else 200, **context
    )


# -- status -------------------------------------------------------------------
async def _channel_checks() -> list[dict[str, Any]]:
    checks = []
    for key in (
        "channels.help",
        "channels.tickets",
        "channels.team",
        "channels.heartbeat",
    ):
        channel = settings.get(key)
        if not channel:
            continue
        entry = {
            "label": REGISTRY[key].label,
            "id": channel,
            "name": None,
            "problem": None,
        }
        try:
            info = (await env.slack_client.conversations_info(channel=channel)).get(
                "channel"
            ) or {}
            entry["name"] = "#" + info.get("name", "")
            if not info.get("is_member"):
                entry["problem"] = "The bot is not in this channel."
            elif info.get("is_archived"):
                entry["problem"] = "This channel is archived."
        except SlackApiError as e:
            entry["problem"] = f"Slack said: {e.response.get('error')}"
        except Exception as e:
            entry["problem"] = str(e)
        checks.append(entry)
    return checks


@page("admin")
async def status_page(req: Request, user: User) -> Response:
    state = runtime.state
    channels = await _channel_checks() if state["slack"] == "connected" else []
    granted = set(state.get("scopes") or [])
    missing = sorted(set(BOT_SCOPES) - granted) if granted else []
    logs = list(runtime.recent_logs.records)
    if req.query_params.get("level") == "problems":
        logs = [r for r in logs if r["level"] in ("WARNING", "ERROR", "CRITICAL")]
    return render(
        req,
        "web/status.jinja",
        user,
        state=state,
        channels=channels,
        missing_scopes=missing,
        jobs=runtime.jobs(),
        logs=list(reversed(logs))[:200],
        only_problems=req.query_params.get("level") == "problems",
        unused_env=unused_env_vars(),
        ai_key=bool(settings.get("ai.api_key")),
        user_token=bool(settings.get("slack.user_token")),
        admin_token=None,
        manager_sync=helper_sync.channel_manager_sync,
        undecryptable=sorted(settings.undecryptable),
        version=os.environ.get("SOURCE_COMMIT", "")[:12],
        events=state["events"],
        help_channel=settings.get("channels.help"),
        mcp_enabled=settings.get("feature.mcp"),
        mcp_write=settings.get("feature.mcp_write"),
        mcp_token_set=bool(settings.get("system.mcp_token_hash")),
        mcp_url=f"{settings.get('system.base_url')}/mcp",
    )


@page("admin")
async def reconnect(req: Request, user: User) -> Response:
    await runtime.connect(announce=False)
    if runtime.state["slack"] == "connected":
        return ok()
    return fail(runtime.state.get("slack_error") or "Not connected.")


@page("admin")
async def ai_test(req: Request, user: User) -> Response:
    from nephthys.utils.ai import ai_client

    if not ai_client:
        return fail("No API key is set.")
    model = settings.get("ai.title_model")
    try:
        response = await asyncio.wait_for(
            ai_client.chat.completions.create(
                model=model,
                max_completion_tokens=200,
                messages=[
                    {"role": "user", "content": "Reply with the single word: ok"}
                ],
            ),
            timeout=30,
        )
    except Exception as e:
        return fail(f"The provider answered with an error: {e}"[:400])
    reply = (
        (response.choices[0].message.content or "").strip() if response.choices else ""
    )
    return ok(reply=reply[:100], model=model)


@page("admin")
async def faq_check(req: Request, user: User) -> Response:
    """Re-read the FAQ now and say what was found."""
    from nephthys.utils import faq

    if not settings.get("feature.faq_matching"):
        return fail("FAQ matching is switched off. Switch it on and save first.")
    if not settings.get("faq.canvas_id") and not settings.get("faq.source_url"):
        return fail("Set an FAQ canvas or web page and save first.")
    await faq.refresh_faq_entries()
    sample = [entry.question for entry in faq.faq_entries[:5]]
    problems = {k: v for k, v in faq.last_refresh.items() if v.startswith("failed")}
    if problems:
        text = "; ".join(f"the {name} {why}" for name, why in problems.items())
        return fail(f"Could not read the FAQ: {text}"[:400])
    return ok(count=len(faq.faq_entries), sample=sample)


@page("admin")
async def mcp_token(req: Request, user: User) -> Response:
    """Create (or replace) the debug access token, or revoke it."""
    from nephthys.web import mcp

    body = await json_body(req)
    if body.get("action") == "revoke":
        await mcp.revoke_token(user.id)
        return ok()
    if not settings.get("feature.mcp"):
        await settings.set_many({"feature.mcp": True}, user_id=user.id, source="ui")
    token = await mcp.create_token(user.id)
    base = settings.get("system.base_url")
    return ok(
        token=token,
        command=f'claude mcp add --transport http nephthys {base}/mcp --header "Authorization: Bearer {token}"',
    )


@page("admin")
async def passthrough_test(req: Request, user: User) -> Response:
    """Send a signed sample request to the passthrough URL, like Slack would."""
    from slack_sdk.signature import SignatureVerifier

    from nephthys.web.slack_endpoint import forward

    url = settings.get("passthrough.url")
    secret = settings.get("slack.signing_secret")
    if not url:
        return fail("Set a URL first.")
    if not secret:
        return fail("No signing secret is set, so the request cannot be signed.")
    body = json.dumps(
        {"type": "nephthys_passthrough_test", "sent_by": user.slack_id}
    ).encode()
    timestamp = str(int(time.time()))
    headers = {
        "content-type": "application/json",
        "x-slack-request-timestamp": timestamp,
        "x-slack-signature": SignatureVerifier(secret).generate_signature(
            timestamp=timestamp, body=body
        ),
    }
    result = await forward(
        url,
        body,
        headers,
        "test",
        "nephthys_passthrough_test",
        settings.get("passthrough.timeout"),
    )
    if result is None:
        return fail(
            "Your server did not answer in time, or the connection failed. See the log below."
        )
    return ok(status=result[0])


@page("admin")
async def manifest_push(req: Request, user: User) -> Response:
    manifest = current_manifest()
    body = await json_body(req)
    try:
        if not body.get("mark_only"):
            await slack_provision.update_app_manifest(manifest)
        await settings.set_many(
            {"system.manifest_hash": manifest_hash(manifest)},
            user_id=user.id,
            source="ui",
        )
    except slack_provision.SlackSetupError as e:
        return fail(str(e))
    logging.info(f"Slack manifest marked current by user_id={user.id}")
    return ok()


@page("admin")
async def backfill_action(req: Request, user: User) -> Response:
    """Start or stop importing past tickets from the help channel."""
    from nephthys.utils import backfill

    body = await json_body(req)
    if body.get("action") == "stop":
        backfill.stop()
        return ok(**backfill.status())
    days = body.get("days")
    if days in (None, "", 0):
        days = None
    elif isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 3650:
        return fail("Days must be a whole number between 1 and 3650, or empty.")
    if runtime.state["slack"] != "connected":
        return fail("Slack is not connected. Fix that on the Slack app page first.")
    if not backfill.start(days):
        return fail("An import is already running.")
    logging.info(f"Import of past tickets started by user_id={user.id} days={days}")
    return ok(**backfill.status())


@page("admin")
async def backfill_status(req: Request, user: User) -> Response:
    from nephthys.utils import backfill

    return ok(**backfill.status())


@page("admin")
async def manifest_merge(req: Request, user: User) -> Response:
    """Update a pasted manifest of an existing Slack app with what the bot needs,
    keeping everything else in it, and optionally remember the extras."""
    body = await json_body(req)
    text = body.get("manifest")
    try:
        result = update_existing_manifest(text if isinstance(text, str) else "")
    except ManifestError as e:
        return fail(str(e))
    extras = result.pop("extras")
    del result["manifest"]
    saved = False
    if body.get("save") and extras:
        old = settings.get("slack.extra_manifest")
        new = deep_merge(old if isinstance(old, dict) else {}, extras)
        if new != old:
            try:
                await settings.set_many(
                    {"slack.extra_manifest": new}, user_id=user.id, source="ui"
                )
            except SettingsInvalid as e:
                return fail("; ".join(e.errors.values()))
            saved = True
    return ok(
        **result,
        saved=saved,
        has_extras=bool(extras),
        current=json.dumps(current_manifest(), indent=2),
    )


@page("admin")
async def logo_upload(req: Request, user: User) -> Response:
    """Upload or remove the bot's logo."""
    form = await req.form()
    try:
        if form.get("action") == "remove":
            await logo.remove_logo(user_id=user.id)
        else:
            upload = form.get("file")
            if upload is None or isinstance(upload, str):
                raise logo.LogoError("Choose an image first.")
            await logo.save_logo(await upload.read(logo.MAX_BYTES + 1), user_id=user.id)
    except logo.LogoError as e:
        return RedirectResponse(
            f"/admin/s/features?logo_error={quote(str(e))}#logo", status_code=303
        )
    return RedirectResponse("/admin/s/features#logo", status_code=303)


async def logo_file(req: Request) -> Response:
    """The logo itself. Public, because Slack fetches it for message pictures."""
    found = await logo.load_logo()
    if not found:
        return Response("No logo has been uploaded.", status_code=404)
    content_type, data = found
    headers = {"Cache-Control": "public, max-age=31536000, immutable"}
    if req.query_params.get("download"):
        extension = content_type.split("/")[1].replace("jpeg", "jpg")
        headers["Content-Disposition"] = f'attachment; filename="bot-logo.{extension}"'
    return Response(data, media_type=content_type, headers=headers)


async def health_json() -> JSONResponse:
    return JSONResponse({"ok": True})
