from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable, Sequence

from ..config.constants import HORIZON_WEEKS, PLAN_START_OVERRIDE, week_of_year

PLAN_START_KEY = "plan_start"
# Positions in the plan: W1 is the current week.
WEEKS = [f"W{i}" for i in range(1, HORIZON_WEEKS + 1)]


def get_plan_start(conn) -> date:
    """The week the plan starts in: the current week. The plan itself is stored by date."""
    return current_plan_start()


def current_plan_start(today: date | None = None) -> date:
    """Return the Sunday that starts the current week, unless PLAN_START_OVERRIDE is set."""
    if PLAN_START_OVERRIDE:
        return PLAN_START_OVERRIDE
    today = today or date.today()
    return today - timedelta(days=(today.weekday() + 1) % 7)


class PlanningService:
    def __init__(
        self,
        periods: Sequence[tuple[str, str, str]],
        translate: Callable[[str, str], str],
        plan_start: date | None = None,
    ) -> None:
        self.periods = periods
        self.translate = translate
        self.plan_start = plan_start or current_plan_start()

    @staticmethod
    def parse_date(value: object) -> date | None:
        try:
            return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return None

    def eta_to_week(self, eta_str: object) -> str | None:
        eta_date = self.parse_date(eta_str)
        if eta_date is None:
            return None
        delta = (eta_date - self.plan_start).days
        if delta < 0:
            return "W1"
        index = delta // 7
        return f"W{index + 1}" if index < len(WEEKS) else None

    def eta_week_label(self, eta_str: object) -> str:
        eta_date = self.parse_date(eta_str)
        if eta_date is None:
            return self.translate("אין ETA תקין", "No valid ETA")
        week = self.eta_to_week(eta_str)
        if week is None:
            return self.translate("מעבר לטווח התכנון", "Beyond the planning horizon")
        suffix = self.translate(" (באיחור - נספר בשבוע הנוכחי)", " (overdue - counted in this week)") \
            if eta_date < self.plan_start else ""
        start = self.plan_start + timedelta(weeks=WEEKS.index(week))
        number, year = week_of_year(start)[1], week_of_year(start)[0]
        label = f"{self.translate('שבוע', 'Week')} {number}/{year}"
        return f"{label} · {start:%d/%m}{suffix}"
