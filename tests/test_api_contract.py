"""Verifica le richieste HTTP reali dell'SDK openai verso un server compatibile OpenRouter simulato."""

from __future__ import annotations

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.ai.client import make_client
from app.ai.llm import Structurer
from app.ai.prompts import ExtractionContext
from app.ai.stt import Transcriber
from tests.conftest import TODAY


class _Handler(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _Handler.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        if self.path.endswith("/audio/transcriptions"):
            payload = {"text": "latte intero scade il 20 ottobre", "usage": {"seconds": 3, "cost": 0.00015}}
        else:
            content = json.dumps({"items": [{
                "action": "add", "name": "latte intero", "quantity": 1, "unit": "pz",
                "expiry_date": "2026-10-20", "category": "Latticini e formaggi", "confidence": 0.97, "notes": None,
            }]})
            payload = {
                "id": "gen-1", "object": "chat.completion", "created": 0, "model": "google/gemini-2.5-flash-lite",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 2100, "completion_tokens": 80, "total_tokens": 2180, "cost": 0.000242},
            }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    _Handler.requests = []
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_port}/api/v1"
    httpd.shutdown()


async def test_transcription_request(server, tmp_path):
    audio = tmp_path / "a.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1",
                    "-c:a", "libmp3lame", str(audio)], check=True)
    t = Transcriber(make_client(server, "sk-or-abc"), "openai/gpt-4o-mini-transcribe", 0.003)
    res = await t.transcribe(audio, 1.0, "Prodotti: latte intero.")
    assert res.text == "latte intero scade il 20 ottobre"
    assert res.cost_usd == pytest.approx(0.00015)  # costo letto dalla risposta
    req = _Handler.requests[0]
    assert req["path"] == "/api/v1/audio/transcriptions"
    assert req["headers"]["authorization"] == "Bearer sk-or-abc"
    assert req["headers"]["content-type"].startswith("multipart/form-data")
    body = req["body"]
    for field, value in (("model", b"openai/gpt-4o-mini-transcribe"), ("language", b"it"),
                         ("prompt", "Prodotti: latte intero.".encode())):
        assert f'name="{field}"'.encode() in body and value in body
    assert b'filename="a.mp3"' in body


async def test_chat_request(server):
    s = Structurer(make_client(server, "sk-or-abc"), "google/gemini-2.5-flash-lite", 0.1, 0.4)
    ctx = ExtractionContext(TODAY, "Europe/Rome", ["Latticini e formaggi", "Altro"], [])
    res = await s.extract("latte intero scade il 20 ottobre", ctx)
    assert res.extraction.items[0].expiry_date == "2026-10-20"
    assert res.cost_usd == pytest.approx(0.000242)
    req = _Handler.requests[0]
    assert req["path"] == "/api/v1/chat/completions"
    payload = json.loads(req["body"])
    assert payload["model"] == "google/gemini-2.5-flash-lite" and payload["temperature"] == 0
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["strict"] is True
    assert payload["messages"][0]["role"] == "system"
    assert req["headers"]["x-title"] == "Dispensa Vocale"
