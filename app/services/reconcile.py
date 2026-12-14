"""Riconciliazione dei nomi detti con i prodotti in catalogo (§7)."""

from __future__ import annotations

from dataclasses import dataclass, field

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Product, ProductAlias
from app.services.text import normalize, singular_variants

SURE_THRESHOLD = 92
PROBABLE_THRESHOLD = 75


@dataclass
class CatalogEntry:
    product_id: int
    display_name: str
    keys: list[str]  # nome canonico + alias (normalizzati)
    forms: set[str] = field(default_factory=set)  # chiavi + varianti al singolare


@dataclass
class Match:
    kind: str  # "sure" | "probable" | "new"
    product_id: int | None = None
    display_name: str | None = None
    score: float = 0.0


def load_catalog(session: Session) -> list[CatalogEntry]:
    entries: dict[int, CatalogEntry] = {}
    for p in session.scalars(select(Product)):
        entries[p.id] = CatalogEntry(product_id=p.id, display_name=p.display_name, keys=[p.name])
    for a in session.scalars(select(ProductAlias)):
        if a.product_id in entries:
            entries[a.product_id].keys.append(a.alias)
    for e in entries.values():
        for k in e.keys:
            e.forms |= singular_variants(k)
    return list(entries.values())


def match_name(spoken: str, catalog: list[CatalogEntry]) -> Match:
    norm = normalize(spoken)
    if not norm or not catalog:
        return Match("new")

    # 1-2. Match esatto (incluse varianti singolare/plurale) su nome o alias
    forms = singular_variants(norm)
    for e in catalog:
        if forms & e.forms:
            return Match("sure", e.product_id, e.display_name, 100)

    # 3. Fuzzy (con riconoscimento delle sigle: "latte p s" ≈ "latte parzialmente scremato")
    best: tuple[float, CatalogEntry, str] | None = None
    for e in catalog:
        for k in e.keys:
            score = fuzz.token_set_ratio(norm, k)
            if is_abbreviation(norm, k) or is_abbreviation(k, norm):
                score = max(score, 85)
            if best is None or score > best[0]:
                best = (score, e, k)
    assert best is not None
    score, entry, key = best
    if score >= SURE_THRESHOLD:
        # token_set_ratio dà 100 anche quando un nome è contenuto nell'altro
        # ("latte" vs "latte intero"): in quel caso chiediamo conferma.
        if set(norm.split()) != set(key.split()) and fuzz.ratio(norm, key) < SURE_THRESHOLD:
            return Match("probable", entry.product_id, entry.display_name, score)
        return Match("sure", entry.product_id, entry.display_name, score)
    if score >= PROBABLE_THRESHOLD:
        return Match("probable", entry.product_id, entry.display_name, score)
    return Match("new", score=score)


def match_literal(name: str, catalog: list[CatalogEntry]) -> Match:
    """Nome scelto dall'utente (tra virgolette o con ✏️ Nome): vale solo il nome del prodotto,
    al singolare o al plurale, senza sinonimi né somiglianze ("pizzette" non diventa "pizza")."""
    forms = singular_variants(normalize(name))
    for e in catalog:
        if forms & singular_variants(e.keys[0]):
            return Match("sure", e.product_id, e.display_name, 100)
    return Match("new")


def is_abbreviation(full: str, short: str) -> bool:
    """`short` abbrevia `full` con le iniziali: stesso inizio, poi token di 1-2 lettere."""
    f, s = full.split(), short.split()
    common = 0
    while common < min(len(f), len(s)) and f[common] == s[common]:
        common += 1
    rest_f, rest_s = f[common:], s[common:]
    if not rest_s or len(rest_f) != len(rest_s):
        return False
    return all(len(a) <= 2 and b.startswith(a) and len(b) > len(a) for a, b in zip(rest_s, rest_f))


def search_products(session: Session, query: str, limit: int = 10) -> list[tuple[Product, float]]:
    """Ricerca fuzzy per /cerca."""
    q = normalize(query)
    if not q:
        return []
    results: list[tuple[Product, float]] = []
    aliases: dict[int, list[str]] = {}
    for a in session.scalars(select(ProductAlias)):
        aliases.setdefault(a.product_id, []).append(a.alias)
    for p in session.scalars(select(Product)):
        keys = [p.name, *aliases.get(p.id, [])]
        score = max(max(fuzz.partial_ratio(q, k), fuzz.token_set_ratio(q, k)) for k in keys)
        if score >= 70:
            results.append((p, score))
    results.sort(key=lambda r: (-r[1], r[0].display_name))
    return results[:limit]
