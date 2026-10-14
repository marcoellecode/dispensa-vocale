"""Impostazioni modificabili da Telegram (tabella `setting`), con default dal .env."""

from __future__ import annotations

import re
from datetime import time

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Setting
from app.services.dates import parse_alert_days

NOTIFY_TIME = "notify_time"
DEFAULT_ALERT_DAYS = "default_alert_days"
LAST_DIGEST_DATE = "last_digest_date"


def get(session: Session, key: str, default: str | None = None) -> str | None:
    row = session.get(Setting, key)
    return row.value if row else default


def set_(session: Session, key: str, value: str) -> None:
    row = session.get(Setting, key)
    if row:
        row.value = value
    else:
        session.add(Setting(key=key, value=value))


def parse_time(text: str) -> time:
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", text or "")
    if not m:
        raise ValueError("formato atteso HH:MM")
    h, mi = int(m[1]), int(m[2])
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError("orario non valido")
    return time(h, mi)


def notify_time(session: Session) -> time:
    return parse_time(get(session, NOTIFY_TIME, get_settings().notify_time))


def default_alert_days(session: Session) -> list[int]:
    return parse_alert_days(get(session, DEFAULT_ALERT_DAYS, get_settings().default_alert_days))
