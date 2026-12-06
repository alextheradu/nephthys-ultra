# Builds the Slack app manifest for this instance.
#
# The manifest generated here is the single source of truth for the scopes,
# events, shortcuts and URLs the bot needs. The setup wizard shows it (or
# creates the Slack app from it), and the Status page compares it with what the
# app was last given.
import copy
import hashlib
import json
from typing import Any

from nephthys.actions.message_shortcuts import DELETE_SHORTCUT
from nephthys.actions.message_shortcuts import EDIT_SHORTCUT

BOT_SCOPES = [
    "channels:history",
    "channels:join",
    "channels:read",
    "chat:write",
    "chat:write.customize",
    "chat:write.public",
    "commands",
    "files:write",
    "groups:history",
    "groups:read",
    "groups:write",
    "metadata.message:read",
    "reactions:read",
    "reactions:write",
    "users:read",
]
USER_SCOPES = [
    "bookmarks:read",
    "channels:read",
    "chat:write",
    "files:read",
    "search:read",
    "users:read",
]
# Must match FORWARD_EVENT_TYPE in nephthys/macros/forward.py
FORWARD_EVENT_TYPE = "nephthys_plus_forward"
BOT_EVENTS = [
    "app_home_opened",
    "member_joined_channel",
    "member_left_channel",
    "message.channels",
    "message.groups",
    "message_metadata_posted",
]


def deep_merge(base: Any, extra: Any) -> Any:
    """Merge `extra` into `base`: dicts recursively, lists as a union, anything
    else replaced."""
    if isinstance(base, dict) and isinstance(extra, dict):
        merged = dict(base)
        for key, value in extra.items():
            merged[key] = deep_merge(base[key], value) if key in base else value
        return merged
    if isinstance(base, list) and isinstance(extra, list):
        merged_list = list(base)
        for item in extra:
            if item not in merged_list:
                merged_list.append(item)
        return merged_list
    return copy.deepcopy(extra)


def build_manifest(
    base_url: str,
    name: str,
    extra: dict[str, Any] | None = None,
    socket_mode: bool = False,
) -> dict[str, Any]:
    base_url = base_url.rstrip("/")
    events_url = f"{base_url}/slack/events"
    name = (name or "Nephthys")[:35]
    manifest: dict[str, Any] = {
        "display_information": {
            "name": name,
            "description": "Keeps a help channel running smoothly",
            "background_color": "#c47600",
        },
        "features": {
            "app_home": {
                "home_tab_enabled": True,
                "messages_tab_enabled": True,
                "messages_tab_read_only_enabled": True,
            },
            "bot_user": {"display_name": name, "always_online": False},
            "shortcuts": [
                {
                    "name": "Edit bot message",
                    "type": "message",
                    "callback_id": EDIT_SHORTCUT,
                    "description": "Edit a message this bot posted",
                },
                {
                    "name": "Delete bot message",
                    "type": "message",
                    "callback_id": DELETE_SHORTCUT,
                    "description": "Delete a message this bot posted",
                },
            ],
        },
        "oauth_config": {
            "redirect_urls": [
                f"{base_url}/oauth/callback",
                f"{base_url}/setup/slack/callback",
            ],
            "scopes": {"user": list(USER_SCOPES), "bot": list(BOT_SCOPES)},
        },
        "settings": {
            "event_subscriptions": {
                "request_url": events_url,
                "bot_events": list(BOT_EVENTS),
                # Slack requires this alongside message_metadata_posted. The
                # ?forward macro tags forwarded questions with this event
                # type; "*" accepts it from any app, so one instance can
                # forward into another's help channel.
                "metadata_subscriptions": [
                    {"app_id": "*", "event_type": FORWARD_EVENT_TYPE}
                ],
            },
            "interactivity": {
                "is_enabled": True,
                "request_url": events_url,
                "message_menu_options_url": events_url,
            },
            "org_deploy_enabled": False,
            "socket_mode_enabled": socket_mode,
            "token_rotation_enabled": False,
        },
    }
    if extra:
        manifest = deep_merge(manifest, extra)
    return manifest


class ManifestError(ValueError):
    """A pasted manifest that cannot be used. The message is shown to the person."""


MAX_PASTED_CHARS = 200_000
# Settings of an existing app that are left as they are, because the bot works
# either way. Everything else the generated manifest sets is required.
KEEP_EXISTING = {
    ("display_information", "description"),
    ("display_information", "background_color"),
    ("features", "bot_user", "always_online"),
    ("settings", "org_deploy_enabled"),
}
_MISSING: Any = object()


def parse_pasted_manifest(text: str) -> dict[str, Any]:
    """Read a manifest pasted from Slack's App Manifest page, as JSON or YAML."""
    text = text.strip()
    if not text:
        raise ManifestError("Paste your Slack app's current manifest first.")
    if len(text) > MAX_PASTED_CHARS:
        raise ManifestError("That is too long to be a Slack app manifest.")
    try:
        data = json.loads(text)
    except ValueError:
        import yaml

        try:
            data = yaml.safe_load(text)
        except (yaml.YAMLError, RecursionError):
            raise ManifestError(
                "That is not valid JSON or YAML. Copy the whole manifest from the "
                "Slack app's App Manifest page."
            ) from None
    if not isinstance(data, dict) or not data:
        raise ManifestError("That does not look like a Slack app manifest.")
    try:
        # YAML allows values JSON cannot hold, such as dates and non-text keys
        return json.loads(json.dumps(data))
    except (TypeError, ValueError, RecursionError):
        raise ManifestError("That does not look like a Slack app manifest.") from None


def _same_entry(a: Any, b: Any) -> bool:
    """Whether two list items are the same thing. Shortcuts are matched by their
    callback ID, so a renamed copy of one of the bot's shortcuts is not doubled."""
    if a == b:
        return True
    return (
        isinstance(a, dict)
        and isinstance(b, dict)
        and a.get("callback_id") is not None
        and a.get("callback_id") == b.get("callback_id")
    )


def merge_into_existing(
    existing: Any, required: Any, path: tuple[str, ...] = ()
) -> Any:
    """Add what the bot needs (`required`) to an `existing` manifest. Nothing is
    removed: keys the bot does not set are kept, lists only grow, and a value is
    replaced only where the bot needs a different one."""
    if isinstance(existing, dict) and isinstance(required, dict):
        merged = copy.deepcopy(existing)
        for key, value in required.items():
            if key in existing:
                merged[key] = merge_into_existing(existing[key], value, path + (key,))
            else:
                merged[key] = copy.deepcopy(value)
        return merged
    if isinstance(existing, list) and isinstance(required, list):
        merged_list = copy.deepcopy(existing)
        for item in required:
            if not any(_same_entry(item, have) for have in existing):
                merged_list.append(copy.deepcopy(item))
        return merged_list
    if path in KEEP_EXISTING and type(existing) is type(required):
        return copy.deepcopy(existing)
    return copy.deepcopy(required)


def manifest_extras(manifest: Any, generated: Any) -> Any:
    """The part of `manifest` that `generated` does not have, in the shape of the
    Extra manifest setting: deep_merge(generated, extras) holds everything in
    `manifest`. Returns _MISSING when there is nothing extra."""
    if isinstance(manifest, dict) and isinstance(generated, dict):
        extras = {}
        for key, value in manifest.items():
            if key not in generated:
                extras[key] = copy.deepcopy(value)
                continue
            inner = manifest_extras(value, generated[key])
            if inner is not _MISSING:
                extras[key] = inner
        return extras or _MISSING
    if isinstance(manifest, list) and isinstance(generated, list):
        added = [copy.deepcopy(item) for item in manifest if item not in generated]
        return added or _MISSING
    return _MISSING if manifest == generated else copy.deepcopy(manifest)


def extras_of(manifest: dict[str, Any], generated: dict[str, Any]) -> dict[str, Any]:
    extras = manifest_extras(manifest, generated)
    return {} if extras is _MISSING else extras


def diff_lines(
    before: dict[str, Any], after: dict[str, Any]
) -> tuple[list[dict[str, str]], list[str]]:
    """`after` as indented JSON, one entry per line, each marked with how it
    differs from `before`: "" (same), "added" or "replaced" (with the old value).
    Also a short list of the changes in words. The lines joined with newlines are
    exactly json.dumps(after, indent=2)."""
    lines: list[dict[str, str]] = []
    summary: list[str] = []

    def emit(text: str, mark: str, old: Any = _MISSING) -> None:
        line = {"text": text, "mark": mark}
        if old is not _MISSING:
            line["old"] = json.dumps(old)
        lines.append(line)

    def short(value: Any) -> str:
        if isinstance(value, dict):
            for key in ("name", "command", "callback_id", "event_type"):
                if isinstance(value.get(key), str):
                    return value[key]
        text = value if isinstance(value, str) else json.dumps(value)
        return text if len(text) <= 60 else text[:57] + "…"

    def walk(
        value: Any, old: Any, depth: int, prefix: str, comma: str, mark: str, where: str
    ) -> None:
        pad = "  " * depth
        inherited = mark == "added"
        if not inherited and old is _MISSING:
            mark = "added"
            summary.append(f"Added {where}")
        is_container = isinstance(value, (dict, list)) and bool(value)
        if not is_container:
            if mark != "added" and old != value:
                summary.append(f"Changed {where} from {short(old)} to {short(value)}")
                emit(pad + prefix + json.dumps(value) + comma, "replaced", old)
            else:
                emit(pad + prefix + json.dumps(value) + comma, mark)
            return
        opener, closer = ("{", "}") if isinstance(value, dict) else ("[", "]")
        if mark != "added" and type(old) is not type(value):
            # A different kind of value was there before: all of this is new
            summary.append(f"Changed {where}")
            emit(pad + prefix + opener, "replaced", old)
            mark, old = "added", _MISSING
        else:
            emit(pad + prefix + opener, mark)
        if isinstance(value, dict):
            for i, (key, child) in enumerate(value.items()):
                walk(
                    child,
                    old.get(key, _MISSING) if isinstance(old, dict) else _MISSING,
                    depth + 1,
                    json.dumps(key) + ": ",
                    "," if i < len(value) - 1 else "",
                    mark,
                    f"{where}.{key}" if where else key,
                )
        else:
            new_items = []
            for i, child in enumerate(value):
                is_new = mark != "added" and child not in old
                if is_new:
                    new_items.append(short(child))
                walk(
                    child,
                    child,
                    depth + 1,
                    "",
                    "," if i < len(value) - 1 else "",
                    "added" if is_new else mark,
                    where,
                )
            if new_items:
                summary.append(f"Added to {where}: {', '.join(new_items)}")
        emit(pad + closer + comma, mark)

    walk(after, before, 0, "", "", "", "")
    return lines, summary


def update_existing_manifest(text: str) -> dict[str, Any]:
    """Everything the web UI shows after a manifest is pasted: the updated
    manifest, what changed line by line, and the extras worth remembering."""
    from nephthys.config.store import settings

    existing = parse_pasted_manifest(text)
    merged = merge_into_existing(existing, current_manifest())
    lines, summary = diff_lines(existing, merged)
    plain = build_manifest(
        settings.get("system.base_url"),
        settings.get("general.app_title"),
        socket_mode=settings.get("slack.socket_mode"),
    )
    return {
        "manifest": merged,
        "text": json.dumps(merged, indent=2),
        "lines": lines,
        "summary": summary,
        "extras": extras_of(merged, plain),
    }


def manifest_hash(manifest: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[
        :16
    ]


def current_manifest() -> dict[str, Any]:
    from nephthys.config.store import settings

    extra = settings.get("slack.extra_manifest")
    return build_manifest(
        settings.get("system.base_url"),
        settings.get("general.app_title"),
        extra if isinstance(extra, dict) else None,
        socket_mode=settings.get("slack.socket_mode"),
    )
