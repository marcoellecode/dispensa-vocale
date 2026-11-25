"""Ciclo di vita delle bozze e applicazione all'inventario."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Category, Draft, Product
from app.services import inventory
from app.services.dates import parse_italian_date
from app.services.reconcile import load_catalog, match_name
from app.services.text import display_name, normalize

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


# ---------- modifica di una singola voce ----------

MAX_NAME_LENGTH = 80
NO_DATE_WORDS = {"nessuna", "nessuno", "niente", "no", "-", "senza", "senza data", "senza scadenza"}
NAME_WARNINGS = ("riconoscimento incerto", "non presente in dispensa")
DATE_WARNINGS = ("data non riconosciuta", "senza scadenza", "data passata")


def editable_item(draft: Draft, index: int) -> tuple[list[dict], dict]:
    if draft.status != REVIEW:
        raise DraftError("Questa bozza non è più modificabile")
    items = draft.items_list
    if not 0 <= index < len(items):
        raise DraftError("Voce inesistente")
    return items, items[index]


def _expiry_from_category(item: dict) -> bool:
    """Scadenza stimata, o mancante perché non detta (non se l'utente ha scritto «nessuna»)."""
    if item.get("expiry_estimated"):
        return True
    return (not item.get("expiry_date") and not item.get("expiry_manual")
            and "senza scadenza" in (item.get("warnings") or []))


def _estimate_expiry(item: dict, category: Category | None, today: date) -> None:
    """Ricalcola la scadenza stimata dalla durata tipica della categoria."""
    warnings = [w for w in item.get("warnings") or [] if not w.startswith(DATE_WARNINGS)]
    shelf = category.default_shelf_days if category else None
    if shelf:
        item["expiry_date"] = (today + timedelta(days=shelf)).isoformat()
        item["expiry_estimated"] = True
    else:
        item["expiry_date"] = None
        item["expiry_estimated"] = False
        warnings.append("senza scadenza")
    item["warnings"] = warnings


def rename_item(session: Session, draft: Draft, index: int, new_name: str, today: date) -> dict:
    """Nome scritto dall'utente: collega solo i prodotti che corrispondono con certezza."""
    items, item = editable_item(draft, index)
    name = " ".join((new_name or "").split())
    if not normalize(name):
        raise DraftError("Il nome è vuoto: scrivi il nome del prodotto")
    if len(name) > MAX_NAME_LENGTH:
        raise DraftError(f"Il nome è troppo lungo (massimo {MAX_NAME_LENGTH} caratteri)")

    item["name"] = name.lower()
    item["display_name"] = display_name(name)
    item["confidence"] = 1.0
    item["resolved"] = True  # una correzione successiva non deve richiedere di nuovo ✔ / 🆕
    item["save_alias"] = False
    item["warnings"] = [w for w in item.get("warnings") or [] if w not in NAME_WARNINGS]

    m = match_name(name, load_catalog(session))
    product = session.get(Product, m.product_id) if m.kind == "sure" and m.product_id else None
    if product is not None:
        item.update(match="sure", product_id=product.id, matched_name=product.display_name)
        if item["category"] != product.category.name:
            item["category"] = product.category.name
            if item["action"] == "add" and _expiry_from_category(item):
                _estimate_expiry(item, product.category, today)
    else:
        item.update(match="new", product_id=None, matched_name=None)
        if item["action"] != "add":
            item["warnings"].append("non presente in dispensa")
    draft.items_list = items
    return item


def set_item_category(session: Session, draft: Draft, index: int, category_id: int, today: date) -> dict:
    items, item = editable_item(draft, index)
    if item["action"] != "add":
        raise DraftError("La categoria si sceglie solo per i prodotti da aggiungere")
    if item["match"] != "new":
        raise DraftError("Il prodotto è già in dispensa: la categoria si cambia dalla sua scheda")
    cat = session.get(Category, category_id)
    if cat is None:
        raise DraftError("Categoria inesistente")
    item["category"] = cat.name
    if _expiry_from_category(item):
        _estimate_expiry(item, cat, today)
    draft.items_list = items
    return item


def set_item_expiry(draft: Draft, index: int, text: str, today: date) -> dict:
    """Scadenza scritta dall'utente (es. 15/12/26, 15 dicembre, fine marzo 2027, «nessuna»)."""
    items, item = editable_item(draft, index)
    raw = " ".join((text or "").split())
    if raw.lower() in NO_DATE_WORDS:
        expiry = None
    else:
        expiry = parse_italian_date(raw, today)
        if expiry is None:
            raise DraftError(f"Data non riconosciuta «{raw}»")
    warnings = [w for w in item.get("warnings") or [] if not w.startswith(DATE_WARNINGS)]
    if item["action"] == "add":
        if expiry is None:
            warnings.append("senza scadenza")
        elif expiry < today:
            warnings.append("data passata, verifica")
    item["expiry_date"] = expiry.isoformat() if expiry else None
    item["expiry_estimated"] = False
    item["expiry_manual"] = True
    item["warnings"] = warnings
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
