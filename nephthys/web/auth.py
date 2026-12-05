# Signing in to the web UI with Sign in with Slack.
import logging
import secrets

from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.responses import Response

from nephthys import runtime
from nephthys.config.legacy import legacy_mode
from nephthys.config.store import settings
from nephthys.database.tables import User
from nephthys.web import slack_provision
from nephthys.web.core import current_user
from nephthys.web.core import has_role
from nephthys.web.core import render


def public_url(req: Request, path: str) -> str:
    """An absolute URL to this site, preferring the address stored at setup."""
    base = settings.get("system.base_url") or str(req.base_url).rstrip("/")
    return f"{base}{path}"


def safe_next(target: str | None) -> str:
    """Only ever redirect to a path on this site."""
    if (
        target
        and target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
    ):
        return target
    return "/admin"


def sign_in_ready() -> bool:
    return bool(settings.get("slack.client_id") and settings.get("slack.client_secret"))


async def login(req: Request) -> Response:
    if legacy_mode():
        return Response("The web UI is off on this instance.", status_code=404)
    user = await current_user(req)
    next_path = safe_next(req.query_params.get("next"))
    if user:
        return RedirectResponse(next_path, status_code=303)
    if not sign_in_ready():
        return render(req, "web/login.jinja", ready=False)
    if req.query_params.get("go") != "1":
        return render(req, "web/login.jinja", ready=True, next=next_path)
    state = secrets.token_urlsafe(24)
    req.session["oauth_state"] = state
    req.session["oauth_next"] = next_path
    return RedirectResponse(
        slack_provision.sign_in_url(
            public_url(req, "/oauth/callback"), state, secrets.token_urlsafe(16)
        ),
        status_code=303,
    )


async def oauth_callback(req: Request) -> Response:
    if legacy_mode():
        return Response("The web UI is off on this instance.", status_code=404)
    expected = req.session.pop("oauth_state", None)
    next_path = safe_next(req.session.pop("oauth_next", None))
    if req.query_params.get("error"):
        return render(
            req,
            "web/login.jinja",
            ready=sign_in_ready(),
            error="Slack sign-in was cancelled.",
            status_code=400,
        )
    code = req.query_params.get("code")
    state = req.query_params.get("state")
    if (
        not code
        or not expected
        or not state
        or not secrets.compare_digest(state, expected)
    ):
        return render(
            req,
            "web/login.jinja",
            ready=sign_in_ready(),
            error="That sign-in link expired. Try again.",
            status_code=400,
        )
    try:
        identity = await slack_provision.sign_in_identity(
            code, public_url(req, "/oauth/callback")
        )
    except slack_provision.SlackSetupError as e:
        return render(
            req, "web/login.jinja", ready=sign_in_ready(), error=str(e), status_code=400
        )

    team_id = await runtime.team_id()
    slack_id = identity["user_id"]
    if team_id and identity["team_id"] and identity["team_id"] != team_id:
        logging.warning(f"Rejected sign-in from another workspace slack_id={slack_id}")
        return render(
            req,
            "web/login.jinja",
            ready=True,
            error="That Slack account is in a different workspace from this bot.",
            status_code=403,
        )
    user = await User.objects().get_or_create(
        User.slack_id == slack_id, defaults={User.username: identity["name"] or None}
    )
    if not team_id and not has_role(user, "helper"):
        # The bot is not connected, so the workspace cannot be checked: only let
        # in people who already have a role.
        return render(
            req,
            "web/login.jinja",
            ready=True,
            error="The bot is not connected to Slack right now, so only existing helpers can sign in.",
            status_code=403,
        )

    # Finishing setup: the person who ran the wizard becomes the first admin
    from nephthys.web.setup import unlocked

    from nephthys.web.setup import wizard_step

    if (
        unlocked(req)
        and not settings.get("setup.complete")
        and wizard_step() == "/setup/finish"
    ):
        from nephthys.web.setup import complete_setup

        await complete_setup(slack_id)
        user = await User.objects().get_or_create(User.slack_id == slack_id)
        next_path = "/admin"

    csrf = req.session.get("csrf")
    req.session.clear()
    if csrf:
        req.session["csrf"] = csrf
    req.session["user_id"] = user.id
    req.session["slack_id"] = slack_id
    logging.info(f"User signed in slack_id={slack_id} user_id={user.id}")
    if not has_role(user, "helper") and next_path.startswith("/admin"):
        next_path = "/lobby"
    return RedirectResponse(next_path, status_code=303)


async def logout(req: Request) -> Response:
    if "session" in req.scope:
        req.session.clear()
    return RedirectResponse("/login", status_code=303)
