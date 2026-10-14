"""Ora e data correnti nel fuso configurato (sostituibili nei test)."""

from __future__ import annotations

from datetime import date, datetime

from app.config import get_settings


def now() -> datetime:
    return datetime.now(get_settings().tzinfo)


def today() -> date:
    return now().date()


def naive_now() -> datetime:
    """Ora locale senza fuso, per le colonne DateTime di SQLite."""
    return now().replace(tzinfo=None)
