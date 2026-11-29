"""Changing the order of the menu: dragged in place in the top menu, or from a list in the side-menu looks."""
from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from erp.layout import save_area_order, save_menu_order, saved_area_order, saved_menu_order

from .page import Page, nav_groups, nav_items, safe_next


@login_required
@require_http_methods(["GET", "POST"])
def menu_order(request):
    if not request.user.has_perm("erp.edit_dashboard"):  # Admin group (and superusers) only
        raise PermissionDenied
    with Page(request, "dashboard") as page:
        current = nav_items(request.user, "", page.lang)
        keys = [item["key"] for item in current]

        if request.method == "POST":
            action = request.POST.get("action", "")
            key = request.POST.get("key", "")
            if action == "reset":
                save_menu_order([])
                save_area_order([])
            elif action == "layout":
                # The order as it was arranged in the top menu. Names that are not in the menu are ignored.
                known = [area["key"] for area in nav_groups(current, page.lang)]
                for field, allowed, save in (("areas", known, save_area_order), ("items", keys, save_menu_order)):
                    posted = request.POST.get(field, "").split(",")
                    order = list(dict.fromkeys(key for key in posted if key in allowed))
                    if order:
                        save(order)
                page.flash(page.L("סדר התפריט נשמר.", "Menu order saved."))
            elif action in ("up", "down") and key in keys:
                i = keys.index(key)
                j = i - 1 if action == "up" else i + 1
                if 0 <= j < len(keys):
                    keys[i], keys[j] = keys[j], keys[i]
                    save_menu_order(keys)
            return redirect(safe_next(request, reverse("menu_order")))

        labels = {item["key"]: item["label"] for item in current}
        rows = [{"key": k, "label": labels[k], "first": i == 0, "last": i == len(keys) - 1}
                for i, k in enumerate(keys)]
        return page.render(
            "erp/menu_order.html",
            title=page.L("סדר התפריט", "Menu order"),
            subtitle=page.L("שנה את סדר הפריטים בתפריט הצד. השינוי נשמר לכל המשתמשים.",
                            "Change the order of the sidebar items. The change applies to all users."),
            rows=rows,
            has_saved=bool(saved_menu_order() or saved_area_order()),
        )
