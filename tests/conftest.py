from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from app import clock
from app.config import get_settings
from app.db.seed import seed_categories
from app.db.session import init_engine, run_migrations, session_scope

TODAY = date(2026, 10, 12)  # lunedì, data di riferimento dei criteri di accettazione


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TEST-TOKEN-abcdefghijkl")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_ID", "4242")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key-1234567890")
    monkeypatch.setenv("KEEP_AUDIO", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def today(monkeypatch):
    """Blocca l'orologio dell'app al 12/10/2026 alle 10:00."""
    state = {"now": datetime(2026, 10, 12, 10, 0, tzinfo=ZoneInfo("Europe/Rome"))}
    monkeypatch.setattr(clock, "now", lambda: state["now"])
    monkeypatch.setattr(clock, "today", lambda: state["now"].date())
    monkeypatch.setattr(clock, "naive_now", lambda: state["now"].replace(tzinfo=None))
    return state


@pytest.fixture
def db(tmp_path):
    url = f"sqlite:///{tmp_path / 'dispensa.db'}"
    run_migrations(url)
    init_engine(url)
    with session_scope() as s:
        seed_categories(s)
    return url
