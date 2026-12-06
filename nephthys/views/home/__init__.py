from enum import Enum

from nephthys.config.store import settings


class AppHomeView(Enum):
    id: str
    label: str

    DASHBOARD = "dashboard", "Dashboard"
    ASSIGNED_TICKETS = "assigned-tickets", "Assigned Tickets"
    TEAM_TAGS = "team-tags", "Team Tags"
    CATEGORY_TAGS = "category-tags", "Category Tags"
    MY_STATS = "my-stats", "My Stats"
    MACROS = "macros", "Macros"

    def __new__(cls, id: str, label: str):
        member = object.__new__(cls)
        member._value_ = id
        member.id = id
        member.label = label
        return member


def enabled_views() -> list[AppHomeView]:
    """The tabs to show, in the configured order."""
    by_id = {view.id: view for view in AppHomeView}
    order = [by_id[i] for i in settings.get("home.tab_order").split() if i in by_id]
    order += [view for view in AppHomeView if view not in order]
    return [v for v in order if settings.get(f"home.tab.{v.id}.enabled")]


def default_view() -> AppHomeView:
    """The first enabled tab. With every tab switched off, the dashboard."""
    views = enabled_views()
    return views[0] if views else AppHomeView.DASHBOARD


def view_label(view: AppHomeView) -> str:
    return settings.get(f"home.tab.{view.id}.label") or view.label


def settings_url() -> str | None:
    """Address of the web UI, when there is one to link to."""
    base = settings.get("system.base_url")
    return f"{base}/admin" if base and not settings.read_only else None


def manage_in_slack() -> bool:
    """Whether macros and category tags may be edited from the App Home."""
    return settings.read_only or settings.get("home.manage_in_slack")
