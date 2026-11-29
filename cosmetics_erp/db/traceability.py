"""Schema for batch traceability: production runs, lot details and the links between lots.

``Batches`` holds the lots and ``BatchConsumption`` the genealogy (which lot went into which). A link
names both lots by SKU and batch number, and also by ``batch_id``. There are no foreign keys: undo and
the catalog editor delete rows and insert them again, which foreign keys would refuse.

Every step here is safe to run on every start. A database that already holds data is copied to a file
beside it before it is changed for the first time.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

NEW_COLUMNS = {
    "Batches": (
        ("initial_qty_units", "REAL DEFAULT 0"),
        ("initial_weight_grams", "REAL DEFAULT 0"),
        ("supplier", "TEXT DEFAULT ''"),
        ("supplier_lot", "TEXT DEFAULT ''"),
        ("po_number", "TEXT DEFAULT ''"),
    ),
    "BatchConsumption": (
        ("run_id", "INTEGER"),
        ("parent_batch_id", "INTEGER"),
        ("component_batch_id", "INTEGER"),
    ),
}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def backup_before_upgrade(conn: sqlite3.Connection) -> str | None:
    """Copy a database that still has the old lot tables. Returns the copy's path, or None."""
    old = _columns(conn, "Batches")
    if not old or "initial_weight_grams" in old:
        return None  # a new database, or one already upgraded
    path = next((row[2] for row in conn.execute("PRAGMA database_list").fetchall() if row[1] == "main"), "")
    if not path:
        return None  # in memory
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = Path(f"{path}.before-traceability-{stamp}.bak")
    copy = sqlite3.connect(target)
    try:
        conn.backup(copy)
    finally:
        copy.close()
    return str(target)


def link_lots(conn: sqlite3.Connection) -> None:
    """Fill in the lot ids of links that only name their lots, such as rows restored from an old backup."""
    for side in ("component", "parent"):
        conn.execute(
            f"UPDATE BatchConsumption SET {side}_batch_id = "
            f"(SELECT b.batch_id FROM Batches b WHERE b.sku = BatchConsumption.{side}_sku "
            f" AND b.batch_no = BatchConsumption.{side}_batch ORDER BY b.batch_id LIMIT 1) "
            f"WHERE {side}_batch_id IS NULL AND {side}_sku <> 'ADJUST'"
        )


def fill_initial_amounts(conn: sqlite3.Connection) -> None:
    """What each lot started with: what is left of it plus what was already taken from it."""
    for column, initial in (("qty_units", "initial_qty_units"), ("weight_grams", "initial_weight_grams")):
        conn.execute(
            f"UPDATE Batches SET {initial} = {column} + COALESCE("
            f"(SELECT SUM(c.{column}) FROM BatchConsumption c WHERE c.component_batch_id = Batches.batch_id), 0)"
        )


def migrate_traceability(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS ProductionRuns (
        run_id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_type TEXT NOT NULL,
        output_sku TEXT NOT NULL,
        output_batch_no TEXT NOT NULL,
        output_batch_id INTEGER,
        output_qty_units REAL DEFAULT 0,
        output_weight_grams REAL DEFAULT 0,
        run_date TEXT,
        created_by TEXT DEFAULT '',
        note TEXT DEFAULT ''
    )""")
    added = False
    for table, columns in NEW_COLUMNS.items():
        have = _columns(conn, table)
        for name, definition in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
                added = True

    # A new lot starts with what it holds, wherever it is inserted from.
    conn.execute("""CREATE TRIGGER IF NOT EXISTS batches_initial_amount AFTER INSERT ON Batches
        WHEN COALESCE(NEW.initial_qty_units, 0) = 0 AND COALESCE(NEW.initial_weight_grams, 0) = 0
        BEGIN
            UPDATE Batches SET initial_qty_units = NEW.qty_units, initial_weight_grams = NEW.weight_grams
            WHERE batch_id = NEW.batch_id;
        END""")

    if added:
        link_lots(conn)
        fill_initial_amounts(conn)
    # One lot per SKU and batch number. A database that already has a repeat keeps working without the rule.
    repeated = conn.execute("SELECT 1 FROM Batches GROUP BY sku, batch_no HAVING COUNT(*) > 1 LIMIT 1").fetchone()
    if not repeated:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS batches_sku_number ON Batches (sku, batch_no)")
    conn.execute("CREATE INDEX IF NOT EXISTS consumption_parent ON BatchConsumption (parent_batch_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS consumption_component ON BatchConsumption (component_batch_id)")
    conn.commit()
