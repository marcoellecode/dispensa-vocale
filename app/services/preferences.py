"""Modifica delle preferenze (soglie e orario) condivisa da bot e web."""

from __future__ import annotations

import json
from datetime import time

from sqlalchemy.orm import Session

from app.db.models import Category, Product
from app.services import settings_store
from app.services.dates import format_alert_days, parse_alert_days


def set_default_alert_days(session: Session, text: str) -> list[int]:
    days = parse_alert_days(text)
    settings_store.set_(session, settings_store.DEFAULT_ALERT_DAYS, format_alert_days(days))
    return days


def set_category_alert_days(session: Session, category: Category, text: str) -> list[int]:
    days = parse_alert_days(text)
    category.alert_days = json.dumps(days)
    return days


def set_product_alert_days(session: Session, product: Product, text: str | None) -> list[int] | None:
    """Testo vuoto o None = eredita dalla categoria."""
    if text is None or not text.strip():
        product.alert_days = None
        return None
    days = parse_alert_days(text)
    product.alert_days = json.dumps(days)
    return days


def set_notify_time(session: Session, text: str) -> time:
    t = settings_store.parse_time(text)
    settings_store.set_(session, settings_store.NOTIFY_TIME, f"{t:%H:%M}")
    return t
