"""Punto di avvio: migrazioni, seed, bot Telegram e job."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

from telegram import BotCommand, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    Defaults,
    MessageHandler,
    filters,
)

from app.ai.client import make_client
from app.ai.llm import Structurer
from app.ai.stt import Transcriber
from app.bot import callbacks, handlers, jobs
from app.config import Settings, get_settings
from app.db.seed import seed_categories
from app.db.session import init_engine, run_migrations, session_scope
from app.logging_setup import setup_logging
from app.services import drafts, history
from app.services.ingest import Pipeline

log = logging.getLogger("app")

COMMANDS = [
    ("scorte", "Cosa c'è in dispensa, per categoria"),
    ("ordine", "Tutto in ordine di scadenza"),
    ("storico", "Aggiunte e rimozioni (es. /storico 30)"),
    ("scadenze", "Cosa scade a breve (es. /scadenze 7)"),
    ("cerca", "Scheda di un prodotto (es. /cerca latte)"),
    ("annulla", "Annulla la bozza in corso"),
    ("soglie", "Preavvisi di scadenza"),
    ("orario", "Ora del riepilogo giornaliero"),
    ("costi", "Spesa API del mese"),
    ("export", "Inventario in CSV"),
    ("aiuto", "Come si usa"),
]


def build_pipeline(settings: Settings) -> Pipeline:
    transcriber = Transcriber(
        make_client(settings.stt_base_url, settings.effective_stt_key),
        settings.stt_model,
        settings.stt_price_per_min,
    )
    structurer = Structurer(
        make_client(settings.llm_base_url, settings.effective_llm_key),
        settings.llm_model,
        settings.llm_price_in_per_m,
        settings.llm_price_out_per_m,
    )
    return Pipeline(transcriber, structurer, settings.low_confidence_threshold, settings.max_audio_minutes * 60)


def prepare_database(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    url = f"sqlite:///{settings.db_path}"
    run_migrations(url)
    init_engine(url)
    with session_scope() as s:
        added = seed_categories(s)
        interrupted = drafts.fail_interrupted(s)
        rebuilt = history.ensure_reconstructed(s)
    if added:
        log.info("Categorie iniziali create: %d", added)
    if rebuilt:
        log.info("Storico ricostruito dai dati esistenti: %d movimenti", rebuilt)
    if interrupted:
        log.info("Bozze interrotte dal riavvio: %d", len(interrupted))


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS])
    jobs.register_jobs(app)
    me = await app.bot.get_me()
    log.info("Bot avviato come @%s", me.username)


def build_application(settings: Settings) -> Application:
    defaults = Defaults(
        parse_mode=ParseMode.HTML,
        tzinfo=settings.tzinfo,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    app = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .defaults(defaults)
        .post_init(post_init)
        .build()
    )
    app.bot_data["pipeline"] = build_pipeline(settings)

    app.add_handler(CommandHandler("start", handlers.cmd_start))
    app.add_handler(CommandHandler(["aiuto", "help"], handlers.cmd_help))
    app.add_handler(CommandHandler("scorte", handlers.cmd_stock))
    app.add_handler(CommandHandler("ordine", handlers.cmd_order))
    app.add_handler(CommandHandler("storico", handlers.cmd_history))
    app.add_handler(CommandHandler("scadenze", handlers.cmd_expiring))
    app.add_handler(CommandHandler("cerca", handlers.cmd_search))
    app.add_handler(CommandHandler("annulla", handlers.cmd_cancel))
    app.add_handler(CommandHandler("soglie", handlers.cmd_thresholds))
    app.add_handler(CommandHandler("orario", handlers.cmd_time))
    app.add_handler(CommandHandler("costi", handlers.cmd_costs))
    app.add_handler(CommandHandler("export", handlers.cmd_export))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handlers.on_voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.on_text))
    app.add_handler(CallbackQueryHandler(callbacks.on_callback))
    app.add_error_handler(handlers.on_error)
    return app


async def run_bot(app: Application, stop: asyncio.Event) -> None:
    """Avvia il bot; se Telegram non è raggiungibile riprova senza fermare l'interfaccia web."""
    delay = 5
    while not stop.is_set():
        try:
            await app.initialize()
            break
        except Exception as exc:  # rete assente, DNS, token errato…
            log.error("Bot non avviato (%s): nuovo tentativo tra %ss", exc, delay)
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            delay = min(delay * 2, 300)
    if stop.is_set():
        return
    try:
        await post_init(app)
        await app.start()
        await app.updater.start_polling(
            allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY],
            drop_pending_updates=False,
            bootstrap_retries=-1,
        )
        await stop.wait()
    finally:
        if app.updater and app.updater.running:
            await app.updater.stop()
        if app.running:
            await app.stop()
        await app.shutdown()


async def run(settings: Settings) -> None:
    app = build_application(settings)
    stop = asyncio.Event()

    if not settings.web_enabled:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await run_bot(app, stop)
        return

    import uvicorn

    from app.web.server import create_app

    web = create_app(telegram_app=app)
    server = uvicorn.Server(uvicorn.Config(
        web, host=settings.web_host, port=settings.web_port,
        log_config=None, access_log=False, proxy_headers=False, server_header=False,
    ))
    bot_task = asyncio.create_task(run_bot(app, stop), name="bot")
    log.info("Interfaccia web su http://%s:%s", settings.web_host, settings.web_port)
    try:
        await server.serve()  # gestisce SIGINT/SIGTERM e ritorna quando il container si ferma
    finally:
        stop.set()
        await bot_task


def main() -> None:
    settings = get_settings()
    setup_logging(
        settings.log_level,
        [settings.telegram_bot_token, settings.openrouter_api_key, settings.stt_api_key, settings.llm_api_key],
    )
    if not settings.telegram_bot_token:
        log.error("TELEGRAM_BOT_TOKEN mancante nel file .env")
        sys.exit(1)
    if not settings.effective_llm_key:
        log.error("OPENROUTER_API_KEY mancante nel file .env")
        sys.exit(1)
    if settings.telegram_allowed_chat_id is None:
        log.warning("TELEGRAM_ALLOWED_CHAT_ID non impostato: scrivi /start al bot per conoscere il tuo chat_id")

    prepare_database(settings)
    log.info("Avvio (STT=%s, LLM=%s)", settings.stt_model, settings.llm_model)
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
