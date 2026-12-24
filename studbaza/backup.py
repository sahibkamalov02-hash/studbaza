"""Копия базы и файлов одним архивом. Запуск: python -m studbaza.backup ПАПКА_ДЛЯ_КОПИЙ"""
import sqlite3
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from . import config

KEEP = 7  # сколько последних копий хранить


def backup(data_dir, target, stamp=None):
    data_dir, target = Path(data_dir), Path(target)
    if not (data_dir / "studbaza.db").exists():
        raise SystemExit(f"В папке {data_dir} нет базы, копировать нечего")
    target.mkdir(parents=True, exist_ok=True)
    archive = target / f"studbaza-{stamp or time.strftime('%Y-%m-%d_%H%M%S')}.tar.gz"
    part = archive.with_name(archive.name + ".part")
    try:
        with tempfile.TemporaryDirectory(dir=target) as tmp:
            # обычное копирование работающей базы может дать битый файл, поэтому снимок делает сама SQLite
            source, copy = sqlite3.connect(data_dir / "studbaza.db"), sqlite3.connect(Path(tmp) / "studbaza.db")
            try:
                source.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise SystemExit("База повреждена, копия не создана")
                paths = [row[0] for row in copy.execute("SELECT path FROM files")]
            finally:
                source.close()
                copy.close()
            with tarfile.open(part, "w:gz") as tar:
                tar.add(Path(tmp) / "studbaza.db", "studbaza.db")
                for path in paths:
                    try:
                        tar.add(data_dir / "files" / path, f"files/{path}")
                    except FileNotFoundError:  # клиент как раз удалил черновик
                        print(f"Файла {path} уже нет, пропускаю", file=sys.stderr)
        part.rename(archive)
    finally:
        part.unlink(missing_ok=True)
    for old in sorted(target.glob("studbaza-*.tar.gz"))[:-KEEP]:
        old.unlink()
    return archive


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    print("Копия создана:", backup(config.load().data_dir, sys.argv[1]))
