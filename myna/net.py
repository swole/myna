"""HTTP plumbing shared by Groq and Claude: system trust store, system proxy, usage log."""
from __future__ import annotations

import functools
import json
import logging
import ssl
import threading
import time
import urllib.request
from datetime import datetime

from .config import USAGE_FILE

log = logging.getLogger("myna.net")
_usage_lock = threading.Lock()


@functools.lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """Windows' own certificate store, so a corporate TLS-inspection root is trusted when IT installed it."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return ssl.create_default_context()


def system_proxy() -> str | None:
    try:
        p = urllib.request.getproxies()
        return p.get("https") or p.get("http")
    except Exception:
        return None


def http_client(timeout: float = 10.0):
    import httpx2
    kw = {"verify": ssl_context(), "timeout": timeout}
    px = system_proxy()
    if px:
        kw["proxy"] = px
    return httpx2.Client(**kw)


def anthropic_http_client():
    import anthropic
    kw = {"verify": ssl_context()}
    px = system_proxy()
    if px:
        kw["proxy"] = px
    return anthropic.DefaultHttpxClient(**kw)


def is_network_error(exc: BaseException) -> bool:
    name = type(exc).__name__
    if name in ("ConnectError", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout", "TimeoutException",
                "RemoteProtocolError", "NetworkError", "ProxyError", "APIConnectionError", "APITimeoutError",
                "ReadError", "WriteError"):
        return True
    return isinstance(exc, (ConnectionError, TimeoutError, OSError)) and not isinstance(exc, FileNotFoundError)


def log_usage(kind: str, model: str, usage=None, audio_s: float = 0.0, ok: bool = True) -> None:
    rec = {"ts": time.time(), "kind": kind, "model": model, "ok": ok}
    if usage is not None:
        rec["in"] = getattr(usage, "input_tokens", 0) or 0
        rec["out"] = getattr(usage, "output_tokens", 0) or 0
        rec["cr"] = getattr(usage, "cache_read_input_tokens", 0) or 0
        rec["cw"] = getattr(usage, "cache_creation_input_tokens", 0) or 0
    if audio_s:
        rec["audio_s"] = round(audio_s, 2)
    try:
        with _usage_lock:
            USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(USAGE_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def month_spend(prices: dict, now: datetime | None = None) -> tuple[float, dict]:
    """Estimated US$ this calendar month, and a per-model breakdown."""
    now = now or datetime.now()
    start = datetime(now.year, now.month, 1).timestamp()
    total, by = 0.0, {}
    try:
        lines = USAGE_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0.0, {}
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("ts", 0) < start:
            continue
        p = prices.get(r.get("model"), {})
        cost = 0.0
        if "audio_hour" in p:
            secs = max(r.get("audio_s", 0.0), p.get("min_seconds", 0)) if r.get("audio_s") else 0.0
            cost = secs / 3600 * p["audio_hour"]
        else:
            cost = (r.get("in", 0) * p.get("input", 0) + r.get("out", 0) * p.get("output", 0)
                    + r.get("cr", 0) * p.get("cache_read", 0) + r.get("cw", 0) * p.get("cache_write", 0)) / 1e6
        total += cost
        by[r.get("model", "?")] = by.get(r.get("model", "?"), 0.0) + cost
    return total, by
