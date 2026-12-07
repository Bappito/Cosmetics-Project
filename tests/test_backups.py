from cosmetics_erp.services.backups import MAX_BACKUPS_PER_SCOPE, BackupService


def test_undo_restores_catalog_snapshot(conn):
    backups = BackupService(conn)
    before = conn.execute("SELECT weight_grams FROM Catalog WHERE sku='1001'").fetchone()[0]
    backups.push_backup("stock", "test change")
    conn.execute("UPDATE Catalog SET weight_grams = 1 WHERE sku='1001'")
    conn.commit()
    assert backups.undo_last("stock") == "test change"
    restored = conn.execute("SELECT weight_grams FROM Catalog WHERE sku='1001'").fetchone()[0]
    assert restored == before


def test_only_latest_backups_are_kept(conn):
    backups = BackupService(conn)
    for i in range(MAX_BACKUPS_PER_SCOPE + 5):
        backups.push_backup("stock", f"b{i}")
    count = conn.execute("SELECT COUNT(*) FROM TableBackups WHERE scope='stock'").fetchone()[0]
    assert count == MAX_BACKUPS_PER_SCOPE


def test_undo_with_no_backup_returns_none(conn):
    assert BackupService(conn).undo_last("schedule") is None


def test_backup_and_undo_are_written_to_audit_log(conn):
    backups = BackupService(conn)
    backups.push_backup("stock", "Manual receipt 1001")
    backups.undo_last("stock")
    actions = [r[0] for r in conn.execute("SELECT action FROM AuditLog ORDER BY audit_id").fetchall()]
    assert actions == ["Manual receipt 1001", "UNDO: Manual receipt 1001"]


def test_undo_refuses_another_users_backup(conn):
    import pytest
    from cosmetics_erp.services.backups import UndoNotYours

    backups = BackupService(conn)
    backups.push_backup("stock", "Dan's receipt", by="dan")
    with pytest.raises(UndoNotYours):
        backups.undo_last("stock", by="anna")
    assert backups.undo_last("stock", by="dan") == "Dan's receipt"
    backups.push_backup("stock", "Dan again", by="dan")
    assert backups.undo_last("stock") == "Dan again"  # by=None is the admin path
