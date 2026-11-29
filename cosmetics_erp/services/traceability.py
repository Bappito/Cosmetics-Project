"""Batch genealogy: what a lot was made from (backward) and where it went (forward, for a recall).

A lot is identified by its SKU and batch number. ``BatchConsumption`` links a lot to the lot it went
into; rows of stock counts and corrections (parent "ADJUST") are write-offs, not products.
"""
from __future__ import annotations

import sqlite3

ADJUST = "ADJUST"
WEIGHT_TYPES = ("RAW", "BULK")
MAX_DEPTH = 20
_LOT = (
    "SELECT b.batch_id, b.sku, b.batch_no, c.name, c.item_type, b.source, b.status, b.expiry_date, b.received_date, "
    "b.supplier, b.supplier_lot, b.po_number, b.qty_units, b.weight_grams, b.initial_qty_units, b.initial_weight_grams "
    "FROM Batches b LEFT JOIN Catalog c ON c.sku = b.sku"
)


def _lot_from(row) -> dict:
    (batch_id, sku, batch_no, name, item_type, source, status, expiry, received, supplier, supplier_lot, po_number,
     units, grams, initial_units, initial_grams) = row
    # An item that left the catalog has no type; its lot shows which kind of amount it holds.
    is_weight = item_type in WEIGHT_TYPES if item_type else bool(grams or initial_grams)
    return {
        "batch_id": batch_id, "sku": sku, "batch_no": batch_no, "name": name or "", "type": item_type or "",
        "source": source or "", "status": status or "", "expiry": expiry or "", "received": received or "",
        "supplier": supplier or "", "supplier_lot": supplier_lot or "", "po_number": po_number or "",
        "is_weight": is_weight,
        "remaining": float((grams if is_weight else units) or 0),
        "initial": float((initial_grams if is_weight else initial_units) or 0),
    }


def lot_by_id(conn: sqlite3.Connection, batch_id: int) -> dict | None:
    row = conn.execute(f"{_LOT} WHERE b.batch_id = ?", (batch_id,)).fetchone()
    return _lot_from(row) if row else None


def lot_by_number(conn: sqlite3.Connection, sku: str, batch_no: str) -> dict | None:
    row = conn.execute(f"{_LOT} WHERE b.sku = ? AND b.batch_no = ? ORDER BY b.batch_id LIMIT 1", (sku, batch_no)).fetchone()
    return _lot_from(row) if row else None


def _unknown_lot(conn, sku: str, batch_no: str) -> dict:
    """A lot that only a link still names."""
    row = conn.execute("SELECT name, item_type FROM Catalog WHERE sku = ?", (sku,)).fetchone()
    name, item_type = row if row else ("", "")
    return {
        "batch_id": None, "sku": sku, "batch_no": batch_no, "name": name or "", "type": item_type or "",
        "source": "", "status": "Removed", "expiry": "", "received": "", "supplier": "", "supplier_lot": "",
        "po_number": "", "is_weight": item_type in WEIGHT_TYPES, "remaining": 0.0, "initial": 0.0,
    }


def search_lots(conn: sqlite3.Connection, text: str, limit: int = 50) -> list[dict]:
    """Lots whose batch number, supplier lot or SKU contains the text. An exact batch number comes first."""
    like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = conn.execute(
        f"{_LOT} WHERE b.batch_no LIKE ? ESCAPE '\\' OR b.supplier_lot LIKE ? ESCAPE '\\' OR b.sku LIKE ? ESCAPE '\\' "
        "ORDER BY CASE WHEN lower(b.batch_no) = lower(?) OR lower(b.supplier_lot) = lower(?) THEN 0 ELSE 1 END, "
        "b.sku, b.batch_id DESC LIMIT ?",
        (like, like, like, text, text, limit),
    ).fetchall()
    return [_lot_from(row) for row in rows]


def _links(conn, sku: str, batch_no: str, direction: str) -> list[tuple]:
    """The lots one step away: (sku, batch_no, units, grams, last date, reference)."""
    near, far = ("parent", "component") if direction == "back" else ("component", "parent")
    return conn.execute(
        f"SELECT {far}_sku, {far}_batch, SUM(qty_units), SUM(weight_grams), MAX(move_date), MAX(reference) "
        f"FROM BatchConsumption WHERE {near}_sku = ? AND {near}_batch = ? AND parent_sku <> ? "
        f"GROUP BY {far}_sku, {far}_batch ORDER BY {far}_sku, {far}_batch",
        (sku, batch_no, ADJUST),
    ).fetchall()


def written_off(conn: sqlite3.Connection, lot: dict) -> float:
    """How much of the lot stock counts and corrections removed."""
    column = "weight_grams" if lot["is_weight"] else "qty_units"
    return float(conn.execute(
        f"SELECT COALESCE(SUM({column}), 0) FROM BatchConsumption WHERE parent_sku = ? AND component_sku = ? "
        "AND component_batch = ?", (ADJUST, lot["sku"], lot["batch_no"])).fetchone()[0])


def genealogy(conn: sqlite3.Connection, lot: dict, direction: str) -> list[dict]:
    """The tree under a lot. direction "back": its components; "forward": the lots it went into.

    Each node holds the lot, ``used`` (how much of the component went into the product of that
    link, in the component's unit), ``used_is_weight``, the date, the reference and its children.
    """
    if direction not in ("back", "forward"):
        raise ValueError(f"unknown direction: {direction}")

    def walk(node_lot: dict, path: frozenset, depth: int) -> list[dict]:
        out = []
        for sku, batch_no, units, grams, when, reference in _links(conn, node_lot["sku"], node_lot["batch_no"], direction):
            if (sku, batch_no) in path or depth >= MAX_DEPTH:
                continue  # a lot cannot be part of itself
            child = lot_by_number(conn, sku, batch_no) or _unknown_lot(conn, sku, batch_no)
            component = child if direction == "back" else node_lot
            out.append({
                "lot": child,
                "used": float((grams if component["is_weight"] else units) or 0),
                "used_is_weight": component["is_weight"],
                "date": when or "", "reference": reference or "", "level": depth + 1,
                "children": walk(child, path | {(sku, batch_no)}, depth + 1),
            })
        return out

    return walk(lot, frozenset({(lot["sku"], lot["batch_no"])}), 0)


def flatten(nodes: list[dict], through: dict) -> list[tuple[dict, dict]]:
    """(node, the lot it hangs from) for every node of a tree, each branch in order."""
    out = []
    for node in nodes:
        out.append((node, through))
        out += flatten(node["children"], node["lot"])
    return out


def distinct_lots(nodes: list[dict]) -> list[dict]:
    """Each lot of a tree once, nearest level first."""
    found: dict[tuple[str, str], dict] = {}

    def walk(branch):
        for node in branch:
            key = (node["lot"]["sku"], node["lot"]["batch_no"])
            if key not in found or node["level"] < found[key]["level"]:
                found[key] = {**node["lot"], "level": node["level"]}
            walk(node["children"])

    walk(nodes)
    return sorted(found.values(), key=lambda lot: (lot["level"], lot["sku"], lot["batch_no"]))


def run_for(conn: sqlite3.Connection, lot: dict) -> dict | None:
    """The record of the run that made the lot, if it was made by one."""
    row = conn.execute(
        "SELECT run_type, run_date, created_by, note FROM ProductionRuns WHERE output_sku = ? AND output_batch_no = ? "
        "ORDER BY run_id DESC LIMIT 1", (lot["sku"], lot["batch_no"])).fetchone()
    return dict(zip(("type", "date", "user", "note"), row)) if row else None
