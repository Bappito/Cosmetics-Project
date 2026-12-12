import shutil
import tempfile
from pathlib import Path

from django.contrib.auth.models import Group, Permission, User
from django.test import Client, TestCase


class _DashboardTestSetup:
    def setUp(self):
        # Give the tests their own copy of the ERP database so they never touch the real one.
        self.tmp = Path(tempfile.mkdtemp())
        self.erp_db = self.tmp / "erp.db"
        self.enterContext(self.settings(ERP_DB_PATH=str(self.erp_db)))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.client = Client()

    def make_user(self, username, group=None):
        user = User.objects.create_user(username=username, password="pw-test-123")
        if group:
            user.groups.add(Group.objects.get(name=group))
        return user

    def test_anonymous_user_is_sent_to_login(self):
        response = self.client.get("/")
        self.assertRedirects(response, "/login/?next=/")

    def test_user_without_dashboard_permission_is_refused(self):
        self.make_user("nobody")
        self.client.login(username="nobody", password="pw-test-123")
        response = self.client.get("/")
        self.assertEqual(response.status_code, 403)

    def test_viewer_group_sees_dashboard(self):
        self.make_user("viewer", group="Viewer")
        self.client.login(username="viewer", password="pw-test-123")
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "לוח בקרה")  # Hebrew title by default
        self.assertContains(response, 'dir="rtl"')

    def test_english_toggle_switches_direction(self):
        self.make_user("viewer", group="Viewer")
        self.client.login(username="viewer", password="pw-test-123")
        self.client.post("/settings/language/en/")
        response = self.client.get("/")
        self.assertContains(response, 'dir="ltr"')
        self.assertContains(response, "Open purchase orders")

    def test_sidebar_hides_screens_the_user_cannot_view(self):
        self.make_user("viewer", group="Viewer")
        self.client.login(username="viewer", password="pw-test-123")
        response = self.client.get("/")
        # The viewer only has the dashboard, so no other screen is listed in the sidebar.
        self.assertEqual(len(response.context["nav"]), 1)

    def test_admin_group_sees_every_screen_in_sidebar(self):
        self.make_user("admin", group="Admin")
        self.client.login(username="admin", password="pw-test-123")
        response = self.client.get("/")
        self.assertEqual(len(response.context["nav"]), 16)

    def test_default_groups_exist_after_migration(self):
        self.assertTrue(Group.objects.filter(name="Admin").exists())
        self.assertTrue(Group.objects.filter(name="Viewer").exists())


class DashboardAccessTests(_DashboardTestSetup, TestCase):
    pass


class ProfitAndRoleTests(_DashboardTestSetup, TestCase):
    """Profit is visible only with the view_profit permission; the Warehouse role exists."""

    def test_viewer_does_not_see_profit(self):
        self.make_user("viewer", group="Viewer")
        self.client.login(username="viewer", password="pw-test-123")
        response = self.client.post("/settings/language/en/")
        self.assertNotContains(self.client.get("/"), "?show=profit")  # no profit tile
        response = self.client.get("/?show=profit")  # nor the table when asked for by address
        self.assertNotContains(response, "Estimated profit per finished product")

    def test_admin_sees_profit(self):
        self.make_user("boss", group="Admin")
        self.client.login(username="boss", password="pw-test-123")
        self.client.post("/settings/language/en/")
        self.assertContains(self.client.get("/"), "?show=profit")
        response = self.client.get("/?show=profit")
        self.assertContains(response, "Estimated profit per finished product")

    def test_warehouse_group_has_warehouse_screens_but_no_profit(self):
        from django.contrib.auth.models import Group
        group = Group.objects.get(name="Warehouse")
        codenames = set(group.permissions.values_list("codename", flat=True))
        self.assertIn("view_inventory", codenames)
        self.assertIn("edit_purchase_orders", codenames)
        self.assertNotIn("view_profit", codenames)

    def test_wrong_password_is_refused(self):
        self.make_user("viewer", group="Viewer")
        response = self.client.post("/login/", {"username": "viewer", "password": "wrong"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)


# ---------------------------------------------------------------------------
# Screens: every page renders, permissions gate them, and the write flows work.
# ---------------------------------------------------------------------------

import csv
import io
import json
import re
from datetime import date, timedelta

from django.test import override_settings
from django.urls import reverse
from openpyxl import load_workbook

from cosmetics_erp.services.excel import workbook_bytes
from erp.bridge import open_erp_connection
from cosmetics_erp.services.planning import current_plan_start
from cosmetics_erp.services.schedule import set_week


class ScreenTestBase(TestCase):
    """Gives each test a fresh ERP database (demo data is created on first use) and a logged-in user."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.override = override_settings(ERP_DB_PATH=str(self.tmp / "erp.db"))
        self.override.enable()
        self.addCleanup(self.override.disable)
        from erp.bridge import open_erp_connection
        open_erp_connection().close()  # creates the schema and demo data in the temp database
        self.client = Client()
        self.user = User.objects.create_user(username="admin", password="pw-test-123")
        self.user.groups.add(Group.objects.get(name="Admin"))
        self.client.login(username="admin", password="pw-test-123")

    def erp(self):
        """The ERP database the app is using, opened directly for assertions."""
        import sqlite3
        return sqlite3.connect(self.tmp / "erp.db")

    def query(self, sql, *args):
        conn = self.erp()
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def first_sku(self, item_type):
        return self.query("SELECT sku FROM Catalog WHERE item_type = ? ORDER BY sku", item_type)[0][0]


class ScreensRenderTests(ScreenTestBase):
    PAGES = [
        "/", "/inventory/", "/inventory/?tab=po", "/inventory/?tab=sup", "/inventory/?tab=edit",
        "/inventory/?tab=count", "/inventory/?tab=import&wh=BULK", "/inventory/?wh=PKG", "/inventory/?wh=FG",
        "/po-list/", "/projects/", "/alt-skus/", "/prr/?kind=packaging", "/prr/export/?kind=packaging&only=short", "/shipments/", "/scenarios/", "/production-planning/?view=packaging", "/purchase-orders/", "/mrp/", "/mrp/export/", "/batches/", "/batches/?tab=receipt",
        "/batches/?tab=trace", "/bom/", "/bom/tree/2001/", "/bom/?mode=new", "/production/", "/packaging/?view=bulk",
        "/packaging/?view=pkg", "/master-work/", "/quick-command/", "/audit/",
    ]

    def test_every_screen_renders_for_admin(self):
        for url in self.PAGES:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, url)

    def test_hebrew_default_and_english_toggle(self):
        response = self.client.get("/inventory/")
        self.assertContains(response, 'dir="rtl"')
        self.client.post("/settings/language/en/")
        response = self.client.get("/inventory/")
        self.assertContains(response, 'dir="ltr"')
        self.assertContains(response, "Warehouses (stock, expiry &amp; PO)")

    def test_weight_unit_switch_changes_labels(self):
        self.client.post("/settings/language/en/")
        self.client.post("/settings/unit/g/")
        response = self.client.get("/inventory/?wh=RAW")
        self.assertContains(response, "(g)")

    def test_dark_theme_switch(self):
        self.client.post("/settings/theme/dark/")
        response = self.client.get("/")
        self.assertContains(response, 'data-theme="dark"')

    def test_external_next_is_not_followed(self):
        response = self.client.post("/settings/language/en/", {"next": "https://evil.example/"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)


class PermissionTests(ScreenTestBase):
    def test_viewer_is_refused_on_warehouse_screen(self):
        Viewer = User.objects.create_user(username="viewer", password="pw-test-123")
        Viewer.groups.add(Group.objects.get(name="Viewer"))
        self.client.login(username="viewer", password="pw-test-123")
        self.assertEqual(self.client.get("/inventory/").status_code, 403)
        self.assertEqual(self.client.get("/audit/").status_code, 403)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_warehouse_cannot_post_to_mrp(self):
        Wh = User.objects.create_user(username="wh", password="pw-test-123")
        Wh.groups.add(Group.objects.get(name="Warehouse"))
        self.client.login(username="wh", password="pw-test-123")
        response = self.client.post("/mrp/", {"action": "create", "confirmed": "1"})
        self.assertEqual(response.status_code, 403)

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        response = self.client.get("/inventory/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])


class PurchaseOrderListTests(ScreenTestBase):
    def test_list_shows_every_order_and_filters_by_search(self):
        response = self.client.get("/po-list/")
        self.assertEqual(response.status_code, 200)
        total = self.query("SELECT COUNT(*) FROM PurchaseOrders")[0][0]
        self.assertContains(response, f"Order list ({total})".replace("Order list", "רשימת הזמנות"))
        po = self.query("SELECT po_number FROM PurchaseOrders ORDER BY po_id LIMIT 1")[0][0]
        response = self.client.get("/po-list/", {"q": po})
        self.assertContains(response, po)

    def test_viewer_with_list_permission_can_open_list_but_not_management(self):
        from django.contrib.auth.models import Permission
        Reader = User.objects.create_user(username="reader", password="pw-test-123")
        Reader.user_permissions.add(Permission.objects.get(codename="view_po_list"))
        self.client.login(username="reader", password="pw-test-123")
        self.assertEqual(self.client.get("/po-list/").status_code, 200)
        self.assertEqual(self.client.get("/purchase-orders/").status_code, 403)


class QuickCommandTests(ScreenTestBase):
    def test_command_is_reviewed_then_applied(self):
        sku = self.first_sku("FG")
        before = self.query("SELECT qty_units FROM Catalog WHERE sku=?", sku)[0][0]
        self.client.post("/quick-command/", {"action": "submit", "command": f"add 5 units to {sku}"})
        self.assertEqual(self.query("SELECT qty_units FROM Catalog WHERE sku=?", sku)[0][0], before)  # not yet
        self.client.post("/quick-command/", {"action": "confirm", "confirmed": "1"})
        self.assertEqual(self.query("SELECT qty_units FROM Catalog WHERE sku=?", sku)[0][0], before + 5)

    def test_wrong_unit_is_refused(self):
        sku = self.first_sku("RAW")
        self.client.post("/quick-command/", {"action": "submit", "command": f"add 5 units to {sku}"})
        self.assertIsNone(self.client.session.get("pending:quick_command"))

    def test_undo_restores_stock(self):
        sku = self.first_sku("FG")
        before = self.query("SELECT qty_units FROM Catalog WHERE sku=?", sku)[0][0]
        self.client.post("/quick-command/", {"action": "submit", "command": f"add 7 units to {sku}"})
        self.client.post("/quick-command/", {"action": "confirm", "confirmed": "1"})
        self.client.post("/undo/quick_command/stock/", {"next": "/quick-command/"})
        self.assertEqual(self.query("SELECT qty_units FROM Catalog WHERE sku=?", sku)[0][0], before)


class PurchaseOrderTests(ScreenTestBase):
    def test_receive_order_creates_batch_and_marks_received(self):
        po = self.query("SELECT po_number, sku FROM PurchaseOrders WHERE status NOT IN ('Received','Cancelled') ORDER BY po_id LIMIT 1")
        if not po:
            self.skipTest("demo data has no open purchase order")
        po_number, sku = po[0]
        self.client.get(f"/purchase-orders/?po={po_number}")
        self.client.post("/purchase-orders/", {
            "action": "receipt_review", "po_number": po_number, "batch": f"TEST-{sku}",
            "expiry": (date.today() + timedelta(days=200)).isoformat(),
        })
        self.client.post("/purchase-orders/", {"action": "receipt_confirm", "confirmed": "1"})
        status = self.query("SELECT status FROM PurchaseOrders WHERE po_number=?", po_number)[0][0]
        self.assertEqual(status, "Received")
        self.assertEqual(self.query("SELECT COUNT(*) FROM Batches WHERE sku=? AND batch_no=?", sku, f"TEST-{sku}")[0][0], 1)

    def test_an_order_received_in_another_tab_is_not_received_again(self):
        po = self.query("SELECT po_number, sku FROM PurchaseOrders WHERE status NOT IN ('Received','Cancelled') ORDER BY po_id LIMIT 1")
        if not po:
            self.skipTest("demo data has no open purchase order")
        po_number, sku = po[0]
        self.client.post("/purchase-orders/", {
            "action": "receipt_review", "po_number": po_number, "batch": f"TWICE-{sku}",
            "expiry": (date.today() + timedelta(days=200)).isoformat(),
        })
        conn = open_erp_connection()
        conn.execute("UPDATE PurchaseOrders SET status='Received' WHERE po_number=?", (po_number,))
        conn.commit()
        conn.close()
        self.client.post("/purchase-orders/", {"action": "receipt_confirm", "confirmed": "1"})
        self.assertEqual(self.query("SELECT COUNT(*) FROM Batches WHERE sku=? AND batch_no=?", sku, f"TWICE-{sku}")[0][0], 0)

    def test_po_edit_requires_review_before_save(self):
        response = self.client.get("/purchase-orders/")
        rows = response.context["editable"]
        self.assertTrue(rows)
        po_number = rows[0]["po_number"]
        data = {"action": "po_review", "row_count": str(len(rows))}
        for i, r in enumerate(rows):
            data[f"po_id_{i}"] = str(r.get("po_id", ""))
            for f in ("po_number", "sku", "supplier", "order_qty_units", "order_weight_grams", "unit_price", "order_date", "eta_date", "target_wh", "status"):
                data[f"{f}_{i}"] = str(r.get(f, ""))
        data["supplier_0"] = "Changed Supplier"
        self.client.post("/purchase-orders/", data)
        self.assertEqual(self.query("SELECT supplier FROM PurchaseOrders WHERE po_number=?", po_number)[0][0] != "Changed Supplier", True)
        self.assertIsNotNone(self.client.session.get("pending:po"))
        self.client.post("/purchase-orders/", {"action": "po_confirm", "confirmed": "1"})
        self.assertEqual(self.query("SELECT supplier FROM PurchaseOrders WHERE po_number=?", po_number)[0][0], "Changed Supplier")

    def test_save_on_a_new_row_adds_only_that_order(self):
        before = self.query("SELECT COUNT(*) FROM PurchaseOrders")[0][0]
        sku = self.client.get("/purchase-orders/").context["editable"][0]["sku"]
        data = {"row_count": "1", "save_row": "0", "po_id_0": "", "po_number_0": "PO-ONE", "sku_0": sku, "supplier_0": "X",
                "order_qty_units_0": "5", "eta_date_0": "2027-01-05", "status_0": "Draft"}
        self.client.post("/purchase-orders/", data)
        self.assertEqual(self.query("SELECT COUNT(*) FROM PurchaseOrders")[0][0], before + 1)
        self.assertEqual(self.query("SELECT status FROM PurchaseOrders WHERE po_number='PO-ONE'"), [("Draft",)])
        self.client.post("/purchase-orders/", data)  # the same number again is refused
        self.assertEqual(self.query("SELECT COUNT(*) FROM PurchaseOrders")[0][0], before + 1)

    def test_save_on_an_existing_row_changes_only_that_order(self):
        rows = self.client.get("/purchase-orders/").context["editable"]
        r = rows[0]
        data = {"row_count": "1", "save_row": "0", "po_id_0": str(r["po_id"]), "po_number_0": r["po_number"], "sku_0": r["sku"],
                "supplier_0": "Row Supplier", "order_qty_units_0": r["order_qty_units"], "order_weight_grams_0": r["order_weight_grams"],
                "eta_date_0": r["eta_date"], "status_0": r["status"]}
        count = self.query("SELECT COUNT(*) FROM PurchaseOrders")[0][0]
        self.client.post("/purchase-orders/", data)
        self.assertEqual(self.query("SELECT supplier FROM PurchaseOrders WHERE po_number=?", r["po_number"])[0][0], "Row Supplier")
        self.assertEqual(self.query("SELECT COUNT(*) FROM PurchaseOrders")[0][0], count)
        self.client.post("/purchase-orders/", {"delete_rows": "1", "row_count": "1", "delete_0": "1", "po_id_0": str(r["po_id"])})
        self.assertEqual(self.query("SELECT COUNT(*) FROM PurchaseOrders")[0][0], count - 1)

    def test_mark_arrived_receives_the_order_in_one_step(self):
        conn = open_erp_connection()
        po_number, sku = conn.execute("SELECT po_number, sku FROM PurchaseOrders WHERE status NOT IN ('Received','Cancelled') AND (order_qty_units > 0 OR order_weight_grams > 0) LIMIT 1").fetchone()
        conn.close()
        self.client.post("/purchase-orders/", {"quick_po": po_number})
        self.assertEqual(self.query("SELECT status FROM PurchaseOrders WHERE po_number=?", po_number), [("Received",)])
        self.assertTrue(self.query("SELECT 1 FROM Batches WHERE po_number=?", po_number))
        self.client.post("/purchase-orders/", {"quick_po": po_number})  # a second click receives nothing more
        self.assertEqual(self.query("SELECT COUNT(*) FROM Batches WHERE po_number=?", po_number)[0][0], 1)

    def test_a_new_order_is_saved_as_a_draft(self):
        response = self.client.get("/purchase-orders/")
        self.assertTrue(response.context["suppliers"])
        rows = response.context["editable"]
        sku = rows[0]["sku"]
        data = {"action": "po_review", "row_count": "1", "po_id_0": "", "po_number_0": "PO-NEW-1", "sku_0": sku,
                "supplier_0": response.context["suppliers"][0], "order_qty_units_0": "5", "eta_date_0": "2027-01-05", "status_0": ""}
        self.client.post("/purchase-orders/", data)
        self.client.post("/purchase-orders/", {"action": "po_confirm", "confirmed": "1"})
        self.assertEqual(self.query("SELECT status FROM PurchaseOrders WHERE po_number='PO-NEW-1'"), [("Draft",)])


class MrpTests(ScreenTestBase):
    def test_mrp_creates_monthly_draft_orders(self):
        response = self.client.get("/mrp/")
        if not response.context["has_suggestions"]:
            self.skipTest("demo plan needs nothing to buy")
        self.client.post("/mrp/", {"action": "create", "confirmed": "1"})
        drafts = self.query("SELECT po_number, sku, eta_date FROM PurchaseOrders WHERE status = 'Draft'")
        self.assertTrue(drafts)
        self.assertTrue(all(po.startswith("MRP-") for po, _, _ in drafts))
        pairs = [(sku, eta[:7]) for _, sku, eta in drafts]
        self.assertEqual(len(pairs), len(set(pairs)))

    def test_mrp_excel_download(self):
        response = self.client.get("/mrp/export/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        sheet = load_workbook(io.BytesIO(response.content)).active
        self.assertEqual(sheet["A2"].value, 'מק"ט')

    def test_table_export_formats_the_rows_it_is_given(self):
        response = self.client.post("/export/excel/", json.dumps({
            "title": "מלאי", "rtl": True, "headers": ['מק"ט', "שם פריט", "תאריך"],
            "rows": [["1001", "=1+1", "2027-11-27"]],
        }), content_type="application/json")
        sheet = load_workbook(io.BytesIO(response.content)).active
        self.assertEqual([str(r) for r in sheet.merged_cells.ranges], ["A1:C1"])
        self.assertEqual(sheet["A1"].fill.fgColor.rgb[-6:], "215C98")
        self.assertEqual(sheet["A2"].fill.fgColor.rgb[-6:], "A6C9EC")
        self.assertEqual(sheet["A3"].value, 1001)
        self.assertEqual((sheet["B3"].value, sheet["B3"].data_type), ("=1+1", "s"))
        self.assertEqual(sheet["C3"].value.date(), date(2027, 11, 27))
        self.assertEqual(sheet["C3"].border.bottom.style, "thin")

    def test_excel_numbers_stay_numbers_and_codes_stay_text(self):
        values = ["1,000,000", "-3.50", "₪4,532", "86.3%", "00123", "72 ק\"ג"]
        data = workbook_bytes("t", [str(i) for i in range(len(values))], [values])
        cells = list(load_workbook(io.BytesIO(data)).active[3])
        self.assertEqual([c.value for c in cells[:4]], [1000000, -3.5, 4532, 0.863])
        self.assertEqual([c.number_format for c in cells[:4]], ["#,##0", "0.00", '"₪"#,##0', "0.0%"])
        self.assertEqual([c.value for c in cells[4:]], ["00123", values[5]])
        self.assertEqual(cells[5].alignment.readingOrder, 2)

    def test_table_export_refuses_bad_input_and_visitors(self):
        bad = self.client.post("/export/excel/", "{}", content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.get("/export/excel/").status_code, 405)
        self.client.logout()
        away = self.client.post("/export/excel/", "{}", content_type="application/json")
        self.assertEqual(away.status_code, 302)


class ScheduleAndRunTests(ScreenTestBase):
    def test_quick_planner_sets_week_and_can_be_undone(self):
        sku = self.first_sku("FG")
        self.client.post("/production/", {"action": "plan"})  # no-op submit with missing values is refused
        week = (current_plan_start() + timedelta(weeks=2)).isoformat()
        planned = "SELECT qty FROM PlanWeeks WHERE parent_sku=? AND week_start=?"
        self.client.post("/master-work/", {"action": "plan", "plan_sku": sku, "plan_week": week, "plan_qty": "42"})
        self.assertEqual(self.query(planned, sku, week), [(42,)])
        self.client.post(f"/undo/master_work/schedule/", {"next": "/master-work/"})
        self.assertNotEqual(self.query(planned, sku, week), [(42,)])

    def test_production_run_posts_and_creates_bulk_batch(self):
        bulk = self.first_sku("BULK")
        self.client.post("/production/", {
            "action": "run", "bulk_sku": bulk, "kg": "1", "batch": "RUN-TEST-1",
            "expiry": (date.today() + timedelta(days=180)).isoformat(),
        })
        # Starting a run only chooses lots; nothing is stored before the confirmation.
        count = "SELECT COUNT(*) FROM Batches WHERE sku=? AND batch_no='RUN-TEST-1'"
        self.assertEqual(self.query(count, bulk)[0][0], 0)
        components = self.client.get("/production/").context["runs"]["components"]
        amounts = {f"lot_{lot['batch_id']}": lot["value"] for c in components for lot in c["lots"]}
        self.client.post("/production/", {"action": "run_review", "unit": "kg", **amounts})
        token = self.client.session["pending:run_production"]["token"]
        self.client.post("/production/", {"action": "run_confirm", "confirmed": "1", "token": token})
        self.assertEqual(self.query(count, bulk)[0][0], 1)

    def test_packaging_run_with_zero_units_is_refused(self):
        self.client.post("/settings/language/en/")
        fg = self.first_sku("FG")
        response = self.client.post("/packaging/", {"action": "run", "fg_sku": fg, "units": "0", "expiry": date.today().isoformat()}, follow=True)
        self.assertContains(response, "at least one unit")


class CatalogAndCountTests(ScreenTestBase):
    def test_catalog_editor_review_then_confirm(self):
        response = self.client.get("/inventory/?tab=edit")
        rows = response.context["catalog_editable"]
        data = {"action": "review", "row_count": str(len(rows))}
        for i, r in enumerate(rows):
            for f in ("sku", "name", "item_type", "stock_val", "open_orders", "stock_movements", "main_supplier", "alt_suppliers", "last_stock_entry"):
                data[f"{f}_{i}"] = str(r.get(f, "") or "")
        data["name_0"] = data["name_0"] + " (edited)"
        self.client.post("/inventory/?tab=edit", data)
        self.assertIsNotNone(self.client.session.get("pending:catalog"))
        self.client.post("/inventory/?tab=edit", {"action": "confirm", "confirmed": "1"})
        names = self.query("SELECT name FROM Catalog WHERE sku=?", rows[0]["sku"])
        self.assertTrue(names[0][0].endswith("(edited)"))

    def test_count_difference_is_applied_after_confirmation(self):
        sku = self.first_sku("PKG")
        response = self.client.get("/inventory/?tab=count&wh=PKG")
        rows = response.context["count_rows"]
        index = next(i for i, r in enumerate(rows) if r["sku"] == sku)
        # The form posts every counted field; unchanged rows keep the system value.
        data = {"action": "review"}
        for i, r in enumerate(rows):
            data[f"counted_{i}"] = "999" if i == index else str(r["system"])
        self.client.post("/inventory/?tab=count&wh=PKG", data)
        self.assertIsNotNone(self.client.session.get("pending:count"))
        self.client.post("/inventory/?tab=count&wh=PKG", {"action": "confirm", "confirmed": "1"})
        self.assertEqual(self.query("SELECT qty_units FROM Catalog WHERE sku=?", sku)[0][0], 999)


class ErpImportTests(ScreenTestBase):
    def _csv(self, rows):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["MATNR", "LABST"])
        writer.writerows(rows)
        return io.BytesIO(out.getvalue().encode("utf-8"))

    def test_stock_import_upload_map_confirm(self):
        sku = self.first_sku("PKG")
        upload = self._csv([[sku, "250"]])
        upload.name = "stock.csv"
        self.client.post("/inventory/?tab=import&wh=PKG", {"action": "upload", "file": upload})
        self.assertIsNotNone(self.client.session.get("pending:import_file"))
        self.client.post("/inventory/?tab=import&wh=PKG", {
            "action": "map", "kind": "stock", "unit": "kg", "map_sku": "MATNR", "map_qty": "LABST",
        })
        self.assertIsNotNone(self.client.session.get("pending:import"))
        self.client.post("/inventory/?tab=import&wh=PKG", {"action": "confirm", "confirmed": "1"})
        self.assertEqual(self.query("SELECT qty_units FROM Catalog WHERE sku=?", sku)[0][0], 250)


class BomTests(ScreenTestBase):
    def test_new_bulk_tree_is_saved(self):
        raw = self.first_sku("RAW")
        response = self.client.post("/bom/", {
            "mode": "new", "new_sku": "NEW-BULK-1", "new_name": "Test bulk", "new_type": "BULK",
            "row_count": "1", "comp_0": raw, "qty_0": "250", "confirmed": "1",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT COUNT(*) FROM BOM WHERE parent_sku='NEW-BULK-1'")[0][0], 1)

    def test_tree_with_wrong_component_type_is_refused(self):
        raw = self.first_sku("RAW")
        response = self.client.post("/bom/", {
            "mode": "new", "new_sku": "NEW-FG-BAD", "new_name": "Bad", "new_type": "FG",
            "row_count": "1", "comp_0": raw, "qty_0": "5", "confirmed": "1",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.query("SELECT COUNT(*) FROM Catalog WHERE sku='NEW-FG-BAD'")[0][0], 0)


class ExpiredDateTests(ScreenTestBase):
    def set_expiry(self, *dates):
        """The first active batches get these dates; every other batch gets none."""
        self.client.get("/")  # creates the test database
        conn = self.erp()
        conn.execute("UPDATE Batches SET expiry_date = ''")
        batches = [r[0] for r in conn.execute(
            "SELECT batch_id FROM Batches WHERE status = 'Active' LIMIT ?", (len(dates),))]
        for batch, expiry in zip(batches, dates):
            conn.execute("UPDATE Batches SET expiry_date = ? WHERE batch_id = ?", (expiry.isoformat(), batch))
        conn.commit()
        conn.close()

    def test_the_dashboard_opens_on_the_expired_batches(self):
        self.set_expiry(date(2001, 2, 3), date(2000, 1, 31))
        page = self.client.get("/")
        self.assertContains(page, 'href="?show=expired" aria-current="true"')
        (block,) = page.context["blocks"]
        self.assertEqual(len(block["table"]["rows"]), 2)
        self.assertIn("31/01/2000", block["table"]["rows"][0][4])  # the longest expired comes first

    def test_the_soon_tab_lists_the_next_30_days_and_then_the_later_dates(self):
        today = date.today()
        self.set_expiry(today - timedelta(days=1), today + timedelta(days=20), today + timedelta(days=2),
                        today + timedelta(days=31))
        context = self.client.get("/?show=soon").context
        soon, later = context["blocks"]
        self.assertEqual([row[5] for row in soon["table"]["rows"]], ["2", "20"])
        self.assertEqual([row[5] for row in later["table"]["rows"]], ["31"])
        self.assertEqual([t["key"] for t in context["tabs"] if t["active"]], ["soon"])
        self.assertEqual([t["value"] for t in context["tabs"][:2]], [1, 2])

    def test_each_tab_shows_its_own_table(self):
        columns = {"expired": 6, "soon": 6, "orders": 6, "pack": 4, "profit": 8}
        self.set_expiry(date(2000, 1, 31), date.today())
        for key, width in columns.items():
            with self.subTest(tab=key):
                block = self.client.get(f"/?show={key}").context["blocks"][0]
                self.assertEqual(len(block["table"]["headers"]), width)

    def test_without_expiry_dates_the_dashboard_opens_on_the_orders(self):
        self.set_expiry()
        context = self.client.get("/?show=nonsense").context
        self.assertEqual([t["key"] for t in context["tabs"] if t["active"]], ["orders"])
        self.assertIsNone(self.client.get("/?show=expired").context["blocks"][0]["table"])

    def test_passed_dates_are_red_and_close_ones_yellow(self):
        today = date.today()
        # passed, today, the last day of the warning, one day after it
        dates = [today - timedelta(days=1), today, today + timedelta(days=30), today + timedelta(days=31)]
        self.client.get("/")  # creates the test database
        conn = self.erp()
        conn.execute("UPDATE Batches SET expiry_date = ''")
        batches = [r[0] for r in conn.execute("SELECT batch_id FROM Batches WHERE status = 'Active' LIMIT 4")]
        for batch, expiry in zip(batches, dates):
            conn.execute("UPDATE Batches SET expiry_date = ? WHERE batch_id = ?", (expiry.isoformat(), batch))
        conn.commit()
        conn.close()
        for urls in (("/?show=expired", "/?show=soon"), ("/batches/",)):
            with self.subTest(urls=urls):
                page = "".join(self.client.get(url).content.decode("utf-8") for url in urls)
                marked = {kind: re.findall(rf'class="exp-badge-{kind}" title="[^"]+">([^<]+)</span>', page)
                          for kind in ("bad", "warn")}
                self.assertEqual(marked["bad"], [dates[0].strftime("%d/%m/%Y")])
                self.assertEqual(sorted(marked["warn"]), sorted(d.strftime("%d/%m/%Y") for d in dates[1:3]))
        register = self.client.get("/batches/").content.decode("utf-8")
        self.assertEqual([register.count(f'class="{row}"') for row in ("row-expired", "row-soon")], [1, 2])


class ProductTreeTests(ScreenTestBase):
    """One tree per product: the bulk on one branch, the packaging options on the other."""

    def options(self):
        return self.client.get("/bom/tree/2001/").context["branches"][1]["rows"]

    def test_list_has_one_row_per_bulk_with_its_options(self):
        context = self.client.get("/bom/").context
        bulks = self.query("SELECT COUNT(*) FROM Catalog WHERE item_type = 'BULK'")[0][0]
        self.assertEqual(len(context["products"]), bulks)
        first = next(p for p in context["products"] if p["sku"] == "2001")
        self.assertIn("5001", [o["sku"] for o in first["options"]])
        listed = {o["sku"] for p in context["products"] for o in p["options"]} | {r["sku"] for r in context["loose"]}
        self.assertEqual(listed, {r[0] for r in self.query("SELECT sku FROM Catalog WHERE item_type = 'FG'")})

    def test_a_packaging_option_opens_inside_its_product(self):
        response = self.client.get("/bom/tree/5001/")
        self.assertRedirects(response, "/bom/tree/2001/#opt-5001", fetch_redirect_response=False)
        self.assertContains(self.client.get("/bom/tree/2001/"), 'id="opt-5001"')
        for option in self.options():
            self.assertNotIn("2001", [child["sku"] for child in option["children"]])

    def test_new_option_starts_with_the_bulk_and_joins_the_tree(self):
        editor = self.client.get("/bom/?mode=new&new_type=FG&product=2001")
        self.assertEqual(editor.context["rows"][0]["component_sku"], "2001")
        packaging = self.first_sku("PKG")
        post = {"mode": "new", "product": "2001", "new_sku": "NEW-100", "new_name": "Cream 100 ml", "new_type": "FG",
                "row_count": "2", "comp_0": "2001", "qty_0": "100", "comp_1": packaging, "qty_1": "1"}
        refused = self.client.post("/bom/", post)  # not confirmed yet: what was typed stays in the form
        self.assertEqual([r["component_sku"] for r in refused.context["rows"][:2]], ["2001", packaging])
        saved = self.client.post("/bom/", {**post, "confirmed": "1"})
        self.assertRedirects(saved, "/bom/tree/2001/#opt-NEW-100", fetch_redirect_response=False)
        self.assertIn("NEW-100", [o["sku"] for o in self.options()])

    def test_finished_product_without_a_bulk_keeps_its_own_tree(self):
        conn = self.erp()
        conn.execute("DELETE FROM BOM WHERE parent_sku = '5001' AND component_sku = '2001'")
        conn.commit()
        conn.close()
        self.assertEqual(self.client.get("/bom/tree/5001/").status_code, 200)
        self.assertIn("5001", [r["sku"] for r in self.client.get("/bom/").context["loose"]])


class AuditTests(ScreenTestBase):
    def test_undo_is_logged_and_listed(self):
        sku = self.first_sku("FG")
        self.client.post("/quick-command/", {"action": "submit", "command": f"add 2 units to {sku}"})
        self.client.post("/quick-command/", {"action": "confirm", "confirmed": "1"})
        self.client.post("/undo/quick_command/stock/", {"next": "/quick-command/"})
        response = self.client.get("/audit/")
        actions = [e["action"] for e in response.context["entries"]]
        self.assertTrue(any(a.startswith("UNDO") for a in actions))


class PrrAndSummaryTests(ScreenTestBase):
    def test_prr_colours_follow_the_stock_rule(self):
        response = self.client.get("/prr/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["rows"])
        statuses = {c["status"] for r in response.context["rows"] for c in r["weeks"]}
        self.assertTrue(statuses <= {"green", "yellow", "red", "none"})
        self.assertContains(response, "prr-")

    def test_prr_export_is_formatted_excel_with_one_line_per_week(self):
        components = len(self.client.get("/prr/").context["rows"])
        response = self.client.get("/prr/export/?kind=production")
        self.assertIn("spreadsheetml", response["Content-Type"])
        sheet = load_workbook(io.BytesIO(response.content)).active
        self.assertTrue(sheet.sheet_view.rightToLeft)
        self.assertEqual(sheet["A2"].value, 'מק"ט')
        self.assertEqual(sheet.max_row, 2 + components * 8)

    def test_only_the_shortage_report_is_red(self):
        def colours(url):
            sheet = load_workbook(io.BytesIO(self.client.get(url).content)).active
            return [sheet[cell].fill.fgColor.rgb[-6:] for cell in ("A1", "A2")]

        for kind in ("production", "packaging"):
            self.assertEqual(colours(f"/prr/export/?kind={kind}&only=short"), ["FF0000", "E6B8B7"])
            self.assertEqual(colours(f"/prr/export/?kind={kind}"), ["215C98", "A6C9EC"])

    def test_warehouse_screen_shows_summary_cards(self):
        self.client.post("/settings/language/en/")
        response = self.client.get("/inventory/")
        labels = [m["label"] for m in response.context["summary"]]
        self.assertIn("Unique SKUs", labels)

    def test_viewer_cannot_open_prr(self):
        viewer = User.objects.create_user(username="v2", password="pw-test-123")
        viewer.groups.add(Group.objects.get(name="Viewer"))
        self.client.login(username="v2", password="pw-test-123")
        self.assertEqual(self.client.get("/prr/").status_code, 403)


class PrrNoteTests(ScreenTestBase):
    """The PRR note column: typed notes replace the open-order text, which stays visible."""

    def row(self, sku="1003"):
        return next(r for r in self.client.get("/prr/").context["rows"] if str(r["sku"]) == sku)

    def save(self, note, sku="1003"):
        return self.client.post("/prr/note/", {"sku": sku, "note": note})

    def test_without_a_typed_note_the_open_orders_show(self):
        row = self.row()
        self.assertTrue(row["pos"])
        self.assertEqual((row["note"], row["note_typed"]), (row["pos"], False))
        self.assertContains(self.client.get("/prr/"), 'class="prr-note-input"')

    def test_a_typed_note_is_saved_and_clearing_it_returns_the_orders(self):
        auto = self.row()["pos"]
        saved = self.save("  call the supplier  ")
        self.assertEqual(saved.json(), {"note": "call the supplier", "auto": auto, "typed": True})
        row = self.row()
        self.assertEqual((row["note"], row["note_typed"], row["pos"]), ("call the supplier", True, auto))
        self.assertEqual(self.save("").json(), {"note": auto, "auto": auto, "typed": False})
        self.assertEqual(self.query("SELECT COUNT(*) FROM PrrNotes"), [(0,)])

    def test_saving_the_automatic_text_keeps_it_automatic(self):
        auto = self.row()["pos"]
        self.assertFalse(self.save(auto).json()["typed"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM PrrNotes"), [(0,)])

    def test_bad_input_is_refused(self):
        self.client.get("/prr/")
        self.assertEqual(self.save("x", sku="NOPE").status_code, 404)
        self.assertEqual(self.save("x" * 501).status_code, 400)
        self.assertEqual(self.client.get("/prr/note/").status_code, 405)

    def test_a_user_without_edit_permission_cannot_change_notes(self):
        reader = User.objects.create_user(username="reader", password="pw-test-123")
        reader.user_permissions.add(Permission.objects.get(codename="view_prr"))
        self.client.login(username="reader", password="pw-test-123")
        self.assertNotContains(self.client.get("/prr/"), "prr-note-input")
        self.assertEqual(self.save("x").status_code, 403)


class PrrProductFilterTests(ScreenTestBase):
    """The product filter takes typed SKUs, several at once, and shows what is planned of each."""

    def screen(self, *products, **extra):
        return self.client.get("/prr/", {"product": list(products), **extra})

    def chosen(self, response):
        return [p["sku"] for p in response.context["chosen"]]

    def test_several_products_show_their_components_and_their_plan(self):
        self.client.get("/prr/")
        self.client.post("/master-work/", {"action": "plan", "plan_sku": "2001",
                                           "plan_week": current_plan_start().isoformat(), "plan_qty": "40"})
        response = self.screen("2001", "2002")
        self.assertEqual(self.chosen(response), ["2001", "2002"])
        for row in response.context["rows"]:
            self.assertTrue({"2001", "2002"} & {str(p["sku"]) for p in row["parents"]})
        plan = response.context["plan_rows"]
        self.assertEqual([p["sku"] for p in plan], ["2001", "2002"])
        self.assertEqual(plan[0]["weeks"][0]["text"], "40")
        self.assertEqual(response.context["plan_unit"], 'ק"ג')
        self.assertContains(response, "prr-plan-grid")

    def test_a_product_clicked_in_the_plan_lists_only_its_components(self):
        both = self.screen("2001", "2002")
        link = both.context["plan_rows"][0]["url"]
        self.assertIn("focus=2001", link)
        narrowed = self.client.get(f"/prr/{link}")
        self.assertEqual(narrowed.context["focus"], "2001")
        for row in narrowed.context["rows"]:
            self.assertIn("2001", {str(p["sku"]) for p in row["parents"]})
        self.assertLess(len(narrowed.context["rows"]), len(both.context["rows"]))
        # The plan keeps every chosen product, and the clicked one now leads back to all of them.
        plan = narrowed.context["plan_rows"]
        self.assertEqual([p["active"] for p in plan], [True, False])
        self.assertNotIn("focus", plan[0]["url"])
        self.assertIn("focus=2002", plan[1]["url"])
        self.assertIn("focus=2001", narrowed.context["window"]["next"])
        self.assertNotIn("focus", narrowed.context["chosen"][0]["remove_url"])
        alone = self.screen("2001", focus="2001")
        self.assertEqual((alone.context["focus"], alone.context["plan_rows"][0]["url"]), ("", ""))

    def test_typed_skus_add_to_the_chosen_ones_and_stay_in_the_links(self):
        response = self.screen("", "2002, 2001 2002")
        self.assertEqual(self.chosen(response), ["2002", "2001"])
        window = response.context["window"]
        self.assertEqual([v for k, v in window["keep"] if k == "product"], ["2002", "2001"])
        self.assertIn("product=2002&product=2001", window["next"])
        self.assertNotIn("product=2001", response.context["chosen"][1]["remove_url"])
        self.assertNotIn("product=", response.context["clear_url"])

    def test_an_unknown_sku_and_one_of_the_other_tab_are_explained(self):
        everything = len(self.screen().context["rows"])
        response = self.screen("NOPE", "5001")
        self.assertEqual((self.chosen(response), len(response.context["rows"])), ([], everything))
        notices = response.context["product_notices"]
        self.assertNotIn("url", notices[0])
        self.assertEqual(notices[1]["url"], "?kind=packaging&product=5001")
        packaging = self.screen("5001", kind="packaging")
        self.assertEqual(self.chosen(packaging), ["5001"])
        self.assertEqual(packaging.context["plan_unit"], "יח'")

    def test_the_export_follows_every_chosen_product(self):
        rows = len(self.screen("2001", "2002").context["rows"])
        sheet = load_workbook(io.BytesIO(
            self.client.get("/prr/export/?kind=production&product=2001&product=2002").content)).active
        self.assertEqual(sheet.max_row, 2 + rows * 8)


class YearPlanTests(ScreenTestBase):
    """The plan is stored by date and reaches a year ahead; screens show eight weeks of it."""

    def week(self, index):
        return (current_plan_start() + timedelta(weeks=index)).isoformat()

    def plan(self, sku, index, qty):
        return self.client.post("/master-work/", {"action": "plan", "plan_sku": sku, "plan_week": self.week(index),
                                                  "plan_qty": str(qty)})

    def planned(self, sku):
        return dict(self.query("SELECT week_start, qty FROM PlanWeeks WHERE parent_sku=?", sku))

    def test_any_week_of_the_next_year_can_be_planned(self):
        self.client.get("/prr/")
        self.plan("5001", 52, 70)
        self.assertEqual(self.planned("5001")[self.week(52)], 70)
        self.plan("5001", 53, 70)  # beyond the horizon
        self.assertNotIn(self.week(53), self.planned("5001"))

    def test_every_planning_screen_shows_the_chosen_eight_weeks(self):
        for url in ("/prr/", "/production/", "/packaging/", "/master-work/"):
            with self.subTest(url=url):
                now = self.client.get(url).context["window"]
                self.assertEqual([w["value"] for w in now["weeks"]], [self.week(i) for i in range(8)])
                self.assertEqual((now["previous"], bool(now["next"])), ("", True))
                far = self.client.get(url, {"from": self.week(30)}).context["window"]
                self.assertEqual(far["weeks"][0]["value"], self.week(30))
                last = self.client.get(url, {"from": "2999-01-01"}).context["window"]
                self.assertEqual(last["first"], 0)  # an unknown date shows the current weeks
                end = self.client.get(url, {"from": self.week(52)}).context["window"]
                self.assertEqual((end["weeks"][-1]["value"], end["next"]), (self.week(52), ""))

    def test_the_heading_arrows_move_one_week(self):
        for url in ("/prr/", "/production/", "/packaging/", "/master-work/"):
            with self.subTest(url=url):
                first = self.client.get(url)
                window = first.context["window"]
                self.assertEqual(window["step_previous"], "")
                self.assertEqual(window["step_next"], f"?from={self.week(1)}")
                self.assertContains(first, "week-arrow is-next")
                self.assertNotContains(first, "week-arrow is-prev")
                second = self.client.get(url, {"from": self.week(1)}).context["window"]
                self.assertEqual((second["step_previous"], second["step_next"]), ("?", f"?from={self.week(2)}"))
                end = self.client.get(url, {"from": self.week(52)})
                self.assertEqual(end.context["window"]["step_next"], "")
                self.assertNotContains(end, "week-arrow is-next")

    def test_the_weekly_table_edits_far_weeks_after_review(self):
        weeks = [self.week(i) for i in range(20, 28)]
        url = f"/packaging/?from={weeks[0]}"
        self.client.get(url)
        post = {"action": "sched_review", "edit_week": weeks}
        post.update({f"q_{week}_5001": "0" for week in weeks})
        post[f"q_{weeks[3]}_5001"] = "125"
        self.client.post(url, post)
        self.assertNotIn(weeks[3], self.planned("5001"))  # nothing is saved before the confirmation
        review = self.client.get(url).context["schedule_review"]
        self.assertEqual([r["values"][3] for r in review["rows"]], ["125"])
        self.client.post(url, {"action": "sched_confirm", "confirmed": "1"})
        self.assertEqual(self.planned("5001")[weeks[3]], 125)

    def test_a_far_shortage_is_flagged_and_exported(self):
        self.client.post("/settings/language/en/")
        self.client.get("/prr/")
        conn = self.erp()
        conn.execute("DELETE FROM PlanWeeks")
        set_week(conn, "5001", current_plan_start() + timedelta(weeks=40), 10_000_000)
        conn.commit()
        conn.close()
        rows = self.client.get("/prr/?kind=packaging").context["rows"]
        flagged = [r for r in rows if r["short_later"]]
        self.assertTrue(flagged)
        self.assertEqual(flagged[0]["short_later"]["from"], self.week(40))
        self.assertNotIn("red", {w["status"] for r in rows for w in r["weeks"]})

        def sheet(query):
            return load_workbook(io.BytesIO(self.client.get(f"/prr/export/?kind=packaging{query}").content)).active

        self.assertEqual(sheet("&range=year").max_row, 2 + len(rows) * 53)
        self.assertEqual(sheet("").max_row, 2 + len(rows) * 8)
        self.assertEqual(sheet("&only=short").max_row, 2 + len(flagged) * 53)

    def test_purchase_planning_follows_the_chosen_range(self):
        self.client.get("/mrp/")
        conn = self.erp()
        conn.execute("DELETE FROM PlanWeeks")
        set_week(conn, "5001", current_plan_start() + timedelta(weeks=40), 10_000_000)
        conn.commit()
        conn.close()
        self.assertTrue(self.client.get("/mrp/").context["has_suggestions"])  # a year by default
        self.assertFalse(self.client.get("/mrp/?weeks=8").context["has_suggestions"])
        before = self.query("SELECT COUNT(*) FROM PurchaseOrders")
        self.client.post("/mrp/", {"action": "create", "confirmed": "1", "weeks": "8"})
        self.assertEqual(self.query("SELECT COUNT(*) FROM PurchaseOrders"), before)

    def test_a_week_without_a_plan_is_not_shown_as_short(self):
        self.client.get("/prr/")
        conn = self.erp()
        conn.execute("DELETE FROM PlanWeeks")
        set_week(conn, "5001", current_plan_start(), 10_000_000)  # leaves its stock short from then on
        conn.commit()
        conn.close()
        page = self.client.get("/master-work/", {"from": self.week(20)})
        row = next(r for r in page.context["rows"] if str(r["sku"]) == "5001")
        self.assertEqual([c["planned"] for c in row["weeks"]], [0] * 8)
        self.assertNotContains(page, "week-cell stock-short")
        self.assertContains(page, "week-cell stock-idle")

    def test_the_old_eight_columns_move_to_dates_once(self):
        from cosmetics_erp.services.schedule import MIGRATED_KEY, migrate_week_columns
        self.client.get("/prr/")
        conn = self.erp()
        conn.execute("DELETE FROM PlanWeeks")
        conn.execute("DELETE FROM WeeklySchedule")
        conn.execute("INSERT INTO WeeklySchedule (parent_sku, W1, W3) VALUES ('5001', 5, 7)")
        conn.execute("DELETE FROM Settings WHERE key = ?", (MIGRATED_KEY,))
        anchor = date(2026, 11, 22)
        migrate_week_columns(conn, anchor)
        conn.execute("UPDATE WeeklySchedule SET W1 = 99")
        migrate_week_columns(conn, anchor)  # the second time changes nothing
        rows = conn.execute("SELECT week_start, qty FROM PlanWeeks ORDER BY week_start").fetchall()
        conn.close()
        self.assertEqual(rows, [("2026-11-22", 5), ("2026-12-06", 7)])


class ScenarioPrivacyTests(ScreenTestBase):
    def setUp(self):
        super().setUp()
        from django.contrib.auth.models import User as AuthUser
        from erp.models import Scenario
        self.Scenario = Scenario
        self.other = AuthUser.objects.create_user(username="other", password="pw-test-123")
        self.other.groups.add(Group.objects.get(name="Warehouse"))

    def test_owner_creates_and_saves_a_scenario(self):
        self.client.post("/scenarios/", {"action": "create", "name": "Plan A"})
        scenario = self.Scenario.objects.get(name="Plan A")
        week = (current_plan_start() + timedelta(weeks=40)).isoformat()
        self.client.post("/scenarios/", {
            "action": "save", "scenario_id": scenario.pk, "row_count": "1",
            "line_sku_0": "5001", "line_week_0": week, "line_qty_0": "100",
        })
        scenario.refresh_from_db()
        self.assertEqual(scenario.lines, [{"sku": "5001", "week_start": week, "qty": 100.0}])
        self.assertContains(self.client.get(f"/scenarios/?id={scenario.pk}"), f'value="{week}" selected')

    def test_private_scenario_is_hidden_from_other_users(self):
        scenario = self.Scenario.objects.create(owner=self.user, name="Secret", lines=[])
        self.client.login(username="other", password="pw-test-123")
        self.assertEqual(self.client.get(f"/scenarios/?id={scenario.pk}").status_code, 404)

    def test_shared_scenario_is_visible_but_not_editable_by_others(self):
        scenario = self.Scenario.objects.create(owner=self.user, name="Shared", lines=[], shared=True)
        self.client.login(username="other", password="pw-test-123")
        self.assertEqual(self.client.get(f"/scenarios/?id={scenario.pk}").status_code, 200)
        self.client.post("/scenarios/", {"action": "delete", "scenario_id": scenario.pk})
        self.assertTrue(self.Scenario.objects.filter(pk=scenario.pk).exists())


class LookTests(ScreenTestBase):
    """A look changes style and menu layout only: every screen and control stays reachable."""

    def test_rose_is_the_standard_look(self):
        page = self.client.get("/")
        self.assertContains(page, 'data-look="rose"')
        self.assertContains(page, 'class="topnav"')
        self.assertContains(page, "erp/looks/rose.css")

    def test_every_look_keeps_every_control(self):
        for look in ("rose", "teal", ""):
            with self.subTest(look=look), self.settings(ERP_LOOK=look):
                page = self.client.get("/batches/")
                for target in ("/settings/language/", "/settings/unit/", "/settings/theme/", "/logout/",
                               "/menu-order/"):
                    self.assertContains(page, target)

    def test_every_screen_is_reachable_from_the_top_menu(self):
        every = {item["url"] for item in self.client.get("/").context["nav"]}
        reached = set()
        for group in self.client.get("/").context["nav_groups"]:
            page = self.client.get(group["items"][0]["url"])
            shown = next(g for g in page.context["nav_groups"] if g["open"])
            for item in shown["items"]:
                self.assertContains(page, f'href="{item["url"]}"')
                reached.add(item["url"])
        self.assertEqual(reached, every)


class MenuOrderTests(ScreenTestBase):
    def test_admin_moves_a_menu_item_up(self):
        from erp.layout import saved_menu_order
        before = [i['key'] for i in self.client.get('/').context['nav']]
        target = before[2]
        expected = list(before)
        idx = expected.index(target)
        expected[idx - 1], expected[idx] = expected[idx], expected[idx - 1]
        self.client.post('/menu-order/', {'action': 'up', 'key': target})
        after = [i['key'] for i in self.client.get('/').context['nav']]
        self.assertEqual(after, expected)
        self.assertEqual(saved_menu_order(), expected)

    def test_reset_returns_default_order(self):
        self.client.post('/menu-order/', {'action': 'up', 'key': 'purchase_orders'})
        self.client.post('/menu-order/', {'action': 'reset'})
        from erp.layout import saved_menu_order
        self.assertEqual(saved_menu_order(), [])

    def areas(self):
        return [g["key"] for g in self.client.get('/').context['nav_groups']]

    def test_the_order_arranged_in_the_top_menu_is_saved(self):
        page = self.client.get('/batches/')
        self.assertContains(page, 'menu-edit-start')
        self.assertContains(page, 'erp/menu-edit.js')
        areas = self.areas()
        screens = [i['key'] for i in self.client.get('/').context['nav']]
        response = self.client.post('/menu-order/', {
            'action': 'layout', 'next': '/batches/',
            'areas': ','.join(reversed(areas)) + ',nonsense',
            'items': ','.join(reversed(screens)) + ',nonsense',
        })
        self.assertRedirects(response, '/batches/', fetch_redirect_response=False)
        self.assertEqual(self.areas(), list(reversed(areas)))
        self.assertEqual([i['key'] for i in self.client.get('/').context['nav']], list(reversed(screens)))
        self.client.post('/menu-order/', {'action': 'reset'})
        self.assertEqual(self.areas(), areas)

    def test_an_outside_address_is_not_followed_after_saving(self):
        response = self.client.post('/menu-order/', {'action': 'reset', 'next': 'https://example.com/'})
        self.assertRedirects(response, '/menu-order/', fetch_redirect_response=False)

    def test_only_who_may_reorder_gets_the_reorder_controls(self):
        viewer = User.objects.create_user(username='viewer3', password='pw-test-123')
        viewer.groups.add(Group.objects.get(name='Viewer'))
        self.client.login(username='viewer3', password='pw-test-123')
        page = self.client.get('/')
        self.assertNotContains(page, 'menu-edit')
        self.assertNotContains(page, ' hidden>')

    def test_non_admin_cannot_change_the_menu(self):
        Viewer = User.objects.create_user(username='viewer2', password='pw-test-123')
        Viewer.groups.add(Group.objects.get(name='Viewer'))
        self.client.login(username='viewer2', password='pw-test-123')
        self.assertEqual(self.client.get('/menu-order/').status_code, 403)


class OneLanguageNameTests(ScreenTestBase):
    def test_bom_tree_shows_only_the_page_language(self):
        self.client.post("/settings/language/en/")
        english = self.client.get("/bom/tree/5001/", follow=True).content.decode("utf-8")
        self.assertIn("Cream Base", english)
        self.assertNotIn("בסיס אמולסיה לקרם", english)
        self.client.post("/settings/language/he/")
        hebrew = self.client.get("/bom/tree/5001/", follow=True).content.decode("utf-8")
        self.assertIn("בסיס אמולסיה לקרם", hebrew)
        self.assertNotIn("Cream Base", hebrew)


class WeekWindowArrivalTests(ScreenTestBase):
    """The week windows say when each open purchase order is due."""

    def test_window_shows_the_arrival_date_and_the_next_arrival(self):
        self.client.post("/settings/language/en/")
        rows = self.client.get("/prr/").context["rows"]
        weeks = next(r for r in rows if str(r["sku"]) == "1003")["weeks"]
        arriving = next(i for i, week in enumerate(weeks) if week["incoming"])
        self.assertEqual([a["kind"] for a in weeks[arriving]["arrivals"]][0], "now")
        self.assertEqual(weeks[-1]["arrivals"][0]["kind"], "past")
        self.assertContains(self.client.get("/prr/"), "Arrives this week")

    def test_item_without_an_open_order_says_so(self):
        self.client.post("/settings/language/en/")
        conn = self.erp()
        conn.execute("DELETE FROM PurchaseOrders")
        conn.commit()
        conn.close()
        for url in ("/prr/", "/production-planning/?view=master_work"):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), "No open purchase order for this item")


class SmallFormulaQuantityTests(ScreenTestBase):
    def test_a_few_grams_in_a_formula_do_not_read_as_zero(self):
        self.client.post("/settings/language/en/")
        conn = self.erp()
        conn.execute("UPDATE BOM SET req_weight_grams = 1.5 WHERE parent_sku = '2001' AND component_sku = '1003'")
        conn.commit()
        conn.close()
        self.assertContains(self.client.get("/bom/tree/2001/"), "1.5 g")


class PrrQuietWeekTests(ScreenTestBase):
    """A week without production still shows the stock; a shared material counts every product."""

    def plan(self, **weeks_by_parent):
        conn = self.erp()
        conn.execute("DELETE FROM PlanWeeks")
        for parent, (week, qty) in weeks_by_parent.items():
            set_week(conn, parent[1:], current_plan_start() + timedelta(weeks=int(week[1:]) - 1), qty)
        conn.commit()
        conn.close()

    def weeks(self, sku):
        rows = self.client.get("/prr/").context["rows"]
        return next(r for r in rows if str(r["sku"]) == sku)["weeks"]

    def test_week_without_production_shows_the_stock(self):
        self.client.post("/settings/language/en/")
        self.plan()
        cell = self.weeks("1002")[0]
        self.assertEqual(cell["status"], "none")
        page = self.client.get("/prr/")
        self.assertContains(page, f'<span class="prr-value">{cell["value"]}</span>')
        self.assertContains(page, "No production uses this item this week")

    def test_material_used_by_an_earlier_product_is_not_idle(self):
        # 1003 goes into 2001 and 2002; only the first one is planned.
        self.plan(p2001=("W1", 1))
        cell = self.weeks("1003")[0]
        self.assertNotEqual(cell["status"], "none")
        self.assertGreater(cell["used"], 0)


class SampleDataCommandTests(ScreenTestBase):
    """load_sample_data replaces the data with the four sample formulas, after a copy."""

    def load(self, *args):
        from io import StringIO
        from django.core.management import call_command
        call_command("load_sample_data", *args, stdout=StringIO())

    def test_loads_formulas_pack_sizes_and_orders(self):
        self.load("--yes")
        self.load("--yes")  # loading again gives the same result
        totals = self.query("SELECT parent_sku, ROUND(SUM(req_weight_grams), 3) FROM BOM "
                            "WHERE comp_type = 'RAW' GROUP BY parent_sku ORDER BY parent_sku")
        self.assertEqual(totals, [("2001", 1000), ("2002", 1000), ("2003", 1000), ("2004", 1000)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM Catalog WHERE item_type = 'FG'"), [(6,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM PurchaseOrders"), [(25,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM Catalog WHERE primary_warehouse = 'WH_COLOR'"), [(5,)])
        rows = self.client.get("/prr/").context["rows"]
        statuses = {week["status"] for row in rows for week in row["weeks"]}
        self.assertEqual(statuses, {"green", "yellow", "red", "none"})
        self.assertTrue(list(self.tmp.glob("*.bak")))

    def test_without_confirmation_nothing_changes(self):
        from unittest import mock
        from django.core.management import CommandError
        before = self.query("SELECT sku, name FROM Catalog ORDER BY sku")
        with mock.patch("builtins.input", return_value="no"), self.assertRaises(CommandError):
            self.load()
        self.assertEqual(self.query("SELECT sku, name FROM Catalog ORDER BY sku"), before)
        self.assertFalse(list(self.tmp.glob("*.bak")))


class LotRunBase(ScreenTestBase):
    """Production of bulk 2001 (raw 1001, 1003, 1004) and packaging of product 5001, with chosen lots."""

    def change(self, sql, *args):
        conn = self.erp()
        try:
            with conn:
                return conn.execute(sql, args).lastrowid
        finally:
            conn.close()

    def lot_id(self, sku, number):
        return self.query("SELECT batch_id FROM Batches WHERE sku=? AND batch_no=?", sku, number)[0][0]

    def held(self, sku, number):
        return self.query("SELECT weight_grams + qty_units FROM Batches WHERE sku=? AND batch_no=?", sku, number)[0][0]

    def add_lot(self, sku, number, amount, days=200, supplier_lot=""):
        column = "weight_grams" if sku.startswith(("1", "2", "6")) else "qty_units"
        self.change(f"INSERT INTO Batches (sku, batch_no, {column}, expiry_date, received_date, source, status, supplier_lot) "
                    "VALUES (?,?,?,?,?,'MANUAL','Active',?)", sku, number, amount,
                    (date.today() + timedelta(days=days)).isoformat(), date.today().isoformat(), supplier_lot)
        self.change(f"UPDATE Catalog SET {column} = {column} + ? WHERE sku = ?", amount, sku)
        return self.lot_id(sku, number)

    def start(self, screen="production", batch="B-1", quantity="1", sku=None):
        product = {"bulk_sku": sku or "2001", "kg": quantity} if screen == "production" else {"fg_sku": sku or "5001", "units": quantity}
        return self.client.post(f"/{screen}/", {
            "action": "run", "batch": batch, "expiry": (date.today() + timedelta(days=120)).isoformat(), **product})

    def components(self, screen="production"):
        return {c["sku"]: c for c in self.client.get(f"/{screen}/").context["runs"]["components"]}

    def typed(self, screen="production", **changes):
        """The lot form as shown, with some amounts replaced: {"lot_<id>": "0.2"}."""
        data = {f"lot_{lot['batch_id']}": lot["value"] for c in self.components(screen).values() for lot in c["lots"]}
        return {**data, **changes}

    def send(self, screen, action, **data):
        return self.client.post(f"/{screen}/", {"action": action, "unit": "kg", **data}, follow=True)

    def confirm(self, screen="production"):
        token = (self.client.session.get(f"pending:run_{screen}") or {}).get("token", "")
        return self.send(screen, "run_confirm", confirmed="1", note="test run", token=token)

    def step(self, screen="production"):
        state = self.client.session.get(f"pending:run_{screen}")
        return state["step"] if state else ""

    def run_through(self, screen="production", batch="B-1", quantity="1", **changes):
        self.start(screen, batch, quantity)
        self.send(screen, "run_review", **self.typed(screen, **changes))
        return self.confirm(screen)

    def links(self, batch):
        return self.query("SELECT component_sku, component_batch, ROUND(weight_grams + qty_units, 3) FROM BatchConsumption "
                          "WHERE parent_batch=? ORDER BY component_sku, component_batch", batch)


class LotSelectionTests(LotRunBase):
    def test_the_chosen_lots_are_taken_and_linked_to_the_new_lot(self):
        other = self.add_lot("1004", "SUP-B", 5000, days=300)
        first = self.lot_id("1004", "OPEN-1004")
        self.start()
        suggested = {lot["batch_no"]: lot["value"] for lot in self.components()["1004"]["lots"]}
        self.assertEqual(suggested, {"OPEN-1004": "", "SUP-B": "0.7"})  # the earlier expiry is suggested first
        self.send("production", "run_review", **self.typed(**{f"lot_{first}": "0.5", f"lot_{other}": "0.2"}))
        self.assertEqual(self.step(), "review")
        self.assertEqual(self.links("B-1"), [])  # still nothing saved
        self.confirm()
        self.assertEqual(self.step(), "")
        self.assertEqual(self.links("B-1"), [("1001", "OPEN-1001", 200), ("1003", "OPEN-1003", 100),
                                             ("1004", "OPEN-1004", 500), ("1004", "SUP-B", 200)])
        self.assertEqual((self.held("1004", "SUP-B"), self.held("2001", "B-1")), (4800, 1000))
        run = self.query("SELECT run_id, run_type, output_batch_id, created_by, note FROM ProductionRuns")
        self.assertEqual(run[0][1:], ("production", self.lot_id("2001", "B-1"), "admin", "test run"))
        ids = self.query("SELECT DISTINCT run_id, parent_batch_id FROM BatchConsumption")
        self.assertEqual(ids, [(run[0][0], self.lot_id("2001", "B-1"))])
        self.assertFalse(self.query("SELECT 1 FROM BatchConsumption c LEFT JOIN Batches b ON b.batch_id = c.component_batch_id "
                                    "WHERE b.batch_no IS NOT c.component_batch"))

    def test_undo_removes_the_run_and_returns_the_stock(self):
        before = self.held("1004", "OPEN-1004")
        self.run_through()
        self.client.post("/undo/production/stock/", {"next": "/production/"})
        self.assertEqual(self.held("1004", "OPEN-1004"), before)
        self.assertEqual(self.query("SELECT COUNT(*) FROM ProductionRuns"), [(0,)])
        self.assertEqual(self.links("B-1"), [])

    def test_a_missing_component_an_excess_and_an_expired_lot_are_refused(self):
        old = self.add_lot("1004", "OLD", 5000, days=-3)
        lot = self.lot_id("1004", "OPEN-1004")
        self.start()
        self.assertTrue(next(x for x in self.components()["1004"]["lots"] if x["batch_no"] == "OLD")["expired"])
        for changes in ({f"lot_{lot}": ""}, {f"lot_{lot}": "999"}, {f"lot_{lot}": "-1"},
                        {f"lot_{lot}": "0", f"lot_{old}": "0.7"}):
            with self.subTest(changes=changes):
                self.send("production", "run_review", **self.typed(**changes))
                self.assertEqual(self.step(), "lots")
        self.assertEqual(self.query("SELECT COUNT(*) FROM ProductionRuns"), [(0,)])

    def test_an_amount_unlike_the_formula_is_shown_and_allowed(self):
        lot = self.lot_id("1004", "OPEN-1004")
        self.start()
        response = self.send("production", "run_review", **self.typed(**{f"lot_{lot}": "0.65"}))
        self.assertEqual([d["sku"] for d in response.context["runs"]["differences"]], ["1004"])
        self.confirm()
        self.assertIn(("1004", "OPEN-1004", 650), self.links("B-1"))

    def test_nothing_is_saved_if_a_lot_changed_after_the_review(self):
        self.start()
        self.send("production", "run_review", **self.typed())
        self.change("UPDATE Batches SET weight_grams = 10 WHERE batch_no = 'OPEN-1004'")
        self.confirm()
        self.assertEqual(self.step(), "lots")
        self.assertEqual(self.query("SELECT COUNT(*) FROM ProductionRuns"), [(0,)])
        self.assertEqual(self.held("1001", "OPEN-1001"), 15000)

    def test_an_older_review_page_cannot_confirm(self):
        self.start()
        self.send("production", "run_review", **self.typed())
        old = self.client.session["pending:run_production"]["token"]
        self.send("production", "run_edit")
        self.send("production", "run_review", **self.typed())
        self.send("production", "run_confirm", confirmed="1", token=old)
        self.assertEqual((self.step(), self.query("SELECT COUNT(*) FROM ProductionRuns")), ("review", [(0,)]))

    def test_confirming_needs_the_checkbox(self):
        self.start()
        self.send("production", "run_review", **self.typed())
        token = self.client.session["pending:run_production"]["token"]
        self.send("production", "run_confirm", token=token)
        self.assertEqual((self.step(), self.query("SELECT COUNT(*) FROM ProductionRuns")), ("review", [(0,)]))

    def test_a_material_can_be_added_to_a_packaging_run_and_removed(self):
        self.start("packaging", "FG-1", "10")
        self.send("packaging", "run_add", extra_sku="1002", **self.typed("packaging"))
        extra = self.components("packaging")["1002"]
        self.assertEqual((extra["extra"], extra["is_weight"]), (True, True))
        self.send("packaging", "run_drop:1002", **self.typed("packaging"))
        self.assertNotIn("1002", self.components("packaging"))
        self.send("packaging", "run_add", extra_sku="1002", **self.typed("packaging"))
        lot = self.components("packaging")["1002"]["lots"][0]["batch_id"]
        self.send("packaging", "run_review", **self.typed("packaging", **{f"lot_{lot}": "0.03"}))
        self.confirm("packaging")
        self.assertIn(("1002", "OPEN-1002", 30), self.links("FG-1"))
        self.assertEqual(self.held("1002", "OPEN-1002"), 8970)

    def test_a_finished_product_cannot_be_added_as_a_material(self):
        self.start("packaging", "FG-1", "10")
        self.send("packaging", "run_add", extra_sku="5002", **self.typed("packaging"))
        self.assertNotIn("5002", self.components("packaging"))


class TraceScreenTests(LotRunBase):
    def setUp(self):
        super().setUp()
        self.raw = self.add_lot("1003", "HA-77", 400, days=60, supplier_lot="SUPPLIER-9")
        self.run_through("production", "BULK-1", "1")
        bulk = self.lot_id("2001", "BULK-1")
        opening = self.lot_id("2001", "OPEN-2001")
        self.run_through("packaging", "FG-1", "10", **{f"lot_{bulk}": "0.5", f"lot_{opening}": "0"})

    def trace(self, **params):
        return self.client.get("/batches/", {"tab": "trace", **params}).context["trace"]

    def numbers(self, nodes):
        return {n["lot"]["batch_no"]: self.numbers(n["children"]) for n in nodes}

    def test_backward_from_a_finished_lot_reaches_every_raw_lot(self):
        found = self.trace(lot=self.lot_id("5001", "FG-1"))
        tree = self.numbers(found["back"])
        self.assertEqual(set(tree["BULK-1"]), {"OPEN-1001", "HA-77", "OPEN-1004"})
        self.assertIn("OPEN-3001", tree)
        self.assertEqual([x["batch_no"] for x in found["bulk_lots"]], ["BULK-1"])
        self.assertIn("HA-77", [x["batch_no"] for x in found["sources"]])
        self.assertEqual(found["forward"], [])

    def test_forward_from_a_raw_lot_lists_the_bulk_and_finished_lots(self):
        found = self.trace(lot=self.raw)
        self.assertEqual(self.numbers(found["forward"]), {"BULK-1": {"FG-1": {}}})
        self.assertEqual((found["affected_bulk"], found["affected_finished"]), (1, 1))
        self.assertTrue(found["affected_units"].startswith("10"))

    def test_search_finds_a_lot_by_its_supplier_lot_or_sku(self):
        self.assertEqual(self.trace(q="supplier-9")["lot"]["batch_no"], "HA-77")
        several = self.trace(q="OPEN-100")
        self.assertIsNone(several["lot"])
        self.assertGreater(len(several["matches"]), 1)
        self.assertEqual(self.trace(q="no such lot")["matches"], [])
        self.assertEqual([x["batch_no"] for x in self.trace()["recent"]], ["FG-1", "BULK-1"])
        self.assertEqual(self.trace(sku="2001", batch="BULK-1")["lot"]["batch_no"], "BULK-1")

    def test_both_directions_download_as_excel(self):
        for direction, lot, expected in (("back", self.lot_id("5001", "FG-1"), "HA-77"), ("forward", self.raw, "FG-1")):
            with self.subTest(direction=direction):
                response = self.client.get(f"/batches/trace/export/?lot={lot}&direction={direction}")
                sheet = load_workbook(io.BytesIO(response.content)).active
                self.assertIn(expected, [row[4].value for row in sheet.iter_rows(min_row=3)])
        self.assertEqual(self.client.get("/batches/trace/export/?lot=999999").status_code, 404)

    def test_the_export_needs_the_batches_permission(self):
        User.objects.create_user(username="nobody", password="pw-test-123")
        self.client.login(username="nobody", password="pw-test-123")
        self.assertEqual(self.client.get(f"/batches/trace/export/?lot={self.raw}").status_code, 403)

    def test_the_bulk_warehouse_lists_every_lot_with_its_source(self):
        rows = {r["sku"]: r for r in self.client.get("/inventory/?wh=BULK&tab=stock").context["stock"]["rows"]}
        made = next(x for x in rows["2001"]["lots"] if x["batch_no"] == "BULK-1")
        self.assertIn(f"lot={self.lot_id('2001', 'BULK-1')}", made["url"])
        self.assertEqual(len(rows["2001"]["lots"]), 2)

    def test_the_genealogy_outlives_an_item_removed_from_the_catalog(self):
        from cosmetics_erp.services.inventory import InventoryService
        from cosmetics_erp.services.planning import PlanningService
        conn = self.erp()
        try:
            conn.execute("DELETE FROM Catalog WHERE sku = '1003'")
            planning = PlanningService(periods=[], translate=lambda he, en: en)
            InventoryService(conn, lambda he, en: en, planning.parse_date, planning.eta_to_week).reconcile_batches()
        finally:
            conn.close()
        tree = self.numbers(self.trace(lot=self.lot_id("2001", "BULK-1"))["back"])
        self.assertIn("HA-77", tree)
        self.assertEqual(self.query("SELECT status, supplier_lot FROM Batches WHERE batch_no='HA-77'"),
                         [("Removed", "SUPPLIER-9")])


class SupplierLotTests(LotRunBase):
    def test_a_manual_receipt_stores_the_supplier_and_its_lot(self):
        self.client.post("/batches/?tab=receipt", {
            "action": "review", "sku": "1001", "amount": "2", "batch": "R-1", "supplier": "Acme", "supplier_lot": "AC-5",
            "expiry": (date.today() + timedelta(days=90)).isoformat()})
        self.client.post("/batches/?tab=receipt", {"action": "confirm", "confirmed": "1"})
        self.assertEqual(self.query("SELECT supplier, supplier_lot, initial_weight_grams FROM Batches WHERE batch_no='R-1'"),
                         [("Acme", "AC-5", 2000)])

    def test_a_received_order_stores_its_number_supplier_and_lot(self):
        po, sku, supplier = self.query("SELECT po_number, sku, supplier FROM PurchaseOrders "
                                       "WHERE status NOT IN ('Received','Cancelled') ORDER BY po_id LIMIT 1")[0]
        self.client.post("/purchase-orders/", {
            "action": "receipt_review", "po_number": po, "batch": "R-PO", "supplier_lot": "S-1",
            "expiry": (date.today() + timedelta(days=90)).isoformat()})
        self.client.post("/purchase-orders/", {"action": "receipt_confirm", "confirmed": "1"})
        self.assertEqual(self.query("SELECT supplier, supplier_lot, po_number FROM Batches WHERE sku=? AND batch_no='R-PO'", sku),
                         [(supplier, "S-1", po)])

