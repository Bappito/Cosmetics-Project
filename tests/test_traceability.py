import sqlite3
from datetime import date, timedelta

import pytest

from cosmetics_erp.db.schema import init_db
from cosmetics_erp.services.backups import SCOPES, BackupService
from cosmetics_erp.services.inventory import InventoryService, StockChanged
from cosmetics_erp.services.manufacturing import (
    BatchTaken, formula_needs, plan_selection, post_run, suggest_lots,
)
from cosmetics_erp.services.planning import PlanningService
from cosmetics_erp.services.traceability import distinct_lots, genealogy, lot_by_number, written_off


def make_service(conn):
    planning = PlanningService(periods=[], translate=lambda he, en: en)
    return InventoryService(conn, lambda he, en: en, planning.parse_date, planning.eta_to_week)


def produce(conn, number, kg=1.0, **extra):
    svc = make_service(conn)
    needs = formula_needs(conn, "2001", kg)
    plans, problems, differences = plan_selection(svc, needs, suggest_lots(svc, needs))
    assert problems == [] and differences == []
    return post_run(conn, svc, kind="production", parent_sku="2001", batch_no=number, plans=plans,
                    expiry=(date.today() + timedelta(days=90)).isoformat(), output_amount=kg * 1000,
                    output_is_weight=True, now_d=date.today().isoformat(), **extra)


def count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_a_run_links_both_lots_by_id(conn):
    result = produce(conn, "T-1")
    rows = conn.execute("SELECT run_id, parent_batch_id, component_batch_id FROM BatchConsumption").fetchall()
    assert len(rows) == 3
    assert {r[:2] for r in rows} == {(result["run_id"], result["batch_id"])}
    assert all(r[2] for r in rows)


def test_a_run_saves_nothing_when_a_lot_holds_less_than_planned(conn):
    svc = make_service(conn)
    needs = formula_needs(conn, "2001", 1.0)
    plans, _, _ = plan_selection(svc, needs, suggest_lots(svc, needs))
    conn.execute("UPDATE Batches SET weight_grams = 1 WHERE batch_no = 'OPEN-1004'")  # the last component
    conn.commit()
    stock = conn.execute("SELECT sku, weight_grams FROM Catalog ORDER BY sku").fetchall()
    lots = count(conn, "Batches")
    with pytest.raises(StockChanged):
        post_run(conn, svc, kind="production", parent_sku="2001", batch_no="T-1", plans=plans, expiry="2099-01-01",
                 output_amount=1000, output_is_weight=True, now_d=date.today().isoformat(),
                 before_changes=lambda: BackupService(conn).push_backup("stock", "run", commit=False))
    assert (count(conn, "BatchConsumption"), count(conn, "ProductionRuns"), count(conn, "TableBackups")) == (0, 0, 0)
    assert count(conn, "Batches") == lots
    assert conn.execute("SELECT sku, weight_grams FROM Catalog ORDER BY sku").fetchall() == stock


def test_an_output_batch_number_is_used_once(conn):
    produce(conn, "T-1")
    with pytest.raises(BatchTaken):
        produce(conn, "T-1")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO Batches (sku, batch_no) VALUES ('2001', 'T-1')")


def test_the_genealogy_ignores_a_loop_and_counts_write_offs_apart(conn):
    produce(conn, "T-1")
    conn.execute("INSERT INTO BatchConsumption (parent_sku, parent_batch, component_sku, component_batch, weight_grams) "
                 "VALUES ('1001', 'OPEN-1001', '2001', 'T-1', 5)")
    conn.execute("INSERT INTO BatchConsumption (parent_sku, parent_batch, component_sku, component_batch, weight_grams) "
                 "VALUES ('ADJUST', 'ADJ-1', '1001', 'OPEN-1001', 40)")
    lot = lot_by_number(conn, "1001", "OPEN-1001")
    tree = genealogy(conn, lot, "forward")
    assert [(n["lot"]["batch_no"], n["children"]) for n in tree] == [("T-1", [])]
    assert [x["sku"] for x in distinct_lots(tree)] == ["2001"]
    assert written_off(conn, lot) == 40


def test_a_new_lot_remembers_what_it_started_with(conn):
    produce(conn, "T-1")
    lot = lot_by_number(conn, "1001", "OPEN-1001")
    assert (lot["initial"], lot["remaining"]) == (15000, 14800)


def old_database(path):
    """A database with lots and links as they were before lot tracking: no ids, no initial amounts."""
    conn = sqlite3.connect(path)
    init_db(conn)
    conn.execute("DROP TRIGGER batches_initial_amount")
    conn.execute("DROP INDEX consumption_parent")
    conn.execute("DROP INDEX consumption_component")
    conn.execute("DROP TABLE ProductionRuns")
    for column in ("initial_qty_units", "initial_weight_grams", "supplier", "supplier_lot", "po_number"):
        conn.execute(f"ALTER TABLE Batches DROP COLUMN {column}")
    for column in ("run_id", "parent_batch_id", "component_batch_id"):
        conn.execute(f"ALTER TABLE BatchConsumption DROP COLUMN {column}")
    conn.execute("UPDATE Batches SET weight_grams = weight_grams - 300 WHERE batch_no = 'OPEN-1001'")
    conn.execute("INSERT INTO BatchConsumption (parent_sku, parent_batch, component_sku, component_batch, weight_grams) "
                 "VALUES ('2001', 'OPEN-2001', '1001', 'OPEN-1001', 300)")
    conn.commit()
    return conn


def test_upgrading_an_old_database_copies_it_once_and_fills_the_links(tmp_path):
    old_database(tmp_path / "erp.db").close()
    conn = sqlite3.connect(tmp_path / "erp.db")
    init_db(conn)
    init_db(conn)
    copies = list(tmp_path.glob("erp.db.before-traceability-*.bak"))
    assert len(copies) == 1
    before = sqlite3.connect(copies[0])
    assert "supplier_lot" not in [r[1] for r in before.execute("PRAGMA table_info(Batches)")]
    before.close()
    link = conn.execute("SELECT parent_batch_id, component_batch_id FROM BatchConsumption").fetchone()
    assert all(link)
    lot = lot_by_number(conn, "1001", "OPEN-1001")
    assert (lot["initial"], lot["remaining"]) == (15000, 14700)
    conn.close()


def test_a_new_database_is_not_copied(tmp_path):
    conn = sqlite3.connect(tmp_path / "erp.db")
    init_db(conn)
    conn.close()
    assert not list(tmp_path.glob("*.bak"))


def test_undoing_a_backup_from_before_the_upgrade_restores_the_links(tmp_path, monkeypatch):
    conn = old_database(tmp_path / "erp.db")
    with monkeypatch.context() as before_the_upgrade:
        tables = [t for t in SCOPES["stock"] if t != "ProductionRuns"]
        before_the_upgrade.setitem(SCOPES, "stock", tables)
        BackupService(conn).push_backup("stock", "old")
    init_db(conn)
    conn.execute("DELETE FROM BatchConsumption")
    conn.commit()
    assert BackupService(conn).undo_last("stock") == "old"
    assert all(conn.execute("SELECT parent_batch_id, component_batch_id FROM BatchConsumption").fetchone())
    assert lot_by_number(conn, "1001", "OPEN-1001")["initial"] == 15000
    conn.close()
