"""Schema dell'output strutturato dell'LLM (§5.4) e modelli Pydantic di validazione."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

UNITS = ["pz", "g", "kg", "ml", "l", "conf"]
ACTIONS = ["add", "consume", "discard"]

_UNIT_ALIASES = {
    "pezzo": "pz", "pezzi": "pz", "pz.": "pz", "unità": "pz", "n": "pz",
    "grammi": "g", "gr": "g", "grammo": "g",
    "chili": "kg", "chilo": "kg", "chilogrammi": "kg",
    "millilitri": "ml",
    "litri": "l", "litro": "l", "lt": "l",
    "confezione": "conf", "confezioni": "conf", "pacco": "conf", "pacchi": "conf",
    "scatola": "conf", "scatole": "conf", "barattolo": "conf", "barattoli": "conf",
}


class ExtractedItem(BaseModel):
    action: Literal["add", "consume", "discard"] = "add"
    name: str
    quantity: float = 1
    unit: str = "pz"
    expiry_date: str | None = None
    category: str = "Altro"
    confidence: float = 1.0
    notes: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("nome vuoto")
        return v

    @field_validator("quantity", mode="before")
    @classmethod
    def _quantity(cls, v):
        try:
            q = float(v)
        except (TypeError, ValueError):
            return 1.0
        return q if q > 0 else 1.0

    @field_validator("unit", mode="before")
    @classmethod
    def _unit(cls, v):
        u = str(v or "pz").strip().lower()
        u = _UNIT_ALIASES.get(u, u)
        return u if u in UNITS else "pz"

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence(cls, v):
        try:
            return min(max(float(v), 0.0), 1.0)
        except (TypeError, ValueError):
            return 1.0

    @field_validator("expiry_date", "notes", mode="before")
    @classmethod
    def _empty_to_none(cls, v):
        if v is None:
            return None
        v = str(v).strip()
        return v if v and v.lower() not in ("null", "none") else None


class Extraction(BaseModel):
    items: list[ExtractedItem] = Field(default_factory=list)


def json_schema(categories: list[str]) -> dict:
    """JSON Schema per `response_format` (modalità strict)."""
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "action": {"type": "string", "enum": ACTIONS},
                        "name": {"type": "string"},
                        "quantity": {"type": "number"},
                        "unit": {"type": "string", "enum": UNITS},
                        "expiry_date": {"type": ["string", "null"]},
                        "category": {"type": "string", "enum": categories},
                        "confidence": {"type": "number"},
                        "notes": {"type": ["string", "null"]},
                    },
                    "required": ["action", "name", "quantity", "unit", "expiry_date",
                                 "category", "confidence", "notes"],
                },
            }
        },
        "required": ["items"],
    }
