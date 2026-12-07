"""Paths, YAML settings (default < settings.yaml < machine.yaml), API keys and logging."""
from __future__ import annotations

import copy
import json
import logging
import logging.handlers
import os
import threading
from pathlib import Path

import yaml

PKG_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PKG_DIR.parent
CONFIG_DIR = PROJECT_DIR / "config"
PROMPTS_DIR = PROJECT_DIR / "prompts"
EVALS_DIR = PROJECT_DIR / "evals"
EXPORTS_DIR = PROJECT_DIR / "exports"

DATA_DIR = Path(os.environ.get("MYNA_DATA_DIR") or (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Myna"))
LOG_DIR = DATA_DIR / "logs"
PENDING_DIR = DATA_DIR / "pending"
HISTORY_DB = DATA_DIR / "history.db"
STATE_FILE = DATA_DIR / "state.json"
USAGE_FILE = DATA_DIR / "usage.jsonl"
LATENCY_FILE = DATA_DIR / "latency.jsonl"
VOCAB_STATS = DATA_DIR / "vocab_stats.json"

KEYRING_SERVICE = "myna"
KEY_NAMES = ("groq", "anthropic", "openai")
MACHINE_KEYS = {"recording.device", "stt.local_model"}

log = logging.getLogger("myna")


def ensure_dirs() -> None:
    for d in (DATA_DIR, LOG_DIR, PENDING_DIR):
        d.mkdir(parents=True, exist_ok=True)


def setup_logging(level: int = logging.INFO) -> None:
    ensure_dirs()
    root = logging.getLogger()
    if any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        return
    fh = logging.handlers.RotatingFileHandler(LOG_DIR / "myna.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    root.setLevel(level)
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic", "comtypes", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load_yaml(path: Path):
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.load(f, Loader=_Loader)
    except FileNotFoundError:
        return None


def save_yaml(path: Path, data, header: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        if header:
            f.write(header.rstrip() + "\n")
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    os.replace(tmp, path)


def deep_merge(base, over):
    if not isinstance(base, dict) or not isinstance(over, dict):
        return copy.deepcopy(over if over is not None else base)
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = deep_merge(out.get(k), v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def _dig(d: dict, dotted: str, default=None):
    cur = d
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _put(d: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    cur = d
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value


class Settings:
    def __init__(self, default_path: Path | None = None, user_path: Path | None = None, machine_path: Path | None = None):
        self.default_path = default_path or CONFIG_DIR / "settings.default.yaml"
        self.user_path = user_path or DATA_DIR / "settings.yaml"
        self.machine_path = machine_path or DATA_DIR / "machine.yaml"
        self._lock = threading.RLock()
        self.reload()

    def reload(self) -> None:
        with self._lock:
            self.defaults = load_yaml(self.default_path) or {}
            self.user = load_yaml(self.user_path) or {}
            self.machine = load_yaml(self.machine_path) or {}
            self.data = deep_merge(deep_merge(self.defaults, self.user), self.machine)

    def get(self, dotted: str, default=None):
        with self._lock:
            return copy.deepcopy(_dig(self.data, dotted, default))

    def set(self, dotted: str, value, scope: str | None = None) -> None:
        scope = scope or ("machine" if dotted in MACHINE_KEYS else "user")
        with self._lock:
            target = self.machine if scope == "machine" else self.user
            _put(target, dotted, value)
            if scope == "machine":
                save_yaml(self.machine_path, self.machine, "# Myna settings for this machine only (microphone).")
            else:
                save_yaml(self.user_path, self.user, "# Your Myna settings. Written by the Settings page; edit freely. Defaults: config/settings.default.yaml")
            self.data = deep_merge(deep_merge(self.defaults, self.user), self.machine)


class State:
    """Small machine-local counters and flags (state.json)."""

    def __init__(self, path: Path = STATE_FILE):
        self.path = path
        self._lock = threading.Lock()
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value) -> None:
        self.update({key: value})

    def update(self, values: dict) -> None:
        with self._lock:
            self.data.update(values)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)


# --- API keys (Windows Credential Manager through keyring) ----------------------
_vault = None
_key_cache: dict[str, tuple[float, str | None]] = {}


def _kr():
    """The Windows Credential Manager backend, loaded directly (skips keyring's slow backend discovery)."""
    global _vault
    if _vault is None:
        try:
            from keyring.backends.Windows import WinVaultKeyring
            _vault = WinVaultKeyring()
        except Exception:
            import keyring
            _vault = keyring.get_keyring()
    return _vault


def get_key(name: str) -> str | None:
    if os.environ.get("MYNA_FAKE_KEYS") == "1":  # end-to-end tests against local mock servers only
        return f"test-{name}"
    import time as _t
    hit = _key_cache.get(name)
    if hit and _t.monotonic() - hit[0] < 30:
        return hit[1]
    try:
        val = _kr().get_password(KEYRING_SERVICE, name) or None
    except Exception as e:  # never log the value
        log.warning("keyring read failed for %s: %s", name, type(e).__name__)
        val = None
    _key_cache[name] = (_t.monotonic(), val)
    return val


def set_key(name: str, value: str) -> None:
    _kr().set_password(KEYRING_SERVICE, name, value.strip())
    _key_cache.pop(name, None)


def delete_key(name: str) -> None:
    try:
        _kr().delete_password(KEYRING_SERVICE, name)
    except Exception:
        pass
    _key_cache.pop(name, None)


def has_key(name: str) -> bool:
    return bool(get_key(name))
