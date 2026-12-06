from prometheus_client import CONTENT_TYPE_LATEST
from prometheus_client import generate_latest
from starlette.applications import Starlette
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.routing import Mount
from starlette.routing import Route
from starlette.staticfiles import StaticFiles
from starlette_exporter import PrometheusMiddleware

from nephthys.__main__ import main
from nephthys.api.auth import InvalidAPIKeyError
from nephthys.api.lobby.lobby import api_keys
from nephthys.api.lobby.lobby import create_api_key
from nephthys.api.lobby.lobby import delete_api_key
from nephthys.api.lobby.lobby import lobby
from nephthys.api.stats import stats
from nephthys.api.stats_range import stats_range
from nephthys.api.stats_v2 import stats_v2
from nephthys.api.ticket import ticket_info
from nephthys.api.tickets import tickets_list
from nephthys.api.user import user_stats
from nephthys.config import crypto
from nephthys.config.legacy import legacy_mode
from nephthys.config.store import secret_key
from nephthys.config.store import settings
from nephthys.utils.env import env
from nephthys.utils.env import STATIC_DIR
from nephthys.web import admin
from nephthys.web import auth
from nephthys.web import mcp
from nephthys.web import setup
from nephthys.web.slack_endpoint import slack_events


async def health(req: Request):
    """Liveness for the platform. An instance waiting for setup is healthy: it
    is serving the wizard. Slack trouble is reported but does not fail the check,
    or a bad token would get the container restarted in a loop."""
    try:
        from nephthys.database.tables import User

        await User.raw("SELECT 1")
        db_healthy = True
    except Exception:
        db_healthy = False

    from nephthys import runtime

    return JSONResponse(
        {
            "healthy": db_healthy,
            "slack": runtime.state["slack"] == "connected",
            "configured": env.configured,
            "database": db_healthy,
        },
        status_code=200 if db_healthy else 503,
    )


async def metrics(req: Request):
    """Prometheus metrics endpoint"""
    main_metrics: bytes = generate_latest()
    return Response(main_metrics, media_type=CONTENT_TYPE_LATEST)


async def root(req: Request):
    if legacy_mode():
        return Response(
            "Nephthys is running from environment variables. Set SECRET_KEY and "
            "SETUP_PASSWORD to manage it from the web UI."
        )
    if not settings.get("setup.complete"):
        return RedirectResponse(url="/setup", status_code=303)
    return RedirectResponse(url="/admin", status_code=303)


def api(endpoint):
    """Public API endpoints can be switched off in Features."""

    async def wrapped(req: Request):
        if not settings.get("feature.public_api"):
            return JSONResponse({"error": "api_disabled"}, status_code=404)
        return await endpoint(req)

    return wrapped


def lobby_page(endpoint):
    async def wrapped(req: Request):
        if legacy_mode() or not settings.get("feature.lobby"):
            return Response(
                "The lobby is switched off on this instance.", status_code=404
            )
        return await endpoint(req)

    return wrapped


async def invalid_api_key(req: Request, exc: Exception):
    return JSONResponse(
        {"error": "invalid_api_key"},
        status_code=401,
        headers={"WWW-Authenticate": "Bearer"},
    )


GET_POST = ["GET", "POST"]

app = Starlette(
    debug=env.environment == "development",
    exception_handlers={InvalidAPIKeyError: invalid_api_key},
    routes=[
        Route(path="/", endpoint=root, methods=["GET"]),
        Route(path="/slack/events", endpoint=slack_events, methods=["POST"]),
        Route(path="/api/stats", endpoint=api(stats), methods=["GET"]),
        Route(path="/api/stats/range", endpoint=api(stats_range), methods=["GET"]),
        Route(path="/api/stats_v2", endpoint=api(stats_v2), methods=["GET"]),
        Route(path="/api/user", endpoint=api(user_stats), methods=["GET"]),
        Route(path="/api/tickets", endpoint=api(tickets_list), methods=["GET"]),
        Route(path="/api/ticket", endpoint=api(ticket_info), methods=["GET"]),
        Route(path="/health", endpoint=health, methods=["GET"]),
        Route(path="/metrics", endpoint=metrics, methods=["GET"]),
        Mount("/public", app=StaticFiles(directory=STATIC_DIR), name="static"),
        # Sign-in
        Route(path="/login", endpoint=auth.login, methods=["GET"]),
        Route(path="/logout", endpoint=auth.logout, methods=["GET", "POST"]),
        Route(path="/oauth/callback", endpoint=auth.oauth_callback, methods=["GET"]),
        # Setup wizard and repair
        Route(path="/setup", endpoint=setup.unlock, methods=GET_POST),
        Route(path="/setup/slack", endpoint=setup.slack_step, methods=GET_POST),
        Route(
            path="/setup/slack/callback", endpoint=setup.slack_callback, methods=["GET"]
        ),
        Route(path="/setup/channels", endpoint=setup.channels_step, methods=GET_POST),
        Route(path="/setup/finish", endpoint=setup.finish_step, methods=GET_POST),
        Route(path="/setup/repair", endpoint=setup.repair, methods=GET_POST),
        Route(
            path="/setup/manifest/merge",
            endpoint=setup.manifest_merge,
            methods=["POST"],
        ),
        # Settings UI
        Route(path="/admin", endpoint=admin.overview, methods=["GET"]),
        Route(path="/admin/s/{page}", endpoint=admin.settings_page, methods=["GET"]),
        Route(path="/admin/save", endpoint=admin.save_settings, methods=["POST"]),
        Route(path="/admin/reset", endpoint=admin.reset_settings, methods=["POST"]),
        Route(
            path="/admin/test-message", endpoint=admin.test_message, methods=["POST"]
        ),
        Route(path="/admin/api/lookup", endpoint=admin.lookup, methods=["GET"]),
        Route(path="/admin/api/suggest", endpoint=admin.suggest, methods=["GET"]),
        Route(path="/admin/macros", endpoint=admin.macros_page, methods=["GET"]),
        Route(path="/admin/macros/save", endpoint=admin.macro_save, methods=["POST"]),
        Route(
            path="/admin/macros/delete", endpoint=admin.macro_delete, methods=["POST"]
        ),
        Route(
            path="/admin/macros/reorder", endpoint=admin.macro_reorder, methods=["POST"]
        ),
        Route(path="/admin/tags", endpoint=admin.tags_page, methods=["GET"]),
        Route(path="/admin/tags/save", endpoint=admin.tag_save, methods=["POST"]),
        Route(path="/admin/tags/delete", endpoint=admin.tag_delete, methods=["POST"]),
        Route(path="/admin/users", endpoint=admin.users_page, methods=["GET"]),
        Route(path="/admin/users/role", endpoint=admin.user_role, methods=["POST"]),
        Route(path="/admin/users/sync", endpoint=admin.users_sync, methods=["POST"]),
        Route(path="/admin/history", endpoint=admin.history_page, methods=["GET"]),
        Route(
            path="/admin/history/rollback", endpoint=admin.rollback, methods=["POST"]
        ),
        Route(path="/admin/export", endpoint=admin.export_page, methods=GET_POST),
        Route(path="/admin/import", endpoint=admin.import_page, methods=GET_POST),
        Route(path="/assets/logo", endpoint=admin.logo_file, methods=["GET"]),
        Route(path="/admin/logo", endpoint=admin.logo_upload, methods=["POST"]),
        Route(path="/admin/status", endpoint=admin.status_page, methods=["GET"]),
        Route(
            path="/admin/status/reconnect", endpoint=admin.reconnect, methods=["POST"]
        ),
        Route(path="/admin/ai/test", endpoint=admin.ai_test, methods=["POST"]),
        Route(path="/admin/faq/check", endpoint=admin.faq_check, methods=["POST"]),
        Route(path="/admin/mcp/token", endpoint=admin.mcp_token, methods=["POST"]),
        Route(path="/mcp", endpoint=mcp.endpoint, methods=["GET", "POST", "DELETE"]),
        Route(
            path="/admin/passthrough/test",
            endpoint=admin.passthrough_test,
            methods=["POST"],
        ),
        Route(
            path="/admin/slack/manifest", endpoint=admin.manifest_push, methods=["POST"]
        ),
        Route(
            path="/admin/slack/manifest/merge",
            endpoint=admin.manifest_merge,
            methods=["POST"],
        ),
        Route(path="/admin/backfill", endpoint=admin.backfill_action, methods=["POST"]),
        Route(
            path="/admin/backfill/status",
            endpoint=admin.backfill_status,
            methods=["GET"],
        ),
        # Lobby: API keys for any signed-in member of the workspace
        Route(path="/lobby", endpoint=lobby_page(lobby), methods=["GET"]),
        Route(path="/lobby/login", endpoint=auth.login, methods=["GET"]),
        Route(path="/lobby/logout", endpoint=auth.logout, methods=["GET"]),
        Route(path="/lobby/api_keys", endpoint=lobby_page(api_keys), methods=["GET"]),
        Route(
            path="/lobby/api_keys/create",
            endpoint=lobby_page(create_api_key),
            methods=["POST"],
        ),
        Route(
            path="/lobby/api_keys/{id}",
            endpoint=lobby_page(delete_api_key),
            methods=["DELETE"],
        ),
    ],
    lifespan=main,
)


class SecurityHeaders:
    """Headers for the HTML pages: no framing, no content sniffing, and a
    content security policy that only allows this site's own scripts."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers += [
                    (b"x-frame-options", b"DENY"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"same-origin"),
                    (
                        b"content-security-policy",
                        b"default-src 'self'; img-src 'self' data: https:; "
                        b"style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
                        b"base-uri 'none'; form-action 'self' https://slack.com",
                    ),
                ]
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(SecurityHeaders)

if not legacy_mode():
    # Sessions for the web UI, signed with a key derived from SECRET_KEY
    app.add_middleware(
        SessionMiddleware,
        secret_key=crypto.session_secret(secret_key() or ""),
        https_only=env.environment != "development",
        same_site="lax",
        max_age=7 * 86400,
    )

app.add_middleware(
    PrometheusMiddleware,
    app_name="nephthys",
    buckets=[
        0.001,
        0.01,
        0.025,
        0.05,
        0.1,
        0.25,
        0.5,
        0.75,
        1.0,
        1.5,
        2.5,
    ],
)
