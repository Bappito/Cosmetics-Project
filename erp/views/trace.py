"""The traceability tab of the batches screen, and its Excel download.

Backward: what a lot was made from. Forward: where it went, for a recall. The links come from
``cosmetics_erp.services.traceability``; this module only arranges them for the screen.
"""
from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.urls import reverse

from cosmetics_erp.formatting import format_date
from cosmetics_erp.services.traceability import (
    distinct_lots, flatten, genealogy, lot_by_id, lot_by_number, run_for, search_lots, written_off,
)

from .exports import excel_response
from .page import Page

DIRECTIONS = ("back", "forward")
SOURCES = {
    "OPENING": ("מלאי פתיחה", "Opening stock"),
    "MANUAL": ("כניסה ידנית", "Manual receipt"),
    "PO": ("הזמנת רכש", "Purchase order"),
    "PRODUCTION": ("ייצור", "Production"),
    "PACKING": ("אריזה", "Packing"),
    "ADJUST": ("תיקון ספירה", "Stock correction"),
}
RECENT = 8


def no_supplier_lot(source: str, supplier_lot, item_type: str) -> bool:
    """A bought material whose lot did not come from a receipt, so no supplier lot stands behind it."""
    return not supplier_lot and source in ("OPENING", "ADJUST") and item_type in ("RAW", "PKG")


def _lot_view(page: Page, lot: dict) -> dict:
    source = SOURCES.get(lot["source"])
    return {
        **lot,
        "url": f"?tab=trace&lot={lot['batch_id']}" if lot["batch_id"] else "",
        "source_text": page.L(*source) if source else lot["source"],
        "expiry_text": format_date(lot["expiry"], is_he=page.is_he) if lot["expiry"] else "",
        "received_text": format_date(lot["received"], is_he=page.is_he) if lot["received"] else "",
        "remaining_text": page.fmt(lot["remaining"], lot["is_weight"]),
        "initial_text": page.fmt(lot["initial"], lot["is_weight"]),
        "no_supplier_lot": no_supplier_lot(lot["source"], lot["supplier_lot"], lot["type"]),
        "removed": lot["status"] == "Removed",
    }


def _tree_view(page: Page, nodes: list[dict]) -> list[dict]:
    return [{
        "lot": _lot_view(page, node["lot"]),
        "used_text": page.fmt(node["used"], node["used_is_weight"]),
        "date": format_date(node["date"], is_he=page.is_he),
        "children": _tree_view(page, node["children"]),
    } for node in nodes]


def _chosen_lot(page: Page, params, df_b) -> dict | None:
    """The lot the address names: ?lot=<id>, or ?sku= with ?batch= from the two lists."""
    text = params.get("lot", "")
    if text.isdigit():
        return lot_by_id(page.conn, int(text))
    sku = params.get("sku", "")
    if not sku or df_b.empty:
        return None
    numbers = list(df_b[df_b["sku"] == sku]["batch_no"])
    if not numbers:
        return None
    batch = params.get("batch")
    return lot_by_number(page.conn, sku, batch if batch in numbers else numbers[0])


def trace_context(page: Page, params, df_b) -> dict:
    query = params.get("q", "").strip()
    matches = search_lots(page.conn, query) if query else []
    lot = None if query else _chosen_lot(page, params, df_b)
    if query:
        exact = [m for m in matches if query.casefold() in (m["batch_no"].casefold(), m["supplier_lot"].casefold())]
        if len(matches) == 1 or len(exact) == 1:
            lot = (exact or matches)[0]
    skus = sorted(df_b["sku"].unique()) if not df_b.empty else []
    sku = lot["sku"] if lot else params.get("sku", "")
    out = {
        "q": query,
        "skus": skus,
        "sku": sku,
        "batches": list(df_b[df_b["sku"] == sku]["batch_no"]) if sku and not df_b.empty else [],
        "lot": None,
        "matches": [] if lot else [_lot_view(page, m) for m in matches],
        "recent": [],
    }
    if not lot:
        if not query:
            made = page.conn.execute(
                "SELECT output_sku, output_batch_no FROM ProductionRuns ORDER BY run_id DESC LIMIT ?", (RECENT,)).fetchall()
            found = [lot_by_number(page.conn, sku_, number) for sku_, number in made]
            out["recent"] = [_lot_view(page, m) for m in found if m]
        return out

    back = genealogy(page.conn, lot, "back")
    forward = genealogy(page.conn, lot, "forward")
    affected = distinct_lots(forward)
    sources = [x for x in distinct_lots(back) if x["type"] != "BULK"]
    removed = written_off(page.conn, lot)
    run = run_for(page.conn, lot)
    export = f"{reverse('trace_export')}?lot={lot['batch_id']}&direction=" if lot["batch_id"] else ""
    out.update(
        lot=_lot_view(page, lot),
        run={**run, "date": format_date(run["date"], is_he=page.is_he)} if run else None,
        written_off=page.fmt(removed, lot["is_weight"]) if removed > 1e-6 else "",
        back=_tree_view(page, back),
        forward=_tree_view(page, forward),
        sources=[_lot_view(page, x) for x in sources],
        bulk_lots=[_lot_view(page, x) for x in distinct_lots(back) if x["type"] == "BULK"],
        affected=[_lot_view(page, x) for x in affected],
        affected_bulk=sum(1 for x in affected if x["type"] == "BULK"),
        affected_finished=sum(1 for x in affected if x["type"] == "FG"),
        affected_units=page.fmt(sum(x["remaining"] for x in affected if x["type"] == "FG"), False),
        export_back=f"{export}back" if export and back else "",
        export_forward=f"{export}forward" if export and forward else "",
    )
    return out


HEADERS_HE = ["רמה", "מק\"ט", "פריט", "סוג", "אצווה", "אצוות ספק", "ספק", "הזמנת רכש", "כמות בשימוש", "בתוך / מתוך אצווה",
              "תפוגה", "יתרה במלאי"]
HEADERS_EN = ["Level", "SKU", "Item", "Type", "Lot", "Supplier lot", "Supplier", "PO", "Quantity used", "Into / from lot",
              "Expiry", "In stock"]


@login_required
def trace_export(request):
    """Excel of one lot's genealogy: ?lot=<id>&direction=back|forward."""
    with Page(request, "batches") as page:
        text, direction = request.GET.get("lot", ""), request.GET.get("direction", "back")
        lot = lot_by_id(page.conn, int(text)) if text.isdigit() else None
        if lot is None or direction not in DIRECTIONS:
            raise Http404

        def line(level, item, used, through):
            view = _lot_view(page, item)
            return [level, item["sku"], item["name"], item["type"], item["batch_no"], item["supplier_lot"],
                    item["supplier"], item["po_number"], used, through, view["expiry_text"], view["remaining_text"]]

        rows = [line(0, lot, "", "")]
        for node, through in flatten(genealogy(page.conn, lot, direction), lot):
            rows.append(line(node["level"], node["lot"], page.fmt(node["used"], node["used_is_weight"]),
                             f"{through['sku']} · {through['batch_no']}"))
        title = (page.L("עקיבות אחורה", "Backward trace") if direction == "back"
                 else page.L("עקיבות קדימה", "Forward trace"))
        return excel_response(
            f"trace-{direction}-{lot['batch_id']}.xlsx",
            f"{title} — {lot['sku']} · {lot['batch_no']}",
            HEADERS_HE if page.is_he else HEADERS_EN,
            rows,
            rtl=page.is_he,
        )
