import json
import logging
import sqlite3
import time


from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from app.config import get_settings
from app.db.models import Base
from app.db.session import session_scope
from app.logging_setup import JsonFormatter, SecretFilter
from app.services import inventory
from app.services.backup import backup_database
from tests.conftest import TODAY


def test_migration_matches_models(db):
    engine = create_engine(db)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_migrations_idempotent_and_seed_once(db):
    from app.db.seed import CATEGORIES, seed_categories
    from app.db.session import run_migrations

    run_migrations(db)
    with session_scope() as s:
        assert seed_categories(s) == 0
        assert len(inventory.categories(s)) == len(CATEGORIES)


def test_foreign_keys_enforced(db):
    import pytest
    from sqlalchemy.exc import IntegrityError

    from app.db.models import Batch

    with pytest.raises(IntegrityError):
        with session_scope() as s:
            s.add(Batch(product_id=999, quantity=1, unit="pz", purchased_at=TODAY))


def test_backup_and_retention(db, tmp_path):
    s = get_settings()
    old = s.backup_dir / "dispensa-20260901.db"
    s.backup_dir.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"x")
    target = backup_database(s.db_path, s.backup_dir, TODAY, 14)
    assert target.exists() and not old.exists()
    conn = sqlite3.connect(target)
    assert conn.execute("select count(*) from category").fetchone()[0] == 13


def test_healthcheck(db, monkeypatch):
    from app import healthcheck

    monkeypatch.setenv("WEB_ENABLED", "false")
    get_settings.cache_clear()
    s = get_settings()
    assert healthcheck.main() == 1  # niente heartbeat
    s.heartbeat_path.write_text(str(int(time.time())))
    assert healthcheck.main() == 0
    s.heartbeat_path.write_text(str(int(time.time()) - 3600))
    assert healthcheck.main() == 1


def test_secret_filter_redacts_token():
    token = "123456:TEST-TOKEN-abcdefghijkl"
    record = logging.LogRecord("httpx", logging.INFO, "", 0,
                               "POST https://api.telegram.org/bot%s/getUpdates", (token,), None)
    SecretFilter([token, ""]).filter(record)
    out = json.loads(JsonFormatter().format(record))
    assert token not in out["msg"] and "***" in out["msg"]
    try:
        raise RuntimeError(f"errore su https://api.telegram.org/bot{token}/getMe")
    except RuntimeError:
        import sys

        rec = logging.LogRecord("x", logging.ERROR, "", 0, "boom", None, sys.exc_info())
    assert token not in JsonFormatter([token]).format(rec)


def test_settings_fallback_keys(monkeypatch):
    get_settings.cache_clear()
    s = get_settings()
    assert s.effective_stt_key == s.effective_llm_key == "sk-or-test-key-1234567890"
    assert s.telegram_allowed_chat_id == 4242
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_ID", "")
    get_settings.cache_clear()
    assert get_settings().telegram_allowed_chat_id is None


def test_build_application_and_jobs(db, today):
    from app.bot import jobs
    from app.main import build_application

    app = build_application(get_settings())
    assert app.bot_data["pipeline"].structurer.model == "google/gemini-2.5-flash-lite"
    commands = {c for h in app.handlers[0] for c in getattr(h, "commands", [])}
    assert {"start", "scorte", "scadenze", "cerca", "annulla", "soglie", "orario", "costi", "export",
            "aiuto"} <= commands
    jobs.register_jobs(app)
    names = sorted(j.name for j in app.job_queue.jobs())
    # alle 10:00 il riepilogo delle 08:45 non è ancora stato inviato → recupero immediato
    assert names == ["backup", "digest", "digest-catchup", "heartbeat", "housekeeping"]
