"""The production plan, stored by calendar week.

Each quantity belongs to a parent product and to the Sunday that starts its week, so it stays on
its dates when time passes. The calculations read it as columns W1..Wn: W1 is the week the plan
starts in (the current week) and Wn the last week of the planning horizon.
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pandas as pd

from .planning import WEEKS

MIGRATED_KEY = "plan_weeks_migrated"
OLD_COLUMNS = tuple(f"W{i}" for i in range(1, 9))


def week_dates(start: date) -> list[date]:
    """The Sunday of every week in the horizon, from ``start``."""
    return [start + timedelta(weeks=i) for i in range(len(WEEKS))]


def create_plan_table(c: sqlite3.Cursor) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS PlanWeeks (
        parent_sku TEXT NOT NULL,
        week_start TEXT NOT NULL,
        qty REAL NOT NULL,
        PRIMARY KEY (parent_sku, week_start)
    )""")


def migrate_week_columns(conn: sqlite3.Connection, anchor: date) -> None:
    """Move the old eight columns (W1 = the week of ``anchor``) into dated weeks. Runs once.

    The old table is left as it was.
    """
    if conn.execute("SELECT 1 FROM Settings WHERE key = ?", (MIGRATED_KEY,)).fetchone():
        return
    rows = conn.execute(f"SELECT parent_sku, {', '.join(OLD_COLUMNS)} FROM WeeklySchedule").fetchall()
    for sku, *values in rows:
        for index, qty in enumerate(values):
            if qty:
                conn.execute("INSERT OR IGNORE INTO PlanWeeks (parent_sku, week_start, qty) VALUES (?,?,?)",
                             (sku, (anchor + timedelta(weeks=index)).isoformat(), qty))
    conn.execute("INSERT INTO Settings (key, value) VALUES (?, '1')", (MIGRATED_KEY,))
    conn.commit()


def planned_quantities(conn: sqlite3.Connection, start: date) -> dict[str, list[float]]:
    """{parent_sku: [quantity for every week of the horizon]}, for parents with a plan in it."""
    index = {day.isoformat(): i for i, day in enumerate(week_dates(start))}
    out: dict[str, list[float]] = {}
    for sku, week, qty in conn.execute("SELECT parent_sku, week_start, qty FROM PlanWeeks").fetchall():
        if week in index:
            out.setdefault(str(sku), [0.0] * len(WEEKS))[index[week]] = float(qty or 0)
    return out


def load_schedule(conn: sqlite3.Connection, start: date, item_type: str | None = None) -> pd.DataFrame:
    """One row per parent product (bulk or finished), with its quantity for every week W1..Wn."""
    types = (item_type,) if item_type else ("BULK", "FG")
    parents = conn.execute(
        f"SELECT sku, name FROM Catalog WHERE item_type IN ({','.join('?' * len(types))}) ORDER BY sku", types
    ).fetchall()
    planned = planned_quantities(conn, start)
    rows = []
    for sku, name in parents:
        values = planned.get(str(sku), [0.0] * len(WEEKS))
        rows.append({"parent_label": f"{sku} - {name}", "sku": sku, "parent_sku": sku, "parent_name": name,
                     **dict(zip(WEEKS, values))})
    return pd.DataFrame(rows, columns=["parent_label", "sku", "parent_sku", "parent_name", *WEEKS])


def set_week(conn: sqlite3.Connection, sku: str, week_start: date, qty: float) -> None:
    """Set one parent's quantity for one week. Zero removes it."""
    if qty:
        conn.execute(
            "INSERT INTO PlanWeeks (parent_sku, week_start, qty) VALUES (?,?,?) "
            "ON CONFLICT(parent_sku, week_start) DO UPDATE SET qty = excluded.qty",
            (sku, week_start.isoformat(), qty),
        )
    else:
        conn.execute("DELETE FROM PlanWeeks WHERE parent_sku = ? AND week_start = ?", (sku, week_start.isoformat()))
