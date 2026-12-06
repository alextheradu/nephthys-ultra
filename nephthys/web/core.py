# Shared pieces of the web UI: templates, the signed-in user, role checks and
# CSRF protection.
import functools
import hmac
import json
import secrets
from typing import Any
from typing import Awaitable
from typing import Callable
from urllib.parse import quote

import jinja2
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import RedirectResponse
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from nephthys.config.legacy import legacy_mode
from nephthys.config.logo import logo_path
from nephthys.config.store import settings
from nephthys.database.tables import User
from nephthys.utils.env import TEMPLATES_DIR

jinja_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(TEMPLATES_DIR),
    autoescape=jinja2.select_autoescape(["html", "jinja"]),
)
jinja_env.filters["tojson_safe"] = lambda value: jinja2.utils.htmlsafe_json_dumps(value)
templates = Jinja2Templates(env=jinja_env)

ROLES = {"member": 0, "helper": 1, "admin": 2}

# (path, label, least role that may see it)
NAV: list[tuple[str, str, str]] = [
    ("/admin", "Overview", "helper"),
    ("/admin/s/messages", "Messages", "helper"),
    ("/admin/macros", "Macros", "helper"),
    ("/admin/tags", "Tags", "helper"),
    ("/admin/s/home", "App Home", "helper"),
    ("/admin/s/features", "Features", "admin"),
    ("/admin/s/ai", "AI", "admin"),
    ("/admin/s/channels", "Channels", "admin"),
    ("/admin/s/slack", "Slack app", "admin"),
    ("/admin/s/passthrough", "Passthrough", "admin"),
    ("/admin/s/integrations", "Integrations", "admin"),
    ("/admin/users", "Users", "admin"),
    ("/admin/export", "Export", "admin"),
    ("/admin/import", "Import", "admin"),
    ("/admin/history", "History", "helper"),
    ("/admin/status", "Status", "admin"),
]


def role_of(user: User | None) -> str | None:
    if user is None:
        return None
    if user.admin:
        return "admin"
    if user.helper:
        return "helper"
    return "member"


def has_role(user: User | None, needed: str) -> bool:
    role = role_of(user)
    return role is not None and ROLES[role] >= ROLES[needed]


async def current_user(req: Request) -> User | None:
    if "session" not in req.scope:
        return None
    user_id = req.session.get("user_id")
    if not user_id:
        return None
    user = await User.objects().get(User.id == user_id)
    if not user:
        req.session.clear()
    return user


def csrf_token(req: Request) -> str:
    token = req.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        req.session["csrf"] = token
    return token


async def csrf_ok(req: Request) -> bool:
    expected = req.session.get("csrf")
    if not expected:
        return False
    sent = req.headers.get("x-csrf-token")
    if sent is None:
        content_type = req.headers.get("content-type", "")
        if "form" in content_type:
            form = await req.form()
            value = form.get("_csrf")
            sent = value if isinstance(value, str) else None
    return bool(sent) and hmac.compare_digest(sent, expected)


def wants_json(req: Request) -> bool:
    return "application/json" in req.headers.get(
        "accept", ""
    ) or "application/json" in req.headers.get("content-type", "")


def render(
    req: Request,
    template: str,
    user: User | None = None,
    status_code: int = 200,
    **ctx: Any,
) -> Response:
    role = role_of(user)
    context = {
        "user": user,
        "role": role,
        "app_title": settings.get("general.app_title"),
        "nav": [
            (path, label)
            for path, label, needed in NAV
            if role and ROLES[role] >= ROLES[needed]
        ],
        "path": req.url.path,
        "csrf": csrf_token(req) if "session" in req.scope else "",
        "paused": settings.get("bot.paused"),
        "logo": logo_path(),
        "search_index": search_index(role),
        **ctx,
    }
    return templates.TemplateResponse(
        req, template, context=context, status_code=status_code
    )


def search_index(role: str | None) -> list[dict[str, str]]:
    """Every setting the person may see, for the search box in the top bar."""
    from nephthys.config.registry import REGISTRY
    from nephthys.config.registry import SECTIONS

    if role not in ("helper", "admin"):
        return []
    index = []
    for key, defn in REGISTRY.items():
        section = SECTIONS[defn.section]
        if section.hidden or (section.admin_only and role != "admin"):
            continue
        page_id = "features" if section.page == "settings" else section.page
        url = "/admin/macros" if page_id == "macros" else f"/admin/s/{page_id}"
        index.append(
            {
                "label": defn.label,
                "where": section.title,
                "url": f"{url}#f-{key}",
                "help": defn.help,
            }
        )
    return index


def error_page(
    req: Request, user: User | None, status: int, title: str, message: str
) -> Response:
    if wants_json(req):
        return JSONResponse({"ok": False, "error": message}, status_code=status)
    return render(
        req, "web/error.jinja", user, status_code=status, title=title, message=message
    )


Handler = Callable[[Request, User], Awaitable[Response]]


def page(
    role: str = "helper",
) -> Callable[[Handler], Callable[[Request], Awaitable[Response]]]:
    """Wraps a web UI endpoint: requires sign-in and a role, and checks the CSRF
    token on anything that changes state."""

    def decorator(handler: Handler):
        @functools.wraps(handler)
        async def wrapped(req: Request) -> Response:
            if legacy_mode():
                return Response(
                    "The web UI is off: this instance runs from environment variables.\n"
                    "Set SECRET_KEY and SETUP_PASSWORD, restart, then open /setup/repair.",
                    status_code=404,
                )
            if not settings.get("setup.complete"):
                return RedirectResponse("/setup", status_code=303)
            user = await current_user(req)
            if user is None:
                if wants_json(req):
                    return JSONResponse(
                        {"ok": False, "error": "You are signed out. Reload the page."},
                        status_code=401,
                    )
                return RedirectResponse(
                    f"/login?next={quote(req.url.path)}", status_code=303
                )
            if not has_role(user, role):
                needed = "an admin" if role == "admin" else "a helper"
                return error_page(
                    req,
                    user,
                    403,
                    "Not allowed",
                    f"You need to be {needed} to open this. Helpers are the members of "
                    "the team channel; it can take a few minutes after joining.",
                )
            if req.method not in ("GET", "HEAD") and not await csrf_ok(req):
                return error_page(
                    req, user, 403, "Session expired", "Reload the page and try again."
                )
            return await handler(req, user)

        return wrapped

    return decorator


async def json_body(req: Request) -> dict[str, Any]:
    try:
        data = json.loads(await req.body())
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def ok(**extra: Any) -> JSONResponse:
    return JSONResponse({"ok": True, **extra})


def fail(message: str, status: int = 400, **extra: Any) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message, **extra}, status_code=status)
