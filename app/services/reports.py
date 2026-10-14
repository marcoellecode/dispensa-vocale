"""Funzioni condivise da bot e interfaccia web: costi del mese ed export CSV."""

from __future__ import annotations

import csv
import io
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Draft
from app.services import inventory
from app.services.inventory import fmt_qty

CSV_HEADER = ["prodotto", "categoria", "quantità", "unità", "scadenza", "stimata", "acquistato_il"]


def month_cost(session: Session, now: datetime) -> tuple[float, int]:
    """Spesa API stimata e numero di elaborazioni del mese di `now`."""
    month_start = datetime(now.year, now.month, 1)
    total, count = session.execute(
        select(func.coalesce(func.sum(Draft.cost_usd), 0.0), func.count(Draft.id))
        .where(Draft.created_at >= month_start, Draft.cost_usd > 0)
    ).one()
    return float(total), int(count)


def inventory_csv(session: Session) -> tuple[bytes, int]:
    """CSV (separatore ;, UTF-8 con BOM per Excel) dei lotti attivi. Ritorna (dati, righe)."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(CSV_HEADER)
    rows = 0
    for b in inventory.active_batches(session):
        writer.writerow([
            b.product.display_name, b.product.category.name, fmt_qty(b.quantity).replace(".", ","),
            b.unit, b.expiry_date.isoformat() if b.expiry_date else "",
            "sì" if b.expiry_estimated else "no", b.purchased_at.isoformat(),
        ])
        rows += 1
    return buf.getvalue().encode("utf-8-sig"), rows
