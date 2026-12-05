# The bot's logo: uploaded in the web UI, kept in the database, served at
# /assets/logo, shown in the web UI and used as the picture on the bot's Slack
# messages.
import time
from typing import Any

from slack_sdk.web.async_client import AsyncWebClient

from nephthys.config.store import settings

MAX_BYTES = 1024 * 1024
# Slack only accepts PNG, JPEG and GIF for message pictures
SIGNATURES = {
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF87a": "image/gif",
    b"GIF89a": "image/gif",
}
_cache: dict[str, tuple[str, bytes]] = {}


class LogoError(Exception):
    """The uploaded file cannot be used. The message is shown to the user."""


def sniff(data: bytes) -> str | None:
    """The image type, judged by the file's first bytes rather than its name."""
    for signature, content_type in SIGNATURES.items():
        if data.startswith(signature):
            return content_type
    return None


def logo_path() -> str | None:
    """Path of the logo on this site, or None when there is none."""
    version = settings.get("system.logo_version")
    return f"/assets/logo?v={version}" if version else None


def logo_url() -> str | None:
    """Public address of the logo, for Slack to fetch."""
    path = logo_path()
    base = settings.get("system.base_url")
    return f"{base}{path}" if path and base else None


async def save_logo(data: bytes, *, user_id: int | None) -> None:
    from nephthys.database.tables import Asset

    if not data:
        raise LogoError("Choose an image first.")
    if len(data) > MAX_BYTES:
        raise LogoError("That image is too big. Use one under 1 MB.")
    content_type = sniff(data)
    if content_type is None:
        raise LogoError("Use a PNG, JPEG or GIF image.")
    await Asset.raw(
        'INSERT INTO "Asset" ("name", "contentType", "data", "updatedAt") '
        "VALUES ('logo', {}, {}, now()) "
        'ON CONFLICT ("name") DO UPDATE SET "contentType" = EXCLUDED."contentType", '
        '"data" = EXCLUDED."data", "updatedAt" = now()',
        content_type,
        data,
    )
    _cache.clear()
    await settings.set_many(
        {"system.logo_version": str(int(time.time()))}, user_id=user_id, source="ui"
    )


async def remove_logo(*, user_id: int | None) -> None:
    from nephthys.database.tables import Asset

    await Asset.delete().where(Asset.name == "logo")
    _cache.clear()
    await settings.set_many({"system.logo_version": ""}, user_id=user_id, source="ui")


async def load_logo() -> tuple[str, bytes] | None:
    """(content type, bytes) of the logo, cached in memory per version."""
    from nephthys.database.tables import Asset

    version = settings.get("system.logo_version")
    if not version:
        return None
    if version not in _cache:
        row = await Asset.objects().where(Asset.name == "logo").first()
        if not row:
            return None
        _cache.clear()
        _cache[version] = (row.content_type, bytes(row.data))
    return _cache[version]


class BrandedWebClient(AsyncWebClient):
    """A Slack client that puts the uploaded logo on the bot's messages.

    Messages that already choose their own picture or name (macros posted in a
    helper's name, forwarded messages) are left alone."""

    def _branded(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        if not settings.get("general.logo_on_messages"):
            return kwargs
        if any(kwargs.get(k) for k in ("icon_url", "icon_emoji", "username", "token")):
            return kwargs
        url = logo_url()
        return {**kwargs, "icon_url": url} if url else kwargs

    async def chat_postMessage(self, **kwargs: Any):  # type: ignore[override]
        return await super().chat_postMessage(**self._branded(kwargs))

    async def chat_postEphemeral(self, **kwargs: Any):  # type: ignore[override]
        return await super().chat_postEphemeral(**self._branded(kwargs))
