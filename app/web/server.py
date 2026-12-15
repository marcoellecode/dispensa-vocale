"""Interfaccia web per consultare e modificare la dispensa.

Gira nello stesso processo (e nello stesso event loop) del bot Telegram: gli endpoint sono
`async` e usano il database in modo sincrono come gli handler del bot, così tutte le
scritture su SQLite avvengono in un solo thread.
"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__, clock
from app.ai.schemas import UNITS
from app.db.models import Batch, Category, Product
from app.db.session import session_scope
from app.services import history, inventory, notifier, preferences, reports, settings_store
from app.services.dates import MONTH_NAMES, fmt_long, format_alert_days
from app.services.inventory import InventoryError, fmt_qty
from app.services.reconcile import search_products
from app.web.api import create_api

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent
FLASH_COOKIE = "flash"
API_PREFIX = "/api/v1"

STATUS_BY_BADGE = {"⛔": "scaduto", "🔴": "urgente", "🟡": "presto", "🟢": "ok", "⚪": "nodata"}
STATUS_LABEL = {"scaduto": "Scaduto", "urgente": "Da consumare subito", "presto": "Scade presto",
                "ok": "Va bene", "nodata": "Senza scadenza"}
EXPIRING_RANGES = (3, 7, 14, 30)
HISTORY_RANGES = ((7, "7 giorni"), (30, "30 giorni"), (90, "90 giorni"), (0, "Tutto"))
HISTORY_LIMIT = 500
PRODUCT_HISTORY = 10


# ---------- filtri dei template ----------

def stamp(d: date | None) -> str:
    """Data nello stile stampato sulle confezioni: 15.10.26"""
    return d.strftime("%d.%m.%y") if d else "--.--.--"


def relative(d: date | None, today: date | None = None) -> str:
    if d is None:
        return "senza data"
    today = today or clock.today()
    delta = (d - today).days
    if delta == 0:
        return "scade oggi"
    if delta == 1:
        return "scade domani"
    if delta == -1:
        return "scaduto ieri"
    if delta < 0:
        return f"scaduto da {-delta} giorni"
    if delta < 60:
        return f"tra {delta} giorni"
    months = round(delta / 30)
    return f"tra {months} mesi"


def status_of(session: Session, product: Product, expiry: date | None, today: date) -> str:
    badge = inventory.status_badge(expiry, inventory.effective_thresholds(session, product), today)
    return STATUS_BY_BADGE[badge]


# ---------- utilità di richiesta/risposta ----------

def _safe_next(target: str | None, fallback: str) -> str:
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return fallback


def redirect(url: str, message: str | None = None, kind: str = "ok") -> RedirectResponse:
    resp = RedirectResponse(url, status_code=303)
    if message:
        resp.set_cookie(FLASH_COOKIE, quote(json.dumps({"kind": kind, "text": message})), max_age=60,
                        samesite="lax")
    return resp


def _read_flash(request: Request) -> dict | None:
    raw = request.cookies.get(FLASH_COOKIE)
    if not raw:
        return None
    try:
        return json.loads(unquote(raw))
    except (ValueError, TypeError):
        return None


def _parse_qty(text: str) -> float:
    try:
        q = float((text or "").replace(",", ".").strip())
    except ValueError as exc:
        raise InventoryError("Quantità non valida") from exc
    if q < 0:
        raise InventoryError("La quantità non può essere negativa")
    return q


def _parse_date(text: str | None) -> date | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise InventoryError("Data non valida") from exc


def _parse_unit(text: str) -> str:
    unit = (text or "pz").strip()
    if unit not in UNITS:
        raise InventoryError("Unità non valida")
    return unit


class SourceMiddleware:
    """Segna i movimenti dello storico come fatti dal sito o dalle API."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        name = history.API if scope["path"].startswith(API_PREFIX) else history.WEB
        with history.source(name):
            await self.app(scope, receive, send)


def history_row(m) -> dict:
    return {
        "movement": m,
        "icon": history.KIND_ICON[m.kind],
        "name": history.name_of(m),
        "product_id": m.product_id,
        "time": f"{m.at:%H:%M}" if history.time_known(m) else None,
        "date": m.at.date(),
        "text": history.describe(m),
        "source": history.SOURCE_LABEL.get(m.source) if m.source in (history.WEB, history.API) else None,
        "reconstructed": m.reconstructed,
    }


def day_label(d: date, today: date) -> str:
    if d == today:
        return "Oggi"
    if (today - d).days == 1:
        return "Ieri"
    label = fmt_long(d)
    return label[:1].upper() + label[1:] + (f" {d.year}" if d.year != today.year else "")


# ---------- applicazione ----------

def create_app(telegram_app: Any | None = None) -> FastAPI:
    app = FastAPI(title="Dispensa Vocale", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.telegram_app = telegram_app
    templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
    templates.env.filters["stamp"] = stamp
    templates.env.filters["qty"] = fmt_qty
    templates.env.filters["alertdays"] = format_alert_days
    templates.env.globals["STATUS_LABEL"] = STATUS_LABEL
    templates.env.globals["UNITS"] = UNITS
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
    app.mount(API_PREFIX, create_api(), name="api")
    app.add_middleware(SourceMiddleware)

    def render(request: Request, name: str, session: Session, **ctx) -> HTMLResponse:
        today = clock.today()
        attention = 0
        for b in inventory.active_batches(session):
            if b.expiry_date and status_of(session, b.product, b.expiry_date, today) in ("scaduto", "urgente"):
                attention += 1
        ctx.update(
            request=request,
            today=today,
            today_long=fmt_long(today),
            flash=_read_flash(request),
            attention=attention,
            relative=lambda d: relative(d, today),
        )
        resp = templates.TemplateResponse(request, name, ctx)
        if ctx["flash"]:
            resp.delete_cookie(FLASH_COOKIE)
        return resp

    # ----- dispensa -----

    @app.get("/", response_class=HTMLResponse)
    async def stock(request: Request, q: str = "", cat: int | None = None):
        today = clock.today()
        with session_scope() as s:
            cats = inventory.categories(s)
            stocks = inventory.stock(s)
            if q.strip():
                ids = {p.id for p, _ in search_products(s, q, limit=200)}
                stocks = [st for st in stocks if st.product.id in ids]
            used_cats = {st.product.category_id for st in inventory.stock(s)}
            if cat is not None:
                stocks = [st for st in stocks if st.product.category_id == cat]
            groups: "OrderedDict[int, dict]" = OrderedDict()
            counts = {"scaduto": 0, "urgente": 0}
            for st in sorted(stocks, key=lambda x: (x.product.category_id, x.product.display_name.lower())):
                c = st.product.category
                g = groups.setdefault(c.id, {"category": c, "rows": []})
                status = status_of(s, st.product, st.nearest_expiry, today)
                if status in counts:
                    counts[status] += 1
                g["rows"].append({
                    "product": st.product,
                    "totals": inventory.fmt_totals(st.totals()),
                    "nearest": st.nearest_expiry,
                    "lots": len(st.batches),
                    "status": status,
                })
            return render(request, "stock.html", s, active="stock", groups=list(groups.values()),
                          categories=[c for c in cats if c.id in used_cats], q=q, cat=cat, counts=counts,
                          total=len(stocks))

    # ----- prodotto -----

    @app.get("/prodotto/{pid}", response_class=HTMLResponse)
    async def product_page(request: Request, pid: int):
        today = clock.today()
        with session_scope() as s:
            p = s.get(Product, pid)
            if p is None:
                raise HTTPException(404)
            batches = inventory.active_batches(s, pid)
            lots = [{"batch": b, "status": status_of(s, p, b.expiry_date, today)} for b in batches]
            return render(request, "product.html", s, active="stock", product=p, lots=lots,
                          totals=inventory.fmt_totals(inventory.ProductStock(p, batches).totals()),
                          thresholds=inventory.effective_thresholds(s, p),
                          threshold_source=inventory.threshold_source(p),
                          categories=inventory.categories(s), synonyms=inventory.aliases(s, pid),
                          history=[history_row(m) for m in history.movements(s, product_id=pid,
                                                                             limit=PRODUCT_HISTORY + 1)],
                          history_limit=PRODUCT_HISTORY)

    @app.post("/prodotto/{pid}/sinonimo/elimina")
    async def product_remove_alias(pid: int, alias: str = Form(...)):
        with session_scope() as s:
            p = s.get(Product, pid)
            if p is None:
                return redirect("/", "Prodotto non trovato", "error")
            removed = inventory.remove_alias(s, pid, alias)
        back = f"/prodotto/{pid}"
        if not removed:
            return redirect(back, "Sinonimo non trovato", "error")
        return redirect(back, f"«{alias}» non è più un sinonimo")

    def _batch_action(bid: int, action: str, next_url: str | None):
        with session_scope() as s:
            b = s.get(Batch, bid)
            if b is None:
                return redirect("/", "Lotto non trovato", "error")
            back = _safe_next(next_url, f"/prodotto/{b.product_id}")
            name = b.product.display_name
            if b.status != inventory.ACTIVE:
                return redirect(back, f"{name}: già aggiornato")
            if action == "meno":
                inventory.decrement_batch(b, 1)
                msg = f"{name}: tolto 1 {b.unit}"
            elif action == "finito":
                inventory.close_batch(b, inventory.CONSUMED)
                msg = f"{name}: segnato come finito"
            else:
                inventory.close_batch(b, inventory.DISCARDED)
                msg = f"{name}: segnato come buttato"
        return redirect(back, msg)

    @app.post("/lotto/{bid}/meno")
    async def batch_minus(bid: int, next: str = Form("")):
        return _batch_action(bid, "meno", next)

    @app.post("/lotto/{bid}/finito")
    async def batch_done(bid: int, next: str = Form("")):
        return _batch_action(bid, "finito", next)

    @app.post("/lotto/{bid}/buttato")
    async def batch_discard(bid: int, next: str = Form("")):
        return _batch_action(bid, "buttato", next)

    @app.post("/lotto/{bid}/modifica")
    async def batch_edit(bid: int, quantity: str = Form(...), unit: str = Form("pz"),
                         expiry: str = Form("")):
        with session_scope() as s:
            b = s.get(Batch, bid)
            if b is None:
                return redirect("/", "Lotto non trovato", "error")
            back = f"/prodotto/{b.product_id}"
            try:
                inventory.update_batch(s, b, _parse_qty(quantity), _parse_unit(unit), _parse_date(expiry))
            except InventoryError as exc:
                return redirect(back, str(exc), "error")
        return redirect(back, "Lotto aggiornato")

    @app.post("/prodotto/{pid}/lotto")
    async def product_add_batch(pid: int, quantity: str = Form(...), unit: str = Form("pz"),
                                expiry: str = Form("")):
        with session_scope() as s:
            p = s.get(Product, pid)
            if p is None:
                return redirect("/", "Prodotto non trovato", "error")
            back = f"/prodotto/{pid}"
            try:
                q = _parse_qty(quantity)
                if q <= 0:
                    raise InventoryError("La quantità deve essere maggiore di zero")
                _, merged = inventory.add_batch(s, p, q, _parse_unit(unit), _parse_date(expiry), False,
                                                clock.today())
            except InventoryError as exc:
                return redirect(back, str(exc), "error")
        return redirect(back, "Quantità aggiunta al lotto esistente" if merged else "Lotto aggiunto")

    @app.post("/prodotto/{pid}/modifica")
    async def product_edit(pid: int, name: str = Form(...), category_id: int = Form(...),
                           alert_mode: str = Form("inherit"), alert_days: str = Form("")):
        back = f"/prodotto/{pid}"
        with session_scope() as s:
            p = s.get(Product, pid)
            if p is None:
                return redirect("/", "Prodotto non trovato", "error")
            try:
                if name.strip() and name.strip() != p.display_name:
                    inventory.rename_product(s, p, name)
                if s.get(Category, category_id):
                    p.category_id = category_id
                preferences.set_product_alert_days(s, p, alert_days if alert_mode == "custom" else None)
            except (InventoryError, ValueError) as exc:
                s.rollback()  # niente salvato a metà
                return redirect(back, f"Non salvato: {exc}", "error")
        return redirect(back, "Prodotto aggiornato")

    @app.post("/prodotto/{pid}/elimina")
    async def product_delete(pid: int):
        with session_scope() as s:
            p = s.get(Product, pid)
            if p is None:
                return redirect("/", "Prodotto non trovato", "error")
            name = p.display_name
            inventory.delete_product(s, p)
        return redirect("/", f"{name} eliminato")

    # ----- aggiunta manuale -----

    def _add_form(request: Request, s: Session, values: dict | None = None):
        products = list(s.scalars(select(Product).order_by(Product.display_name)))
        return render(request, "add.html", s, active="add", categories=inventory.categories(s),
                      products=[{"name": p.display_name, "category_id": p.category_id, "unit": p.default_unit}
                                for p in products],
                      values=values or {"quantity": "1", "unit": "pz"})

    @app.get("/aggiungi", response_class=HTMLResponse)
    async def add_page(request: Request, nome: str = ""):
        with session_scope() as s:
            values = {"quantity": "1", "unit": "pz", "name": nome}
            return _add_form(request, s, values)

    @app.post("/aggiungi")
    async def add_submit(request: Request, name: str = Form(...), quantity: str = Form("1"),
                         unit: str = Form("pz"), expiry: str = Form(""), category_id: int = Form(...),
                         another: str = Form("")):
        with session_scope() as s:
            cat = s.get(Category, category_id)
            try:
                if not name.strip():
                    raise InventoryError("Scrivi il nome del prodotto")
                res = inventory.add_manual(s, name, _parse_qty(quantity), _parse_unit(unit),
                                           _parse_date(expiry), cat.name if cat else "Altro", clock.today())
            except InventoryError as exc:
                resp = _add_form(request, s, {"name": name, "quantity": quantity, "unit": unit,
                                              "expiry": expiry, "category_id": category_id,
                                              "error": str(exc), "another": another})
                resp.status_code = 400
                return resp
            what = res.product.display_name
            if res.created_product:
                msg = f"{what} aggiunto alla dispensa"
            elif res.merged:
                msg = f"{what}: quantità aggiunta al lotto con la stessa scadenza"
            else:
                msg = f"{what}: nuovo lotto aggiunto"
            if res.estimated:
                msg += f" (scadenza stimata {stamp(res.batch.expiry_date)})"
            pid = res.product.id
        if another:
            return redirect("/aggiungi?altro=1", msg)
        return redirect(f"/prodotto/{pid}", msg)

    # ----- scadenze -----

    @app.get("/scadenze", response_class=HTMLResponse)
    async def expiring(request: Request, giorni: int = 7):
        giorni = max(0, min(giorni, 3650))
        today = clock.today()
        with session_scope() as s:
            rows = [{"batch": b, "status": status_of(s, b.product, b.expiry_date, today)}
                    for b in notifier.upcoming(s, today, giorni)]
            return render(request, "expiring.html", s, active="expiring", rows=rows, giorni=giorni,
                          ranges=EXPIRING_RANGES)

    # ----- storico -----

    @app.get("/storico", response_class=HTMLResponse)
    async def history_page(request: Request, giorni: int = 30, prodotto: int | None = None, tipo: str = ""):
        today = clock.today()
        giorni = max(0, min(giorni, 3650))
        kind = tipo if tipo in history.KINDS else None
        with session_scope() as s:
            product = s.get(Product, prodotto) if prodotto is not None else None
            items = history.movements(s, since=history.since_days(giorni, today),
                                      product_id=product.id if product else None, kind=kind,
                                      limit=HISTORY_LIMIT + 1)
            truncated = len(items) > HISTORY_LIMIT
            items = items[:HISTORY_LIMIT]
            days: "OrderedDict[date, dict]" = OrderedDict()
            for m in items:
                d = m.at.date()
                days.setdefault(d, {"label": day_label(d, today), "rows": []})["rows"].append(history_row(m))
            counts = history.counts(items)
            return render(request, "history.html", s, active="history", days=list(days.values()),
                          giorni=giorni, ranges=HISTORY_RANGES, product=product, tipo=kind or "",
                          kinds=[(k, history.KIND_PLURAL[k].capitalize()) for k in history.KINDS],
                          counts=[(history.KIND_ICON[k], n, history.KIND_PLURAL[k]) for k, n in counts.items() if n],
                          truncated=truncated, limit=HISTORY_LIMIT,
                          reconstructed=any(m.reconstructed for m in items))

    # ----- impostazioni -----

    @app.get("/impostazioni", response_class=HTMLResponse)
    async def settings_page(request: Request):
        now = clock.naive_now()
        with session_scope() as s:
            cost, count = reports.month_cost(s, now)
            overrides = list(s.scalars(select(Product).where(Product.alert_days.is_not(None))
                                       .order_by(Product.display_name)))
            return render(request, "settings.html", s, active="settings",
                          notify_time=settings_store.notify_time(s),
                          default_days=settings_store.default_alert_days(s),
                          categories=inventory.categories(s), overrides=overrides,
                          cost=cost, cost_count=count, month=MONTH_NAMES[now.month - 1])

    @app.post("/impostazioni/orario")
    async def settings_time(notify_time: str = Form(...)):
        with session_scope() as s:
            try:
                t = preferences.set_notify_time(s, notify_time)
            except ValueError as exc:
                return redirect("/impostazioni", f"Orario non valido: {exc}", "error")
        tg = app.state.telegram_app
        if tg is not None and getattr(tg, "job_queue", None) is not None:
            from app.bot import jobs

            jobs.schedule_digest(tg, t)
        return redirect("/impostazioni", f"Riepilogo giornaliero alle {t:%H:%M}")

    @app.post("/impostazioni/soglie")
    async def settings_thresholds(request: Request):
        form = await request.form()
        errors = []
        with session_scope() as s:
            if form.get("default") is not None:
                try:
                    preferences.set_default_alert_days(s, str(form.get("default")))
                except ValueError as exc:
                    errors.append(f"default: {exc}")
            for c in inventory.categories(s):
                value = form.get(f"cat_{c.id}")
                if value is None:
                    continue
                try:
                    preferences.set_category_alert_days(s, c, str(value))
                except ValueError as exc:
                    errors.append(f"{c.name}: {exc}")
            if errors:
                s.rollback()
        if errors:
            return redirect("/impostazioni", "Non salvato. " + "; ".join(errors), "error")
        return redirect("/impostazioni", "Preavvisi salvati")

    @app.get("/api", response_class=HTMLResponse)
    async def api_page(request: Request):
        base = str(request.base_url).rstrip("/") + API_PREFIX
        with session_scope() as s:
            return render(request, "api.html", s, active="settings", base=base, version=__version__,
                          categories=inventory.categories(s))

    @app.get("/export.csv")
    async def export_csv():
        with session_scope() as s:
            data, _ = reports.inventory_csv(s)
        name = f"dispensa-{clock.today():%Y%m%d}.csv"
        return Response(data, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/health")
    async def health():
        with session_scope() as s:
            s.execute(select(Category.id).limit(1))
        return JSONResponse({"status": "ok"})

    @app.exception_handler(404)
    async def not_found(request: Request, exc):
        with session_scope() as s:
            resp = render(request, "not_found.html", s, active=None)
            resp.status_code = 404
            return resp

    return app
