"""Ciclo di vita delle bozze e applicazione all'inventario."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Draft, Product
from app.services import inventory

log = logging.getLogger(__name__)

PROCESSING = "processing"
REVIEW = "review"
CONFIRMED = "confirmed"
CANCELLED = "cancelled"
ERROR = "error"
EXPIRED = "expired"

DRAFT_TTL = timedelta(hours=24)


class DraftError(Exception):
    pass


def new_draft(session: Session, input_type: str, stt_model: str | None, llm_model: str) -> Draft:
    draft = Draft(
        id=str(uuid.uuid4()),
        status=PROCESSING,
        input_type=input_type,
        stt_model=stt_model,
        llm_model=llm_model,
        cost_usd=0.0,
        created_at=datetime.now(),
    )
    session.add(draft)
    session.flush()
    return draft


def current_review(session: Session) -> Draft | None:
    return session.scalar(
        select(Draft).where(Draft.status == REVIEW).order_by(Draft.created_at.desc()).limit(1)
    )


def supersede_reviews(session: Session, keep_id: str | None = None) -> list[Draft]:
    """Annulla le bozze in revisione (una sola alla volta, §6)."""
    stmt = select(Draft).where(Draft.status == REVIEW)
    if keep_id:
        stmt = stmt.where(Draft.id != keep_id)
    drafts = list(session.scalars(stmt))
    for d in drafts:
        d.status = CANCELLED
        delete_audio(d)
    return drafts


def add_cost(draft: Draft, cost: float) -> None:
    draft.cost_usd = round((draft.cost_usd or 0) + (cost or 0), 6)


def set_review(draft: Draft, items: list[dict], transcript: str | None) -> None:
    draft.items_list = items
    if transcript is not None:
        draft.transcript = transcript
    draft.status = REVIEW
    draft.error = None


def set_error(draft: Draft, message: str) -> None:
    draft.status = ERROR
    draft.error = message[:500]


def resolve(draft: Draft, index: int, accept: bool) -> dict:
    items = draft.items_list
    if not 0 <= index < len(items):
        raise DraftError("Voce inesistente")
    item = items[index]
    if item["match"] != "probable":
        raise DraftError("Voce già risolta")
    if accept:
        item["match"] = "sure"
        item["save_alias"] = True
    else:
        item["match"] = "new"
        item["product_id"] = None
        item["matched_name"] = None
        if item["action"] != "add":
            item.setdefault("warnings", []).append("non presente in dispensa")
    item["resolved"] = True
    draft.items_list = items
    return item


def unresolved_indexes(draft: Draft) -> list[int]:
    return [i for i, it in enumerate(draft.items_list) if it["match"] == "probable"]


@dataclass
class ConfirmSummary:
    added: int = 0
    merged: int = 0
    consumed: int = 0
    discarded: int = 0
    skipped: list[str] = field(default_factory=list)

    def text(self) -> str:
        parts = []
        if self.added:
            parts.append(f"{self.added} {'lotto' if self.added == 1 else 'lotti'}")
        if self.merged:
            parts.append(f"{self.merged} {'aggiunta' if self.merged == 1 else 'aggiunte'} a lotti esistenti")
        if self.consumed:
            parts.append(f"{self.consumed} {'consumo' if self.consumed == 1 else 'consumi'}")
        if self.discarded:
            parts.append(f"{self.discarded} {'buttato' if self.discarded == 1 else 'buttati'}")
        head = "✅ Salvati " + ", ".join(parts) if parts else "ℹ️ Nessuna modifica applicata"
        if self.skipped:
            head += "\n⚠️ Non applicate: " + ", ".join(self.skipped)
        return head


def confirm(session: Session, draft: Draft, today: date) -> ConfirmSummary:
    if draft.status != REVIEW:
        raise DraftError("Questa bozza non è più modificabile")
    if unresolved_indexes(draft):
        raise DraftError("Prima rispondi alle voci con ≈ (pulsanti ✔ / 🆕)")
    summary = ConfirmSummary()
    for item in draft.items_list:
        expiry = date.fromisoformat(item["expiry_date"]) if item.get("expiry_date") else None
        if item["action"] == "add":
            if item.get("product_id"):
                product = session.get(Product, item["product_id"])
                if product is None:
                    product = inventory.get_or_create_product(session, item["name"], item["category"], item["unit"])
            else:
                product = inventory.get_or_create_product(session, item["name"], item["category"], item["unit"])
            if item.get("save_alias"):
                inventory.add_alias(session, product.id, item["name"])
            _, merged = inventory.add_batch(
                session, product, item["quantity"], item["unit"], expiry,
                bool(item.get("expiry_estimated")), today, draft.id,
            )
            if merged:
                summary.merged += 1
            else:
                summary.added += 1
        else:
            status = inventory.CONSUMED if item["action"] == "consume" else inventory.DISCARDED
            if not item.get("product_id"):
                summary.skipped.append(item["display_name"])
                continue
            if item.get("save_alias"):
                inventory.add_alias(session, item["product_id"], item["name"])
            affected = inventory.remove_from_product(
                session, item["product_id"], item["quantity"], item["unit"], expiry, status
            )
            if not affected:
                summary.skipped.append(item["display_name"])
            elif status == inventory.CONSUMED:
                summary.consumed += 1
            else:
                summary.discarded += 1
    draft.status = CONFIRMED
    delete_audio(draft)
    return summary


def cancel(draft: Draft) -> None:
    draft.status = CANCELLED
    delete_audio(draft)


def expire_stale(session: Session, now: datetime) -> list[Draft]:
    stale = list(
        session.scalars(select(Draft).where(Draft.status == REVIEW, Draft.created_at < now - DRAFT_TTL))
    )
    for d in stale:
        d.status = EXPIRED
        delete_audio(d)
    return stale


def fail_interrupted(session: Session) -> list[Draft]:
    """All'avvio: le bozze rimaste in elaborazione passano in errore (§14)."""
    drafts = list(session.scalars(select(Draft).where(Draft.status == PROCESSING)))
    for d in drafts:
        set_error(d, "Elaborazione interrotta dal riavvio del servizio")
    return drafts


def delete_audio(draft: Draft, force: bool = False) -> None:
    from app.config import get_settings

    if not draft.audio_path or (get_settings().keep_audio and not force):
        return
    base = Path(draft.audio_path)
    for p in {base, base.with_suffix(".mp3")}:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            log.warning("Impossibile cancellare %s", p)
    draft.audio_path = None
