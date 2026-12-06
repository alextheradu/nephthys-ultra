from datetime import datetime
from datetime import timedelta

from blockkit import Header
from blockkit import Section
from blockkit import Text

from nephthys.utils.env import env
from nephthys.utils.stats import calculate_daily_stats
from nephthys.utils.stats import calculate_overall_stats
from nephthys.utils.stats import leaderboard_name


def fit_lines(lines: list[str], limit: int = 1900) -> str:
    """Joins ranked lines, stopping before the section field's 2000 char cap."""
    out, size = [], 0
    for line in lines:
        size += len(line) + 1
        if size > limit:
            break
        out.append(line)
    return "\n".join(out)


async def get_leaderboard_components():
    stats = await calculate_overall_stats()
    overall_leaderboard_lines = [
        f"{i + 1}. {leaderboard_name(entry)} - {entry['count']} closed"
        for i, entry in enumerate(stats.helpers_leaderboard)
    ]
    if not overall_leaderboard_lines:
        overall_leaderboard_str = "_No one's on the board yet!_"
    else:
        overall_leaderboard_str = fit_lines(overall_leaderboard_lines)

    now = datetime.now().astimezone()
    prev_day_start = now - timedelta(days=1)
    prev_day = await calculate_daily_stats(prev_day_start, now)

    prev_day_leaderboard_lines = [
        f"{i + 1}. {leaderboard_name(entry)} - {entry['count']} closed"
        for i, entry in enumerate(prev_day.helpers_leaderboard)
    ]
    if not prev_day_leaderboard_lines:
        prev_day_leaderboard_str = "_No one's on the board yet!_"
    else:
        prev_day_leaderboard_str = fit_lines(prev_day_leaderboard_lines)

    avg_hang_time_str = (
        f"{stats.mean_hang_time_minutes_unresolved:.2f} minutes"
        if stats.mean_hang_time_minutes_unresolved is not None
        else "No hang time data available"
    )
    avg_prev_day_hang_time_str = (
        f"{prev_day.mean_hang_time_minutes_unresolved:.2f} minutes"
        if prev_day.mean_hang_time_minutes_unresolved is not None
        else "No hang time data available"
    )

    return [
        Section()
        .add_field(
            Text(
                f"*Total Tickets*\nTotal: {stats.tickets_total}, "
                f"Open: {stats.tickets_open}, "
                f"In Progress: {stats.tickets_in_progress}, "
                f"Closed: {stats.tickets_closed}\n"
                f"Hang time: {avg_hang_time_str}",
            )
        )
        .add_field(
            Text(
                f"*Past 24 Hours*\nTotal: {prev_day.new_tickets_total}, "
                f"Open: {prev_day.new_tickets_still_open}, "
                f"In Progress: {prev_day.assigned_today_in_progress}, "
                f"Closed: {prev_day.closed_today}, "
                f"Closed Today: {prev_day.closed_today_from_today}\n"
                f"Hang time: {avg_prev_day_hang_time_str}",
            )
        ),
        Header(str(env.transcript.home_leaderboard_heading)[:150]),
        Section()
        .add_field(Text(f"*Overall*\n{overall_leaderboard_str}"))
        .add_field(Text(f"*Past 24 hours*\n{prev_day_leaderboard_str}")),
    ]
