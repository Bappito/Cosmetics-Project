"""Settings toggles, undo, the change log and the quick command agent."""
from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from cosmetics_erp.services.backups import UndoNotYours
from cosmetics_erp.services.schedule import set_week
from cosmetics_erp.services.work_order import kilograms_to_plan, work_needs
from cosmetics_erp.services.quick_command import CommandError, added_base_amount, check_unit_for_type, parse_command

from .page import LANGS, THEMES, UNITS, Page, safe_next
from .weeks import week_index, week_name, week_options, week_start

COMMAND_PENDING = "quick_command"


# Settings: language, weight unit and theme are stored in the session.

@require_POST
def set_language(request, lang: str):
    if lang in LANGS:
        request.session["lang"] = lang
    return redirect(safe_next(request, reverse("dashboard")))


@require_POST
def set_unit(request, unit: str):
    if unit in UNITS:
        request.session["unit"] = unit
    return redirect(safe_next(request, reverse("dashboard")))


@require_POST
def set_theme(request, theme: str):
    if theme in THEMES:
        request.session["theme"] = theme
    return redirect(safe_next(request, reverse("dashboard")))


@login_required
@require_POST
def undo(request, screen: str, scope: str):
    """Restore the last backup of a scope (stock or schedule)."""
    with Page(request, screen, edit=True) as page:
        if scope not in ("stock", "schedule"):
            return HttpResponseNotAllowed([])
        # Only an admin may undo a change another user made.
        by = None if request.user.is_superuser else request.user.get_username()
        try:
            done = page.backups.undo_last(scope, by=by)
        except UndoNotYours as exc:
            who, change = exc.args
            page.error(page.L(f"השינוי האחרון ({change}) נעשה על ידי {who}. רק הוא או מנהל יכולים לבטל אותו.",
                              f"The last change ({change}) was made by {who}. Only they or an admin can undo it."))
            return redirect(safe_next(request, reverse(screen)))
        if done:
            page.flash(page.L(f"שוחזר המצב שלפני: {done}", f"Restored the state before: {done}"))
        else:
            page.error(page.L("אין גיבוי זמין לשחזור", "No backup available to restore"))
    return redirect(safe_next(request, reverse(screen)))


@login_required
def audit(request):
    with Page(request, "audit") as page:
        rows = page.conn.execute(
            "SELECT at, scope, action FROM AuditLog ORDER BY audit_id DESC LIMIT 300"
        ).fetchall()
        area = {"stock": page.L("מלאי ועצים", "Stock & trees"), "schedule": page.L("תכנון", "Planning")}
        entries = [{"time": at, "area": area.get(scope, scope), "action": action} for at, scope, action in rows]
        return page.render(
            "erp/audit.html",
            title=page.L("יומן שינויים", "Change log"),
            subtitle=page.L(
                "כל שינוי במלאי, בעצי המוצר ובתכנון נרשם כאן, כולל ביטולים. היומן לא נמחק אוטומטית.",
                "Every change to stock, product trees and planning is recorded here, including undos. The log is never trimmed automatically.",
            ),
            entries=entries,
        )


def _command_error_text(page: Page, key: str, sku: str | None = None) -> str:
    texts = {
        "need_two_numbers": page.L("הפקודה צריכה לכלול כמות, יחידה ומק\"ט.", "The command must include a quantity, unit, and SKU."),
        "not_positive": page.L("הכמות חייבת להיות גדולה מאפס.", "The quantity must be greater than zero."),
        "sku_missing": page.L(f"מק\"ט {sku} לא קיים בקטלוג.", f"SKU {sku} was not found in the catalog."),
        "weight_needs_unit": page.L("למק\"ט משקלי יש לציין קילו או גרם.", "For a weight-based SKU, specify kg or grams."),
        "units_needed": page.L("למק\"ט יחידות יש לציין יחידות (units).", "For a unit-based SKU, specify units."),
        "unit_whole_numbers": page.L("כמות ביחידות חייבת להיות מספר שלם.", "Unit quantities must be whole numbers."),
        "sku_removed": page.L("המק\"ט הוסר מהקטלוג. בטל/י את הפקודה.", "The SKU was removed from the catalog. Cancel this command."),
    }
    return texts[key]


@login_required
def quick_command(request):
    with Page(request, "quick_command") as page:
        if request.method == "POST":
            action = request.POST.get("action", "")
            if action == "submit":
                _submit_command(page, request.POST.get("command", "").strip())
            elif action == "confirm":
                _apply_command(page)
            elif action == "cancel":
                page.clear_pending(COMMAND_PENDING)
            return redirect("quick_command")

        pending = page.pending(COMMAND_PENDING)
        preview = None
        if pending:
            current = page.conn.execute(
                "SELECT qty_units, weight_grams FROM Catalog WHERE sku=?", (pending["sku"],)
            ).fetchone()
            if current is None:
                page.error(_command_error_text(page, "sku_removed"))
            else:
                is_weight = pending["is_weight"]
                current_base = float(current[1] if is_weight else current[0])
                preview = {
                    **pending,
                    "amount_text": f"{pending['amount']:g} {pending['unit']}",
                    "current_text": page.fmt(current_base, is_weight),
                    "next_text": page.fmt(current_base + pending["added_base"], is_weight),
                }
        return page.render(
            "erp/quick_command.html",
            title=page.L("סוכן פקודות מהיר", "Quick command agent"),
            subtitle=page.L(
                "הזן/י כמות ויחידה מפורשות ואחריהן מק\"ט, לדוגמה: “הוסף 5 קילו ל-1001” או “הוסף 300 יחידות ל-3001”.",
                "Enter an amount and explicit unit followed by an SKU, e.g. “add 5 kg to 1001” or “add 300 units to 3001”.",
            ),
            preview=preview,
            pending_missing=pending is not None and preview is None,
            undo_available=page.last_backup("stock") is not None,
        )


def _submit_command(page: Page, text: str) -> None:
    try:
        parsed = parse_command(text)
    except CommandError as exc:
        page.error(_command_error_text(page, exc.key))
        return
    item = page.conn.execute(
        "SELECT name, item_type FROM Catalog WHERE sku=?", (parsed["sku"],)
    ).fetchone()
    if not item:
        page.error(_command_error_text(page, "sku_missing", parsed["sku"]))
        return
    name, item_type = item
    try:
        check_unit_for_type(item_type, parsed["unit"], parsed["amount"])
    except CommandError as exc:
        page.error(_command_error_text(page, exc.key))
        return
    page.set_pending(COMMAND_PENDING, {
        "sku": parsed["sku"],
        "name": name,
        "item_type": item_type,
        "amount": parsed["amount"],
        "unit": parsed["unit"],
        "added_base": added_base_amount(parsed["amount"], parsed["unit"]),
        "is_weight": item_type in ("RAW", "BULK"),
        "command": text,
    })


def _apply_command(page: Page) -> None:
    pending = page.pending(COMMAND_PENDING)
    if not pending:
        return
    if not page.request.POST.get("confirmed"):
        page.error(page.L("יש לאשר את השינוי לפני העדכון.", "Confirm the change before updating stock."))
        return
    if page.conn.execute("SELECT 1 FROM Catalog WHERE sku=?", (pending["sku"],)).fetchone() is None:
        page.error(_command_error_text(page, "sku_removed"))
        return
    page.push_backup("stock", f"{page.L('פקодת מלאי', 'Stock command')}: {pending['command'][:40]}")
    column = "weight_grams" if pending["is_weight"] else "qty_units"
    page.conn.execute(f"UPDATE Catalog SET {column} = {column} + ? WHERE sku=?", (pending["added_base"], pending["sku"]))
    page.conn.commit()
    page.inventory.reconcile_batches()
    page.clear_pending(COMMAND_PENDING)
    page.flash(page.L(
        f"נוספו {pending['amount']:g} {pending['unit']} למק\"ט {pending['sku']}.",
        f"Added {pending['amount']:g} {pending['unit']} to SKU {pending['sku']}.",
    ))


# Add work: enter finished units, see the bulk and packaging they need, put them in the plan.

def _planned(conn, sku: str, day) -> float:
    row = conn.execute("SELECT qty FROM PlanWeeks WHERE parent_sku = ? AND week_start = ?", (sku, day.isoformat())).fetchone()
    return float(row[0]) if row else 0.0


def _work_units(text: str) -> int | None:
    try:
        value = float(str(text).strip().replace(",", "."))
    except ValueError:
        return None
    return int(value) if value >= 1 and value == int(value) and value < 10**9 else None


def _add_work(page: Page, sku: str, units: int, index: int) -> bool:
    """Add the units to the finished product's plan, and what must be cooked to the bulk's, in that week."""
    L = page.L
    needs = work_needs(page.conn, sku, units)
    if needs is None:
        page.error(L("בחר/י מוצר סופי.", "Choose a finished product."))
        return False
    day, name = week_start(page, index), week_name(page, index)
    page.push_backup("schedule", f"{L('הוספת עבודה', 'Add work')} {sku} × {units} · {name}")
    set_week(page.conn, sku, day, _planned(page.conn, sku, day) + units)
    for line in needs["bulk"]:
        kg = kilograms_to_plan(line["cook_g"])
        if kg:
            set_week(page.conn, line["sku"], day, round(_planned(page.conn, line["sku"], day) + kg, 1))
    page.conn.commit()
    page.flash(L(f"נוספה עבודה: {sku} × {units} לשבוע {name}.", f"Work added: {sku} × {units} in {name}."))
    return True


@login_required
def work_order(request):
    with Page(request, "work_order", edit=request.method == "POST") as page:
        L = page.L
        source = request.POST if request.method == "POST" else request.GET
        sku = source.get("sku", "")
        units = _work_units(source.get("units", "")) if source.get("units") else None
        index = week_index(page, source.get("week", ""))
        index = 0 if index is None else index

        if request.method == "POST":
            if units is None:
                page.error(L("הכמות חייבת להיות מספר שלם של יחידות, לפחות 1.", "The quantity must be a whole number of units, at least 1."))
            elif not source.get("confirmed"):
                page.error(L("יש לאשר את ההוספה.", "Confirm the addition."))
            elif _add_work(page, sku, units, index):
                return redirect("work_order")
            return redirect(f"{reverse('work_order')}?sku={sku}&units={source.get('units', '')}&week={source.get('week', '')}")

        if "find" in request.GET:
            q = request.GET["find"].strip()
            like = "%" + q.replace("%", "").replace("_", "") + "%"
            rows = page.conn.execute(
                "SELECT sku, name FROM Catalog WHERE item_type = 'FG' AND (sku LIKE ? OR name LIKE ?) ORDER BY sku LIMIT 30", (like, like)).fetchall()
            return JsonResponse([{"sku": r[0], "name": r[1]} for r in rows], safe=False)

        needs = work_needs(page.conn, sku, units) if units else None
        if source.get("units") and units is None:
            page.error(L("הכמות חייבת להיות מספר שלם של יחידות, לפחות 1.", "The quantity must be a whole number of units, at least 1."))
        picked = page.conn.execute("SELECT sku, name FROM Catalog WHERE item_type = 'FG' AND sku = ?", (sku,)).fetchone() if sku else None
        view = None
        if needs:
            w = page.fmt
            view = {
                "sku": needs["sku"], "name": needs["name"], "units": needs["units"],
                "bulk": [{**b, "need": w(b["need_g"], True), "stock": w(b["stock_g"], True), "cook": w(b["cook_g"], True),
                          "plan": w(kilograms_to_plan(b["cook_g"]) * 1000.0, True) if b["cook_g"] else ""} for b in sorted(needs["bulk"], key=lambda x: (x["cook_g"] <= 0, x["sku"]))],
                "packaging": [{**p, "need": w(p["need"], False), "stock": w(p["stock"], False), "short": w(p["short"], False),
                               "ok": p["short"] <= 0} for p in sorted(needs["packaging"], key=lambda x: (x["short"] <= 0, x["sku"]))],
                "raw": [{**r, "need": w(r["need_g"], True), "stock": w(r["stock_g"], True), "short": w(r["short_g"], True),
                         "ok": r["short_g"] <= 0} for r in sorted(needs["raw"], key=lambda x: (x["short_g"] <= 0, x["sku"]))],
                "any_short": any(p["short"] > 0 for p in needs["packaging"]) or any(r["short_g"] > 0 for r in needs["raw"]),
                "pkg_short_count": sum(1 for p in needs["packaging"] if p["short"] > 0),
                "raw_short_count": sum(1 for r in needs["raw"] if r["short_g"] > 0),
                "bulk_total": w(sum(kilograms_to_plan(b["cook_g"]) * 1000.0 for b in needs["bulk"] if b["cook_g"]), True),
            }
        elif sku and units:
            page.error(L("בחר/י מוצר סופי.", "Choose a finished product."))
        return page.render(
            "erp/work_order.html",
            title=L("הוספת עבודה", "Add work"),
            subtitle=L(
                "הזן/י רק כמה יחידות של מוצר סופי רוצים. המערכת תחשב מעץ המוצר כמה בלק להכין וכמה אריזות צריך, ותוסיף לתכנון.",
                "Enter only how many finished units you want. The system works out from the product tree how much bulk to make and which packaging is needed, and adds it to the plan.",
            ),
            picked=picked, sku=sku, units=source.get("units", ""), view=view,
            week_groups=week_options(page, index), week_value=week_start(page, index).isoformat(),
            week_label=week_name(page, index), undo_info=page.last_backup("schedule"),
        )
