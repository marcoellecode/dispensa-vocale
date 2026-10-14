"""Job pianificati: riepilogo scadenze, pulizia bozze, backup, heartbeat."""

from __future__ import annotations

import asyncio
import logging
import time as time_mod
from datetime import time, timedelta

from telegram.ext import Application, ContextTypes

from app import clock
from app.bot import render
from app.bot.common import safe_edit
from app.config import get_settings
from app.db.session import session_scope
from app.services import drafts, notifier, settings_store
from app.services.backup import backup_database

log = logging.getLogger(__name__)

DIGEST_JOB = "digest"


async def digest_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = get_settings()
    chat_id = settings.telegram_allowed_chat_id
    if chat_id is None:
        log.warning("Riepilogo saltato: TELEGRAM_ALLOWED_CHAT_ID non impostato")
        return
    today = clock.today()
    with session_scope() as s:
        due = notifier.compute_due(s, today, clock.naive_now())
        if due:
            text, kb = render.digest(due, today)
            # Se l'invio fallisce la transazione viene annullata e gli avvisi restano da inviare.
            await context.bot.send_message(chat_id, text, reply_markup=kb)
        settings_store.set_(s, settings_store.LAST_DIGEST_DATE, today.isoformat())
    log.info("Riepilogo scadenze: %d voci", len(due), extra={"event": "digest"})


def schedule_digest(app: Application, at: time) -> None:
    jq = app.job_queue
    for job in jq.get_jobs_by_name(DIGEST_JOB):
        job.schedule_removal()
    jq.run_daily(digest_job, time=at.replace(tzinfo=get_settings().tzinfo), name=DIGEST_JOB)
    log.info("Riepilogo pianificato alle %s", at.strftime("%H:%M"))


def catch_up_if_missed(app: Application) -> None:
    """Se l'esecuzione di oggi è stata saltata (servizio spento) e l'orario è passato, esegue subito."""
    now = clock.now()
    with session_scope() as s:
        at = settings_store.notify_time(s)
        last = settings_store.get(s, settings_store.LAST_DIGEST_DATE)
    if now.time().replace(tzinfo=None) >= at and last != now.date().isoformat():
        log.info("Riepilogo di oggi non ancora inviato: lo invio ora")
        app.job_queue.run_once(digest_job, when=5, name="digest-catchup")


async def housekeeping_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Bozze in revisione da più di 24 ore → scadute."""
    chat_id = get_settings().telegram_allowed_chat_id
    with session_scope() as s:
        expired = [(d.telegram_message_id) for d in drafts.expire_stale(s, clock.naive_now())]
    for mid in expired:
        if chat_id:
            await safe_edit(context, chat_id, mid, "⌛ Bozza scaduta (non confermata entro 24 ore).")


async def backup_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = get_settings()
    await asyncio.to_thread(
        backup_database, settings.db_path, settings.backup_dir, clock.today(), settings.backup_keep_days
    )


async def heartbeat_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    path = get_settings().heartbeat_path
    path.write_text(str(int(time_mod.time())))


def register_jobs(app: Application) -> None:
    settings = get_settings()
    with session_scope() as s:
        at = settings_store.notify_time(s)
    schedule_digest(app, at)
    catch_up_if_missed(app)
    jq = app.job_queue
    jq.run_repeating(housekeeping_job, interval=timedelta(hours=1), first=60, name="housekeeping")
    jq.run_daily(backup_job, time=time(3, 30, tzinfo=settings.tzinfo), name="backup")
    jq.run_repeating(heartbeat_job, interval=60, first=1, name="heartbeat")
