import tarfile

from studbaza import backup as b, store as s


def test_backup_restores_and_rotates(tmp_path):
    db = s.Store(tmp_path / "data")
    db.upsert_client(1, "Клиент")
    i = db.start_draft(1)
    for n in range(2):
        db.add_task_file(i, 1, db.save_bytes("a.txt", b"content"))
    db.submit_order(i, 1, "Студент", "Дизайн", "x", "01.01.2030")
    lost = db.file(db.order_files(i, "task")[1])
    db.file_path(lost).unlink()  # пропавший файл не срывает копию
    for n in range(b.KEEP + 2):  # база открыта, как при работающем боте
        archive = b.backup(tmp_path / "data", tmp_path / "copies", f"2030-01-{n + 1:02}")
    db.close()
    copies = sorted(p.name for p in (tmp_path / "copies").iterdir())
    assert len(copies) == b.KEEP and copies[0] == "studbaza-2030-01-03.tar.gz"

    with tarfile.open(archive) as tar:
        tar.extractall(tmp_path / "restored", filter="data")
    db = s.Store(tmp_path / "restored")
    assert db.order(i)["status"] == s.NEW
    assert db.file_path(db.file(db.order_files(i, "task")[0])).read_bytes() == b"content"
    db.close()
