"""Normalizzazione dei nomi prodotto."""

from __future__ import annotations

import re
import unicodedata

ARTICLES = {"il", "lo", "la", "i", "gli", "le", "l", "un", "uno", "una"}

_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")


def normalize(name: str) -> str:
    """Minuscolo, senza punteggiatura, articoli e spazi multipli."""
    s = unicodedata.normalize("NFKC", name or "").lower()
    s = s.replace("’", " ").replace("'", " ")
    s = _PUNCT_RE.sub(" ", s).replace("_", " ")
    tokens = [t for t in _SPACE_RE.split(s) if t and t not in ARTICLES]
    return " ".join(tokens)


def _singular_token(token: str, plural_i_to: str) -> str:
    if len(token) <= 3:
        return token
    if token.endswith("che"):
        return token[:-3] + "ca"
    if token.endswith("ghe"):
        return token[:-3] + "ga"
    if token.endswith("chi"):
        return token[:-3] + "co"
    if token.endswith("ghi"):
        return token[:-3] + "go"
    if token.endswith("e"):
        return token[:-1] + "a"
    if token.endswith("i"):
        return token[:-1] + plural_i_to
    return token


def singular_variants(normalized: str) -> set[str]:
    """Forme candidate al singolare (regole semplici, usate solo per il confronto)."""
    tokens = normalized.split()
    variants = {normalized}
    for ending in ("o", "e"):
        variants.add(" ".join(_singular_token(t, ending) for t in tokens))
    return variants


def display_name(name: str) -> str:
    s = _SPACE_RE.sub(" ", (name or "").strip())
    return s[:1].upper() + s[1:] if s else s
