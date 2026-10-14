"""Categorie iniziali (§6.1). Inserite solo se mancanti: le modifiche dell'utente restano."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Category

DEFAULT_CATEGORY = "Altro"

CATEGORIES: list[tuple[str, str, list[int], int | None]] = [
    ("Latticini e formaggi", "🧀", [3, 1], 7),
    ("Carne e pesce freschi", "🥩", [2, 0], 3),
    ("Salumi", "🥓", [3, 1], 7),
    ("Frutta e verdura", "🥦", [2], 5),
    ("Pane e prodotti da forno", "🥖", [1], 3),
    ("Uova", "🥚", [5, 2], 21),
    ("Pasta, riso e cereali", "🍝", [30], 365),
    ("Scatolame e conserve", "🥫", [30], 730),
    ("Surgelati", "🧊", [30, 7], 180),
    ("Bevande", "🧃", [14], 180),
    ("Condimenti e salse", "🫙", [14], 180),
    ("Dolci e snack", "🍫", [14], 120),
    (DEFAULT_CATEGORY, "📦", [3], None),
]


def seed_categories(session: Session) -> int:
    existing = set(session.scalars(select(Category.name)))
    added = 0
    for name, icon, alert_days, shelf in CATEGORIES:
        if name in existing:
            continue
        session.add(Category(name=name, icon=icon, alert_days=json.dumps(alert_days), default_shelf_days=shelf))
        added += 1
    return added
