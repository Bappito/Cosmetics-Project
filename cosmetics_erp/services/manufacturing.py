from __future__ import annotations

"""Production (bulk) and packaging runs: choose the lots, check them, then post the movements.

The UI collects the inputs and shows messages. Everything that changes stock lives here,
so it can be tested without the web layer. First-expiry-first-out (FEFO) suggests the lots;
the user may choose others.
"""

from datetime import date, datetime

from cosmetics_erp.services.inventory import StockChanged

WEIGHT_TYPES = ("RAW", "BULK")
SOURCE_WAREHOUSE = {"RAW": "WH_RAW", "BULK": "WH_BULK", "PKG": "WH_PACK"}
# What may be added to a run beside the product tree.
EXTRA_TYPES = {"production": ("RAW",), "packaging": ("RAW", "BULK", "PKG")}
TOLERANCE = 0.01  # grams or units; a smaller difference from the formula is rounding

__all__ = ["BatchTaken", "StockChanged", "expiry_cap", "extra_component", "formula_needs", "plan_components",
           "plan_selection", "post_run", "suggest_lots"]


class BatchTaken(Exception):
    """The output batch number already exists for the product."""


def _component(sku: str, name: str, item_type: str, need: float, extra: bool) -> dict:
    return {
        "sku": sku, "name": name or "", "type": item_type, "is_weight": item_type in WEIGHT_TYPES,
        "from_wh": SOURCE_WAREHOUSE.get(item_type, "WH_RAW"), "need": need, "extra": extra,
    }


def formula_needs(conn, parent_sku: str, quantity: float) -> list[dict]:
    """What the product tree asks for: ``quantity`` is kilograms of a bulk or units of a finished product."""
    rows = conn.execute(
        "SELECT b.component_sku, c.name, COALESCE(c.item_type, b.comp_type), b.req_qty_units, b.req_weight_grams "
        "FROM BOM b LEFT JOIN Catalog c ON c.sku = b.component_sku WHERE b.parent_sku = ? ORDER BY b.component_sku",
        (parent_sku,),
    ).fetchall()
    out = []
    for sku, name, item_type, units, grams in rows:
        per = float((grams if item_type in WEIGHT_TYPES else units) or 0)
        out.append(_component(sku, name, item_type, per * quantity, False))
    return out


def extra_component(conn, kind: str, sku: str) -> dict | None:
    """A material added to a run beside the formula, or None if this kind of run cannot take it."""
    row = conn.execute("SELECT name, item_type FROM Catalog WHERE sku = ?", (sku,)).fetchone()
    if not row or row[1] not in EXTRA_TYPES[kind]:
        return None
    return _component(sku, row[0], row[1], 0.0, True)


def suggest_lots(svc, components: list[dict]) -> dict[int, float]:
    """{batch_id: amount} covering the formula by FEFO, as far as the valid stock goes."""
    chosen: dict[int, float] = {}
    for comp in components:
        picks, _short = svc.plan_fefo(comp["sku"], comp["need"], comp["is_weight"])
        for pick in picks:
            chosen[pick["batch_id"]] = pick["take"]
    return chosen


def plan_selection(svc, components: list[dict], selection: dict[int, float]) -> tuple[list[dict], list[dict], list[dict]]:
    """Check the chosen lots against the stock and the formula.

    Returns (plans, problems, differences). A problem stops the run. A difference is a component
    whose chosen total is not what the formula asks for: allowed, and shown before confirming.
    """
    wanted = {int(batch_id): float(amount) for batch_id, amount in selection.items() if float(amount) > 1e-9}
    plans, problems, differences = [], [], []
    for comp in components:
        picks = []
        for lot in svc.available_lots(comp["sku"], comp["is_weight"]):
            amount = wanted.pop(lot["batch_id"], 0.0)
            if not amount:
                continue
            if lot["expired"]:
                problems.append({"code": "expired", "sku": comp["sku"], "batch_no": lot["batch_no"]})
            elif amount > lot["have"] + 1e-6:
                problems.append({"code": "too_much", "sku": comp["sku"], "batch_no": lot["batch_no"],
                                 "available": lot["have"], "is_weight": comp["is_weight"]})
            else:
                picks.append({"batch_id": lot["batch_id"], "batch_no": lot["batch_no"], "expiry": lot["expiry"],
                              "take": min(amount, lot["have"])})
        total = sum(p["take"] for p in picks)
        if not picks:
            if not comp["extra"]:
                problems.append({"code": "missing", "sku": comp["sku"]})
            continue
        plans.append(dict(comp, picks=picks, formula_need=comp["need"], need=total))
        if not comp["extra"] and abs(total - comp["need"]) > TOLERANCE:
            differences.append({"sku": comp["sku"], "need": comp["need"], "chosen": total, "is_weight": comp["is_weight"]})
    # A chosen lot that no component offers: it was used up, or it belongs to another item.
    problems += [{"code": "gone", "batch_id": batch_id} for batch_id in wanted]
    if not plans and not problems:
        problems.append({"code": "empty"})
    return plans, problems, differences


def plan_components(svc, components: list[dict]) -> tuple[list[dict], list[dict]]:
    """components: dicts with sku, need (base units), is_weight and from_wh.

    Returns (plans, shortages). A plan holds the FEFO picks for a component. A shortage
    lists how much valid (not expired) stock is missing for it.
    """
    plans, shortages = [], []
    for comp in components:
        picks, short = svc.plan_fefo(comp["sku"], comp["need"], comp["is_weight"])
        plan = dict(comp, picks=picks)
        plans.append(plan)
        if short > 1e-6:
            shortages.append({"sku": comp["sku"], "short": short, "is_weight": comp["is_weight"]})
    return plans, shortages


def expiry_cap(plans: list[dict], requested: date | str) -> tuple[str, bool, str | None]:
    """Output expiry is capped at the earliest expiry of the components it uses.

    Returns (expiry as YYYY-MM-DD, was_capped, limiting expiry or None).
    """
    requested_s = requested if isinstance(requested, str) else requested.strftime("%Y-%m-%d")
    limiting = None
    for plan in plans:
        for pick in plan["picks"]:
            exp = pick["expiry"]
            if exp and (limiting is None or exp < limiting):
                limiting = exp
    if limiting and requested_s > limiting:
        return limiting, True, limiting
    return requested_s, False, limiting


def _catalog_column(is_weight: bool) -> str:
    return "weight_grams" if is_weight else "qty_units"


def post_run(conn, svc, *, kind: str, parent_sku: str, batch_no: str, plans: list[dict], expiry: str,
             output_amount: float, output_is_weight: bool, now_d: str, kg_display: float | None = None,
             created_by: str = "", note: str = "", before_changes=None) -> dict:
    """Post a production or packaging run. kind is "production" or "packaging".

    Takes the chosen amounts from their lots, creates the output lot and its record, links the lots,
    logs the movements and updates the catalog balances, all in one transaction that locks the
    database: if anything fails, such as a lot that holds less by now (StockChanged), nothing is
    saved. ``before_changes`` runs inside that transaction, before the first change.
    """
    if kind not in ("production", "packaging"):
        raise ValueError(f"unknown run kind: {kind}")
    exp_s, capped, limiting = expiry_cap(plans, expiry)
    ref = f"PROD {parent_sku}" if kind == "production" else f"PACK {parent_sku}"
    ref_batch = f"{ref} / {batch_no}"
    source = "PRODUCTION" if kind == "production" else "PACKING"
    output_col = _catalog_column(output_is_weight)

    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        if svc.batch_exists(parent_sku, batch_no):
            raise BatchTaken(batch_no)
        if before_changes:
            before_changes()
        run_id = conn.execute(
            "INSERT INTO ProductionRuns (run_type, output_sku, output_batch_no, output_qty_units, output_weight_grams, "
            "run_date, created_by, note) VALUES (?,?,?,?,?,?,?,?)",
            (kind, parent_sku, batch_no, 0.0 if output_is_weight else output_amount,
             output_amount if output_is_weight else 0.0, datetime.now().strftime("%Y-%m-%d %H:%M"), created_by, note),
        ).lastrowid
        batch_id = svc.add_batch(parent_sku, batch_no, output_amount, output_is_weight, exp_s, source)
        conn.execute("UPDATE ProductionRuns SET output_batch_id = ? WHERE run_id = ?", (batch_id, run_id))

        for plan in plans:
            sku, is_weight, picks = plan["sku"], plan["is_weight"], plan["picks"]
            used = sum(p["take"] for p in picks)
            if used <= 0:
                continue
            svc.apply_picks(picks, is_weight)
            svc.log_consumption(parent_sku, batch_no, sku, picks, is_weight, ref, run_id=run_id, parent_batch_id=batch_id)
            svc.log_move(sku, plan["from_wh"], "WH_LINE", used, is_weight, ref_batch)
            col = _catalog_column(is_weight)
            if not is_weight:
                note_text = f"-{used:.0f} יח' לאריזה {parent_sku}"
            elif kind == "production":
                note_text = f"-{used / 1000:.2f} ק\"ג לבלק {parent_sku}"
            else:
                note_text = f"-{used / 1000:.2f} ק\"ג לאריזת {parent_sku}"
            conn.execute(f"UPDATE Catalog SET {col} = MAX(0, {col} - ?), stock_movements = ? WHERE sku = ?",
                         (used, note_text, sku))

        to_wh = "WH_BULK" if kind == "production" else "WH_FG"
        svc.log_move(parent_sku, "WH_LINE", to_wh, output_amount, output_is_weight, ref_batch)
        if kind == "production":
            kg = kg_display if kg_display is not None else output_amount / 1000.0
            conn.execute(
                f"UPDATE Catalog SET {output_col} = {output_col} + ?, stock_movements = ?, last_stock_entry = ? WHERE sku = ?",
                (output_amount, f"+{kg:.1f} ק\"ג מקו ייצור", f"{now_d} (+{kg:.1f} ק\"ג)", parent_sku),
            )
        else:
            conn.execute(
                f"UPDATE Catalog SET {output_col} = {output_col} + ?, last_stock_entry = ? WHERE sku = ?",
                (output_amount, f"{now_d} (+{output_amount:.0f} יח')", parent_sku),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"expiry": exp_s, "capped": capped, "limiting": limiting, "run_id": run_id, "batch_id": batch_id}
