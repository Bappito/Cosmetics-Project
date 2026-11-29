"""Choosing weeks on a screen: the plan covers more than a year, a table shows eight weeks of it."""
from __future__ import annotations

from datetime import date, timedelta

from cosmetics_erp.services.planning import WEEKS

from .page import Page

WINDOW = 8  # weeks side by side: what fits a computer screen without sideways scrolling


def week_start(page: Page, index: int) -> date:
    return page.plan_start + timedelta(weeks=index)


def week_index(page: Page, value: str) -> int | None:
    """Position in the horizon of the week that holds this ISO date; None when it is outside it."""
    day = page.planning.parse_date(value)
    if day is None:
        return None
    index = (day - page.plan_start).days // 7
    return index if 0 <= index < len(WEEKS) else None


def short_date(page: Page, day: date) -> str:
    return day.strftime("%d/%m" if page.is_he else "%b %d")


def week_name(page: Page, index: int) -> str:
    """"Week 49 · 29/11/2026": the week of the year and the date it starts."""
    day = week_start(page, index)
    return f"{page.periods[index][2]} · {day.strftime('%d/%m/%Y' if page.is_he else '%b %d, %Y')}"


def week_info(page: Page, index: int) -> dict:
    """One week as a table heading or a list option."""
    code, month, label = page.periods[index]
    day = week_start(page, index)
    return {"code": code, "month": month, "label": label, "date": short_date(page, day),
            "value": day.isoformat(), "name": week_name(page, index), "current": index == 0}


def week_options(page: Page, selected: int | None = None) -> list[dict]:
    """Every week of the horizon, grouped by month, for a drop-down list."""
    groups: list[dict] = []
    for index in range(len(WEEKS)):
        info = {**week_info(page, index), "selected": index == selected}
        if not groups or groups[-1]["month"] != info["month"]:
            groups.append({"month": info["month"], "weeks": []})
        groups[-1]["weeks"].append(info)
    return groups


def month_groups(weeks: list[dict]) -> list[dict]:
    """Consecutive weeks that share a month, for the two-level table header."""
    groups: list[dict] = []
    for week in weeks:
        if groups and groups[-1]["label"] == week["month"]:
            groups[-1]["span"] += 1
        else:
            groups.append({"label": week["month"], "span": 1})
    return groups


def window_for(page: Page, params) -> dict:
    """The eight weeks a screen shows, chosen by ``?from=<date>`` (the current week without it)."""
    last_first = len(WEEKS) - WINDOW
    index = week_index(page, params.get("from", ""))
    first = 0 if index is None else min(index, last_first)
    weeks = [week_info(page, i) for i in range(first, first + WINDOW)]

    def link(target: int) -> str:
        query = params.copy()
        query.pop("from", None)
        if target:
            query["from"] = week_start(page, target).isoformat()
        return "?" + query.urlencode()

    end = week_start(page, first + WINDOW - 1) + timedelta(days=6)
    return {
        "first": first,
        "indexes": range(first, first + WINDOW),
        "weeks": weeks,
        "month_groups": month_groups(weeks),
        "from": weeks[0]["value"] if first else "",
        "options": week_options(page, first),
        "previous": link(max(first - WINDOW, 0)) if first else "",
        "next": link(min(first + WINDOW, last_first)) if first < last_first else "",
        "today": link(0) if first else "",
        # One week back or on, for the arrows in the table heading.
        "step_previous": link(first - 1) if first else "",
        "step_next": link(first + 1) if first < last_first else "",
        "range": f"{weeks[0]['label']} – {weeks[-1]['label']} · "
                 f"{week_start(page, first):%d/%m/%Y} – {end:%d/%m/%Y}",
        # The other settings of the address, kept when a week is chosen from the list.
        "keep": [(key, value) for key, values in params.lists() if key != "from" for value in values],
        "total": len(WEEKS),
    }
