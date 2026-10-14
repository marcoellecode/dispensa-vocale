# Dispensa Vocale

Bot Telegram self-hosted per registrare a voce la spesa con le date di scadenza, consultare la dispensa e ricevere avvisi prima che i prodotti scadano.

- **Trascrizione:** `openai/gpt-4o-mini-transcribe` via OpenRouter (`/audio/transcriptions`)
- **Strutturazione:** `google/gemini-2.5-flash-lite` via OpenRouter (`/chat/completions`, output JSON Schema)
- **Stack:** Python 3.12, python-telegram-bot 22 (long polling + JobQueue), SQLite + SQLAlchemy + Alembic, ffmpeg
- **Deploy:** un container Docker, nessuna porta esposta

Per installarlo su un server con Docker segui **[GUIDA_CONFIGURAZIONE.md](GUIDA_CONFIGURAZIONE.md)**; per CasaOS segui **[GUIDA_CASAOS.md](GUIDA_CASAOS.md)** (immagine costruita da GitHub Actions e pubblicata su ghcr.io). In breve, con Docker:

```bash
cp .env.example .env && chmod 600 .env     # compila token Telegram e chiave OpenRouter
mkdir -p data
docker compose up -d --build
```

## Struttura

```
app/
├── main.py            avvio: migrazioni, seed, bot, job
├── config.py          impostazioni da .env
├── clock.py           data/ora nel fuso configurato
├── healthcheck.py     healthcheck del container
├── ai/                client OpenRouter: stt.py, llm.py, prompts.py, schemas.py
├── bot/               handlers.py, callbacks.py, flows.py, render.py, jobs.py, common.py
├── services/          ingest, reconcile, inventory, dates, notifier, drafts, audio, backup
└── db/                models.py, session.py, seed.py
alembic/               migrazioni dello schema
tests/                 test unitari e d'integrazione (bot e AI simulati)
casaos/                compose e icona per CasaOS
.github/workflows/     test + immagine multi-architettura su ghcr.io
docker-entrypoint.sh   sistema i permessi di /data e avvia l'app come PUID:PGID
```

## Sviluppo

```bash
pip install -r requirements.txt pytest pytest-asyncio
python -m pytest
```

I test non chiamano servizi esterni: Telegram e OpenRouter sono simulati, ffmpeg viene usato davvero.
