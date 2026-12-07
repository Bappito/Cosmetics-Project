"""A production or packaging run on screen: its details, choosing the lots, the review, the confirmation.

The run waits in the session between the steps. Nothing changes stock before the confirmation, and
``cosmetics_erp.services.manufacturing`` checks the chosen lots again at that moment.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from math import isfinite
from secrets import token_hex

from django.urls import reverse

from cosmetics_erp.formatting import format_date
from cosmetics_erp.services.manufacturing import (
    EXTRA_TYPES, BatchTaken, StockChanged, expiry_cap, extra_component, formula_needs, plan_selection, post_run,
    suggest_lots,
)

from .page import Page

PRODUCT_TYPE = {"production": "BULK", "packaging": "FG"}
SHELF_DAYS = {"production": 180, "packaging": 730}


def _pending_name(kind: str) -> str:
    return f"run_{kind}"


def _done_name(kind: str) -> str:
    return f"run_done_{kind}"


def _number(text: str) -> float | None:
    """A typed quantity, or None if it is not a number of zero or more."""
    try:
        value = float(text.strip().replace(",", ".") or 0)
    except ValueError:
        return None
    return value if isfinite(value) and value >= 0 else None


def _input_text(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def _components(page: Page, kind: str, state: dict) -> list[dict]:
    """The formula's components for the run's quantity, then the materials added to this run."""
    components = formula_needs(page.conn, state["sku"], state["quantity"])
    listed = {c["sku"] for c in components}
    for sku in state["extras"]:
        extra = extra_component(page.conn, kind, sku)
        if extra and sku not in listed:
            components.append(extra)
    return components


def _selection(state: dict) -> dict[int, float]:
    return {int(batch_id): amount for batch_id, amount in state["selection"].items()}


# The steps

def _start(page: Page, post, kind: str) -> None:
    L = page.L
    sku = post.get("bulk_sku" if kind == "production" else "fg_sku", "")
    if not page.conn.execute("SELECT 1 FROM Catalog WHERE sku = ? AND item_type = ?", (sku, PRODUCT_TYPE[kind])).fetchone():
        page.error(L("בחר/י מוצר.", "Choose a product."))
        return
    quantity = _number(post.get("kg" if kind == "production" else "units", ""))
    if kind == "production" and (quantity is None or quantity < 1):
        page.error(L("הכמות חייבת להיות לפחות 1 ק\"ג.", "The quantity must be at least 1 kg."))
        return
    if kind == "packaging":
        quantity = int(quantity or 0)
        if quantity < 1:
            page.error(L("הכמות חייבת להיות לפחות יחידה אחת.", "The quantity must be at least one unit."))
            return
    try:
        expiry = date.fromisoformat(post.get("expiry", ""))
    except ValueError:
        page.error(L("יש להזין תאריך תפוגה תקין.", "Enter a valid expiry date."))
        return
    if expiry < date.today():
        page.error(L("תאריך התפוגה חייב להיות היום או בעתיד.", "The expiry date must be today or later."))
        return
    batch = post.get("batch", "").strip() or page.inventory.gen_batch_no(sku)
    if page.batch_exists(sku, batch):
        page.error(L(f"אצווה {batch} כבר קיימת למק\"ט {sku}. בחר/י מספר אצווה אחר.",
                     f"Batch {batch} already exists for SKU {sku}. Choose another batch number."))
        return
    components = formula_needs(page.conn, sku, quantity)
    if not components:
        page.error(L(f"למוצר {sku} אין עץ מוצר.", f"Product {sku} has no product tree."))
        return
    chosen = suggest_lots(page.inventory, components)
    page.session_pop(_done_name(kind))
    page.set_pending(_pending_name(kind), {
        "step": "lots", "sku": sku, "quantity": quantity, "batch": batch, "expiry": expiry.isoformat(),
        "extras": [], "selection": {str(k): v for k, v in chosen.items()}, "reviewed": [],
    })


def _read_amounts(page: Page, post, kind: str, state: dict) -> bool:
    """Keep the amounts typed beside the lots, in base units. False if one is not a quantity."""
    # The unit the form was shown in, so that a unit switched meanwhile cannot change the amounts.
    factor = 1000.0 if post.get("unit", page.unit) == "kg" else 1.0
    chosen, bad = {}, False
    for comp in _components(page, kind, state):
        for lot in page.inventory.available_lots(comp["sku"], comp["is_weight"]):
            text = post.get(f"lot_{lot['batch_id']}")
            if text is None:
                continue
            value = _number(text)
            if value is None:
                bad = True
                continue
            amount = value * factor if comp["is_weight"] else value
            if abs(amount - lot["have"]) < 0.002:
                amount = lot["have"]  # the whole lot, shown rounded
            if amount > 0:
                chosen[str(lot["batch_id"])] = amount
    state["selection"] = chosen
    if bad:
        page.error(page.L("הכמויות חייבות להיות מספרים שאינם שליליים.", "Quantities must be valid non-negative numbers."))
    return not bad


def _problem_text(page: Page, problem: dict) -> str:
    L = page.L
    code, sku, batch = problem["code"], problem.get("sku"), problem.get("batch_no")
    if code == "missing":
        return f"{sku}: " + L("לא נבחרה אצווה לרכיב הזה.", "no lot is chosen for this component.")
    if code == "expired":
        return f"{sku}: " + L(f"אצווה {batch} פגת תוקף וחסומה לשימוש.", f"lot {batch} has expired and cannot be used.")
    if code == "too_much":
        have = page.fmt(problem["available"], problem["is_weight"])
        return f"{sku}: " + L(f"באצווה {batch} יש רק {have}.", f"lot {batch} holds only {have}.")
    if code == "gone":
        return L("אחת האצוות שנבחרו כבר אינה זמינה. בדוק/י את הבחירה.",
                 "One of the chosen lots is no longer available. Check the selection.")
    return L("לא נבחרה אף אצווה.", "No lot is chosen.")


def _check(page: Page, kind: str, state: dict):
    return plan_selection(page.inventory, _components(page, kind, state), _selection(state))


def _snapshot(differences: list[dict]) -> list:
    return [[d["sku"], round(d["need"], 3), round(d["chosen"], 3)] for d in differences]


def _review(page: Page, kind: str, state: dict) -> None:
    _plans, problems, differences = _check(page, kind, state)
    if problems:
        state["step"] = "lots"
        for problem in problems:
            page.error(_problem_text(page, problem))
        return
    state["step"] = "review"
    state["reviewed"] = _snapshot(differences)
    # Only the page that shows this review can confirm it, not an older one left open.
    state["token"] = token_hex(8)


def _confirm(page: Page, post, kind: str, state: dict) -> bool:
    """Post the run. True once it is saved."""
    L = page.L
    if not post.get("confirmed"):
        page.error(L("יש לאשר את הפעולה לפני עדכון המלאי.", "Confirm the run before updating stock."))
        return False
    plans, problems, differences = _check(page, kind, state)
    if problems:
        state["step"] = "lots"
        for problem in problems:
            page.error(_problem_text(page, problem))
        return False
    if _snapshot(differences) != state["reviewed"]:
        state["reviewed"] = _snapshot(differences)
        page.warn(L("עץ המוצר או המלאי השתנו מאז הבדיקה. בדוק/י שוב ואשר/י.",
                    "The product tree or the stock changed since the review. Check again and confirm."))
        return False
    sku, quantity, batch = state["sku"], state["quantity"], state["batch"]
    weight = kind == "production"
    if weight:
        label = f"{L('ייצור בלק', 'Bulk production')} {sku} ({quantity:g} {L('ק\"ג', 'kg')})"
    else:
        label = f"{L('אריזת', 'Packing')} {sku} ({quantity} {page.u_label})"
    try:
        result = post_run(
            page.conn, page.inventory, kind=kind, parent_sku=sku, batch_no=batch, plans=plans, expiry=state["expiry"],
            output_amount=quantity * 1000.0 if weight else float(quantity), output_is_weight=weight,
            now_d=datetime.now().strftime("%Y-%m-%d"), kg_display=quantity if weight else None,
            created_by=page.request.user.get_username(), note=post.get("note", "").strip()[:500],
            before_changes=lambda: page.backups.push_backup("stock", label, commit=False, by=page.request.user.get_username()),
        )
    except StockChanged as exc:
        state["step"] = "lots"
        page.error(L(f"אצווה {exc} כבר אינה מכילה את הכמות שנבחרה. לא נשמר דבר.",
                     f"Lot {exc} no longer holds the chosen amount. Nothing was saved."))
        return False
    except BatchTaken:
        page.error(L(f"אצווה {batch} כבר קיימת למק\"ט {sku}. בטל/י והתחל/י עם מספר אחר.",
                     f"Batch {batch} already exists for SKU {sku}. Cancel and start with another number."))
        return False
    if weight:
        message = L(f"יוצרו {quantity:g} ק\"ג של בלק {sku} באצווה {batch} (תפוגה {result['expiry']}). חומרי הגלם נגרעו מהאצוות שנבחרו והבלק הועבר למחסן בלקים.",
                    f"Produced {quantity:g} kg of bulk {sku} in batch {batch} (expiry {result['expiry']}). Raw materials were taken from the chosen lots and the bulk moved to the bulk warehouse.")
    else:
        message = L(f"נארזו {quantity} יח' של {sku} באצווה {batch} (תפוגה {result['expiry']}). הרכיבים נגרעו מהאצוות שנבחרו.",
                    f"Packed {quantity} units of {sku} in batch {batch} (expiry {result['expiry']}). Components were taken from the chosen lots.")
    if result["capped"]:
        message += L(f" שים/י לב: התפוגה הוגבלה לתפוגה המוקדמת ביותר של הרכיבים ({result['limiting']}).",
                     f" Note: the expiry was capped at the earliest component expiry ({result['limiting']}).")
    page.flash(message)
    page.request.session[_done_name(kind)] = {"batch_id": result["batch_id"], "batch": batch, "sku": sku}
    return True


def handle(page: Page, post, kind: str) -> None:
    action = post.get("action", "")
    name = _pending_name(kind)
    if action == "run":
        _start(page, post, kind)
        return
    if action == "run_cancel":
        page.clear_pending(name)
        return
    state = page.pending(name)
    if not state:
        page.error(page.L("הפעולה כבר אינה פתוחה. התחל/י מחדש.", "This run is no longer open. Start it again."))
        return
    if action == "run_edit":
        state["step"] = "lots"
    elif action == "run_confirm":
        if state["step"] != "review" or post.get("token") != state.get("token"):
            page.error(page.L("הדף הזה אינו מעודכן. בדוק/י את הפעולה שוב ואשר/י.",
                              "This page is out of date. Check the run again and confirm."))
        elif _confirm(page, post, kind, state):
            page.clear_pending(name)
            return
    elif action in ("run_review", "run_add") or action.startswith("run_drop:"):
        state["step"] = "lots"
        if not _read_amounts(page, post, kind, state):
            pass  # the message is shown; the amounts that were valid are kept
        elif action == "run_review":
            _review(page, kind, state)
        elif action == "run_add":
            sku = post.get("extra_sku", "")
            if extra_component(page.conn, kind, sku) is None:
                page.error(page.L("בחר/י חומר להוספה.", "Choose a material to add."))
            elif sku in {c["sku"] for c in _components(page, kind, state)}:
                page.warn(page.L(f"{sku} כבר ברשימה.", f"{sku} is already listed."))
            else:
                state["extras"].append(sku)
        elif action.startswith("run_drop:"):
            sku = action.split(":", 1)[1]
            lots = {str(lot["batch_id"]) for c in _components(page, kind, state) if c["sku"] == sku
                    for lot in page.inventory.available_lots(sku, c["is_weight"])}
            state["extras"] = [s for s in state["extras"] if s != sku]
            state["selection"] = {k: v for k, v in state["selection"].items() if k not in lots}
    page.set_pending(name, state)


# What the templates show

def _lot_view(page: Page, comp: dict, lot: dict, selection: dict) -> dict:
    factor = page.w_factor if comp["is_weight"] else 1.0
    amount = selection.get(lot["batch_id"], 0.0)
    return {
        **lot,
        "expiry_text": format_date(lot["expiry"], is_he=page.is_he) if lot["expiry"] else "",
        "have_text": page.fmt(lot["have"], comp["is_weight"]),
        "amount": amount,
        "amount_text": page.fmt(amount, comp["is_weight"]),
        "left_text": page.fmt(max(0.0, lot["have"] - amount), comp["is_weight"]),
        "value": _input_text(amount / factor) if amount else "",
    }


def _component_views(page: Page, kind: str, state: dict) -> list[dict]:
    selection = _selection(state)
    out = []
    for comp in _components(page, kind, state):
        factor = page.w_factor if comp["is_weight"] else 1.0
        lots = [_lot_view(page, comp, lot, selection)
                for lot in page.inventory.available_lots(comp["sku"], comp["is_weight"])]
        chosen = sum(lot["amount"] for lot in lots)
        valid = sum(lot["have"] for lot in lots if not lot["expired"])
        out.append({
            **comp,
            "unit": page.unit_for(comp["is_weight"]),
            "need_text": page.fmt(comp["need"], comp["is_weight"]),
            "need_value": _input_text(comp["need"] / factor),
            "chosen_text": page.fmt(chosen, comp["is_weight"]),
            "short_text": page.fmt(comp["need"] - valid, comp["is_weight"]) if comp["need"] - valid > 0.01 else "",
            "differs": not comp["extra"] and abs(chosen - comp["need"]) > 0.01,
            "lots": lots,
        })
    return out


def context(page: Page, kind: str) -> dict:
    today = date.today()
    products = page.conn.execute(
        "SELECT sku, name FROM Catalog WHERE item_type = ? ORDER BY sku", (PRODUCT_TYPE[kind],)).fetchall()
    out = {
        "products": [{"sku": sku, "name": name} for sku, name in products],
        "default_expiry": (today + timedelta(days=SHELF_DAYS[kind])).isoformat(),
        "step": "",
    }
    done = page.request.session.get(_done_name(kind))
    if done and page.request.user.has_perm("erp.view_batches"):
        out["done"] = {**done, "url": f"{reverse('batches')}?tab=trace&lot={done['batch_id']}"}
    state = page.pending(_pending_name(kind))
    if not state:
        return out
    names = dict(products)
    if state["sku"] not in names:
        page.clear_pending(_pending_name(kind))  # the product left the catalog meanwhile
        return out
    components = _component_views(page, kind, state)
    quantity_text = page.fmt(state["quantity"] * 1000.0 if kind == "production" else state["quantity"],
                             kind == "production")
    out.update(
        step=state["step"], sku=state["sku"], name=names[state["sku"]], batch=state["batch"],
        quantity_text=quantity_text, components=components,
        expiry_text=format_date(state["expiry"], is_he=page.is_he),
    )
    if state["step"] == "lots":
        listed = {c["sku"] for c in components}
        types = EXTRA_TYPES[kind]
        out["extra_options"] = [
            {"sku": sku, "name": name} for sku, name in page.conn.execute(
                f"SELECT sku, name FROM Catalog WHERE item_type IN ({','.join('?' * len(types))}) ORDER BY sku", types)
            if sku not in listed
        ]
    else:
        plans, _problems, differences = _check(page, kind, state)
        expiry, capped, _limiting = expiry_cap(plans, state["expiry"])
        out.update(
            expiry_text=format_date(expiry, is_he=page.is_he), capped=capped, token=state["token"],
            used=[{"sku": c["sku"], "name": c["name"], "extra": c["extra"], "lots": [x for x in c["lots"] if x["amount"]]}
                  for c in components if any(x["amount"] for x in c["lots"])],
            differences=[{"sku": d["sku"], "need": page.fmt(d["need"], d["is_weight"]),
                          "chosen": page.fmt(d["chosen"], d["is_weight"])} for d in differences],
        )
    return out
