from __future__ import annotations

import json
import sqlite3
from datetime import datetime

import pandas as pd

from cosmetics_erp.db.traceability import fill_initial_amounts, link_lots


SCOPES = {
    "stock": ["Catalog", "Batches", "BatchConsumption", "ProductionRuns", "StockMovements", "PurchaseOrders", "BOM"],
    "schedule": ["PlanWeeks"],
}
MAX_BACKUPS_PER_SCOPE = 20

class UndoNotYours(Exception):
    """The last backup was made by another user. Carries that user's name and the change."""


class BackupService:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def push_backup(self, scope, label, *, commit=True, by=""):
        """Save the scope's tables. ``commit=False`` leaves that to a caller who is inside a transaction."""
        payload = {}
        for t in SCOPES[scope]:
            payload[t] = json.loads(pd.read_sql(f"SELECT * FROM {t}", self.conn).to_json(orient="records", force_ascii=False, double_precision=15))
        self.conn.execute(
            "INSERT INTO TableBackups (scope, label, created_at, payload, created_by) VALUES (?,?,?,?,?)",
            (scope, label, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), json.dumps(payload, ensure_ascii=False), by)
        )
        self.conn.execute(
            "DELETE FROM TableBackups WHERE scope=? AND backup_id NOT IN "
            "(SELECT backup_id FROM TableBackups WHERE scope=? ORDER BY backup_id DESC LIMIT ?)",
            (scope, scope, MAX_BACKUPS_PER_SCOPE)
        )
        self.log_action(scope, label)
        if commit:
            self.conn.commit()

    def log_action(self, scope, action):
        """Append to the audit log. Unlike backups, audit rows are never trimmed."""
        self.conn.execute(
            "INSERT INTO AuditLog (at, scope, action) VALUES (?,?,?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), scope, action),
        )

    def last_backup(self, scope):
        return self.conn.execute(
            "SELECT backup_id, label, created_at FROM TableBackups WHERE scope=? ORDER BY backup_id DESC LIMIT 1", (scope,)
        ).fetchone()

    def undo_last(self, scope, by=None):
        """Restore the last backup. With ``by`` set, only a backup made by that user (or by nobody known)."""
        row = self.conn.execute(
            "SELECT backup_id, label, payload, created_by FROM TableBackups WHERE scope=? ORDER BY backup_id DESC LIMIT 1", (scope,)
        ).fetchone()
        if not row:
            return None
        if by is not None and row[3] and row[3] != by:
            raise UndoNotYours(row[3], row[1])
        payload = json.loads(row[2])
        for t, recs in payload.items():
            self.conn.execute(f"DELETE FROM {t}")
            for rec in recs:
                cols = list(rec.keys())
                self.conn.execute(
                    f"INSERT INTO {t} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    [rec[k] for k in cols]
                )
        lots = payload.get("Batches") or []
        if lots and "initial_weight_grams" not in lots[0]:
            # A backup from before lot tracking restores lots and links without the newer columns.
            link_lots(self.conn)
            fill_initial_amounts(self.conn)
        self.conn.execute("DELETE FROM TableBackups WHERE backup_id=?", (row[0],))
        self.log_action(scope, f"UNDO: {row[1]}")
        self.conn.commit()
        return row[1]
