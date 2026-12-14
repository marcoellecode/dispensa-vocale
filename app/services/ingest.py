"""Pipeline audio/testo → voci di bozza (§5.1)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from rapidfuzz import fuzz, process
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm import Structurer
from app.ai.prompts import ExtractionContext, stt_vocabulary
from app.ai.schemas import Extraction, ExtractedItem
from app.ai.stt import Transcriber
from app.db.models import Category, Product
from app.db.seed import DEFAULT_CATEGORY
from app.services import audio
from app.services.dates import parse_italian_date
from app.services.reconcile import CatalogEntry, load_catalog, match_literal, match_name
from app.services.text import display_name, normalize

log = logging.getLogger(__name__)

LLM_FIELDS = ("action", "name", "quantity", "unit", "expiry_date", "category", "confidence", "notes")


class EmptyInput(Exception):
    """Niente da elaborare (audio muto o trascrizione vuota)."""


@dataclass
class IngestContext:
    ctx: ExtractionContext
    catalog: list[CatalogEntry]
    categories: dict[str, Category]
    product_categories: dict[int, str]


def build_context(session: Session, today: date, tz: str) -> IngestContext:
    cats = {c.name: c for c in session.scalars(select(Category).order_by(Category.id))}
    products = list(session.scalars(select(Product).order_by(Product.display_name)))
    names = [p.name for p in products]
    return IngestContext(
        ctx=ExtractionContext(today=today, tz=tz, categories=list(cats), existing_names=names),
        catalog=load_catalog(session),
        categories=cats,
        product_categories={p.id: p.category.name for p in products},
    )


class Pipeline:
    def __init__(self, transcriber: Transcriber, structurer: Structurer, low_confidence: float, max_audio_s: float):
        self.transcriber = transcriber
        self.structurer = structurer
        self.low_confidence = low_confidence
        self.max_audio_s = max_audio_s

    async def transcribe(self, raw_path: Path, ictx: IngestContext) -> tuple[str, float, Path]:
        """Preprocessing + trascrizione. Ritorna (testo, costo, percorso mp3)."""
        processed = raw_path.with_suffix(".mp3")
        seconds = await audio.preprocess(raw_path, processed)
        if seconds < 0.5:
            raise EmptyInput("audio vuoto")
        result = await self.transcriber.transcribe(processed, seconds, stt_vocabulary(ictx.ctx.existing_names))
        if not result.text:
            raise EmptyInput("trascrizione vuota")
        return result.text, result.cost_usd, processed

    async def structure(self, text: str, ictx: IngestContext) -> tuple[list[dict], float]:
        res = await self.structurer.extract(text, ictx.ctx)
        items = finalize_items(res.extraction, ictx, self.low_confidence, literal_names=quoted_names(text))
        return items, res.cost_usd

    async def correct(self, items: list[dict], correction: str, ictx: IngestContext) -> tuple[list[dict], float]:
        res = await self.structurer.correct(items_for_llm(items), correction, ictx.ctx)
        new_items = finalize_items(res.extraction, ictx, self.low_confidence, previous=items,
                                   literal_names=quoted_names(correction))
        return new_items, res.cost_usd


QUOTED_RE = re.compile(r'"([^"\n]{1,80})"|“([^”\n]{1,80})”|«([^»\n]{1,80})»')
LITERAL_MIN_SCORE = 60


def quoted_names(text: str | None) -> list[str]:
    """Nomi scritti tra virgolette ("…", “…”, «…»): l'utente li vuole così come sono."""
    names = []
    for m in QUOTED_RE.finditer(text or ""):
        name = " ".join(next(g for g in m.groups() if g is not None).split())
        if normalize(name):
            names.append(name)
    return names


def _assign_literals(items: list[ExtractedItem], names: list[str]) -> dict[int, str]:
    """Abbina ogni nome tra virgolette alla voce dell'LLM che gli corrisponde (indice → nome)."""
    out: dict[int, str] = {}
    for name in names:
        key = normalize(name)
        free = [i for i in range(len(items)) if i not in out]
        exact = [i for i in free if normalize(items[i].name) == key]
        if exact:
            out[exact[0]] = name
            continue
        scored = [(fuzz.WRatio(key, normalize(items[i].name)), i) for i in free]
        if scored:
            score, i = max(scored)
            if score >= LITERAL_MIN_SCORE:
                out[i] = name
    return out


def items_for_llm(items: list[dict]) -> list[dict]:
    """Bozza nel formato dello schema LLM (le date stimate tornano null)."""
    out = []
    for it in items:
        row = {k: it.get(k) for k in LLM_FIELDS}
        if it.get("expiry_estimated"):
            row["expiry_date"] = None
        out.append(row)
    return out


def _resolve_category(name: str, categories: dict[str, Category]) -> str:
    if name in categories:
        return name
    if categories:
        best = process.extractOne(name, list(categories), scorer=fuzz.WRatio)
        if best and best[1] >= 80:
            return best[0]
    return DEFAULT_CATEGORY


def _merge_identical(items: list[ExtractedItem]) -> list[ExtractedItem]:
    merged: dict[tuple, ExtractedItem] = {}
    for it in items:
        key = (it.action, normalize(it.name), it.expiry_date, it.unit)
        if key in merged:
            merged[key].quantity += it.quantity
            merged[key].confidence = min(merged[key].confidence, it.confidence)
        else:
            merged[key] = it.model_copy()
    return list(merged.values())


def finalize_items(
    extraction: Extraction,
    ictx: IngestContext,
    low_confidence: float,
    previous: list[dict] | None = None,
    literal_names: list[str] | None = None,
) -> list[dict]:
    """Post-processing deterministico + riconciliazione."""
    today = ictx.ctx.today
    decisions = {
        normalize(p["name"]): p for p in (previous or []) if p.get("resolved")
    }
    kept_literal = {normalize(p["name"]) for p in (previous or []) if p.get("literal")}
    extracted = _merge_identical(extraction.items)
    literals = _assign_literals(extracted, literal_names or [])
    items: list[dict] = []
    for index, ex in enumerate(extracted):
        if index in literals:
            ex.name = literals[index]
        literal = index in literals or normalize(ex.name) in kept_literal
        warnings: list[str] = []
        category = _resolve_category(ex.category, ictx.categories)

        expiry = parse_italian_date(ex.expiry_date, today) if ex.expiry_date else None
        if ex.expiry_date and expiry is None:
            warnings.append(f"data non riconosciuta «{ex.expiry_date}»")
        estimated = False

        if ex.confidence < low_confidence:
            warnings.append("riconoscimento incerto")
        if ex.notes:
            warnings.append(ex.notes)

        item = {
            "action": ex.action,
            "name": ex.name.strip().lower(),
            "display_name": display_name(ex.name),
            "quantity": ex.quantity,
            "unit": ex.unit,
            "expiry_date": None,
            "expiry_estimated": False,
            "category": category,
            "confidence": ex.confidence,
            "notes": ex.notes,
            "match": "new",
            "product_id": None,
            "matched_name": None,
            "resolved": False,
            "save_alias": False,
            "literal": literal,
            "warnings": warnings,
        }

        prev = decisions.get(normalize(ex.name))
        if literal:
            m = match_literal(ex.name, ictx.catalog)
            item.update(match=m.kind, product_id=m.product_id, matched_name=m.display_name, resolved=True)
        elif prev:
            for k in ("match", "product_id", "matched_name", "resolved", "save_alias"):
                item[k] = prev[k]
        else:
            m = match_name(ex.name, ictx.catalog)
            item["match"] = m.kind
            if m.kind in ("sure", "probable"):
                item["product_id"] = m.product_id
                item["matched_name"] = m.display_name

        if item["match"] == "sure" and item["product_id"] in ictx.product_categories:
            item["category"] = ictx.product_categories[item["product_id"]]

        if ex.action == "add":
            if expiry is None and not ex.expiry_date:
                shelf = ictx.categories.get(item["category"])
                shelf_days = shelf.default_shelf_days if shelf else None
                if shelf_days:
                    expiry = today + timedelta(days=shelf_days)
                    estimated = True
                else:
                    warnings.append("senza scadenza")
            elif expiry is not None and expiry < today:
                warnings.append("data passata, verifica")
        else:
            if item["match"] == "new":
                warnings.append("non presente in dispensa")

        item["expiry_date"] = expiry.isoformat() if expiry else None
        item["expiry_estimated"] = estimated
        items.append(item)
    return items
