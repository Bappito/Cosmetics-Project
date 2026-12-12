"""What a job of finished units asks for: the bulk to make and the packaging to use.

Read from the product trees only: a finished product holds bulk (grams per unit) and packaging
(units per unit); a bulk holds raw materials (grams per kilogram). Nothing here writes.
"""
from __future__ import annotations

from math import ceil


def _stock(row) -> tuple[float, float]:
    return float(row[0] or 0), float(row[1] or 0)  # units, grams


def work_needs(conn, fg_sku: str, units: float) -> dict | None:
    """Bulk, packaging and raw materials for ``units`` of a finished product; None if it is not one.

    Bulk and packaging lines hold what is needed, what is in stock and what is short. For a bulk,
    ``cook_g`` is the part that must still be made, and the raw materials are worked out for that part.
    """
    product = conn.execute("SELECT name FROM Catalog WHERE sku = ? AND item_type = 'FG'", (fg_sku,)).fetchone()
    if product is None:
        return None
    rows = conn.execute(
        "SELECT b.component_sku, c.name, b.comp_type, b.req_qty_units, b.req_weight_grams, c.qty_units, c.weight_grams "
        "FROM BOM b LEFT JOIN Catalog c ON c.sku = b.component_sku WHERE b.parent_sku = ? ORDER BY b.component_sku",
        (fg_sku,),
    ).fetchall()
    bulk, packaging, raw = [], [], {}
    for sku, name, kind, per_units, per_grams, stock_units, stock_grams in rows:
        if kind == "PKG":
            need, have = float(per_units or 0) * units, float(stock_units or 0)
            packaging.append({"sku": sku, "name": name or "", "need": need, "stock": have, "short": max(0.0, need - have)})
        elif kind == "BULK":
            need, have = float(per_grams or 0) * units, float(stock_grams or 0)
            bulk.append({"sku": sku, "name": name or "", "need_g": need, "stock_g": have,
                         "cook_g": max(0.0, need - have)})
    for line in bulk:
        if line["cook_g"] <= 0:
            continue
        for sku, name, per_kg, stock_g in conn.execute(
            "SELECT b.component_sku, c.name, b.req_weight_grams, c.weight_grams "
            "FROM BOM b LEFT JOIN Catalog c ON c.sku = b.component_sku WHERE b.parent_sku = ? AND b.comp_type = 'RAW' "
            "ORDER BY b.component_sku", (line["sku"],),
        ).fetchall():
            entry = raw.setdefault(sku, {"sku": sku, "name": name or "", "need_g": 0.0, "stock_g": float(stock_g or 0)})
            entry["need_g"] += float(per_kg or 0) * line["cook_g"] / 1000.0
    raw_lines = [{**r, "short_g": max(0.0, r["need_g"] - r["stock_g"])} for r in raw.values()]
    return {"sku": fg_sku, "name": product[0], "units": units, "bulk": bulk, "packaging": packaging, "raw": raw_lines}


def kilograms_to_plan(cook_g: float) -> float:
    """Grams to cook as kilograms for the plan, rounded up to 0.1 kg so the plan never falls short."""
    return ceil(cook_g / 100.0 - 1e-9) / 10.0
