# Talking to Slack about the app itself: creating it from a manifest, the
# install flow, and Sign in with Slack.
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from slack_sdk.web.async_client import AsyncWebClient

from nephthys.config.store import settings
from nephthys.slack_manifest import BOT_SCOPES
from nephthys.slack_manifest import USER_SCOPES


class SlackSetupError(Exception):
    """Slack refused something during setup. The message is shown to the user."""


def _explain(error: str) -> str:
    return {
        "invalid_auth": "Slack did not accept that token.",
        "not_authed": "Slack did not accept that token.",
        "token_expired": "That configuration token has expired (they last 12 hours). Generate a new one.",
        "invalid_manifest": "Slack rejected the manifest.",
        "not_allowed_token_type": "That is not an app configuration token.",
        "invalid_code": "The install link expired. Start the install again.",
        "bad_redirect_uri": "The Slack app's redirect URLs do not include this site. Update its manifest.",
        "invalid_client_id": "Slack does not know that client ID.",
        "bad_client_secret": "The client secret is wrong.",
    }.get(error, f"Slack said: {error}")


async def _call(client: AsyncWebClient, method: str, **params: Any) -> dict[str, Any]:
    try:
        response = await client.api_call(method, data=params)
    except Exception as e:
        error = getattr(getattr(e, "response", None), "get", lambda *_: None)("error")
        raise SlackSetupError(
            _explain(error) if error else f"Could not reach Slack: {e}"
        )
    return response.data if isinstance(response.data, dict) else {}


@dataclass
class CreatedApp:
    app_id: str
    client_id: str
    client_secret: str
    signing_secret: str


async def create_app(config_token: str, manifest: dict[str, Any]) -> CreatedApp:
    """Create the Slack app from a manifest, using an app configuration token."""
    data = await _call(
        AsyncWebClient(token=config_token),
        "apps.manifest.create",
        manifest=json.dumps(manifest),
    )
    credentials = data.get("credentials") or {}
    try:
        return CreatedApp(
            app_id=data["app_id"],
            client_id=credentials["client_id"],
            client_secret=credentials["client_secret"],
            signing_secret=credentials["signing_secret"],
        )
    except KeyError:
        raise SlackSetupError(
            "Slack created the app but did not return its credentials."
        )


async def update_app_manifest(manifest: dict[str, Any]) -> None:
    """Push the current manifest to the Slack app, using the stored refresh token."""
    refresh = settings.get("slack.config_refresh_token")
    app_id = settings.get("system.slack_app_id")
    if not refresh or not app_id:
        raise SlackSetupError(
            "No configuration refresh token or app ID is stored, so the manifest must be pasted by hand."
        )
    rotated = await _call(
        AsyncWebClient(), "tooling.tokens.rotate", refresh_token=refresh
    )
    token = rotated.get("token")
    if not token:
        raise SlackSetupError("Slack did not return a new configuration token.")
    # Refresh tokens are single-use: keep the replacement before doing anything else
    await settings.set_many(
        {"slack.config_refresh_token": rotated.get("refresh_token", "")},
        source="system",
    )
    await _call(
        AsyncWebClient(token=token),
        "apps.manifest.update",
        app_id=app_id,
        manifest=json.dumps(manifest),
    )


def install_url(redirect_uri: str, state: str) -> str:
    return "https://slack.com/oauth/v2/authorize?" + urlencode(
        {
            "client_id": settings.get("slack.client_id"),
            "scope": ",".join(BOT_SCOPES),
            "user_scope": ",".join(USER_SCOPES),
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )


async def exchange_install_code(code: str, redirect_uri: str) -> dict[str, str]:
    """Finish the install flow. Returns bot_token, user_token and the installer's ID."""
    data = await _call(
        AsyncWebClient(),
        "oauth.v2.access",
        client_id=settings.get("slack.client_id"),
        client_secret=settings.get("slack.client_secret"),
        code=code,
        redirect_uri=redirect_uri,
    )
    authed_user = data.get("authed_user") or {}
    if not data.get("access_token"):
        raise SlackSetupError("Slack did not return a bot token.")
    return {
        "bot_token": data["access_token"],
        "user_token": authed_user.get("access_token", ""),
        "user_id": authed_user.get("id", ""),
    }


def sign_in_url(redirect_uri: str, state: str, nonce: str) -> str:
    return "https://slack.com/openid/connect/authorize?" + urlencode(
        {
            "response_type": "code",
            "scope": "openid profile",
            "client_id": settings.get("slack.client_id"),
            "redirect_uri": redirect_uri,
            "state": state,
            "nonce": nonce,
        }
    )


async def sign_in_identity(code: str, redirect_uri: str) -> dict[str, str]:
    """Finish Sign in with Slack. Returns the person's user_id, team_id and name."""
    token = await _call(
        AsyncWebClient(),
        "openid.connect.token",
        client_id=settings.get("slack.client_id"),
        client_secret=settings.get("slack.client_secret"),
        code=code,
        redirect_uri=redirect_uri,
    )
    access_token = token.get("access_token")
    if not access_token:
        raise SlackSetupError("Slack did not complete the sign-in.")
    info = await _call(AsyncWebClient(token=access_token), "openid.connect.userInfo")
    user_id = info.get("https://slack.com/user_id") or info.get("sub")
    if not user_id:
        raise SlackSetupError("Slack did not say who signed in.")
    return {
        "user_id": user_id,
        "team_id": info.get("https://slack.com/team_id", ""),
        "name": info.get("name", ""),
    }
