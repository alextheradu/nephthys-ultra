# A small MCP server (Model Context Protocol, Streamable HTTP transport) so an
# AI assistant such as Claude Code can look at a running instance: its status,
# logs, settings and recent changes.
#
# It is off by default. An admin switches it on and creates a token on the
# Status page; every request must carry that token. Tools only read, apart
# from two harmless actions (reconnect to Slack, re-read the FAQ), unless an
# admin also switches on "feature.mcp_write": then settings can be changed and
# reset too (never secrets or internal bookkeeping). Secrets are never returned.
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any
from typing import Awaitable
from typing import Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import Response

from nephthys import runtime
from nephthys.config.legacy import legacy_mode
from nephthys.config.registry import REGISTRY
from nephthys.config.registry import SECTIONS
from nephthys.config.store import settings
from nephthys.config.store import SettingsInvalid
from nephthys.database.rows import named
from nephthys.utils.env import env

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 256 * 1024
TOKEN_PREFIX = "neph_mcp_"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_token(user_id: int | None) -> str:
    """Make a new token, replacing any earlier one. Only its hash is stored."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    await settings.set_many(
        {"system.mcp_token_hash": hash_token(token)}, user_id=user_id, source="ui"
    )
    return token


async def revoke_token(user_id: int | None) -> None:
    await settings.set_many({"system.mcp_token_hash": ""}, user_id=user_id, source="ui")


def _authorized(req: Request) -> bool:
    expected = settings.get("system.mcp_token_hash")
    scheme, _, token = req.headers.get("authorization", "").partition(" ")
    if not expected or scheme.lower() != "bearer" or not token:
        return False
    return hmac.compare_digest(hash_token(token.strip()), expected)


# ---------------------------------------------------------------- tools
Tool = Callable[[dict[str, Any]], Awaitable[Any]]
TOOLS: dict[str, tuple[str, dict[str, Any], Tool]] = {}


def tool(name: str, description: str, properties: dict[str, Any] | None = None):
    def register(function: Tool) -> Tool:
        schema = {
            "type": "object",
            "properties": properties or {},
            "additionalProperties": False,
        }
        TOOLS[name] = (description, schema, function)
        return function

    return register


def _limit(arguments: dict[str, Any], default: int, maximum: int) -> int:
    value = arguments.get("limit", default)
    return max(1, min(value if isinstance(value, int) else default, maximum))


def _stamp(when: Any) -> str | None:
    return when.isoformat(timespec="seconds") if when else None


@tool(
    "status",
    "Overall health of this Nephthys instance: Slack connection and error, how "
    "settings were loaded, scheduled jobs and when they next run, whether the "
    "bot is paused, ticket counts and the running version. Start here.",
)
async def status(arguments: dict[str, Any]) -> Any:
    from nephthys.database.enums import TicketStatus
    from nephthys.database.tables import Ticket
    from nephthys.utils import faq

    state = runtime.state
    return {
        "version": os.environ.get("SOURCE_COMMIT", "")[:12] or "unknown",
        "settings_mode": state.get("mode"),
        "configured": env.configured,
        "paused": settings.get("bot.paused"),
        "slack": {
            "state": state.get("slack"),
            "error": state.get("slack_error"),
            "workspace": state.get("team"),
            "bot_user_id": state.get("bot_user_id"),
            "socket_mode": settings.get("slack.socket_mode"),
            "connected_at": state.get("connected_at"),
        },
        "jobs": [
            {"id": job["id"], "next_run": _stamp(job["next_run"])}
            for job in runtime.jobs()
        ],
        "tickets": {
            "total": await Ticket.count(),
            "open": await Ticket.count().where(Ticket.status != TicketStatus.CLOSED),
        },
        "slack_requests_since_restart": {
            **state["events"],
            "last_at": time.strftime(
                "%Y-%m-%dT%H:%M:%S%z", time.localtime(state["events"]["last_at"])
            )
            if state["events"]["last_at"]
            else None,
            "help_channel": settings.get("channels.help"),
            "hint": "If a message in the help channel does nothing: 'received' not going up "
            "means Slack is not sending it (bot not in the channel, or the Slack app is "
            "missing the message.channels / message.groups events); 'ignored' going up with "
            "last_ignored_channel set means the message was in a different channel from the "
            "configured help channel.",
        },
        "channel_problems": state.get("channel_problems", {}),
        "faq_entries": len(faq.faq_entries),
        "ai_key_set": bool(settings.get("ai.api_key")),
        "user_token_set": bool(settings.get("slack.user_token")),
        "undecryptable_secrets": sorted(settings.undecryptable),
        "server_time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


@tool(
    "logs",
    "Recent log lines from the running process (kept in memory since the last "
    "restart, newest last). Use level='problems' for warnings and errors only, "
    "and 'contains' to filter by text.",
    {
        "level": {"type": "string", "enum": ["all", "problems"], "default": "all"},
        "contains": {
            "type": "string",
            "description": "Only lines containing this text (case-insensitive).",
        },
        "limit": {"type": "integer", "default": 100, "maximum": 400},
    },
)
async def logs(arguments: dict[str, Any]) -> Any:
    records = list(runtime.recent_logs.records)
    if arguments.get("level") == "problems":
        records = [r for r in records if r["level"] in ("WARNING", "ERROR", "CRITICAL")]
    needle = arguments.get("contains")
    if isinstance(needle, str) and needle:
        records = [
            r
            for r in records
            if needle.lower() in f"{r['name']} {r['message']}".lower()
        ]
    records = records[-_limit(arguments, 100, 400) :]
    return [
        {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(r["time"])),
            "level": r["level"],
            "logger": r["name"],
            "message": r["message"],
        }
        for r in records
    ]


@tool(
    "settings",
    "Current configuration. Secrets are never shown, only whether they are "
    "set. Pass 'prefix' (for example 'feature.', 'msg.', 'channels.', 'slack.') "
    "to narrow it, and 'changed_only' to see just what differs from the defaults.",
    {
        "prefix": {"type": "string"},
        "changed_only": {"type": "boolean", "default": False},
    },
)
async def settings_tool(arguments: dict[str, Any]) -> Any:
    prefix = arguments.get("prefix") if isinstance(arguments.get("prefix"), str) else ""
    out: dict[str, Any] = {}
    for key, defn in REGISTRY.items():
        if not key.startswith(prefix or ""):
            continue
        if key == "system.mcp_token_hash":
            continue
        value = settings.get(key)
        if arguments.get("changed_only") and value == defn.default:
            continue
        out[key] = ("(set)" if value else "(not set)") if defn.secret else value
    return out


@tool(
    "history",
    "Recent configuration changes: what changed, old and new value (secrets "
    "redacted), who and when. Newest first. Useful for 'it worked until...'.",
    {
        "key_contains": {"type": "string"},
        "limit": {"type": "integer", "default": 30, "maximum": 200},
    },
)
async def history(arguments: dict[str, Any]) -> Any:
    from nephthys.database.tables import ConfigChange

    query = ConfigChange.select(
        *ConfigChange.all_columns(), ConfigChange.user.slack_id.as_alias("by")
    )
    needle = arguments.get("key_contains")
    if isinstance(needle, str) and needle:
        query = query.where(ConfigChange.key.ilike(f"%{needle[:100]}%"))
    rows = named(
        ConfigChange,
        await query.order_by(ConfigChange.id, ascending=False).limit(
            _limit(arguments, 30, 200)
        ),
    )
    return [
        {
            "key": r["key"],
            "old": r["old_value"],
            "new": r["new_value"],
            "by": r.get("by") or "system",
            "source": r["source"],
            "when": _stamp(r["created_at"]),
        }
        for r in rows
        if r["key"] != "system.mcp_token_hash"
    ]


@tool(
    "slack_check",
    "Ask Slack about this bot right now: is the token valid, which permission "
    "scopes are missing compared with the generated manifest, and is the bot a "
    "member of each configured channel. Use when the bot is silent.",
)
async def slack_check(arguments: dict[str, Any]) -> Any:
    from nephthys.slack_manifest import BOT_SCOPES
    from nephthys.slack_manifest import current_manifest
    from nephthys.slack_manifest import manifest_hash

    result: dict[str, Any] = {"channels": {}}
    try:
        response = await env.slack_client.auth_test()
        granted = set((response.headers.get("x-oauth-scopes") or "").split(","))
        result["token"] = "valid"
        result["workspace"] = response.get("team")
        result["missing_scopes"] = (
            sorted(set(BOT_SCOPES) - granted) if granted - {""} else "unknown"
        )
    except Exception as e:
        result["token"] = runtime.describe_slack_error(e)
        return result
    for key in (
        "channels.help",
        "channels.tickets",
        "channels.team",
        "channels.heartbeat",
    ):
        channel = settings.get(key)
        if not channel:
            result["channels"][key] = "not set"
            continue
        try:
            info = (await env.slack_client.conversations_info(channel=channel)).get(
                "channel"
            ) or {}
            result["channels"][key] = {
                "id": channel,
                "name": info.get("name"),
                "bot_is_member": bool(info.get("is_member")),
                "archived": bool(info.get("is_archived")),
                "private": bool(info.get("is_private")),
            }
        except Exception as e:
            result["channels"][key] = {
                "id": channel,
                "error": runtime.describe_slack_error(e),
            }
    result["manifest_up_to_date"] = settings.get(
        "system.manifest_hash"
    ) == manifest_hash(current_manifest())
    return result


@tool(
    "recent_tickets",
    "The most recent tickets with status, title and timestamps (no message "
    "text). Use to see whether questions are being picked up and answered.",
    {"limit": {"type": "integer", "default": 15, "maximum": 100}},
)
async def recent_tickets(arguments: dict[str, Any]) -> Any:
    from nephthys.database.tables import Ticket

    rows = (
        await Ticket.objects()
        .order_by(Ticket.id, ascending=False)
        .limit(_limit(arguments, 15, 100))
    )
    return [
        {
            "id": t.id,
            "status": str(getattr(t.status, "value", t.status)),
            "title": t.title,
            "msg_ts": t.msg_ts,
            "created_at": _stamp(t.created_at),
            "first_reply_at": _stamp(t.first_reply_at),
            "closed_at": _stamp(t.closed_at),
        }
        for t in rows
    ]


@tool(
    "faq",
    "Where the FAQ is read from, how the last read of each source went, how "
    "many questions are loaded and the first few. Pass refresh=true to re-read "
    "it now.",
    {"refresh": {"type": "boolean", "default": False}},
)
async def faq_tool(arguments: dict[str, Any]) -> Any:
    from nephthys.utils import faq

    if arguments.get("refresh"):
        await faq.refresh_faq_entries()
    return {
        "matching_enabled": settings.get("feature.faq_matching"),
        "canvas_id": settings.get("faq.canvas_id") or None,
        "web_page": settings.get("faq.source_url") or None,
        "last_read": dict(faq.last_refresh),
        "questions_loaded": len(faq.faq_entries),
        "sample": [
            {"question": e.question, "link": faq.faq_section_url(e)}
            for e in faq.faq_entries[:8]
        ],
    }


@tool(
    "passthrough_log",
    "Recent Slack requests forwarded to the passthrough URL, with the HTTP "
    "status or error and how long the owner's server took.",
    {"limit": {"type": "integer", "default": 30, "maximum": 200}},
)
async def passthrough_log(arguments: dict[str, Any]) -> Any:
    from nephthys.database.tables import PassthroughLog

    rows = named(
        PassthroughLog,
        await PassthroughLog.select()
        .order_by(PassthroughLog.id, ascending=False)
        .limit(_limit(arguments, 30, 200)),
    )
    return {
        "enabled": settings.get("feature.passthrough"),
        "url_set": bool(settings.get("passthrough.url")),
        "requests": [
            {
                "kind": r["kind"],
                "what": r["identifier"],
                "status": r["status"],
                "error": r["error"],
                "ms": r["duration_ms"],
                "when": _stamp(r["created_at"]),
            }
            for r in rows
        ],
    }


@tool(
    "reconnect_slack",
    "Reconnect to Slack with the stored credentials and report the result. "
    "Safe to run: it changes no settings.",
)
async def reconnect_slack(arguments: dict[str, Any]) -> Any:
    await runtime.connect(announce=False)
    return {
        "state": runtime.state.get("slack"),
        "error": runtime.state.get("slack_error"),
    }


# ---------------------------------------------------------------- writing
WRITE_OFF = (
    "Changing settings from here is switched off. An admin can switch on "
    "'Let AI tools change settings' under Features in the bot's web UI."
)


def _refusal(key: Any) -> str | None:
    """Why this setting may not be changed from here, or None if it may."""
    defn = REGISTRY.get(key) if isinstance(key, str) else None
    if defn is None:
        return "Unknown setting"
    if SECTIONS[defn.section].hidden:
        return "Internal setting, not changeable"
    if defn.secret:
        return "Secrets can only be changed in the web UI"
    return None


def _shown(keys: set[str]) -> dict[str, Any]:
    return {key: settings.get(key) for key in sorted(keys)}


@tool(
    "set_settings",
    "Change one or more settings. Either all are stored or none. Keys are the "
    "ones the `settings` tool lists; read the current value there first. Values "
    "are validated, and a rejected value comes back with the reason. Secrets and "
    "internal settings cannot be changed here. Every change is recorded in "
    "History (source 'mcp') and can be rolled back in the web UI. Only works "
    "when an admin has switched on 'Let AI tools change settings'.",
    {
        "values": {
            "type": "object",
            "description": "Setting key to new value, for example "
            '{"stale.days": 10, "feature.faq_matching": false}.',
        }
    },
)
async def set_settings(arguments: dict[str, Any]) -> Any:
    if not settings.get("feature.mcp_write"):
        return {"ok": False, "error": WRITE_OFF}
    values = arguments.get("values")
    if not isinstance(values, dict) or not values:
        return {"ok": False, "error": "Pass 'values': an object of key to new value."}
    errors = {str(k): r for k in values if (r := _refusal(k))}
    if errors:
        return {"ok": False, "errors": errors}
    changes: dict[str, Any] = {}
    for key, value in values.items():
        if REGISTRY[key].type == "json" and not isinstance(value, dict):
            return {"ok": False, "errors": {key: "Must be a JSON object"}}
        changes[key] = value
    try:
        changed = await settings.set_many(changes, user_id=None, source="mcp")
    except SettingsInvalid as e:
        return {"ok": False, "errors": e.errors}
    return {"ok": True, "changed": _shown(changed)}


@tool(
    "reset_settings",
    "Put settings back to their defaults. Same limits as `set_settings`.",
    {"keys": {"type": "array", "items": {"type": "string"}}},
)
async def reset_settings(arguments: dict[str, Any]) -> Any:
    if not settings.get("feature.mcp_write"):
        return {"ok": False, "error": WRITE_OFF}
    keys = arguments.get("keys")
    if not isinstance(keys, list) or not keys:
        return {"ok": False, "error": "Pass 'keys': a list of setting keys."}
    errors = {str(k): r for k in keys if (r := _refusal(k))}
    if errors:
        return {"ok": False, "errors": errors}
    changed = await settings.reset(keys, user_id=None, source="mcp")
    return {"ok": True, "reset": _shown(changed)}


# ---------------------------------------------------------------- protocol
def _result(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


async def _handle(message: Any) -> dict[str, Any] | None:
    """Answer one JSON-RPC message. Notifications get no answer."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, -32600, "Not a JSON-RPC 2.0 message")
    method = message.get("method")
    request_id = message.get("id")
    raw_params = message.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
    if "id" not in message:
        return None  # a notification, e.g. notifications/initialized

    if method == "initialize":
        wanted = params.get("protocolVersion")
        return _result(
            request_id,
            {
                "protocolVersion": wanted
                if wanted in PROTOCOL_VERSIONS
                else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "nephthys", "version": "1"},
                "instructions": (
                    f"Debug access to the Nephthys Slack help bot '{settings.get('general.app_title')}'. "
                    "Call `status` first, then `logs` with level='problems'. "
                    + (
                        "Settings can be changed with `set_settings` and `reset_settings` "
                        "(not secrets); say what you changed."
                        if settings.get("feature.mcp_write")
                        else "Settings can be read but not changed here: an admin first has to "
                        "switch on 'Let AI tools change settings' under Features in the bot's "
                        "web UI."
                    )
                ),
            },
        )
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(
            request_id,
            {
                "tools": [
                    {"name": name, "description": description, "inputSchema": schema}
                    for name, (description, schema, _fn) in TOOLS.items()
                ]
            },
        )
    if method == "tools/call":
        name = params.get("name")
        raw_arguments = params.get("arguments")
        arguments: dict[str, Any] = (
            raw_arguments if isinstance(raw_arguments, dict) else {}
        )
        if name not in TOOLS:
            return _error(request_id, -32602, f"Unknown tool: {name}")
        try:
            output = await TOOLS[name][2](arguments)
            text = json.dumps(output, indent=1, default=str)
            return _result(request_id, {"content": [{"type": "text", "text": text}]})
        except Exception as e:
            logging.exception(f"MCP tool {name} failed")
            return _result(
                request_id,
                {
                    "content": [{"type": "text", "text": f"The tool failed: {e}"}],
                    "isError": True,
                },
            )
    return _error(request_id, -32601, f"Method not found: {method}")


async def endpoint(req: Request) -> Response:
    if legacy_mode() or not settings.get("feature.mcp"):
        return Response(
            "Debug access is switched off on this instance.", status_code=404
        )
    if not _authorized(req):
        return JSONResponse(
            {"error": "unauthorized"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    if req.method != "POST":
        # No server-initiated stream is offered
        return Response(status_code=405, headers={"Allow": "POST"})
    body = await req.body()
    if len(body) > MAX_BODY:
        return JSONResponse(_error(None, -32600, "Request too large"), status_code=413)
    try:
        message = json.loads(body)
    except ValueError:
        return JSONResponse(_error(None, -32700, "Parse error"), status_code=400)

    if isinstance(message, list):
        answers = [a for a in [await _handle(m) for m in message[:50]] if a is not None]
        return JSONResponse(answers) if answers else Response(status_code=202)
    answer = await _handle(message)
    return JSONResponse(answer) if answer is not None else Response(status_code=202)
