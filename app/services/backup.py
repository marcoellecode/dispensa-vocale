"""Backup giornaliero del database SQLite (§11.4)."""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, timedelta
from pathlib import Path

log = logging.getLogger(__name__)


def backup_database(db_path: Path, backup_dir: Path, today: date, keep_days: int) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"dispensa-{today:%Y%m%d}.db"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    limit = today - timedelta(days=keep_days)
    for f in backup_dir.glob("dispensa-*.db"):
        try:
            d = date(int(f.stem[9:13]), int(f.stem[13:15]), int(f.stem[15:17]))
        except ValueError:
            continue
        if d < limit:
            f.unlink(missing_ok=True)
    log.info("Backup creato: %s", target.name)
    return target
