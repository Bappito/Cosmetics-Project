"""Dashboard figures.

The calculations use the shared services in ``cosmetics_erp``; this module only prepares the page data.
Each figure at the top of the page is a tab, and the page shows the table behind the chosen one.
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
from django.utils.html import format_html

from cosmetics_erp.config import Localization
from cosmetics_erp.config.constants import week_of_year
from cosmetics_erp.services.capacity import packable_units
from cosmetics_erp.services.costing import product_margins
from cosmetics_erp.services.planning import PlanningService, get_plan_start

EXPIRY_WARNING_DAYS = 30
LATER_BATCHES_SHOWN = 8


def _format_date(value, is_he: bool) -> str:
    if value is None:
        return "—"
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat", "<na>"}:
        return "—"
    try:
        parsed = date.fromisoformat(text[:10])
    except ValueError:
        return text
    return parsed.strftime("%d/%m/%Y") if is_he else parsed.strftime("%b %d, %Y")


def _expiry_cell(expires: date, text: str, today: date, L):
    """A date that has passed is filled red; one that is close is filled yellow."""
    if expires < today:
        badge, meaning = "exp-badge-bad", L("פג תוקף", "Expired")
    elif expires <= today + timedelta(days=EXPIRY_WARNING_DAYS):
        badge, meaning = "exp-badge-warn", L("קרוב לתפוגה", "Expires soon")
    else:
        return text
    return format_html('<span class="{}" title="{}">{}</span>', badge, meaning, text)


def _format_qty(value: float, weighted: bool, unit_label: str, weight_label: str) -> str:
    if weighted:
        return f"{value:,.0f} {weight_label}"
    return f"{value:,.0f} {unit_label}"


def _block(title: str, headers: list[str], rows: list[list], empty: str, **extra) -> dict:
    """One table of the page; without rows it says why instead."""
    block = {"title": title, "table": None, "empty": None, "warning": None, "note": None, "row_class": ""}
    block.update(extra)
    if rows:
        block["table"] = {"headers": headers, "rows": rows}
    else:
        block["empty"] = empty
    return block


def _batch_qty(batch, is_he: bool) -> str:
    weighted = batch.item_type in ("RAW", "BULK")
    value = float(batch.weight_grams if weighted else batch.qty_units)
    return _format_qty(value, weighted, "יח'" if is_he else "u", "גרם" if is_he else "g")


def _batches_block(kind: str, batches: pd.DataFrame, today: date, is_he: bool, L) -> dict:
    """The batches behind an expiry tab ("expired" or "soon"), or those that come "later".

    The earliest date comes first.
    """
    days_left = L("ימים עד התפוגה", "Days left")
    title, empty, days_header, row_class = {
        "expired": (L("אצוות שפג תוקפן", "Expired batches"),
                    L("אין אצוות שפג תוקפן.", "No batch has expired."),
                    L("ימים מאז שפג", "Days since expiry"), "row-expired"),
        "soon": (L(f"אצוות שפגות ב-{EXPIRY_WARNING_DAYS} ימים",
                   f"Batches expiring in {EXPIRY_WARNING_DAYS} days"),
                 L(f"אין אצוות שפגות ב-{EXPIRY_WARNING_DAYS} הימים הקרובים.",
                   f"No batch expires in the next {EXPIRY_WARNING_DAYS} days."),
                 days_left, "row-soon"),
        "later": (L(f"התפוגות הבאות אחרי {EXPIRY_WARNING_DAYS} ימים",
                    f"Next expiry dates after {EXPIRY_WARNING_DAYS} days"),
                  "", days_left, ""),
    }[kind]
    headers = [L("מק\"ט", "SKU"), L("פריט", "Item"), L("אצווה", "Batch"), L("כמות", "Qty"), L("תפוגה", "Expiry"),
               days_header]
    rows = [
        [
            str(r.sku),
            "?" if pd.isna(r.name) else str(r.name),
            str(r.batch_no),
            _batch_qty(r, is_he),
            _expiry_cell(r.exp, _format_date(r.expiry_date, is_he), today, L),
            f"{abs((r.exp - today).days):,}",
        ]
        for r in batches.sort_values("exp").itertuples()
    ]
    return _block(title, headers, rows, empty, row_class=row_class)


def _orders_block(pos: pd.DataFrame, is_he: bool, L) -> dict:
    return _block(
        L("הזמנות רכש פתוחות לפי ETA", "Open purchase orders by ETA"),
        [L("מק\"ט", "SKU"), L("פריט", "Item"), L("הזמנה", "PO"), L("ספק", "Supplier"), "ETA", L("סטטוס", "Status")],
        [
            [
                str(r.sku),
                "?" if pd.isna(r.name) else str(r.name),
                str(r.po_number),
                str(r.supplier),
                _format_date(r.eta_date, is_he),
                str(r.status),
            ]
            for r in pos.itertuples()
        ],
        L("אין הזמנות רכש פתוחות.", "No open purchase orders."),
    )


def _pack_block(capacity: pd.DataFrame, L) -> dict:
    short = 0 if capacity.empty else int((capacity["packable_units"] == 0).sum())
    warning = L(
        f"אי אפשר לארוז {short} מוצרים כרגע בגלל חוסר ברכיב.",
        f"{short} products cannot be packed right now because a component is short.",
    ) if short else None
    return _block(
        L("כמה יחידות ניתן לארוז עכשיו", "Units that can be packed now"),
        [L("מק\"ט", "SKU"), L("פריט", "Item"), L("ניתן לארוז (יח')", "Can pack (units)"), L("הרכיב המגביל", "Limiting component")],
        [
            [str(r.sku), str(r.name), f"{int(r.packable_units):,}", str(r.limiting_component)]
            for r in capacity.itertuples()
        ],
        L("אין מוצרים סופיים בקטלוג.", "No finished products in the catalog."),
        warning=warning,
    )


def _profit_block(margins: pd.DataFrame, L) -> dict:
    return _block(
        L("רווח משוער מכל מוצר סופי", "Estimated profit per finished product"),
        [
            L("מק\"ט", "SKU"),
            L("פריט", "Item"),
            L("מחיר מכירה", "Price"),
            L("עלות", "Cost"),
            L("רווח ליחידה", "Profit / unit"),
            L("רווח %", "Margin %"),
            L("מלאי (יח')", "Stock (units)"),
            L("רווח צפוי מהמלאי", "Profit on stock"),
        ],
        [
            [
                str(r.sku),
                "" if pd.isna(r.name) else str(r.name),
                f"₪{r.price:,.2f}",
                f"₪{r.cost:,.2f}",
                f"₪{r.margin:,.2f}",
                "—" if pd.isna(r.margin_pct) else f"{r.margin_pct:,.1f}%",
                f"{r.stock_units:,.0f}",
                f"₪{r.stock_margin:,.0f}",
            ]
            for r in margins.itertuples()
        ],
        L("אין מוצרים סופיים בקטלוג.", "No finished products in the catalog."),
        note=None if margins.empty else L(
            "העלות מחושבת לפי ה-BOM ומחירי הקטלוג. מחיר המכירה הוא item_price של המוצר הסופי.",
            "Cost is calculated from the BOM and catalog prices. Selling price is the finished product's item_price.",
        ),
    )


def build_dashboard(conn, lang: str, include_profit: bool = True, show: str = "") -> dict:
    i18n = Localization(lang)
    L = i18n.translate
    is_he = i18n.is_he

    cat = pd.read_sql("SELECT sku, name, item_type, qty_units, weight_grams, item_price FROM Catalog", conn)
    bom = pd.read_sql("SELECT parent_sku, component_sku, req_qty_units, req_weight_grams FROM BOM", conn)
    batches = pd.read_sql(
        "SELECT b.sku, c.name AS name, c.item_type AS item_type, b.batch_no, b.qty_units, b.weight_grams, b.expiry_date "
        "FROM Batches b LEFT JOIN Catalog c ON b.sku = c.sku WHERE b.status = 'Active'",
        conn,
    )
    pos = pd.read_sql(
        "SELECT po.po_number, po.sku, c.name AS name, po.supplier, po.eta_date, po.status "
        "FROM PurchaseOrders po LEFT JOIN Catalog c ON po.sku = c.sku "
        "WHERE po.status NOT IN ('Received', 'Cancelled') ORDER BY po.eta_date",
        conn,
    )

    parse_date = PlanningService.parse_date
    today = date.today()
    soon_limit = today + timedelta(days=EXPIRY_WARNING_DAYS)
    batches["exp"] = batches["expiry_date"].map(parse_date)
    dated = batches[batches["exp"].notna()]
    expired = dated[dated["exp"] < today]
    expiring = dated[(dated["exp"] >= today) & (dated["exp"] <= soon_limit)]
    later = dated[dated["exp"] > soon_limit].sort_values("exp").head(LATER_BATCHES_SHOWN)

    start = get_plan_start(conn)
    week = week_of_year(start)[1]

    capacity = packable_units(cat, bom)
    margins = product_margins(cat, bom) if include_profit else None

    # (key, label, figure, colour of the line above the tile)
    tabs = [
        ("expired", L("שפג תוקפן", "Expired batches"), len(expired), "bad"),
        ("soon", L(f"פגות ב-{EXPIRY_WARNING_DAYS} ימים", f"Expiring in {EXPIRY_WARNING_DAYS} days"),
         len(expiring), "warn"),
        ("orders", L("הזמנות רכש פתוחות", "Open purchase orders"), len(pos), "plain"),
        ("pack", L("מוצרים לאריזה", "Products to pack"), len(capacity), "primary"),
    ]
    if include_profit:
        tabs.append(("profit", L("רווח לפי מוצר", "Profit by product"), len(margins), "ok"))

    # Without a valid choice the page opens on the most urgent table that has something in it.
    if show not in [tab[0] for tab in tabs]:
        show = "expired" if len(expired) else "soon" if len(expiring) else "orders"

    if show == "expired":
        blocks = [_batches_block("expired", expired, today, is_he, L)]
    elif show == "soon":
        blocks = [_batches_block("soon", expiring, today, is_he, L)]
        if len(later):
            blocks.append(_batches_block("later", later, today, is_he, L))
    elif show == "orders":
        blocks = [_orders_block(pos, is_he, L)]
    elif show == "pack":
        blocks = [_pack_block(capacity, L)]
    else:
        blocks = [_profit_block(margins, L)]

    return {
        "title": L("לוח בקרה", "Dashboard"),
        "subtitle": L(
            "סקירה כללית של המלאי, תאריכי התפוגה וההזמנות הפתוחות.",
            "Overview of stock levels, expiry dates, and open purchase orders.",
        ),
        "plan_note": L(
            f"תכנון לשנה קדימה, החל משבוע {week} ({start:%d/%m/%Y}) · לחיצה על משבצת מציגה את הפירוט שלה",
            f"Planning a year ahead, from week {week} ({start:%d/%m/%Y}) · Select a tile to see its details",
        ),
        "tabs_label": L("תצוגות לוח הבקרה", "Dashboard views"),
        "tabs": [
            {"key": key, "label": label, "value": value, "tone": tone, "active": key == show}
            for key, label, value, tone in tabs
        ],
        "blocks": blocks,
        # The ring on the main page: how many of the dated, active batches are still in date.
        "health": {
            "pct": round(100 * (len(dated) - len(expired)) / len(dated)) if len(dated) else None,
            "ok": len(dated) - len(expired),
            "total": len(dated),
            "label": L("אצוות בתוקף", "Batches in date"),
        },
    }
