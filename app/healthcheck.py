"""Healthcheck del container: database leggibile e job attivi (heartbeat recente)."""

from __future__ import annotations

import sqlite3
import sys
import time
import urllib.request

from app.config import get_settings

MAX_HEARTBEAT_AGE = 600  # secondi


def _web_ok(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


def main() -> int:
    settings = get_settings()
    try:
        conn = sqlite3.connect(f"file:{settings.db_path}?mode=ro", uri=True, timeout=5)
        conn.execute("SELECT 1 FROM category LIMIT 1").fetchall()
        conn.close()
    except sqlite3.Error as exc:
        print(f"DB non accessibile: {exc}")
        return 1
    try:
        age = time.time() - int(settings.heartbeat_path.read_text().strip())
    except (OSError, ValueError):
        print("Heartbeat assente")
        return 1
    if age > MAX_HEARTBEAT_AGE:
        print(f"Heartbeat vecchio di {int(age)} s")
        return 1
    if settings.web_enabled and not _web_ok(settings.web_port):
        print("Interfaccia web non raggiungibile")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
