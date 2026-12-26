#!/usr/bin/env python3
"""
幼小衔接数学大冒险 - 本地静态文件 + 纯正中文神经网络语音 (Edge-TTS) 服务
默认使用微软神经网络音色 zh-CN-XiaoxiaoNeural（晓晓 · 温柔清晰标准普通话），带本地磁盘缓存。
"""

import asyncio
import hashlib
import os
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import edge_tts

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "tts_cache"
CACHE_DIR.mkdir(exist_ok=True)

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
DEFAULT_RATE = "-8%"  # 稍微放慢，清晰亲和适合小朋友
ALLOWED_VOICES = {
    "zh-CN-XiaoxiaoNeural",
    "zh-CN-XiaoyiNeural",
    "zh-CN-YunxiNeural",
    "zh-CN-YunjianNeural",
    "en-US-AvaNeural",
    "en-US-EmmaNeural",
    "en-US-AndrewNeural",
    "en-US-JennyNeural",
    "en-US-AnaNeural",
    "ja-JP-NanamiNeural",
    "ja-JP-KeitaNeural",
}

_locks_guard = threading.Lock()
_key_locks: dict[str, threading.Lock] = {}


def _get_lock(key: str) -> threading.Lock:
    with _locks_guard:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


def synthesize_to_cache(text: str, voice: str = DEFAULT_VOICE, rate: str = DEFAULT_RATE) -> Path:
    cache_key = hashlib.sha256(f"{voice}|{rate}|{text}".encode("utf-8")).hexdigest()[:24]
    target_path = CACHE_DIR / f"{cache_key}.mp3"
    if target_path.exists() and target_path.stat().st_size > 0:
        return target_path

    lock = _get_lock(cache_key)
    with lock:
        if target_path.exists() and target_path.stat().st_size > 0:
            return target_path

        tmp_path = CACHE_DIR / f"{cache_key}.tmp.mp3"

        async def _run():
            communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            await communicate.save(str(tmp_path))

        last_err = None
        for attempt in range(3):
            try:
                asyncio.run(_run())
                if tmp_path.exists() and tmp_path.stat().st_size > 0:
                    os.replace(tmp_path, target_path)
                    return target_path
            except Exception as exc:
                last_err = exc
                print(f"[TTS retry {attempt + 1}/3] text={text!r} err={exc}", file=sys.stderr, flush=True)
                time.sleep(0.4 * (attempt + 1))

        raise RuntimeError(f"TTS failed after 3 attempts: {last_err}")


class MathAdventureHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)

        # 隐藏内部目录和服务端脚本
        if parsed.path.startswith(("/.venv", "/tts_cache", "/server.py", "/scripts")):
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return

        if parsed.path == "/api/tts":
            self._handle_tts(parsed.query)
            return

        if parsed.path == "/api/health":
            payload = b'{"status":"ok","voice":"zh-CN-XiaoxiaoNeural"}'
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        super().do_GET()

    def _handle_tts(self, query_string: str):
        params = urllib.parse.parse_qs(query_string)
        text = (params.get("text", [""])[0] or "").strip()
        if not text:
            self.send_error(HTTPStatus.BAD_REQUEST, "Missing text parameter")
            return
        if len(text) > 200:
            text = text[:200]

        voice = params.get("voice", [DEFAULT_VOICE])[0]
        if voice not in ALLOWED_VOICES:
            voice = DEFAULT_VOICE

        rate = params.get("rate", [DEFAULT_RATE])[0]
        if not (rate.endswith("%") and (rate.startswith("+") or rate.startswith("-")) and rate[1:-1].isdigit()):
            rate = DEFAULT_RATE

        try:
            audio_path = synthesize_to_cache(text, voice=voice, rate=rate)
            data = audio_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
        except Exception as exc:
            msg = f"TTS error: {exc}".encode("utf-8")
            self.send_response(HTTPStatus.INTERNAL_SERVER_ERROR)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

    def log_message(self, format, *args):
        # 简洁日志
        super().log_message(format, *args)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def main():
    port = int(os.environ.get("MATH_PORT", "8088"))
    server = ReusableThreadingHTTPServer(("0.0.0.0", port), MathAdventureHandler)
    print(f"Kids Math Adventure server running at http://localhost:{port} (Voice: {DEFAULT_VOICE})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
