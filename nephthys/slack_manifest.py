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
