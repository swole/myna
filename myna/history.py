"""History in SQLite with DPAPI-encrypted text, plus the encrypted pending-audio store."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import struct
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import win32 as w
from .config import HISTORY_DB, PENDING_DIR

log = logging.getLogger("myna.history")

ENC = ("title", "raw", "cleaned", "edited", "instruction", "selection", "note")
COLS = ("id", "ts", "app", "profile", "mode", "language", "status") + ENC + ("timings", "meta")


def new_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


@dataclass
class Item:
    id: str
    ts: float
    app: str = ""
    profile: str = ""
    mode: str = "dictate"
    language: str = ""
    status: str = ""          # pasted copied typed raw queued failed
    title: str = ""
    raw: str = ""
    cleaned: str = ""
    edited: str | None = None
    instruction: str = ""
    selection: str = ""
    note: str = ""
    timings: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.edited if self.edited else self.cleaned


class History:
    """Myna keeps one connection open for days, so SQLite never checkpoints on its own (the WAL stays under the
    1000-page trigger) and history.db stayed the empty file from install. Once, a reader running in an app
    sandbox checkpointed that WAL into a sandboxed copy on close, Myna then restarted the WAL over pages the real
    file never got, and the next start found the database malformed. So every write checkpoints at once, and
    tools that only read open it with readonly=True (a read-only connection never checkpoints)."""

    def __init__(self, path: Path = HISTORY_DB, readonly: bool = False):
        self._lock = threading.Lock()
        self.readonly = readonly
        if readonly:
            self.db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False,
                                      isolation_level=None)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, ts REAL, app TEXT, profile TEXT, "
                        "mode TEXT, language TEXT, status TEXT, title BLOB, raw BLOB, cleaned BLOB, edited BLOB, "
                        "instruction BLOB, selection BLOB, note BLOB, timings TEXT, meta TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_ts ON items(ts)")
        self._checkpoint()

    def _checkpoint(self) -> None:
        """Copy the WAL into history.db now (PASSIVE: never waits on a reader). Call with the lock held or at init."""
        try:
            self.db.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error as e:
            log.warning("history checkpoint failed: %s", e)

    @staticmethod
    def _row(item: Item) -> tuple:
        vals = []
        for c in COLS:
            v = getattr(item, c)
            if c in ENC:
                v = w.protect_text(v) if v is not None else None
            elif c in ("timings", "meta"):
                v = json.dumps(v, ensure_ascii=False)
            vals.append(v)
        return tuple(vals)

    @staticmethod
    def _item(row) -> Item:
        d = dict(zip(COLS, row))
        for c in ENC:
            try:
                d[c] = w.unprotect_text(d[c]) if d[c] is not None else (None if c == "edited" else "")
            except OSError:
                d[c] = "" if c != "edited" else None
        for c in ("timings", "meta"):
            try:
                d[c] = json.loads(d[c]) if d[c] else {}
            except ValueError:
                d[c] = {}
        return Item(**d)

    def add(self, item: Item) -> None:
        with self._lock:
            self.db.execute(f"INSERT OR REPLACE INTO items ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})",
                            self._row(item))
            self._checkpoint()

    def update(self, item_id: str, **fields) -> None:
        if not fields:
            return
        sets, vals = [], []
        for k, v in fields.items():
            if k in ENC:
                v = w.protect_text(v) if v is not None else None
            elif k in ("timings", "meta"):
                v = json.dumps(v, ensure_ascii=False)
            sets.append(f"{k}=?")
            vals.append(v)
        with self._lock:
            self.db.execute(f"UPDATE items SET {', '.join(sets)} WHERE id=?", (*vals, item_id))
            self._checkpoint()

    def get(self, item_id: str) -> Item | None:
        with self._lock:
            row = self.db.execute(f"SELECT {','.join(COLS)} FROM items WHERE id=?", (item_id,)).fetchone()
        return self._item(row) if row else None

    def recent(self, limit: int = 500, since: float | None = None) -> list[Item]:
        q = f"SELECT {','.join(COLS)} FROM items"
        args: tuple = ()
        if since:
            q += " WHERE ts>=?"
            args = (since,)
        q += " ORDER BY ts DESC LIMIT ?"
        with self._lock:
            rows = self.db.execute(q, (*args, limit)).fetchall()
        return [self._item(r) for r in rows]

    def last_text(self) -> Item | None:
        for it in self.recent(limit=20):
            if it.text and it.status not in ("queued", "failed", "cancelled"):
                return it
        return None

    def delete(self, item_id: str) -> None:
        with self._lock:
            self.db.execute("DELETE FROM items WHERE id=?", (item_id,))
            self._checkpoint()

    def delete_all(self) -> None:
        with self._lock:
            self.db.execute("DELETE FROM items")
            self.db.execute("VACUUM")
            self._checkpoint()

    def purge(self, days: int) -> int:
        cutoff = time.time() - days * 86400
        with self._lock:
            n = self.db.execute("DELETE FROM items WHERE ts<?", (cutoff,)).rowcount
            if n:
                self._checkpoint()
        return n

    def close(self) -> None:
        with self._lock:
            self.db.close()


class PendingStore:
    """Audio waits here, DPAPI-encrypted, until its text is pasted and saved. Never inside a cloud-synced folder."""
    MAGIC = b"UTA1"

    def __init__(self, folder: Path = PENDING_DIR):
        self.dir = folder
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _part(self, sid: str) -> Path:
        return self.dir / f"{sid}.part"

    def _final(self, sid: str) -> Path:
        return self.dir / f"{sid}.audio"

    def begin(self, sid: str, meta: dict) -> None:
        self._frame(sid, 0, json.dumps(meta, ensure_ascii=False).encode("utf-8"))

    def append(self, sid: str, pcm_bytes: bytes) -> None:
        if pcm_bytes:
            self._frame(sid, 1, pcm_bytes)

    def _frame(self, sid: str, kind: int, data: bytes) -> None:
        blob = w.protect(data)
        with self._lock, open(self._part(sid), "ab") as f:
            f.write(struct.pack("<BI", kind, len(blob)) + blob)
            f.flush()

    def finalize(self, sid: str, flac: bytes, meta: dict) -> None:
        m = json.dumps(meta, ensure_ascii=False).encode("utf-8")
        payload = self.MAGIC + struct.pack("<I", len(m)) + m + flac
        tmp = self._final(sid).with_suffix(".tmp")
        with self._lock:
            tmp.write_bytes(w.protect(payload))
            os.replace(tmp, self._final(sid))
            try:
                self._part(sid).unlink()
            except FileNotFoundError:
                pass

    def load(self, sid: str) -> tuple[str, bytes, dict] | None:
        """('flac', bytes, meta) for a finished recording, ('pcm', bytes, meta) for one cut off by a crash."""
        fp = self._final(sid)
        if fp.exists():
            try:
                data = w.unprotect(fp.read_bytes())
                if data[:4] == self.MAGIC:
                    (n,) = struct.unpack("<I", data[4:8])
                    return "flac", data[8 + n:], json.loads(data[8:8 + n].decode("utf-8"))
            except Exception as e:
                log.warning("pending audio %s unreadable: %s", sid, e)
            return None
        pp = self._part(sid)
        if not pp.exists():
            return None
        meta, pcm = {}, bytearray()
        raw = pp.read_bytes()
        i = 0
        while i + 5 <= len(raw):
            kind, n = struct.unpack("<BI", raw[i:i + 5])
            if i + 5 + n > len(raw):
                break
            try:
                data = w.unprotect(raw[i + 5:i + 5 + n])
            except OSError:
                break
            if kind == 0:
                meta = json.loads(data.decode("utf-8"))
            else:
                pcm += data
            i += 5 + n
        return "pcm", bytes(pcm), meta

    def list(self) -> list[tuple[str, float]]:
        out = {}
        for p in self.dir.glob("*"):
            if p.suffix in (".audio", ".part"):
                out[p.stem] = max(out.get(p.stem, 0.0), p.stat().st_mtime)
        return sorted(out.items(), key=lambda x: x[1])

    def delete(self, sid: str) -> None:
        with self._lock:
            for p in (self._final(sid), self._part(sid)):
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass

    def purge(self, hours: float) -> int:
        cutoff = time.time() - hours * 3600
        n = 0
        for sid, mt in self.list():
            if mt < cutoff:
                self.delete(sid)
                n += 1
        return n

    # --- pasted recordings kept for speech-to-text comparisons (tools/stt_ab.py) -----------------
    @property
    def kept_dir(self) -> Path:
        return self.dir.parent / "kept"

    def keep(self, sid: str, hours: float) -> None:
        """A pasted recording: move it out of the retry queue into kept/ for `hours`, or delete it."""
        fp = self._final(sid)
        if hours > 0 and fp.exists():
            try:
                self.kept_dir.mkdir(parents=True, exist_ok=True)
                with self._lock:
                    os.replace(fp, self.kept_dir / fp.name)
            except OSError as e:
                log.warning("keeping audio %s failed: %s", sid, e)
            self.purge_kept(hours)
        self.delete(sid)

    def purge_kept(self, hours: float) -> int:
        cutoff = time.time() - hours * 3600
        n = 0
        for p in self.kept_dir.glob("*.audio") if self.kept_dir.exists() else []:
            try:
                if hours <= 0 or p.stat().st_mtime < cutoff:
                    p.unlink()
                    n += 1
            except OSError:
                pass
        return n
