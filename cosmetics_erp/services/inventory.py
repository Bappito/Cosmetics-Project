from __future__ import annotations

import sqlite3
from html import escape
from datetime import date, datetime
from typing import Callable

import pandas as pd


class StockChanged(Exception):
    """A lot no longer holds what was chosen from it. The argument is its batch number."""


class InventoryService:
    def __init__(
        self,
        conn: sqlite3.Connection,
        translate: Callable[[str, str], str],
        parse_date: Callable[[object], date | None],
        eta_to_week: Callable[[object], str | None],
    ) -> None:
        self.conn = conn
        self.translate = translate
        self.parse_date = parse_date
        self.eta_to_week = eta_to_week

    def get_incoming_map(self):
        df = pd.read_sql(
            "SELECT po.po_number, po.sku, po.order_qty_units, po.order_weight_grams, po.eta_date, c.item_type "
            "FROM PurchaseOrders po JOIN Catalog c ON po.sku = c.sku "
            "WHERE po.status NOT IN ('Received','Cancelled')", self.conn
        )
        out = {}
        for r in df.itertuples():
            wk = self.eta_to_week(r.eta_date)
            if not wk:
                continue
            is_w_po = r.item_type in ("RAW", "BULK")
            amt = float(r.order_weight_grams if is_w_po else r.order_qty_units)
            ent = out.setdefault((r.sku, wk), {"amt": 0.0, "pos": []})
            ent["amt"] += amt
            ent["pos"].append(str(r.po_number))
        return out

    def get_sku_expiry_summary(self):
        df_b = pd.read_sql(
            "SELECT sku, batch_no, expiry_date FROM Batches WHERE status='Active' "
            "ORDER BY CASE WHEN expiry_date IS NULL OR expiry_date='' THEN 1 ELSE 0 END, expiry_date ASC",
            self.conn
        )
        summary = {}
        today_d = date.today()
        for _, r in df_b.iterrows():
            s = r["sku"]
            if s not in summary:
                exp_s = str(r["expiry_date"] or "").strip()
                exp_text = escape(exp_s)
                d_obj = self.parse_date(exp_s)
                if d_obj is None:
                    badge = f"<span class='exp-badge-ok'>{self.translate('ללא תפוגה', 'No Expiry')}</span>"
                else:
                    days_l = (d_obj - today_d).days
                    if days_l < 0:
                        badge = f"<span class='exp-badge-bad'>{exp_text} ({self.translate('פג תוקף', 'Expired')})</span>"
                    elif days_l <= 30:
                        badge = f"<span class='exp-badge-warn'>{exp_text} ({days_l} {self.translate('ימים', 'days')})</span>"
                    else:
                        badge = f"<span class='exp-badge-ok'>{exp_text}</span>"
                summary[s] = {"batch_no": r["batch_no"], "expiry_html": badge}
        return summary

    def batch_col(self, is_w):
        return "weight_grams" if is_w else "qty_units"

    def plan_fefo(self, sku, amount, is_w, allow_expired=False):
        col = self.batch_col(is_w)
        rows = self.conn.execute(
            f"SELECT batch_id, batch_no, expiry_date, {col} FROM Batches "
            f"WHERE sku=? AND status='Active' AND {col} > 0.000001 "
            f"ORDER BY CASE WHEN expiry_date IS NULL OR expiry_date='' THEN 1 ELSE 0 END, expiry_date, received_date, batch_id",
            (sku,)
        ).fetchall()
        today_d = date.today()
        picks = []
        remaining = float(amount)
        for bid, bno, exp, have in rows:
            if remaining <= 1e-9:
                break
            ed = self.parse_date(exp)
            if ed is not None and ed < today_d and not allow_expired:
                continue
            take = min(float(have), remaining)
            picks.append({"batch_id": bid, "batch_no": bno, "expiry": exp or "", "take": take})
            remaining -= take
        return picks, max(0.0, remaining)

    def available_lots(self, sku, is_w):
        """Every lot of the item that still holds stock, first to expire first. Expired lots are marked."""
        col = self.batch_col(is_w)
        rows = self.conn.execute(
            f"SELECT batch_id, batch_no, supplier_lot, expiry_date, received_date, source, {col} FROM Batches "
            f"WHERE sku=? AND status='Active' AND {col} > 0.000001 "
            f"ORDER BY CASE WHEN expiry_date IS NULL OR expiry_date='' THEN 1 ELSE 0 END, expiry_date, received_date, batch_id",
            (sku,)
        ).fetchall()
        today_d = date.today()
        lots = []
        for bid, bno, supplier_lot, expiry, received, source, have in rows:
            parsed = self.parse_date(expiry)
            lots.append({
                "batch_id": bid, "batch_no": bno, "supplier_lot": supplier_lot or "", "expiry": expiry or "",
                "received": received or "", "source": source or "", "have": float(have),
                "expired": parsed is not None and parsed < today_d,
            })
        return lots

    def apply_picks(self, picks, is_w):
        """Take the chosen amounts from their lots. Raises StockChanged if a lot holds less than that."""
        col = self.batch_col(is_w)
        for p in picks:
            done = self.conn.execute(
                f"UPDATE Batches SET {col} = MAX(0, {col} - ?) "
                f"WHERE batch_id = ? AND status = 'Active' AND {col} >= ? - 0.000001",
                (p["take"], p["batch_id"], p["take"]),
            )
            if done.rowcount != 1:
                raise StockChanged(p["batch_no"])
        self.conn.execute("UPDATE Batches SET status='Depleted' WHERE status='Active' AND weight_grams <= 0.000001 AND qty_units <= 0.000001")

    def add_batch(self, sku, batch_no, amount, is_w, expiry, source, *, supplier="", supplier_lot="", po_number=""):
        """Add stock to a lot, creating it if needed. Returns the lot's id."""
        today_s = date.today().strftime("%Y-%m-%d")
        col = self.batch_col(is_w)
        initial = f"initial_{col}"
        row = self.conn.execute("SELECT batch_id FROM Batches WHERE sku=? AND batch_no=?", (sku, batch_no)).fetchone()
        if row:
            self.conn.execute(
                f"UPDATE Batches SET {col} = {col} + ?, {initial} = {initial} + ?, status='Active', "
                f"expiry_date = CASE WHEN COALESCE(expiry_date,'')='' THEN ? ELSE expiry_date END WHERE batch_id=?",
                (amount, amount, expiry or "", row[0])
            )
            return row[0]
        added = self.conn.execute("""
            INSERT INTO Batches (sku, batch_no, qty_units, weight_grams, expiry_date, received_date, source, status,
                                 supplier, supplier_lot, po_number)
            VALUES (?,?,?,?,?,?,?,'Active',?,?,?)
        """, (sku, batch_no, 0.0 if is_w else amount, amount if is_w else 0.0, expiry or "", today_s, source,
              supplier or "", supplier_lot or "", po_number or ""))
        return added.lastrowid

    def log_move(self, sku, from_wh, to_wh, amount, is_w, reference):
        self.conn.execute("""
            INSERT INTO StockMovements (move_date, sku, from_wh, to_wh, qty_units, weight_grams, reference)
            VALUES (?,?,?,?,?,?,?)
        """, (datetime.now().strftime("%Y-%m-%d %H:%M"), sku, from_wh, to_wh,
              0.0 if is_w else amount, amount if is_w else 0.0, reference))

    def log_consumption(self, parent_sku, parent_batch, comp_sku, picks, is_w, reference, *,
                        run_id=None, parent_batch_id=None):
        """Link each lot taken from to the lot it went into."""
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
        for p in picks:
            self.conn.execute("""
                INSERT INTO BatchConsumption (move_date, parent_sku, parent_batch, component_sku, component_batch, qty_units, weight_grams, reference,
                                              run_id, parent_batch_id, component_batch_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (now_s, parent_sku, parent_batch, comp_sku, p["batch_no"],
                  0.0 if is_w else p["take"], p["take"] if is_w else 0.0, reference,
                  run_id, parent_batch_id, p.get("batch_id")))

    def gen_batch_no(self, sku):
        today_s = date.today().strftime("%Y-%m-%d")
        n = self.conn.execute("SELECT COUNT(*) FROM Batches WHERE sku=? AND received_date=?", (sku, today_s)).fetchone()[0] + 1
        return f"L{sku}-{date.today().strftime('%y%m%d')}-{n:02d}"

    def batch_exists(self, sku, batch_no):
        return self.conn.execute(
            "SELECT 1 FROM Batches WHERE sku=? AND batch_no=?", (sku, batch_no)
        ).fetchone() is not None

    def reconcile_batches(self):
        # Lots of an item removed from the catalog are dropped, except those in a genealogy: a recall needs them.
        self.conn.execute(
            "DELETE FROM Batches WHERE sku NOT IN (SELECT sku FROM Catalog) AND batch_id NOT IN ("
            "SELECT component_batch_id FROM BatchConsumption WHERE component_batch_id IS NOT NULL UNION "
            "SELECT parent_batch_id FROM BatchConsumption WHERE parent_batch_id IS NOT NULL)"
        )
        self.conn.execute(
            "UPDATE Batches SET status='Removed', qty_units=0, weight_grams=0 WHERE sku NOT IN (SELECT sku FROM Catalog)"
        )
        cat = self.conn.execute(
            "SELECT sku, item_type, qty_units, weight_grams, primary_warehouse FROM Catalog"
        ).fetchall()
        today_s = date.today().strftime("%Y-%m-%d")
        for sku, tp, qu, wg, wh in cat:
            is_w = tp in ("RAW", "BULK")
            col = self.batch_col(is_w)
            target = float(wg if is_w else qu)
            cur = float(self.conn.execute(
                f"SELECT COALESCE(SUM({col}),0) FROM Batches WHERE sku=? AND status='Active'", (sku,)
            ).fetchone()[0] or 0)
            diff = target - cur
            if diff > 1e-6:
                adj_batch = f"ADJ-{sku}-{today_s.replace('-', '')}"
                self.add_batch(sku, adj_batch, diff, is_w, "", "ADJUST")
                self.log_move(sku, "ADJUST", wh or "WH_RAW", diff, is_w, f"ADJ {adj_batch}")
            elif diff < -1e-6:
                # Stock was reduced outside a production/packaging run; record the consumption
                # so the traceability chain does not silently lose these units.
                adj_batch = f"ADJ-{sku}-{today_s.replace('-', '')}"
                picks, _ = self.plan_fefo(sku, -diff, is_w, allow_expired=True)
                self.apply_picks(picks, is_w)
                self.log_consumption("ADJUST", adj_batch, sku, picks, is_w, "ADJUST")
                self.log_move(sku, wh or "WH_RAW", "ADJUST", -diff, is_w, f"ADJ {adj_batch}")
        self.conn.commit()
