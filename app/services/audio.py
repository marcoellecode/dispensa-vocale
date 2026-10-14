"""Preprocessing audio con ffmpeg (§5.1 punto 2)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

log = logging.getLogger(__name__)

# Taglia il silenzio iniziale e le pause più lunghe di 1 s sotto i -40 dB (ne lascia 0,3 s),
# così si pagano meno minuti di trascrizione.
SILENCE_FILTER = (
    "silenceremove=start_periods=1:start_threshold=-40dB:"
    "stop_periods=-1:stop_duration=1:stop_threshold=-40dB:stop_silence=0.3"
)
MIN_OUTPUT_BYTES = 1024


class AudioError(Exception):
    pass


async def _run(*args: str) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


async def preprocess(src: Path, dst: Path) -> float:
    """Converte in MP3 mono 16 kHz 64 kbps senza silenzi lunghi. Restituisce la durata in secondi."""
    code, _, err = await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src),
        "-ac", "1", "-ar", "16000",
        "-af", SILENCE_FILTER,
        "-c:a", "libmp3lame", "-b:a", "64k",
        str(dst),
    )
    if code != 0:
        raise AudioError(f"ffmpeg non è riuscito a convertire l'audio: {err.strip()[:200]}")
    if not dst.exists() or dst.stat().st_size < MIN_OUTPUT_BYTES:
        return 0.0  # solo silenzio
    try:
        return await duration(dst)
    except AudioError:
        return 0.0


async def duration(path: Path) -> float:
    code, out, err = await _run(
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    )
    if code != 0:
        raise AudioError(f"ffprobe: {err.strip()[:200]}")
    try:
        return float(out.strip())
    except ValueError:
        return 0.0
