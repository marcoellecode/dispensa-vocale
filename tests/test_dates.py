from datetime import date

import pytest

from app.services.dates import fmt_when, parse_alert_days, parse_italian_date
from tests.conftest import TODAY


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026-10-20", date(2026, 10, 20)),
        ("15 ottobre", date(2026, 10, 15)),
        ("il 15 ottobre", date(2026, 10, 15)),
        ("scade il 20 ottobre", date(2026, 10, 20)),
        ("15/10", date(2026, 10, 15)),
        ("15-10", date(2026, 10, 15)),
        ("15 10 27", date(2027, 10, 15)),
        ("15/10/2027", date(2027, 10, 15)),
        ("ottobre 2027", date(2027, 10, 31)),
        ("marzo", date(2027, 3, 31)),  # criterio 4: anno implicito → prossimo marzo
        ("tra 5 giorni", date(2026, 10, 17)),
        ("tra tre giorni", date(2026, 10, 15)),  # criterio 5
        ("fra due settimane", date(2026, 10, 26)),
        ("tra un mese", date(2026, 11, 12)),
        ("fine mese", date(2026, 10, 31)),
        ("fine novembre", date(2026, 11, 30)),
        ("oggi", TODAY),
        ("domani", date(2026, 10, 13)),
        ("3 novembre", date(2026, 11, 3)),
        ("1 ottobre", date(2027, 10, 1)),  # già passato quest'anno → anno prossimo
        ("12/10", TODAY),  # oggi incluso
        ("primo dicembre", date(2026, 12, 1)),
        ("10/2027", date(2027, 10, 31)),
    ],
)
def test_parse_italian_date(text, expected):
    assert parse_italian_date(text, TODAY) == expected


@pytest.mark.parametrize("text", ["", None, "boh", "31/02", "2026-13-01"])
def test_parse_italian_date_invalid(text):
    assert parse_italian_date(text, TODAY) is None


def test_parse_alert_days():
    assert parse_alert_days("3,1") == [3, 1]
    assert parse_alert_days("1, 3 3") == [3, 1]
    assert parse_alert_days("0") == [0]
    for bad in ("", "a", "400", "-2"):
        with pytest.raises(ValueError):
            parse_alert_days(bad)


def test_fmt_when():
    assert fmt_when(TODAY, TODAY) == "oggi"
    assert fmt_when(date(2026, 10, 13), TODAY) == "domani (13/10/26)"
    assert fmt_when(date(2026, 10, 11), TODAY) == "ieri"
    assert fmt_when(date(2026, 10, 15), TODAY) == "15/10/26"
