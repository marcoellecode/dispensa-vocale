"""Prompt dell'LLM (§5.3)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from app.services.dates import WEEKDAYS

MAX_EXISTING_NAMES = 300
MAX_VOCABULARY_WORDS = 150

SYSTEM_TEMPLATE = """Sei un assistente che gestisce la dispensa alimentare di casa.
Ricevi la trascrizione (o il testo) di un utente italiano.
Oggi è {today} ({weekday}), fuso {tz}.

Compito: estrai le operazioni sulla dispensa.

Regole:
- Restituisci SOLO JSON conforme allo schema fornito: {{"items": [...]}}.
- action: "add" per acquisti; "consume" se l'utente dice di aver finito/mangiato/usato;
  "discard" se l'ha buttato.
- Una voce per ogni coppia prodotto+scadenza: "due yogurt al 20 e uno al 25" = due voci.
- name: forma breve, singolare, minuscola, senza marca salvo sia distintiva
  (es. "latte intero", "mozzarella", "yogurt greco").
- Se l'utente scrive un nome tra virgolette ("…" o «…»), usa come name ESATTAMENTE quel testo,
  senza volgerlo al singolare e senza sostituirlo con un nome esistente.
- Prodotti già in dispensa: {existing_names}
  Usa uno di questi nomi solo se è lo STESSO prodotto (detto al plurale, con un sinonimo o
  trascritto male). Prodotti simili ma diversi restano distinti, con il loro nome:
  "pizzette" non è "pizza", "yogurt greco" non è "yogurt", "panini" non è "pane".
- expiry_date in YYYY-MM-DD. Anno mancante → prima data futura (oggi incluso).
  Solo mese/anno → ultimo giorno del mese. Espressioni relative → calcolale da oggi.
  Nessuna data → null. Per consume/discard → null salvo che l'utente indichi un lotto.
- quantity: numero; se non detto → 1. unit: una tra pz, g, kg, ml, l, conf.
  Se l'utente dice di aver finito un prodotto senza indicare la quantità → quantity 1.
- category: una tra {categories}.
- Se l'utente si corregge ("il 30... no, il 3 novembre") usa l'ultima versione.
- Ignora frasi non pertinenti.
- confidence: da 0 a 1, quanto sei sicuro della voce.
- notes: segnala dubbi (data poco chiara, prodotto incomprensibile), altrimenti null."""

CORRECTION_TEMPLATE = """Questa è la bozza attuale (JSON):
{draft_json}

L'utente chiede questa correzione:
«{correction}»

Applica la correzione e restituisci la bozza COMPLETA aggiornata, con lo stesso schema.
Mantieni invariate le voci non interessate dalla correzione (anche i loro nomi).
Se l'utente aggiunge prodotti, aggiungili; se chiede di toglierli, rimuovili.
Se l'utente dà a una voce un nuovo nome ("si chiamano pizzette", "non è pizza ma pizzette"),
usa quel nome così com'è, senza sostituirlo con un nome già in dispensa."""

RETRY_TEMPLATE = """La tua risposta precedente non era valida: {error}
Rispondi di nuovo con SOLO il JSON conforme allo schema."""


@dataclass
class ExtractionContext:
    today: date
    tz: str
    categories: list[str]
    existing_names: list[str]


def system_prompt(ctx: ExtractionContext) -> str:
    names = ctx.existing_names[:MAX_EXISTING_NAMES]
    return SYSTEM_TEMPLATE.format(
        today=ctx.today.isoformat(),
        weekday=WEEKDAYS[ctx.today.weekday()],
        tz=ctx.tz,
        existing_names=", ".join(names) if names else "(nessuno)",
        categories=", ".join(ctx.categories),
    )


def correction_prompt(draft_items: list[dict], correction: str) -> str:
    return CORRECTION_TEMPLATE.format(
        draft_json=json.dumps({"items": draft_items}, ensure_ascii=False, indent=1),
        correction=correction.strip(),
    )


def stt_vocabulary(existing_names: list[str]) -> str:
    """Prompt per la trascrizione: vocabolario atteso (max ~150 parole)."""
    words: list[str] = []
    picked: list[str] = []
    for name in existing_names:
        n_words = len(name.split())
        if len(words) + n_words > MAX_VOCABULARY_WORDS:
            break
        words.extend(name.split())
        picked.append(name)
    base = "Elenco della spesa con date di scadenza."
    return f"{base} Prodotti: {', '.join(picked)}." if picked else base
