from datetime import date, timedelta

CLOSED_PO_STATUSES = ("Received", "Cancelled")

# Leave as None to start the plan at the current week's Sunday.
# Set a date here to pin the planning window to a fixed start.
PLAN_START_OVERRIDE: date | None = None

# How far ahead production can be planned: this week and the 52 after it.
HORIZON_WEEKS = 53


def week_of_year(week_start: date) -> tuple[int, int]:
    """(year, week number) of a week that starts on Sunday.

    The ISO 8601 numbering, read from the Monday of that week: week 1 is the week that holds the
    year's first Thursday.
    """
    year, week, _ = (week_start + timedelta(days=1)).isocalendar()
    return year, week
