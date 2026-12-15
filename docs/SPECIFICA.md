# Dispensa Vocale — Specifica Software

**Versione:** 3.0 · **Data:** 14 ottobre 2026 · **Stato:** implementata (app 1.1)

Servizio Python self-hosted, eseguito in Docker, gestito tramite un bot Telegram e un'interfaccia web locale. L'utente detta (o scrive) i prodotti acquistati con la data di scadenza; il sistema trascrive, struttura i dati, tiene l'inventario per lotti e invia avvisi su Telegram prima della scadenza. Dal web l'utente consulta e modifica la dispensa e aggiunge prodotti a mano.

**Novità della 3.0:** interfaccia web nello stesso container (§9.4), aggiunta manuale, modifica di lotti e prodotti, porta 8080 esposta senza autenticazione (uso in rete locale o via Tailscale).

---

## 1. Perimetro

- Interfacce utente: **bot Telegram** (messaggi vocali, testo, comandi, pulsanti inline) e **interfaccia web** server-rendered, ottimizzata per il telefono.
- L'inserimento vocale avviene solo da Telegram; il web offre consultazione, modifica e aggiunta manuale.
- Utente singolo (una sola chat Telegram autorizzata). Il web è senza login ed è destinato alla rete locale o a Tailscale.
- Lingua: italiano.

---

## 2. Requisiti funzionali

| ID | Requisito |
|---|---|
| RF-01 | L'utente invia al bot un **messaggio vocale** in cui elenca prodotti, quantità (opzionali) e date di scadenza. |
| RF-02 | L'utente può inviare lo stesso contenuto come **messaggio di testo**; in questo caso si salta la trascrizione. |
| RF-03 | Il sistema trascrive l'audio con un **modello di trascrizione via API** (stadio 1). |
| RF-04 | Un **LLM via OpenRouter** (stadio 2) trasforma la trascrizione in voci strutturate `{azione, prodotto, quantità, unità, scadenza, categoria}`. |
| RF-05 | Le date vengono normalizzate a `YYYY-MM-DD`. Formati gestiti: "15 ottobre", "15/10", "15 10 27", "ottobre 2027" (→ ultimo giorno del mese), "tra 5 giorni", "fine mese". Se l'anno manca si usa la prima data futura, oggi incluso. |
| RF-06 | Per i prodotti senza scadenza dettata si usa una scadenza stimata dalla categoria, marcata come *stimata*. |
| RF-07 | **Bozza e conferma:** prima del salvataggio il bot mostra la bozza con le voci estratte e i pulsanti *Salva*, *Correggi*, *Annulla*. Nulla viene salvato senza conferma. |
| RF-08 | **Correzione in linguaggio naturale:** con *Correggi* (o rispondendo alla bozza) l'utente scrive o detta la correzione ("la mozzarella scade il 18, togli le banane"); l'LLM aggiorna la bozza e il bot la ripropone. In alternativa, con i pulsanti *✏️ n* l'utente modifica a mano una singola voce: nome e scadenza per iscritto, categoria dai pulsanti (§9.2). |
| RF-09 | **Riconoscimento prodotti esistenti:** se il prodotto è già in dispensa, la voce diventa un nuovo *lotto* dello stesso prodotto. La bozza mostra quantità attuale, scadenze esistenti e il totale dopo il salvataggio. |
| RF-10 | **Categorie automatiche:** l'LLM assegna una categoria da un elenco fisso; l'utente può cambiarla dalla scheda prodotto. |
| RF-11 | **Rimozione:** dalla scheda prodotto (pulsanti *−1*, *Finito*, *Buttato* per ogni lotto) oppure a voce/testo ("ho finito il latte", "ho buttato lo yogurt"), sempre con bozza e conferma. Il consumo senza lotto specificato scala dal lotto con scadenza più vicina (FEFO). |
| RF-12 | **Consultazione:** comandi `/scorte`, `/scadenze [giorni]`, `/cerca <testo>` (vedi §9). |
| RF-13 | **Avvisi:** un job giornaliero invia un riepilogo dei lotti che hanno raggiunto una soglia di preavviso e di quelli scaduti, con pulsanti *Consumato*, *Buttato*, *Ricordamelo domani*. |
| RF-14 | **Preavviso configurabile** su tre livelli con priorità **prodotto > categoria > default globale**; ogni livello accetta più soglie (es. `3,1`). |
| RF-15 | Ogni lotto viene notificato **una sola volta per soglia**. |
| RF-16 | Orario del riepilogo configurabile da Telegram. |
| RF-17 | `/export` invia in chat un file CSV dell'inventario attivo. |
| RF-18 | **Web – Dispensa:** elenco dei prodotti attivi raggruppati per categoria, con quantità totale, numero di lotti e scadenza più vicina colorata per stato; ricerca fuzzy e filtro per categoria; riquadro con il numero di prodotti scaduti e da consumare subito. |
| RF-19 | **Web – Scheda prodotto:** lotti in ordine FEFO con azioni *−1*, *Finito*, *Buttato*; modifica di quantità, unità e data di un lotto (una nuova data azzera gli avvisi già inviati per quel lotto); aggiunta di un lotto; modifica di nome (il vecchio nome diventa sinonimo), categoria e avviso personalizzato; eliminazione del prodotto con tutti i lotti, previa conferma. |
| RF-20 | **Web – Aggiunta manuale:** nome con suggerimenti dai prodotti noti, quantità, unità, scadenza, categoria. Se il nome corrisponde con certezza a un prodotto esistente (§7, solo match *sicuro*) diventa un nuovo lotto (o si unisce a quello con la stessa scadenza); altrimenti nasce un nuovo prodotto. Senza data la scadenza è stimata dalla categoria. Opzione "aggiungi un altro". |
| RF-21 | **Web – Scadenze:** lotti in scadenza entro 3, 7, 14 o 30 giorni più gli scaduti, con le azioni rapide di RF-19. |
| RF-22 | **Web – Impostazioni:** orario del riepilogo (ripianificato subito), avvisi per categoria, costi API del mese, download del CSV. |
| RF-23 | Bot e web operano sugli stessi dati: le modifiche sono visibili immediatamente da entrambe le parti; i pulsanti di vecchi messaggi Telegram rivalidano lo stato sul database. |

## 3. Requisiti non funzionali

| Ambito | Requisito |
|---|---|
| Costo | < 0,50 $/mese di API per uso domestico (≈ 2 spese/settimana). |
| Risorse | Un container, < 300 MB RAM, nessuna GPU. |
| Latenza | Bozza disponibile entro 20 s da un vocale di 3 minuti. |
| Rete | Il bot usa *long polling* (solo traffico in uscita). Unica porta in ingresso: 8080/TCP per l'interfaccia web, raggiungibile da rete locale o Tailscale; HTTPS non richiesto. |
| Affidabilità | Errori API con retry ed esponenziale backoff; in caso di fallimento definitivo l'audio resta salvato e la bozza offre *Riprova*. |
| Privacy | Dati in SQLite sul server; audio cancellato dopo la conferma (configurabile). |
| Disponibilità | L'interfaccia web resta attiva anche se Telegram non è raggiungibile; il bot ritenta l'avvio con backoff fino a 5 minuti. |
| Usabilità web | Mobile first, utilizzabile senza JavaScript, tema chiaro/scuro automatico, installabile sulla Home dell'iPhone (manifest + apple-touch-icon). |
| Manutenibilità | Modelli e provider selezionati da variabili d'ambiente; logica di dominio separata dagli handler Telegram. |

---

## 4. Architettura

```
┌──────────────┐  Bot API (long polling, HTTPS uscente)   ┌───────────────────────────────────────┐
│ Telegram     │◀────────────────────────────────────────▶│ container "dispensa" (Python 3.12)    │
│ (iPhone)     │                                          │  un solo processo, un solo event loop │
└──────────────┘                                          │                                       │
┌──────────────┐  HTTP :8080 (LAN / Tailscale)            │  bot/        handler, tastiere, job   │
│ Browser      │─────────────────────────────────────────▶│  web/        FastAPI + Jinja2         │
│ (iPhone, PC) │                                          │  services/   logica condivisa         │
└──────────────┘                                          │  ai/         stt.py, llm.py           │──▶ OpenRouter
                                                          │  db/         SQLAlchemy + SQLite      │
                                                          └───────────────┬───────────────────────┘
                                                                          │ volume /data
                                                                          ▼
                                                              dispensa.db · audio/ · backup/
```

Bot e web condividono il processo: `main.py` avvia Uvicorn e, in un task separato, l'`Application` di python-telegram-bot (initialize → start → polling). Gli endpoint web sono `async` e usano la sessione SQLAlchemy in modo sincrono come gli handler del bot, così tutte le scritture su SQLite avvengono nello stesso thread. Uvicorn gestisce SIGTERM; all'uscita il bot viene fermato in modo ordinato.

Il server è amministrato dalla tailnet (SSH, log, backup). Il container pubblica solo la porta 8080 dell'interfaccia web.

### 4.1 Stack

| Componente | Scelta |
|---|---|
| Linguaggio | Python 3.12 |
| Bot e scheduler | `python-telegram-bot[job-queue]` ≥ 21 (async; `JobQueue.run_daily` per gli avvisi) |
| Client AI | `openai` SDK con `base_url` configurabile (OpenRouter è compatibile sia per trascrizione sia per chat) |
| Validazione | `pydantic` v2 |
| DB | SQLite + `SQLAlchemy` 2 + `alembic` |
| Fuzzy matching | `rapidfuzz` |
| Audio | `ffmpeg` (nel container) |
| Config | `pydantic-settings` da `.env` |
| Web | `FastAPI` + `uvicorn`, template `Jinja2`, form HTML (`python-multipart`), CSS e JS minimi senza build; font self-hosted (Atkinson Hyperlegible Next, Doto) |
| Log | `logging` standard in JSON su stdout |

### 4.2 Struttura del progetto

```
dispensa-vocale/
├── Dockerfile, docker-entrypoint.sh, docker-compose.yml, .env.example
├── casaos/docker-compose.casaos.yml
├── .github/workflows/docker-image.yml
├── alembic/
└── app/
    ├── main.py              # avvio: migrazioni, bot e web nello stesso event loop
    ├── config.py
    ├── healthcheck.py
    ├── bot/
    │   ├── handlers.py      # vocali, testo, comandi
    │   ├── callbacks.py     # pulsanti inline
    │   ├── flows.py         # bozze e correzioni
    │   ├── jobs.py          # riepilogo, pulizia, backup, heartbeat
    │   └── render.py        # formattazione messaggi e tastiere
    ├── web/
    │   ├── server.py        # rotte FastAPI
    │   ├── templates/       # pagine Jinja2
    │   └── static/          # CSS, JS, font, icone, manifest
    ├── services/
    │   ├── ingest.py        # audio/testo → bozza
    │   ├── reconcile.py     # match prodotti esistenti
    │   ├── inventory.py     # lotti, consumo FEFO, modifica, aggiunta manuale
    │   ├── dates.py         # normalizzazione e validazione date
    │   ├── notifier.py      # calcolo soglie e digest
    │   ├── preferences.py   # soglie e orario (bot e web)
    │   └── reports.py       # costi del mese, export CSV
    ├── ai/
    │   ├── stt.py
    │   ├── llm.py
    │   └── prompts.py
    └── db/
        ├── models.py
        └── seed.py          # categorie iniziali
```

---

## 5. Pipeline di elaborazione

### 5.1 Flusso

1. **Ricezione:** l'handler riceve il vocale (OGG/Opus da Telegram) o il testo. Verifica `chat_id` autorizzato. Risponde subito "⏳ Elaboro…".
2. **Preprocessing audio:** `ffmpeg` → mono, 16 kHz, MP3 64 kbps; filtro `silenceremove` per tagliare le pause lunghe (meno minuti fatturati).
3. **Stadio 1 – Trascrizione:** `POST {STT_BASE_URL}/audio/transcriptions` con `model=STT_MODEL`, `language=it` e `prompt` contenente il vocabolario atteso (nomi dei prodotti già in catalogo, max ~150 parole) per migliorare il riconoscimento.
4. **Stadio 2 – Strutturazione:** `POST {LLM_BASE_URL}/chat/completions` con `model=LLM_MODEL`, prompt di §5.3, `response_format` JSON Schema (§5.4), `temperature=0`.
5. **Validazione:** parsing con Pydantic. Se fallisce: un secondo tentativo con il messaggio d'errore incluso nel prompt; se fallisce ancora, errore all'utente con *Riprova*.
6. **Post-processing deterministico (`dates.py`):** controllo date valide, anno mancante, date passate (segnalate in bozza), scadenze stimate per categoria, unione di voci identiche.
7. **Riconciliazione (§7):** match con i prodotti esistenti.
8. **Bozza:** salvataggio in `draft` e invio del messaggio di revisione (§9.2).
9. **Conferma:** creazione/aggiornamento lotti in un'unica transazione; cancellazione audio se `KEEP_AUDIO=false`.

### 5.2 Modelli (default, modificabili da `.env`)

| Stadio | Default | Motivo |
|---|---|---|
| Trascrizione | `openai/gpt-4o-mini-transcribe` via OpenRouter | Economico, buona resa in italiano |
| Alternativa trascrizione | `openai/whisper-1` (o altro modello elencato da OpenRouter con output *transcription*) | Stessa interfaccia, basta cambiare `STT_MODEL` |
| Strutturazione | `google/gemini-2.5-flash-lite` via OpenRouter | Molto economico, supporta output strutturato |

Con `STT_BASE_URL`/`STT_API_KEY` si può puntare anche direttamente all'API OpenAI: il codice non cambia, perché l'endpoint è compatibile.

### 5.3 Prompt di strutturazione (system)

```
Sei un assistente che gestisce la dispensa alimentare di casa.
Ricevi la trascrizione (o il testo) di un utente italiano.
Oggi è {today} ({weekday}), fuso {tz}.

Compito: estrai le operazioni sulla dispensa.

Regole:
- Restituisci SOLO JSON conforme allo schema fornito.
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
- category: una tra {categories}.
- Se l'utente si corregge ("il 30... no, il 3 novembre") usa l'ultima versione.
- Ignora frasi non pertinenti.
- notes: segnala dubbi (data poco chiara, prodotto incomprensibile), altrimenti null.
```

**Prompt di correzione (RF-08):** stesso system prompt + messaggio con la bozza corrente in JSON e la frase di correzione dell'utente; l'LLM restituisce la bozza completa aggiornata con lo stesso schema. Il prompt chiede di non cambiare i nomi delle voci non toccate e di usare così com'è un nuovo nome dato dall'utente ("non è pizza ma pizzette"). Il testo completo è in `app/ai/prompts.py`, che fa fede.

### 5.4 Schema di output

```json
{
  "type": "object",
  "properties": {
    "items": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "action":      { "enum": ["add", "consume", "discard"] },
          "name":        { "type": "string" },
          "quantity":    { "type": "number" },
          "unit":        { "enum": ["pz", "g", "kg", "ml", "l", "conf"] },
          "expiry_date": { "type": ["string", "null"] },
          "category":    { "type": "string" },
          "confidence":  { "type": "number" },
          "notes":       { "type": ["string", "null"] }
        },
        "required": ["action", "name", "quantity", "unit", "expiry_date", "category", "confidence", "notes"]
      }
    }
  },
  "required": ["items"]
}
```

Le voci con `confidence < 0.7`, data passata o `notes` valorizzato sono marcate con ⚠️ nella bozza.

---

## 6. Modello dati

```sql
CREATE TABLE category (
  id                 INTEGER PRIMARY KEY,
  name               TEXT UNIQUE NOT NULL,
  icon               TEXT NOT NULL,
  alert_days         TEXT NOT NULL,          -- JSON, es. "[3,1]"
  default_shelf_days INTEGER                 -- per scadenze stimate; NULL = nessuna stima
);

CREATE TABLE product (
  id            INTEGER PRIMARY KEY,
  name          TEXT UNIQUE NOT NULL,        -- nome canonico normalizzato
  display_name  TEXT NOT NULL,
  category_id   INTEGER NOT NULL REFERENCES category(id),
  default_unit  TEXT NOT NULL DEFAULT 'pz',
  alert_days    TEXT,                        -- override JSON; NULL = eredita dalla categoria
  created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE product_alias (
  alias       TEXT PRIMARY KEY,              -- forma normalizzata di un sinonimo confermato
  product_id  INTEGER NOT NULL REFERENCES product(id) ON DELETE CASCADE
);

CREATE TABLE batch (
  id                INTEGER PRIMARY KEY,
  product_id        INTEGER NOT NULL REFERENCES product(id),
  quantity          REAL NOT NULL CHECK (quantity >= 0),
  unit              TEXT NOT NULL,
  expiry_date       DATE,
  expiry_estimated  BOOLEAN NOT NULL DEFAULT 0,
  purchased_at      DATE NOT NULL,
  status            TEXT NOT NULL DEFAULT 'active',   -- active | consumed | discarded
  closed_at         TIMESTAMP,
  draft_id          TEXT REFERENCES draft(id)
);
CREATE INDEX ix_batch_active_expiry ON batch(status, expiry_date);

CREATE TABLE draft (
  id                  TEXT PRIMARY KEY,      -- uuid
  status              TEXT NOT NULL,         -- processing | review | confirmed | cancelled | error | expired
  input_type          TEXT NOT NULL,         -- voice | text
  audio_path          TEXT,
  transcript          TEXT,
  items               TEXT,                  -- JSON bozza corrente (post riconciliazione)
  telegram_message_id INTEGER,               -- messaggio bozza da aggiornare
  stt_model           TEXT,
  llm_model           TEXT,
  cost_usd            REAL,
  error               TEXT,
  created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE notification_log (
  batch_id      INTEGER NOT NULL REFERENCES batch(id) ON DELETE CASCADE,
  threshold     INTEGER NOT NULL,            -- giorni; 0 = scade oggi; -1 = scaduto
  sent_at       TIMESTAMP NOT NULL,
  PRIMARY KEY (batch_id, threshold)
);

CREATE TABLE snooze (
  batch_id      INTEGER PRIMARY KEY REFERENCES batch(id) ON DELETE CASCADE,
  until_date    DATE NOT NULL
);

CREATE TABLE setting (
  key    TEXT PRIMARY KEY,                   -- notify_time, default_alert_days
  value  TEXT NOT NULL
);
```

Regole:
- Una sola bozza in stato `review` alla volta: una nuova registrazione annulla (con avviso) quella precedente.
- Le bozze in `review` da più di 24 ore passano a `expired`.
- Due lotti attivi dello stesso prodotto con stessa scadenza e unità vengono uniti.
- Un lotto con `quantity = 0` passa a `consumed`.

**Storico (dalla 1.4, migrazione `0002`):**

```sql
CREATE TABLE movement (
  id            INTEGER PRIMARY KEY,
  at            DATETIME NOT NULL,             -- ora locale
  kind          TEXT NOT NULL,                 -- aggiunto | consumato | buttato | modificato | eliminato
  product_id    INTEGER REFERENCES product(id) ON DELETE SET NULL,
  product_name  TEXT NOT NULL,                 -- nome al momento del movimento
  batch_id      INTEGER REFERENCES batch(id) ON DELETE SET NULL,
  quantity      REAL,                          -- quantità mossa; NULL se non nota
  unit          TEXT,
  expiry_date   DATE,
  source        TEXT,                          -- telegram | web | api | NULL
  note          TEXT,                          -- per "modificato": cosa è cambiato
  reconstructed BOOLEAN NOT NULL DEFAULT 0
);
CREATE INDEX ix_movement_at ON movement(at);
CREATE INDEX ix_movement_product_at ON movement(product_id, at);
```

- Registrato da `services/inventory.py` a ogni `add_batch` (anche unione), `decrement_batch`, `close_batch`, `update_batch` (note: scadenza, unità, quantità; quantità 0 = consumato), `rename_product` e `delete_product` (prima dell'eliminazione, con le quantità rimaste in nota). Prodotto e lotto eliminati lasciano il movimento con `product_id`/`batch_id` NULL.
- Provenienza da un `ContextVar` (`history.source`): `@restricted` la imposta a `telegram`, un middleware ASGI del web a `web` o `api` (percorsi `/api/v1`).
- **Ricostruzione del passato**, una sola volta all'avvio (`history.ensure_reconstructed`, flag `history_reconstructed` in `setting`):
  1. ogni voce delle bozze `confirmed` → movimento `telegram` all'ora della bozza, con quantità; i consumi di prodotti sconosciuti sono saltati;
  2. lotti senza `draft_id` → `aggiunto` alla data d'acquisto (ora 00:00, mostrata senza orario), quantità attuale se attivi, NULL se chiusi;
  3. lotti chiusi → `consumato`/`buttato` a `closed_at` senza quantità, salvo che una bozza confermata dello stesso prodotto con consumo/scarto nelle 25 ore precedenti lo spieghi già.
  I `−1` precedenti alla 1.4 non sono ricostruibili. I movimenti ricostruiti hanno `reconstructed = 1` e sono mostrati con «≈».

### 6.1 Categorie iniziali (seed)

| Categoria | Icona | Soglie default | Scadenza stimata (giorni) |
|---|---|---|---|
| Latticini e formaggi | 🧀 | 3,1 | 7 |
| Carne e pesce freschi | 🥩 | 2,0 | 3 |
| Salumi | 🥓 | 3,1 | 7 |
| Frutta e verdura | 🥦 | 2 | 5 |
| Pane e prodotti da forno | 🥖 | 1 | 3 |
| Uova | 🥚 | 5,2 | 21 |
| Pasta, riso e cereali | 🍝 | 30 | 365 |
| Scatolame e conserve | 🥫 | 30 | 730 |
| Surgelati | 🧊 | 30,7 | 180 |
| Bevande | 🧃 | 14 | 180 |
| Condimenti e salse | 🫙 | 14 | 180 |
| Dolci e snack | 🍫 | 14 | 120 |
| Altro | 📦 | 3 | — |

---

## 7. Riconciliazione prodotti

Per ogni voce della bozza:

1. **Normalizzazione:** minuscolo, rimozione articoli, punteggiatura e spazi multipli; singolarizzazione con regole semplici.
2. **Match esatto** su `product.name` o `product_alias.alias` → `match: sicuro`.
3. **Fuzzy** (`rapidfuzz.fuzz.token_set_ratio`) contro nomi e alias:
   - ≥ 92 → `match: sicuro`;
   - 75–91 → `match: probabile` (in bozza: "≈ *latte intero*?" con pulsanti *Sì, è lui* / *No, nuovo*);
   - < 75 → `nuovo prodotto`.
4. Conferma di un match probabile → salvataggio del nome detto in `product_alias`.
5. Per `consume`/`discard`: se il prodotto non esiste o non ha lotti attivi, la voce è marcata ⚠️ e non viene applicata.

Poiché il prompt contiene già i nomi esistenti, nella maggior parte dei casi l'LLM restituisce direttamente il nome canonico e basta il passo 2. Il prompt chiede però di riusare un nome esistente solo per lo **stesso** prodotto: prodotti simili ma diversi restano distinti ("pizzette" ≠ "pizza").

**Nomi scelti dall'utente (dalla 1.3).** Un nome scritto tra virgolette (`"…"`, `“…”`, `«…»`) nel messaggio o nella correzione, oppure con *✏️ Nome* nella bozza, è *letterale*:
- viene abbinato in modo deterministico alla voce dell'LLM con lo stesso nome normalizzato o, se manca, a quella più simile (`fuzz.WRatio` ≥ 60), di cui sostituisce il nome;
- si collega a un prodotto solo se coincide con il suo nome canonico (anche al plurale/singolare), mai tramite sinonimi o fuzzy;
- al salvataggio, se il nome era un sinonimo di un altro prodotto, il sinonimo viene tolto e nasce un prodotto nuovo;
- la scelta resta valida nelle correzioni successive (flag `literal` della voce).

I sinonimi imparati sono visibili e rimovibili dalla scheda prodotto (Telegram `🏷 Sinonimi`, web *Riconosciuto anche come*, API `DELETE /prodotti/{id}/sinonimi/{nome}`).

---

## 8. Motore avvisi

### 8.1 Soglie effettive

```
soglie(lotto) = product.alert_days  ?? category.alert_days ?? setting.default_alert_days
              ∪ {0, -1}             # sempre: "scade oggi" e "scaduto"
```

### 8.2 Job giornaliero

Registrato con `JobQueue.run_daily` all'orario `setting.notify_time` (default `08:45`, `Europe/Rome`). All'avvio del container, se l'esecuzione del giorno è stata saltata e l'orario è passato, viene eseguito subito.

```python
due = []
for batch in active_batches_with_expiry():
    if snoozed(batch, today):
        continue
    d = (batch.expiry_date - today).days
    reached = [t for t in thresholds(batch) if d <= t and not sent(batch, t)]
    if reached:
        t = min(reached)                 # la soglia più stringente raggiunta
        due.append((batch, d))
        mark_sent(batch, all thresholds >= t)   # evita notifiche arretrate multiple
if due:
    send_digest(due)
```

Il pulsante *Ricordamelo domani* crea uno `snooze` fino a domani e rimuove da `notification_log` la soglia corrente, così il lotto ricompare nel riepilogo successivo.

### 8.3 Messaggio di riepilogo

```
🛒 Scadenze — lunedì 12 ottobre

⛔ Scaduti
1. Panna da cucina · 1 pz · ieri

🔴 Oggi / domani
2. Mozzarella · 2 pz · domani (13/10)

🟡 Prossimi giorni
3. Latte intero · 1 pz (di 3) · 15/10
4. Yogurt greco · 4 pz · 15/10
```

Tastiera inline: una riga per voce `[n ✅] [n 🗑] [n ⏰]` (max 20 voci; oltre, il messaggio rimanda a `/scadenze`). I pulsanti modificano il messaggio in place barrando la voce gestita.

---

## 9. Interfacce utente

### 9.1 Comandi

| Comando | Funzione |
|---|---|
| `/start` | Se il `chat_id` è autorizzato mostra l'aiuto; altrimenti non risponde e scrive il `chat_id` nei log (utile alla prima configurazione). |
| `/aiuto` | Esempi d'uso e comandi. |
| `/scorte` | Inventario raggruppato per categoria: nome, quantità totale, scadenza più vicina con badge 🟢🟡🔴⛔. Solo testo; in fondo all'ultimo messaggio `[✏️ Modifica] [📅 Per scadenza]`. |
| `/ordine` | Ogni lotto attivo dalla scadenza più vicina alla più lontana (a parità di data per nome): `🔴 13/10/26 · Mozzarella · 2 pz`; lotti senza data in fondo sotto *Senza scadenza*. Solo testo; in fondo `[✏️ Modifica] [📂 Per categoria]`. Callback `l:ord` / `l:cat` (nuovi messaggi). |
| `/storico [giorni]` | Movimenti degli ultimi N giorni (default 7, oggi compreso), raggruppati per giorno, dal più recente: `➕ 10:32 Mozzarella · aggiunto 2 pz · scad. 20/12/26 · sito`. Riepilogo dei conteggi in testa; massimo 300 righe, divise in più messaggi. `/storico latte`: tutto lo storico del prodotto trovato con la ricerca fuzzy. |
| `/scadenze [giorni]` | Lotti in scadenza entro N giorni (default 7) più gli scaduti. |
| *✏️ Modifica* | Sotto `/scorte` e `/ordine`: `l:pick:{vista}:{pagina}` sostituisce, nello stesso messaggio, i pulsanti con un pulsante per prodotto (badge + nome, stesso ordine della lista, 30 per pagina con `◀️ n/m ▶️`) e `[✖️ Chiudi]` (`l:close:{vista}`, ripristina i due pulsanti). Il pulsante di un prodotto (`p:open`) apre la scheda in un nuovo messaggio. |
| `/cerca <testo>` | Prodotti corrispondenti (fuzzy) → scheda prodotto. |
| `/annulla` | Annulla la bozza in corso. |
| `/soglie` | Mostra soglie default e per categoria. |
| `/soglie default 3,1` | Imposta il default globale. |
| `/soglie <categoria> 3,1` | Imposta le soglie di una categoria (nome con fuzzy match). |
| `/orario 08:45` | Orario del riepilogo giornaliero. |
| `/costi` | Spesa API stimata del mese corrente (somma di `draft.cost_usd`). |
| `/export` | File CSV dell'inventario attivo. |

### 9.2 Messaggio bozza

```
📝 Bozza spesa (6 voci)

1. 🆕 Mozzarella · 2 pz · 15/10/26 · Latticini
2. ➕ Latte intero · 1 pz · 22/10/26
      già presenti: 2 pz (14/10/26, 18/10/26) → totale 3
3. ≈ Yogurt greco? · 4 pz · 20/10/26
4. 🆕 Banane · 6 pz · 17/10/26 (stimata) · Frutta e verdura
5. ➖ Consumo: Pane · 1 pz (lotto 13/10/26)
6. ⚠️ Biscotti · 1 conf · 12/09/26 — data passata, verifica

🗣 «mozzarella due pezzi scade il quindici, latte intero…»

✏️ 1, 2… per modificare nome, categoria o scadenza di una voce
```

Nei messaggi Telegram le date hanno sempre l'anno a due cifre (`gg/mm/aa`).

Pulsanti: `[✅ Salva]` `[✏️ Correggi]` `[❌ Annulla]`, più per ogni match probabile `[3 ✔ è lui]` `[3 🆕 nuovo]`, più una fila `[✏️ 1] [✏️ 2] …` (5 per riga) per modificare le singole voci.

- *Correggi* → il bot chiede "Scrivi o detta la correzione"; il messaggio successivo (vocale o testo) viene trattato come correzione della bozza.
- Rispondere (reply) al messaggio della bozza equivale a *Correggi*.
- *✏️ n* → il messaggio della bozza mostra la voce con i pulsanti `[✏️ Nome]` `[📂 Categoria]` `[📅 Scadenza]` `[↩️ Torna alla bozza]` (per consumi e buttati solo *Nome*; *Categoria* solo per i prodotti nuovi, perché quelli già in dispensa tengono la loro).
  - *Nome* e *Scadenza*: il bot chiede di scrivere il valore; il messaggio di testo successivo lo applica e la bozza aggiornata viene riproposta come nuovo messaggio. Se la data non è riconosciuta il bot lo dice e resta in attesa. *nessuna* toglie la scadenza. Un vocale in questa fase non avvia una nuova bozza: il bot ricorda di scrivere.
  - Il nome scritto collega un prodotto esistente solo con match *sicuro* (come l'aggiunta dal web); altrimenti la voce diventa un prodotto nuovo. La decisione vale anche per correzioni successive.
  - *Categoria*: scelta dai pulsanti; se la scadenza era stimata (o mancante perché non detta) viene ristimata con la nuova categoria.
- Dopo il salvataggio la bozza viene sostituita da un riepilogo: "✅ Salvati 5 lotti, 1 consumo".

### 9.3 Scheda prodotto (Telegram)

```
🧀 Mozzarella — Latticini
Totale: 3 pz · preavviso: 3,1 gg (da categoria)

a) 1 pz · 14/10 🔴
b) 2 pz · 18/10 🟢
```

Pulsanti per lotto: `[a −1] [a ✅ Finito] [a 🗑]`; pulsanti prodotto: `[📂 Categoria]` (lista categorie), `[⏱ Preavviso]` (scelte rapide: *eredita*, 1, 2, 3, 5, 7 giorni; oppure testo libero `3,1`), `[✏️ Rinomina]`.

Ultima riga di pulsanti: `[🕘 Storico]` (`p:hist:{id}`: ultimi 15 movimenti nello stesso messaggio, con `[↩️ Indietro]`) ed eventualmente `[🏷 Sinonimi (n)]`.

Se il prodotto ha sinonimi, la scheda mostra "Riconosciuto anche come: …" e il pulsante `[🏷 Sinonimi (n)]`, che elenca i sinonimi come `[❌ nome]` (`p:unal:{id}:{indice}` sull'elenco ordinato, ricalcolato a ogni pressione) più `[↩️ Indietro]`. Tolto l'ultimo, torna la scheda.

---

### 9.4 Interfaccia web

Indirizzo: `http://IP-DEL-SERVER:8080`. Nessuna autenticazione (vedi §12).

| Percorso | Metodo | Funzione |
|---|---|---|
| `/` | GET | Dispensa: `q` (ricerca), `cat` (id categoria) |
| `/prodotto/{id}` | GET | Scheda prodotto |
| `/prodotto/{id}/lotto` | POST | Aggiunge un lotto (`quantity`, `unit`, `expiry`) |
| `/prodotto/{id}/modifica` | POST | Nome, categoria, avviso (`alert_mode` = inherit/custom, `alert_days`) |
| `/prodotto/{id}/elimina` | POST | Elimina prodotto e lotti |
| `/prodotto/{id}/sinonimo/elimina` | POST | Toglie un sinonimo (`alias`) |
| `/api` | GET | Guida alle API per l'utente, con esempi già compilati con l'indirizzo del server (§9.5) |
| `/lotto/{id}/meno`, `/lotto/{id}/finito`, `/lotto/{id}/buttato` | POST | Azioni rapide; `next` = pagina di ritorno (solo percorsi locali) |
| `/lotto/{id}/modifica` | POST | Quantità, unità, scadenza |
| `/aggiungi` | GET/POST | Aggiunta manuale (`name`, `quantity`, `unit`, `expiry`, `category_id`, `another`) |
| `/scadenze` | GET | `giorni` = 3, 7, 14, 30 |
| `/storico` | GET | Movimenti per giorno: `giorni` = 7, 30, 90, 0 (tutto); `prodotto` (id); `tipo`. Massimo 500. Scheda *Storico* nella barra di navigazione; la scheda prodotto mostra gli ultimi 10 movimenti |
| `/impostazioni` | GET | Orario, avvisi per categoria, costi, export |
| `/impostazioni/orario`, `/impostazioni/soglie` | POST | Salvataggio (ripianificazione immediata del riepilogo) |
| `/export.csv` | GET | Inventario attivo |
| `/health` | GET | `{"status":"ok"}` per l'healthcheck |

Comportamento:
- Pattern POST → redirect 303 → GET; l'esito viene mostrato una volta tramite cookie "flash".
- Errori di validazione: messaggio chiaro, nessun salvataggio parziale (rollback).
- Stato della scadenza con gli stessi criteri del bot (§8): scaduto, da consumare subito (≤ soglia minima), scade presto (≤ soglia massima), va bene, senza data.
- Date mostrate nel formato delle confezioni (`15.10.26`) con indicazione relativa ("scade domani", "tra 4 giorni").
- Navigazione a schede in basso su telefono, in alto su schermi larghi; tema scuro automatico; focus visibile; nessuna animazione non richiesta.

### 9.5 API JSON

Sotto-applicazione FastAPI montata su `/api/v1` nello stesso processo (`app/web/api.py`); endpoint `async` con accesso sincrono al DB come il web. Nessuna autenticazione, per scelta dell'utente (§12). Campi in italiano senza accenti; date `AAAA-MM-GG`; unità `pz|g|kg|ml|l|conf`; stato di scadenza `scaduto|urgente|presto|ok|senza_data` (stessi criteri del §8); stato del lotto `attivo|consumato|buttato`. Errori `{"detail": "…"}`: 400 dati non validi (anche `InventoryError`), 404 non trovato, 409 lotto chiuso o prodotto senza lotti, 422 validazione. I corpi rifiutano campi sconosciuti.

| Percorso | Metodo | Funzione |
|---|---|---|
| `/info` | GET | Versione, data, prodotti e lotti attivi, scaduti, da consumare subito |
| `/categorie` | GET | Categorie con `id`, icona, preavviso, durata tipica |
| `/scadenze?giorni=7` | GET | Lotti in scadenza entro N giorni, compresi gli scaduti |
| `/storico` | GET | Movimenti dal più recente: `giorni` (30; 0 = tutto), `prodotto_id`, `tipo`, `limite` (200, max 1000). Campi: `quando`, `tipo`, `prodotto_id`, `prodotto`, `lotto_id`, `quantita`, `unita`, `scadenza`, `origine`, `nota`, `ricostruito` |
| `/prodotti` | GET | Prodotti con lotti attivi; `q`, `categoria_id`, `tutti`, `ordine=nome\|scadenza\|categoria` |
| `/prodotti/{id}` | GET, PATCH, DELETE | Dettaglio (lotti, sinonimi, preavviso); modifica `nome`, `categoria_id`, `preavviso` (`null` = categoria); eliminazione |
| `/prodotti/{id}/consuma`, `/prodotti/{id}/butta` | POST | FEFO: `quantita` (1), `unita`, `scadenza` |
| `/prodotti/{id}/sinonimi/{nome}` | DELETE | Toglie un sinonimo |
| `/lotti` | GET, POST | Lotti attivi per scadenza (`entro_giorni`, `prodotto_id`, `categoria_id`, `stato`); aggiunta come dal web (`nome`, `quantita`, `unita`, `scadenza`, `categoria_id`, `stima_scadenza`) |
| `/lotti/{id}` | GET, PATCH | Dettaglio (anche chiuso); modifica `quantita`, `unita`, `scadenza` (`null` toglie la data) |
| `/lotti/{id}/consuma`, `/lotti/{id}/butta` | POST | Tutto il lotto o `quantita` |
| `/docs`, `/openapi.json` | GET | Documentazione interattiva (Swagger, grafica da CDN) e schema OpenAPI |

La pagina `/api` del sito documenta ogni endpoint; un test verifica che nessun percorso dello schema OpenAPI manchi dalla pagina.

## 10. Configurazione

`.env.example`:

```dotenv
TZ=Europe/Rome

# Telegram
TELEGRAM_BOT_TOKEN=
TELEGRAM_ALLOWED_CHAT_ID=

# Stadio 1 – trascrizione (endpoint compatibile OpenAI /audio/transcriptions)
STT_BASE_URL=https://openrouter.ai/api/v1
STT_API_KEY=${OPENROUTER_API_KEY}
STT_MODEL=openai/gpt-4o-mini-transcribe

# Stadio 2 – LLM
OPENROUTER_API_KEY=
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_MODEL=google/gemini-2.5-flash-lite

# Comportamento
NOTIFY_TIME=08:45                 # valore iniziale, poi modificabile da /orario
DEFAULT_ALERT_DAYS=3,1
KEEP_AUDIO=false
MAX_AUDIO_MINUTES=10
LOW_CONFIDENCE_THRESHOLD=0.7
DATA_DIR=/data
LOG_LEVEL=INFO
WEB_ENABLED=true
WEB_PORT=8080                    # porta interna; quella esterna si sceglie nella mappatura
```

Le impostazioni modificate da Telegram vengono salvate nella tabella `setting` e hanno priorità sui valori iniziali del `.env`.

---

## 11. Deployment

### 11.1 Immagine

`python:3.12-slim` con `ffmpeg`, `sqlite3`, `tzdata`. Un entrypoint sistema i permessi di `/data` e avvia l'app come utente `PUID:PGID` (default 1000:1000). `EXPOSE 8080`. L'immagine multi-architettura (amd64, arm64) è costruita da GitHub Actions a ogni push su `main` e pubblicata come `ghcr.io/marcoellecode/dispensa-vocale` (`latest`, versione semver dai tag `v*`, hash del commit).

### 11.2 Compose

- `docker-compose.yml`: build locale, `env_file: .env`, volume `./data:/data`, porta `8080:8080`, healthcheck.
- `casaos/docker-compose.casaos.yml`: immagine da ghcr.io, variabili d'ambiente esplicite, volume `/DATA/AppData/dispensa-vocale`, porta 8080, blocco `x-casaos` (titolo, icona, `port_map` per l'apertura dalla dashboard).

L'healthcheck verifica database, heartbeat dei job del bot e `/health` del web.

### 11.3 Avvio

Procedura completa nel `README.md` del repository: bot Telegram, chiave OpenRouter, installazione con Docker o con CasaOS, autorizzazione della chat.

### 11.4 Rete e backup

- Server amministrato via **Tailscale** (SSH e accesso ai file); l'interfaccia web è raggiungibile in rete locale e dalla tailnet, mai esposta su Internet.
- Job interno alle 03:30: `sqlite3 dispensa.db ".backup backup/dispensa-YYYYMMDD.db"`, conservazione 14 giorni.

---

## 12. Sicurezza

- **Interfaccia web e API senza autenticazione, per scelta dell'utente:** chiunque raggiunga la porta 8080 può leggere e modificare la dispensa. Da usare solo in una rete locale fidata o via Tailscale; vietati port forwarding e tunnel pubblici. Mitigazioni: nessun segreto esposto dal web, redirect limitati a percorsi locali, eliminazione con conferma.

- Tutti gli handler e le callback verificano `chat_id == TELEGRAM_ALLOWED_CHAT_ID`; il resto viene ignorato.
- I `callback_data` hanno formato `azione:id` e vengono rivalidati sul DB (il lotto esiste ed è attivo).
- Segreti solo in `.env` (permessi 600), mai nei log.
- Limite di spesa impostato sulla chiave OpenRouter; limite di durata audio (`MAX_AUDIO_MINUTES`).
- Audio cancellato dopo conferma o annullamento.

---

## 13. Costi stimati

Ipotesi: 2 spese/settimana da 3 minuti (≈ 26 min/mese, ≈ 10 chiamate LLM/mese incluse le correzioni).

| Voce | Calcolo | €/mese |
|---|---|---|
| Trascrizione `gpt-4o-mini-transcribe` | ≈ 0,003 $/min × 26 min | ≈ 0,08 $ |
| LLM `gemini-2.5-flash-lite` | ~3.000 token in + ~1.000 out per chiamata × 10 | < 0,01 $ |
| Telegram Bot API | gratuita | 0 |
| Hosting | server esistente | 0 |
| **Totale** | | **≈ 0,10 $** |

Il taglio dei silenzi con ffmpeg riduce i minuti fatturati. Verificare i prezzi correnti su OpenRouter al momento del deploy; il costo reale di ogni bozza è salvato in `draft.cost_usd` (dal campo `usage` delle risposte) e consultabile con `/costi`.

---

## 14. Gestione errori

| Situazione | Comportamento |
|---|---|
| Errore rete/5xx/429 dell'API | 3 tentativi con backoff (2, 4, 8 s) |
| Trascrizione vuota | "Non ho sentito nulla, riprova" |
| JSON LLM non valido | 1 nuovo tentativo con l'errore nel prompt, poi stato `error` con pulsante *Riprova* |
| Nessuna voce estratta | Mostra la trascrizione e chiede di riformulare |
| Audio oltre il limite | Rifiuto con indicazione del limite |
| Callback su lotto già chiuso | Risposta "già aggiornato" e refresh del messaggio |
| Container riavviato durante `processing` | All'avvio le bozze in `processing` passano a `error` con *Riprova* |

---

## 15. Criteri di accettazione

Data di riferimento: lunedì 12/10/2026.

| # | Input | Atteso |
|---|---|---|
| 1 | "latte intero scade il 20 ottobre" | add · latte intero · 1 pz · 2026-10-20 · Latticini |
| 2 | "tre yogurt al 15" | quantità 3 · 2026-10-15 |
| 3 | "due mozzarelle al 14 e una al 18" | 2 voci, stesso prodotto |
| 4 | "biscotti scadenza marzo" | 2027-03-31 |
| 5 | "pane, dura tre giorni" | 2026-10-15 |
| 6 | "uova il 30… no, il 3 novembre" | 2026-11-03 |
| 7 | "quattro banane" | scadenza stimata 2026-10-17, flag *stimata* |
| 8 | "latte intero al 25" con latte già presente | voce ➕ con quantità e scadenze esistenti e totale |
| 9 | "latte parzialmente scremato" con "latte p.s." in catalogo | match probabile con pulsanti; dopo conferma alias salvato |
| 10 | "ho finito il latte" | consume dal lotto con scadenza più vicina, dopo conferma |
| 11 | Correzione "la mozzarella scade il 18, togli le banane" | bozza aggiornata correttamente |
| 12 | Lotto a 3 giorni, soglie 3,1 | notificato oggi; di nuovo a 1 giorno; poi a 0 e −1; mai duplicati |
| 13 | Server spento per 3 giorni, lotto passato da 5 a 1 giorno | un solo avviso (soglia 1), non tre arretrati |
| 14 | Pulsante ⏰ | assente dal riepilogo di oggi, presente domani |
| 15 | `/soglie latticini 5,2` | nuove soglie applicate dal job successivo |
| 16 | Messaggio da chat non autorizzata | ignorato |
| 17 | Web: aggiunta di «mozzarelle» con «Mozzarella» in catalogo | nuovo lotto dello stesso prodotto |
| 18 | Web: aggiunta di «banane» senza data | prodotto nuovo, scadenza stimata 17/10 |
| 19 | Web: modifica data di un lotto già notificato | avvisi ripartono dalla nuova data |
| 20 | Web: modifica prodotto con avviso non valido | errore, nessuna modifica salvata |
| 21 | Web: `next=//sito-esterno` in un'azione rapida | redirect alla scheda prodotto |
| 22 | Telegram irraggiungibile all'avvio | web attivo, bot in nuovo tentativo; SIGTERM chiude tutto in pochi secondi |

Test unitari per `dates.py`, `reconcile.py`, `inventory.py` (FEFO, unione lotti) e `notifier.py`; test dell'interfaccia web con `fastapi.testclient`. Per la pipeline AI: 20–30 registrazioni reali come set di regressione, eseguibile manualmente quando si cambia modello.
