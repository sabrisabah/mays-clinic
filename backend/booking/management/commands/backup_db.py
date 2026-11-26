"""Consistent online copy of the SQLite database (sqlite3 backup API),
run before `migrate` on every deploy. Keeps the newest --keep copies and
verifies each copy with PRAGMA integrity_check.

Restore (with the service stopped or from a one-off shell):
    cp /data/backups/<file>.sqlite3 "$MAYS_DB_PATH"
"""
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Back up the SQLite database before migrations."

    def add_arguments(self, parser):
        parser.add_argument("--keep", type=int, default=10)
        parser.add_argument("--label", default="predeploy")

    def handle(self, *args, keep, label, **opts):
        db = settings.DATABASES["default"]
        if "sqlite3" not in db["ENGINE"]:
            self.stdout.write("backup_db: not SQLite — skipped")
            return
        src = Path(db["NAME"])
        if not src.exists():
            self.stdout.write("backup_db: no database file yet — skipped")
            return
        out_dir = Path(settings.DB_BACKUP_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = out_dir / f"mays_clinic-{label}-{stamp}.sqlite3"
        s = sqlite3.connect(str(src))
        d = sqlite3.connect(str(dest))
        try:
            s.backup(d)
        finally:
            d.close()
            s.close()
        chk = sqlite3.connect(str(dest))
        try:
            ok = chk.execute("PRAGMA integrity_check").fetchone()[0]
            tables = chk.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        finally:
            chk.close()
        if ok != "ok":
            raise CommandError(f"backup_db: integrity check failed on {dest.name}: {ok}")
        os.chmod(dest, 0o600)
        self.stdout.write(f"backup_db: wrote {dest.name} ({dest.stat().st_size} bytes, {tables} tables, integrity ok)")
        backups = sorted(out_dir.glob(f"mays_clinic-{label}-*.sqlite3"))
        for old in backups[:-keep] if keep > 0 else []:
            old.unlink()
