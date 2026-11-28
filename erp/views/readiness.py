"""PRR (Project Readiness Review): each component's stock week by week, coloured by the readiness rule.

One screen with two views: production (bulk products and the raw materials they take) and
packaging (finished products and the bulk and packaging they take). The balance uses every
product that consumes a component, so the colours match the warehouse picture everywhere else.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_POST

from cosmetics_erp.services.excel import BLUE, RED
from cosmetics_erp.services.planning import WEEKS
from cosmetics_erp.services.schedule import planned_quantities
from cosmetics_erp.services.where_used import COVERED, IDLE, READY, SHORT, readiness

from .arrivals import arrivals_for_week, open_arrivals
from .exports import excel_response
from .page import Page
from .weeks import WINDOW, week_name, week_start, window_for

KINDS = {
    "production": ("BULK", "ייצור", "Production"),
    "packaging": ("FG", "אריזות", "Packaging"),
}
LEGEND = {
    READY: ("מלאי פיזי מכסה", "Physical stock covers it"),
    COVERED: ("מכוסה רק ע\"י משלוח", "Covered only by a delivery"),
    SHORT: ("חוסר", "Short"),
}
STATUS_PILL = {
    READY: ("מוכן", "Ready", "pill-closed"),
    COVERED: ("בתהליך", "In progress", "pill-open"),
    SHORT: ("חסר", "Short", "pill-bad"),
    IDLE: ("ללא צורך", "Not needed", ""),
}
NOTE_MAX_LENGTH = 500
CELL_CLASS = {READY: "prr-green", COVERED: "prr-yellow", SHORT: "prr-red", IDLE: "prr-none"}
SEVERITY = [SHORT, COVERED, READY, IDLE]
PRR_HEADERS_HE = ["מק\"ט", "פריט", "ספק", "שבוע", "סטטוס", "מלאי כולל משלוחים", "מלאי ללא משלוחים", "נדרש"]
PRR_HEADERS_EN = ["SKU", "Item", "Supplier", "Week", "Status", "Stock after arrivals", "Stock without arrivals", "Needed"]


def _bom_rows(page: Page) -> list[dict]:
    rows = page.conn.execute("""
        SELECT b.component_sku, c.name AS comp_name, c.item_type AS comp_type,
               b.parent_sku, p.name AS parent_name, p.item_type AS parent_type,
               b.req_qty_units, b.req_weight_grams,
               c.qty_units AS avail_units, c.weight_grams AS avail_grams
        FROM BOM b
        JOIN Catalog p ON b.parent_sku = p.sku
        JOIN Catalog c ON b.component_sku = c.sku
        ORDER BY b.component_sku, b.parent_sku
    """).fetchall()
    cols = ["component_sku", "comp_name", "comp_type", "parent_sku", "parent_name", "parent_type",
            "req_qty_units", "req_weight_grams", "avail_units", "avail_grams"]
    planned = planned_quantities(page.conn, page.plan_start)
    nothing = [0.0] * len(WEEKS)
    out = []
    for r in rows:
        row = dict(zip(cols, r))
        row.update(zip(WEEKS, planned.get(str(row["parent_sku"]), nothing)))
        out.append(row)
    return out


def _supply_info(page: Page) -> dict:
    """Supplier and alternatives for each component."""
    info = {}
    for sku, supplier, alt_suppliers in page.conn.execute("SELECT sku, main_supplier, alt_suppliers FROM Catalog").fetchall():
        info[sku] = {"supplier": supplier or "", "alt_suppliers": alt_suppliers or "", "alt_skus": []}
    for sku, alt_sku in page.conn.execute("SELECT sku, alt_sku FROM AltSkus ORDER BY sku, priority").fetchall():
        info.setdefault(sku, {"supplier": "", "alt_suppliers": "", "alt_skus": []})["alt_skus"].append(alt_sku)
    return info


def _open_pos(page: Page) -> dict:
    """Open purchase orders per component, for the notes column."""
    out = defaultdict(list)
    for po_number, sku, eta in page.conn.execute(
        "SELECT po_number, sku, eta_date FROM PurchaseOrders WHERE status NOT IN ('Received', 'Cancelled') ORDER BY eta_date"
    ).fetchall():
        out[sku].append(f"{po_number} · {eta or '—'}")
    return out


def _auto_note(orders: list[str]) -> str:
    return " · ".join(orders)


def _typed_notes(page: Page) -> dict:
    """Notes typed on this screen, by SKU."""
    return dict(page.conn.execute("SELECT sku, note FROM PrrNotes").fetchall())


def _kind_view(page: Page, kind: str):
    """One row per component of the products of this kind (production or packaging)."""
    parent_type = KINDS[kind][0]
    all_rows = _bom_rows(page)
    result = readiness(all_rows, page.inventory.get_incoming_map())
    supply = _supply_info(page)
    pos = _open_pos(page)
    notes = _typed_notes(page)
    arrivals = open_arrivals(page)

    parents = defaultdict(list)
    for row in all_rows:
        is_w = row["comp_type"] in ("RAW", "BULK")
        per = float(row["req_weight_grams"] if is_w else row["req_qty_units"] or 0)
        parents[row["component_sku"]].append({"sku": row["parent_sku"], "qty": page.fmt_ratio(per, is_w)})

    # Keep the rows of this kind; a component used by several of them is shown once, with its
    # balance after all of its users (the last row of that component).
    last_index: dict[str, int] = {}
    for idx, row in enumerate(all_rows):
        if row["parent_type"] == parent_type:
            last_index[row["component_sku"]] = idx

    # Who needs each component each week, across all products (for the cell details).
    usage: dict[str, list[list[dict]]] = defaultdict(lambda: [[] for _ in WEEKS])
    total_used: dict[str, list[float]] = defaultdict(lambda: [0.0] * len(WEEKS))
    for idx, row in enumerate(all_rows):
        if row["parent_type"] != parent_type:
            continue
        is_w_row = row["comp_type"] in ("RAW", "BULK")
        for w_i, cell in enumerate(result["cells"][idx]):
            total_used[row["component_sku"]][w_i] += cell["used"]
            if cell["used"] > 1e-9:
                usage[row["component_sku"]][w_i].append({"parent": row["parent_sku"], "used": page.fmt(cell["used"], is_w_row)})
    counts = {READY: 0, COVERED: 0, SHORT: 0}
    out = []
    for sku, idx in last_index.items():
        row = all_rows[idx]
        is_w = row["comp_type"] in ("RAW", "BULK")
        weeks = []
        for w_i, cell in enumerate(result["cells"][idx]):
            inc = cell.get("incoming")
            arriving = float(inc["amt"]) if inc else 0.0
            # The last row's balance is after every product's use, so the week's need is the sum over all products.
            need = total_used[sku][w_i]
            before = cell["after"] + need - arriving
            # The service colours the last product's own use. Another product may need it this week.
            status = READY if cell["status"] == IDLE and need > 1e-9 else cell["status"]
            if status in counts:
                counts[status] += 1
            cards = arrivals_for_week(page, arrivals.get(sku, []), w_i)
            now = [a for a in cards if a["kind"] == "now"]
            weeks.append({
                **cell,
                "current": w_i == 0,
                "incoming_late": any(a["late"] for a in now),
                "incoming_draft": bool(now) and all(a["draft"] for a in now),
                "status": status,
                "used": need,
                "css": CELL_CLASS[status],
                "value": page.fmt(cell["after"], is_w),
                "week_label": page.periods[w_i][2],
                "before_text": page.fmt(before, is_w),
                "used_text": page.fmt(need, is_w),
                "incoming_text": page.fmt(arriving, is_w) if inc else "",
                "incoming_pos": ", ".join(inc["pos"]) if inc and isinstance(inc.get("pos"), list) else (inc or {}).get("pos", "") if inc else "",
                "breakdown": usage[sku][w_i],
                "arrivals": cards,
                "title": "",
            })
        info = supply.get(sku, {"supplier": "", "alt_suppliers": "", "alt_skus": []})
        out.append({
            "sku": sku,
            "name": row["comp_name"],
            "type": row["comp_type"],
            "supplier": info["supplier"],
            "alt": ", ".join([*info["alt_skus"], info["alt_suppliers"]]).strip(", "),
            "parents": parents.get(sku, []),
            "stock": page.fmt(float(row["avail_grams"] if is_w else row["avail_units"] or 0), is_w),
            "pos": _auto_note(pos.get(sku, [])),
            "note": notes.get(sku) or _auto_note(pos.get(sku, [])),
            "note_typed": sku in notes,
            "weeks": weeks,
        })
    return out, counts


def _worst(weeks: list[dict]) -> str:
    return min((w["status"] for w in weeks), key=SEVERITY.index)


def _in_window(page: Page, rows: list[dict], window: dict) -> list[dict]:
    """Each row with the weeks on screen, their status, and the first shortage outside them."""
    first = window["first"]
    shown = []
    for row in rows:
        weeks = row["weeks"][first:first + WINDOW]
        pill_he, pill_en, pill_css = STATUS_PILL[_worst(weeks)]
        later = next((i for i in range(first + WINDOW, len(row["weeks"])) if row["weeks"][i]["status"] == SHORT), None)
        short_later = None
        if later is not None:
            # The link opens the eight weeks that start with that shortage.
            short_later = {"label": page.periods[later][2], "date": week_start(page, later).strftime("%d/%m/%y"),
                           "from": week_start(page, later).isoformat()}
        shown.append({**row, "weeks": weeks, "status_label": pill_he if page.is_he else pill_en,
                      "status_css": pill_css, "short_later": short_later})
    return shown


def _filtered(page: Page, request, kind: str):
    rows, counts = _kind_view(page, kind)
    query = request.GET.get("q", "").strip().casefold()
    if query:
        rows = [r for r in rows if query in r["sku"].casefold() or query in r["name"].casefold()
                or query in r["supplier"].casefold()]
    product = request.GET.get("product", "")
    if product:
        rows = [r for r in rows if any(p["sku"] == product for p in r["parents"])]
    return rows, counts


def _kind_from(request) -> str:
    kind = request.GET.get("kind", "production")
    return kind if kind in KINDS else "production"


@login_required
def prr(request):
    """PRR with a switch between production and packaging."""
    kind = _kind_from(request)
    with Page(request, "prr") as page:
        rows, counts = _filtered(page, request, kind)
        window = window_for(page, request.GET)
        rows = _in_window(page, rows, window)
        products = sorted({p["sku"] for r in rows for p in r["parents"]})
        names = dict(page.conn.execute("SELECT sku, name FROM Catalog").fetchall())
        # The exports keep the search and product filter of the screen.
        query = request.GET.copy()
        query["kind"] = kind
        base = f"?{query.urlencode()}"
        return page.render(
            "erp/prr.html",
            title=page.L("PRR — מוכנות פרויקט", "PRR — project readiness"),
            subtitle=page.L(
                "מעקב מקטים וסטטוסים: לכל רכיב, מלאי שבועי, מי משתמש בו, הספק וההזמנות הפתוחות.",
                "SKU and status tracking: for each component, weekly stock, who uses it, the supplier and open orders.",
            ),
            kind=kind,
            kinds=[
                {"key": "production", "label": page.L("ייצור", "Production")},
                {"key": "packaging", "label": page.L("אריזות", "Packaging")},
            ],
            product=request.GET.get("product", ""),
            product_options=[{"sku": s, "label": f"{s} - {names.get(s, '')}"} for s in products],
            rows=rows,
            counts=counts,
            q=request.GET.get("q", ""),
            window=window,
            weeks=window["weeks"],
            month_groups=window["month_groups"],
            legend=[(k, page.L(*v)) for k, v in LEGEND.items()],
            can_edit_notes=request.user.has_perm("erp.edit_prr"),
            note_max_length=NOTE_MAX_LENGTH,
            export_url=f"{reverse('prr_export')}{base}",
            short_export_url=f"{reverse('prr_export')}{base}&only=short",
            year_export_url=f"{reverse('prr_export')}{base}&range=year",
        )


@login_required
@require_POST
def prr_note(request):
    """Save the note of one item. An empty note, or the automatic text, returns to the open orders."""
    sku = request.POST.get("sku", "").strip()
    note = request.POST.get("note", "").replace("\r\n", "\n").strip()
    with Page(request, "prr", edit=True) as page:
        if not page.conn.execute("SELECT 1 FROM Catalog WHERE sku = ?", (sku,)).fetchone():
            return JsonResponse({"error": page.L("המק\"ט לא נמצא.", "SKU not found.")}, status=404)
        if len(note) > NOTE_MAX_LENGTH:
            return JsonResponse({"error": page.L(f"ההערה ארוכה מ-{NOTE_MAX_LENGTH} תווים.",
                                                 f"The note is longer than {NOTE_MAX_LENGTH} characters.")}, status=400)
        auto = _auto_note(_open_pos(page).get(sku, []))
        typed = bool(note) and note != auto
        if typed:
            page.conn.execute(
                "INSERT INTO PrrNotes (sku, note, updated_at, updated_by) VALUES (?,?,?,?) "
                "ON CONFLICT(sku) DO UPDATE SET note = excluded.note, updated_at = excluded.updated_at, "
                "updated_by = excluded.updated_by",
                (sku, note, datetime.now().isoformat(timespec="seconds"), request.user.get_username()),
            )
            action = f"הערת PRR למק\"ט {sku}: {note}"
        else:
            page.conn.execute("DELETE FROM PrrNotes WHERE sku = ?", (sku,))
            action = f"הערת PRR למק\"ט {sku} חזרה להזמנות הפתוחות"
        page.backups.log_action("prr", action)
        page.conn.commit()
        return JsonResponse({"note": note if typed else auto, "auto": auto, "typed": typed})


@login_required
def prr_packaging(request):
    """Old address of the packaging PRR: now a tab on the PRR screen."""
    return HttpResponseRedirect(f"{reverse('prr')}?kind=packaging")


@login_required
def prr_export(request):
    """Excel of the PRR: one line per component and week.

    The view holds the eight weeks on screen; ?range=year every week of the plan; ?only=short the
    components that run short in any week of the plan, with all of their weeks.
    """
    kind = _kind_from(request)
    short_only = request.GET.get("only") == "short"
    with Page(request, "prr") as page:
        rows, _ = _filtered(page, request, kind)
        if short_only:
            rows = [r for r in rows if _worst(r["weeks"]) == SHORT]
        elif request.GET.get("range") != "year":
            rows = _in_window(page, rows, window_for(page, request.GET))
        report = (page.L("PRR — דוח חוסרים", "PRR — shortage report") if short_only
                  else page.L("PRR — מוכנות פרויקט", "PRR — project readiness"))
        names = {code: week_name(page, i) for i, code in enumerate(WEEKS)}
        lines = [
            [r["sku"], r["name"], r["supplier"], names[w["week"]], page.L(*STATUS_PILL[w["status"]][:2]),
             round(w["after"], 3), round(w["stock_only"], 3), round(w["used"], 3)]
            for r in rows for w in r["weeks"]
        ]
        return excel_response(
            f"prr-{kind}{'-shortages' if short_only else ''}.xlsx",
            f"{report} — {page.L(*KINDS[kind][1:])}",
            PRR_HEADERS_HE if page.is_he else PRR_HEADERS_EN,
            lines,
            rtl=page.is_he,
            fills=RED if short_only else BLUE,
        )
