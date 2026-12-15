"""API JSON per gestire la dispensa da programmi esterni, montate su /api/v1.

Senza autenticazione, come l'interfaccia web: si usano solo in rete locale o via Tailscale.
Come le pagine web, gli endpoint sono `async` e usano il database in modo sincrono, così tutte
le scritture su SQLite restano nel thread dell'event loop. Un errore sollevato dentro
`session_scope()` annulla le modifiche parziali.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__, clock
from app.db.models import Batch, Category, Product
from app.db.seed import DEFAULT_CATEGORY
from app.db.session import session_scope
from app.services import history, inventory, notifier, preferences
from app.services.dates import format_alert_days
from app.services.inventory import InventoryError
from app.services.reconcile import search_products

Unita = Literal["pz", "g", "kg", "ml", "l", "conf"]
Stato = Literal["scaduto", "urgente", "presto", "ok", "senza_data"]
StatoLotto = Literal["attivo", "consumato", "buttato"]
TipoMovimento = Literal["aggiunto", "consumato", "buttato", "modificato", "eliminato"]

STATO = {"⛔": "scaduto", "🔴": "urgente", "🟡": "presto", "🟢": "ok", "⚪": "senza_data"}
STATO_LOTTO = {inventory.ACTIVE: "attivo", inventory.CONSUMED: "consumato", inventory.DISCARDED: "buttato"}

DESCRIPTION = """API della **Dispensa Vocale**: leggere e modificare la dispensa da altri programmi
(Comandi Rapidi di iPhone, Home Assistant, script…).

Date in formato `AAAA-MM-GG`. Unità: `pz`, `g`, `kg`, `ml`, `l`, `conf`.
Stato di scadenza: `scaduto`, `urgente`, `presto`, `ok`, `senza_data`.
Gli errori rispondono con `{"detail": "messaggio"}`.

Nessuna chiave di accesso: usa le API solo in rete di casa o via Tailscale."""


# ---------- schemi ----------

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Categoria(BaseModel):
    id: int
    nome: str
    icona: str
    preavviso: list[int] = Field(description="Giorni di preavviso prima della scadenza")
    durata_tipica_giorni: int | None = Field(description="Usata per stimare la scadenza quando manca")


class Lotto(BaseModel):
    id: int
    prodotto_id: int
    prodotto: str
    categoria: str
    quantita: float
    unita: str
    scadenza: date | None
    scadenza_stimata: bool
    giorni_alla_scadenza: int | None = Field(description="Negativo se è già scaduto")
    stato: Stato
    stato_lotto: StatoLotto
    acquistato_il: date


class Prodotto(BaseModel):
    id: int
    nome: str
    categoria_id: int
    categoria: str
    unita_predefinita: str
    quantita: dict[str, float] = Field(description='Totale dei lotti attivi per unità, es. {"pz": 3}')
    scadenza_piu_vicina: date | None
    stato: Stato
    preavviso: list[int] = Field(description="Giorni di preavviso in uso")
    preavviso_personalizzato: bool = Field(description="false = preavviso della categoria")
    sinonimi: list[str] = Field(description="Altri nomi con cui il bot riconosce il prodotto")
    lotti: list[Lotto] = Field(description="Lotti attivi, dal più vicino alla scadenza")


class Info(BaseModel):
    app: str
    versione: str
    oggi: date
    prodotti: int = Field(description="Prodotti con almeno un lotto attivo")
    lotti: int = Field(description="Lotti attivi")
    scaduti: int
    da_consumare_subito: int


class NuovoLotto(Strict):
    nome: str = Field(min_length=1, max_length=80, examples=["mozzarella"],
                      description="Se esiste già un prodotto con questo nome (o sinonimo) il lotto va a lui")
    quantita: float = Field(1, gt=0)
    unita: Unita = "pz"
    scadenza: date | None = None
    categoria_id: int | None = Field(None, description=f"Solo per prodotti nuovi; se manca: {DEFAULT_CATEGORY}")
    stima_scadenza: bool = Field(True, description="Senza scadenza, la stima dalla durata tipica della categoria")


class Aggiunta(BaseModel):
    lotto: Lotto
    prodotto_creato: bool
    unito_a_lotto_esistente: bool = Field(description="Stessa scadenza e unità: quantità sommata")


class ModificaLotto(Strict):
    quantita: float | None = Field(None, ge=0, description="0 chiude il lotto come consumato")
    unita: Unita | None = None
    scadenza: date | None = Field(None, description="null toglie la scadenza; se il campo manca non cambia")


class QuantitaLotto(Strict):
    quantita: float | None = Field(None, gt=0, description="Se manca: tutto il lotto")


class ConsumoProdotto(Strict):
    quantita: float = Field(1, gt=0)
    unita: Unita | None = Field(None, description="Se manca: l'unità del lotto che scade prima")
    scadenza: date | None = Field(None, description="Parte dal lotto con questa scadenza")


class Movimento(BaseModel):
    quantita_tolta: float
    lotti: list[Lotto] = Field(description="Lotti toccati, con la quantità rimasta")


class VoceStorico(BaseModel):
    id: int
    quando: datetime = Field(description="Data e ora locali (solo la data è certa se ricostruito)")
    tipo: TipoMovimento
    prodotto_id: int | None = Field(description="null se il prodotto è stato eliminato")
    prodotto: str
    lotto_id: int | None
    quantita: float | None = Field(description="null se non nota (movimenti ricostruiti)")
    unita: str | None
    scadenza: date | None
    origine: Literal["telegram", "web", "api"] | None = Field(description="Da dove è stata fatta l'operazione")
    nota: str | None = Field(description="Per «modificato»: cosa è cambiato")
    ricostruito: bool = Field(description="Ricostruito dai dati precedenti alla versione 1.4")


class ModificaProdotto(Strict):
    nome: str | None = Field(None, min_length=1, max_length=80)
    categoria_id: int | None = None
    preavviso: list[int] | None = Field(None, description="Giorni di preavviso; null = come la categoria")


# ---------- conversioni ----------

def _stato(session: Session, product: Product, expiry: date | None, today: date) -> str:
    return STATO[inventory.status_badge(expiry, inventory.effective_thresholds(session, product), today)]


def lotto(session: Session, b: Batch, today: date) -> Lotto:
    return Lotto(
        id=b.id, prodotto_id=b.product_id, prodotto=b.product.display_name, categoria=b.product.category.name,
        quantita=b.quantity, unita=b.unit, scadenza=b.expiry_date, scadenza_stimata=bool(b.expiry_estimated),
        giorni_alla_scadenza=(b.expiry_date - today).days if b.expiry_date else None,
        stato=_stato(session, b.product, b.expiry_date, today), stato_lotto=STATO_LOTTO[b.status],
        acquistato_il=b.purchased_at,
    )


def prodotto(session: Session, p: Product, today: date) -> Prodotto:
    batches = inventory.active_batches(session, p.id)
    stock = inventory.ProductStock(p, batches)
    return Prodotto(
        id=p.id, nome=p.display_name, categoria_id=p.category_id, categoria=p.category.name,
        unita_predefinita=p.default_unit, quantita=stock.totals(), scadenza_piu_vicina=stock.nearest_expiry,
        stato=_stato(session, p, stock.nearest_expiry, today),
        preavviso=inventory.effective_thresholds(session, p), preavviso_personalizzato=bool(p.alert_days),
        sinonimi=inventory.aliases(session, p.id), lotti=[lotto(session, b, today) for b in batches],
    )


def _product(session: Session, pid: int) -> Product:
    p = session.get(Product, pid)
    if p is None:
        raise HTTPException(404, "Prodotto non trovato")
    return p


def _batch(session: Session, bid: int, active: bool = False) -> Batch:
    b = session.get(Batch, bid)
    if b is None:
        raise HTTPException(404, "Lotto non trovato")
    if active and b.status != inventory.ACTIVE:
        raise HTTPException(409, "Lotto già chiuso")
    return b


def _category(session: Session, cid: int) -> Category:
    c = session.get(Category, cid)
    if c is None:
        raise HTTPException(400, "Categoria inesistente")
    return c


# ---------- applicazione ----------

def create_api() -> FastAPI:
    api = FastAPI(title="Dispensa Vocale API", version=__version__, description=DESCRIPTION,
                  docs_url="/docs", redoc_url=None, openapi_url="/openapi.json")

    @api.exception_handler(InventoryError)
    async def inventory_error(request: Request, exc: InventoryError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    # ----- generale -----

    @api.get("/info", response_model=Info, tags=["Dispensa"], summary="Riepilogo e versione")
    async def info():
        today = clock.today()
        with session_scope() as s:
            batches = inventory.active_batches(s)
            stati = [_stato(s, b.product, b.expiry_date, today) for b in batches]
            return Info(app="Dispensa Vocale", versione=__version__, oggi=today,
                        prodotti=len({b.product_id for b in batches}), lotti=len(batches),
                        scaduti=stati.count("scaduto"), da_consumare_subito=stati.count("urgente"))

    @api.get("/categorie", response_model=list[Categoria], tags=["Dispensa"], summary="Elenco delle categorie")
    async def categories():
        with session_scope() as s:
            return [Categoria(id=c.id, nome=c.name, icona=c.icon, preavviso=c.alert_days_list,
                              durata_tipica_giorni=c.default_shelf_days) for c in inventory.categories(s)]

    @api.get("/scadenze", response_model=list[Lotto], tags=["Dispensa"],
             summary="Lotti in scadenza entro N giorni, compresi gli scaduti")
    async def expiring(giorni: int = Query(7, ge=0, le=3650)):
        today = clock.today()
        with session_scope() as s:
            return [lotto(s, b, today) for b in notifier.upcoming(s, today, giorni)]

    @api.get("/storico", response_model=list[VoceStorico], tags=["Dispensa"],
             summary="Storico di aggiunte, consumi, scarti e modifiche, dal più recente")
    async def movements(
        giorni: int = Query(30, ge=0, le=3650, description="Ultimi N giorni, oggi compreso; 0 = tutto"),
        prodotto_id: int | None = None,
        tipo: TipoMovimento | None = None,
        limite: int = Query(200, ge=1, le=1000),
    ):
        with session_scope() as s:
            items = history.movements(s, since=history.since_days(giorni, clock.today()), product_id=prodotto_id,
                                      kind=tipo, limit=limite)
            return [VoceStorico(id=m.id, quando=m.at, tipo=m.kind, prodotto_id=m.product_id,
                                prodotto=history.name_of(m), lotto_id=m.batch_id, quantita=m.quantity, unita=m.unit,
                                scadenza=m.expiry_date, origine=m.source, nota=m.note, ricostruito=m.reconstructed)
                    for m in items]

    # ----- prodotti -----

    @api.get("/prodotti", response_model=list[Prodotto], tags=["Prodotti"], summary="Elenco dei prodotti")
    async def products(
        q: str = Query("", description="Ricerca per nome o sinonimo"),
        categoria_id: int | None = None,
        tutti: bool = Query(False, description="Includi i prodotti senza lotti attivi"),
        ordine: Literal["nome", "scadenza", "categoria"] = "nome",
    ):
        today = clock.today()
        with session_scope() as s:
            if tutti:
                items = list(s.scalars(select(Product)))
            else:
                items = [st.product for st in inventory.stock(s)]
            if q.strip():
                found = {p.id for p, _ in search_products(s, q, limit=500)}
                items = [p for p in items if p.id in found]
            if categoria_id is not None:
                items = [p for p in items if p.category_id == categoria_id]
            out = [prodotto(s, p, today) for p in items]
        if ordine == "scadenza":
            out.sort(key=lambda p: (p.scadenza_piu_vicina is None, p.scadenza_piu_vicina or date.max, p.nome.lower()))
        elif ordine == "categoria":
            out.sort(key=lambda p: (p.categoria_id, p.nome.lower()))
        else:
            out.sort(key=lambda p: p.nome.lower())
        return out

    @api.get("/prodotti/{pid}", response_model=Prodotto, tags=["Prodotti"], summary="Un prodotto con i suoi lotti")
    async def product(pid: int):
        with session_scope() as s:
            return prodotto(s, _product(s, pid), clock.today())

    @api.patch("/prodotti/{pid}", response_model=Prodotto, tags=["Prodotti"],
               summary="Rinomina, cambia categoria o preavviso")
    async def product_edit(pid: int, body: ModificaProdotto):
        with session_scope() as s:
            p = _product(s, pid)
            if body.nome is not None and body.nome.strip() != p.display_name:
                inventory.rename_product(s, p, body.nome)
            if body.categoria_id is not None:
                p.category_id = _category(s, body.categoria_id).id
            if "preavviso" in body.model_fields_set:
                days = format_alert_days(body.preavviso) if body.preavviso else None
                try:
                    preferences.set_product_alert_days(s, p, days)
                except ValueError as exc:
                    raise HTTPException(400, f"Preavviso non valido: {exc}") from exc
            s.flush()
            s.refresh(p)
            return prodotto(s, p, clock.today())

    @api.delete("/prodotti/{pid}", status_code=204, response_class=Response, tags=["Prodotti"],
                summary="Elimina un prodotto con tutti i lotti e la loro storia")
    async def product_delete(pid: int):
        with session_scope() as s:
            inventory.delete_product(s, _product(s, pid))
        return Response(status_code=204)

    def _remove(pid: int, body: ConsumoProdotto | None, status: str) -> Movimento:
        body = body or ConsumoProdotto()
        today = clock.today()
        with session_scope() as s:
            _product(s, pid)
            batches = inventory.active_batches(s, pid)
            if not batches:
                raise HTTPException(409, "Nessun lotto attivo per questo prodotto")
            unit = body.unita or batches[0].unit
            affected = inventory.remove_from_product(s, pid, body.quantita, unit, body.scadenza, status)
            return Movimento(quantita_tolta=sum(t for _, t in affected),
                             lotti=[lotto(s, b, today) for b, _ in affected])

    @api.post("/prodotti/{pid}/consuma", response_model=Movimento, tags=["Prodotti"],
              summary="Consuma dal prodotto, a partire dal lotto che scade prima")
    async def product_consume(pid: int, body: ConsumoProdotto | None = None):
        return _remove(pid, body, inventory.CONSUMED)

    @api.post("/prodotti/{pid}/butta", response_model=Movimento, tags=["Prodotti"],
              summary="Butta dal prodotto, a partire dal lotto che scade prima")
    async def product_discard(pid: int, body: ConsumoProdotto | None = None):
        return _remove(pid, body, inventory.DISCARDED)

    @api.delete("/prodotti/{pid}/sinonimi/{alias}", status_code=204, response_class=Response, tags=["Prodotti"],
                summary="Togli un sinonimo imparato")
    async def product_alias_delete(pid: int, alias: str):
        with session_scope() as s:
            _product(s, pid)
            if not inventory.remove_alias(s, pid, alias):
                raise HTTPException(404, "Sinonimo non trovato")
        return Response(status_code=204)

    # ----- lotti -----

    @api.get("/lotti", response_model=list[Lotto], tags=["Lotti"],
             summary="Lotti attivi dal più vicino alla scadenza")
    async def batches(
        entro_giorni: int | None = Query(None, ge=0, le=3650, description="Solo quelli che scadono entro N giorni"),
        prodotto_id: int | None = None,
        categoria_id: int | None = None,
        stato: Stato | None = None,
    ):
        today = clock.today()
        with session_scope() as s:
            out = []
            for b in inventory.batches_by_expiry(s):
                if prodotto_id is not None and b.product_id != prodotto_id:
                    continue
                if categoria_id is not None and b.product.category_id != categoria_id:
                    continue
                if entro_giorni is not None and (b.expiry_date is None or (b.expiry_date - today).days > entro_giorni):
                    continue
                item = lotto(s, b, today)
                if stato is None or item.stato == stato:
                    out.append(item)
            return out

    @api.post("/lotti", response_model=Aggiunta, status_code=201, tags=["Lotti"],
              summary="Aggiungi un prodotto alla dispensa")
    async def batch_add(body: NuovoLotto):
        today = clock.today()
        with session_scope() as s:
            category = _category(s, body.categoria_id).name if body.categoria_id is not None else DEFAULT_CATEGORY
            res = inventory.add_manual(s, body.nome, body.quantita, body.unita, body.scadenza, category, today,
                                       estimate_if_missing=body.stima_scadenza)
            return Aggiunta(lotto=lotto(s, res.batch, today), prodotto_creato=res.created_product,
                            unito_a_lotto_esistente=res.merged)

    @api.get("/lotti/{bid}", response_model=Lotto, tags=["Lotti"], summary="Un lotto (anche già chiuso)")
    async def batch(bid: int):
        with session_scope() as s:
            return lotto(s, _batch(s, bid), clock.today())

    @api.patch("/lotti/{bid}", response_model=Lotto, tags=["Lotti"], summary="Correggi quantità, unità o scadenza")
    async def batch_edit(bid: int, body: ModificaLotto):
        with session_scope() as s:
            b = _batch(s, bid, active=True)
            expiry = body.scadenza if "scadenza" in body.model_fields_set else b.expiry_date
            quantity = body.quantita if body.quantita is not None else b.quantity
            inventory.update_batch(s, b, quantity, body.unita or b.unit, expiry)
            return lotto(s, b, clock.today())

    def _close(bid: int, body: QuantitaLotto | None, status: str) -> Movimento:
        with session_scope() as s:
            b = _batch(s, bid, active=True)
            amount = body.quantita if body and body.quantita is not None else b.quantity
            taken = inventory.decrement_batch(b, amount, status)
            return Movimento(quantita_tolta=taken, lotti=[lotto(s, b, clock.today())])

    @api.post("/lotti/{bid}/consuma", response_model=Movimento, tags=["Lotti"],
              summary="Consuma tutto il lotto o una parte")
    async def batch_consume(bid: int, body: QuantitaLotto | None = None):
        return _close(bid, body, inventory.CONSUMED)

    @api.post("/lotti/{bid}/butta", response_model=Movimento, tags=["Lotti"], summary="Butta tutto il lotto o una parte")
    async def batch_discard(bid: int, body: QuantitaLotto | None = None):
        return _close(bid, body, inventory.DISCARDED)

    return api
