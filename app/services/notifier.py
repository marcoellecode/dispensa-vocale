"""Motore avvisi (§8): soglie, deduplica, posticipo."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import Batch, NotificationLog, Snooze
from app.services import inventory

IMPLICIT_THRESHOLDS = (0, -1)  # "scade oggi" e "scaduto"


@dataclass
class DueItem:
    batch_id: int
    product_id: int
    name: str
    quantity: float
    unit: str
    product_total: float
    expiry: date
    days: int

    @property
    def group(self) -> str:
        if self.days < 0:
            return "expired"
        if self.days <= 1:
            return "urgent"
        return "upcoming"


def thresholds_for(session: Session, batch: Batch) -> set[int]:
    return set(inventory.effective_thresholds(session, batch.product)) | set(IMPLICIT_THRESHOLDS)


def compute_due(session: Session, today: date, now: datetime | None = None) -> list[DueItem]:
    """Lotti che hanno raggiunto una nuova soglia. Registra l'invio (una volta per soglia)."""
    now = now or datetime.now()
    sent: dict[int, set[int]] = {}
    for row in session.scalars(select(NotificationLog)):
        sent.setdefault(row.batch_id, set()).add(row.threshold)
    snoozes = {s.batch_id: s for s in session.scalars(select(Snooze))}

    due: list[DueItem] = []
    batches = [b for b in inventory.active_batches(session) if b.expiry_date is not None]
    totals: dict[tuple[int, str], float] = {}
    for b in inventory.active_batches(session):
        totals[(b.product_id, b.unit)] = totals.get((b.product_id, b.unit), 0) + b.quantity

    for b in batches:
        sz = snoozes.get(b.id)
        if sz is not None:
            if today < sz.until_date:
                continue
            session.delete(sz)
        d = (b.expiry_date - today).days
        thresholds = thresholds_for(session, b)
        already = sent.get(b.id, set())
        reached = [t for t in thresholds if d <= t and t not in already]
        if not reached:
            continue
        t = min(reached)
        for th in thresholds:
            if th >= t and th not in already:
                session.add(NotificationLog(batch_id=b.id, threshold=th, sent_at=now))
        due.append(
            DueItem(
                batch_id=b.id,
                product_id=b.product_id,
                name=b.product.display_name,
                quantity=b.quantity,
                unit=b.unit,
                product_total=totals.get((b.product_id, b.unit), b.quantity),
                expiry=b.expiry_date,
                days=d,
            )
        )
    session.flush()
    due.sort(key=lambda x: (x.days, x.name))
    return due


def snooze(session: Session, batch_id: int, today: date) -> None:
    """Ricordamelo domani: posticipa e riapre la soglia più stringente già notificata."""
    existing = session.get(Snooze, batch_id)
    until = today + timedelta(days=1)
    if existing:
        existing.until_date = until
    else:
        session.add(Snooze(batch_id=batch_id, until_date=until))
    lowest = session.scalar(select(func.min(NotificationLog.threshold)).where(NotificationLog.batch_id == batch_id))
    if lowest is not None:
        session.execute(
            delete(NotificationLog).where(NotificationLog.batch_id == batch_id, NotificationLog.threshold == lowest)
        )
    session.flush()


def upcoming(session: Session, today: date, days: int) -> list[Batch]:
    """Per /scadenze: lotti attivi in scadenza entro N giorni, inclusi gli scaduti."""
    limit = today + timedelta(days=days)
    return [b for b in inventory.active_batches(session) if b.expiry_date and b.expiry_date <= limit]
