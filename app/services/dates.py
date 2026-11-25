"""Date: parsing in italiano, normalizzazione, stime e formattazione."""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

MONTHS = {
    "gennaio": 1, "gen": 1,
    "febbraio": 2, "feb": 2,
    "marzo": 3, "mar": 3,
    "aprile": 4, "apr": 4,
    "maggio": 5, "mag": 5,
    "giugno": 6, "giu": 6,
    "luglio": 7, "lug": 7,
    "agosto": 8, "ago": 8,
    "settembre": 9, "set": 9, "sett": 9,
    "ottobre": 10, "ott": 10,
    "novembre": 11, "nov": 11,
    "dicembre": 12, "dic": 12,
}

NUMBER_WORDS = {
    "un": 1, "uno": 1, "una": 1, "due": 2, "tre": 3, "quattro": 4, "cinque": 5,
    "sei": 6, "sette": 7, "otto": 8, "nove": 9, "dieci": 10, "undici": 11,
    "dodici": 12, "quindici": 15, "venti": 20, "trenta": 30,
}

WEEKDAYS = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
MONTH_NAMES = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
               "agosto", "settembre", "ottobre", "novembre", "dicembre"]

_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))


def last_day_of_month(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _full_year(y: int) -> int:
    return 2000 + y if y < 100 else y


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _next_occurrence(day: int, month: int, today: date) -> date | None:
    """Prima data futura (oggi incluso) con quel giorno e mese."""
    for year in (today.year, today.year + 1, today.year + 2):
        d = _safe_date(year, month, day)
        if d and d >= today:
            return d
    return None


def _month_end_future(month: int, today: date) -> date:
    candidate = last_day_of_month(today.year, month)
    if candidate < today:
        candidate = last_day_of_month(today.year + 1, month)
    return candidate


def _to_int(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    return NUMBER_WORDS.get(token)


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def parse_italian_date(text: str | None, today: date) -> date | None:
    """Interpreta una data scritta o dettata. Restituisce None se non riconosciuta."""
    if not text:
        return None
    s = text.strip().lower()
    s = re.sub(r"\s+", " ", s)

    # ISO
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return _safe_date(int(m[1]), int(m[2]), int(m[3]))

    if s in ("oggi",):
        return today
    if s == "domani":
        return today + timedelta(days=1)
    if s == "dopodomani":
        return today + timedelta(days=2)

    # tra/fra N giorni/settimane/mesi
    m = re.search(r"(?:tra|fra) (\w+) (giorn[oi]|settiman[ae]|mes[ei])", s)
    if m:
        n = _to_int(m[1])
        if n is not None:
            unit = m[2]
            if unit.startswith("giorn"):
                return today + timedelta(days=n)
            if unit.startswith("settiman"):
                return today + timedelta(weeks=n)
            return _add_months(today, n)

    # fine mese / fine <mese> [anno]
    m = re.search(rf"fine (?:del )?(mese|{_MONTH_ALT})(?: (\d{{2,4}}))?\b", s)
    if m:
        if m[1] == "mese":
            return last_day_of_month(today.year, today.month)
        month = MONTHS[m[1]]
        if m[2]:
            return last_day_of_month(_full_year(int(m[2])), month)
        return _month_end_future(month, today)

    # gg/mm[/aa] con separatori / - . o spazi
    m = re.fullmatch(r"(\d{1,2})[/\-. ](\d{1,2})(?:[/\-. ](\d{2,4}))?", s)
    if m:
        day, month = int(m[1]), int(m[2])
        if m[3]:
            return _safe_date(_full_year(int(m[3])), month, day)
        return _next_occurrence(day, month, today)

    # [il] 15 ottobre [2027]
    m = re.search(rf"\b(\d{{1,2}}|primo) (?:di )?({_MONTH_ALT})\b(?: (\d{{2,4}}))?", s)
    if m:
        day = 1 if m[1] == "primo" else int(m[1])
        month = MONTHS[m[2]]
        if m[3]:
            return _safe_date(_full_year(int(m[3])), month, day)
        return _next_occurrence(day, month, today)

    # ottobre 2027 / ottobre → ultimo giorno del mese
    m = re.search(rf"\b({_MONTH_ALT})\b(?: (\d{{2,4}}))?", s)
    if m:
        month = MONTHS[m[1]]
        if m[2]:
            return last_day_of_month(_full_year(int(m[2])), month)
        return _month_end_future(month, today)

    # mm/aaaa
    m = re.fullmatch(r"(\d{1,2})[/\-.](\d{4})", s)
    if m and 1 <= int(m[1]) <= 12:
        return last_day_of_month(int(m[2]), int(m[1]))

    return None


def parse_alert_days(text: str) -> list[int]:
    """'3,1' → [3, 1]. Solleva ValueError se non valido."""
    parts = [p for p in re.split(r"[,\s;]+", (text or "").strip()) if p]
    if not parts:
        raise ValueError("nessun valore")
    values = set()
    for p in parts:
        if not p.lstrip("-").isdigit():
            raise ValueError(f"'{p}' non è un numero")
        v = int(p)
        if not 0 <= v <= 365:
            raise ValueError("i giorni devono essere tra 0 e 365")
        values.add(v)
    return sorted(values, reverse=True)


def format_alert_days(days: list[int]) -> str:
    return ",".join(str(d) for d in sorted(days, reverse=True))


def fmt_short(d: date | None) -> str:
    return d.strftime("%d/%m/%y") if d else "—"


def fmt_long(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d.day} {MONTH_NAMES[d.month - 1]}"


def fmt_when(d: date, today: date) -> str:
    delta = (d - today).days
    if delta == 0:
        return "oggi"
    if delta == 1:
        return f"domani ({fmt_short(d)})"
    if delta == -1:
        return "ieri"
    if delta < -1:
        return f"scaduto da {-delta} gg ({fmt_short(d)})"
    return fmt_short(d)
