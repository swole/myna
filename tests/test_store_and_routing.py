import json
import time

import numpy as np

from myna import win32 as w
from myna.audio import Recorder, Resampler, SR, encode_flac, decode_audio, speech_bounds, vad_frames
from myna.cleanup import Cleaner, GroqUsage
from myna.command import Commander, command_schema, references_clipboard
from myna.context import Profiles, TargetContext
from myna.history import History, Item, PendingStore
from myna.stt import filter_result


def test_dpapi_round_trip():
    blob = w.protect_text("Hi P'Fah, the draft is ready, 我们三点到")
    assert b"draft" not in blob
    assert w.unprotect_text(blob) == "Hi P'Fah, the draft is ready, 我们三点到"


def test_history_is_encrypted_and_searchable(tmp_path):
    h = History(tmp_path / "h.db")
    h.add(Item(id="a", ts=time.time(), app="ms-teams.exe", profile="work_chat", status="pasted", raw="hey priya",
               cleaned="Hey Priya", timings={"stt": 300}))
    h.add(Item(id="old", ts=time.time() - 40 * 86400, cleaned="ancient"))
    raw = (tmp_path / "h.db").read_bytes()
    assert b"Priya" not in raw
    got = h.recent()
    assert [i.id for i in got] == ["a", "old"]
    assert got[0].cleaned == "Hey Priya" and got[0].timings == {"stt": 300}
    h.update("a", edited="Hey Priya!")
    assert h.get("a").text == "Hey Priya!"
    assert h.purge(30) == 1
    assert h.last_text().id == "a"


def test_history_writes_reach_the_main_file(tmp_path):
    """Everything used to live in the WAL, so a sandboxed reader's checkpoint broke the database. Each write
    now lands in history.db itself: a copy of that file alone, without its -wal, has every row."""
    import shutil
    import sqlite3
    h = History(tmp_path / "h.db")
    for i in range(5):
        h.add(Item(id=f"i{i}", ts=time.time() + i, cleaned=f"text {i}"))
    h.update("i4", edited="changed")
    (tmp_path / "copy").mkdir()
    shutil.copy2(tmp_path / "h.db", tmp_path / "copy" / "h.db")
    con = sqlite3.connect(tmp_path / "copy" / "h.db")
    assert con.execute("SELECT count(*) FROM items").fetchone()[0] == 5
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()
    ro = History(tmp_path / "h.db", readonly=True)
    assert [i.id for i in ro.recent(2)] == ["i4", "i3"] and ro.get("i4").text == "changed"
    try:
        ro.add(Item(id="x", ts=0.0))
        raise AssertionError("read-only History wrote")
    except sqlite3.OperationalError:
        pass
    ro.close()
    h.close()


def test_pending_store_part_and_final(tmp_path):
    ps = PendingStore(tmp_path)
    ps.begin("s1", {"profile": "email"})
    ps.append("s1", (np.arange(1600, dtype=np.int16)).tobytes())
    ps.append("s1", (np.arange(1600, dtype=np.int16)).tobytes())
    kind, data, meta = ps.load("s1")
    assert kind == "pcm" and len(data) == 6400 and meta["profile"] == "email"
    with open(tmp_path / "s1.part", "ab") as f:      # a crash mid-write leaves a torn frame
        f.write(b"\x01\xff\xff")
    assert ps.load("s1")[0] == "pcm"
    ps.finalize("s1", b"fLaC-bytes", {"profile": "email"})
    kind, data, meta = ps.load("s1")
    assert kind == "flac" and data == b"fLaC-bytes"
    assert not (tmp_path / "s1.part").exists()
    assert [s for s, _ in ps.list()] == ["s1"]
    ps.delete("s1")
    assert ps.list() == []


def test_clipboard_reference():
    assert references_clipboard("reply to the email I copied")
    assert references_clipboard("summarise what's on my clipboard")
    assert references_clipboard("translate what I just copied into Spanish")
    assert not references_clipboard("make this firmer and ask for it by Friday")
    assert not references_clipboard("make this firmer")


def test_command_schema_is_strict():
    sch = command_schema()
    assert sch["required"] == ["action", "text"] and sch["additionalProperties"] is False
    assert sch["properties"]["action"]["enum"] == ["replace", "insert", "copy"]
    assert set(sch["properties"]) == {"action", "text"}


class Cfg:
    """Dotted-key settings stand-in, like myna.config.Settings.get."""

    def __init__(self, data: dict):
        self.data = data

    def get(self, key, default=None):
        cur = self.data
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur


def test_command_runs_on_groq(monkeypatch):
    """Command mode on the free Groq engine: strict JSON in, a cleaned CommandResult out, never a Claude call."""
    s = Cfg({"cleanup": {"engine": "groq"}, "command": {"groq_model": "openai/gpt-oss-120b", "timeout_s": 5},
             "user": {"name": "Sam"}})
    cleaner = Cleaner(s, None)

    def no_claude():
        raise AssertionError("Claude was called")

    monkeypatch.setattr(cleaner, "client", no_claude)
    monkeypatch.setattr("myna.command.net.log_usage", lambda *a, **k: None)
    seen = {}

    def fake_chat(system, user, model, max_tokens, timeout, schema=None, effort="low"):
        seen.update(system=system, user=user, model=model, schema=schema)
        return replies.pop(0), "stop", GroqUsage({"prompt_tokens": 10, "completion_tokens": 5})

    monkeypatch.setattr("myna.cleanup.groq_chat", fake_chat)
    replies = [json.dumps({"action": "replace", "text": "Can we move it to Wednesday — after lunch?"})]
    r = Commander(s, cleaner).run("make this firmer", "maybe wednesday?", "", None, {"name": "work_chat"})
    assert r.status == "ok" and r.action == "replace" and r.text == "Can we move it to Wednesday - after lunch?"
    assert seen["schema"] == command_schema() and seen["model"] == "openai/gpt-oss-120b"
    assert "Sam" in seen["system"] and "{speaker}" not in seen["system"] and "{shared_rules}" not in seen["system"]
    assert "<selection>\nmaybe wednesday?\n</selection>" in seen["user"] and "<clipboard>" not in seen["user"]
    replies[:] = [json.dumps({"action": "delete_everything", "text": "x"})]
    assert Commander(s, cleaner).run("do it", "", "", None, {}).action == "copy"  # unknown actions fall back to copy
    replies[:] = ["not json"]
    assert Commander(s, cleaner).run("do it", "", "", None, {}).reason == "bad_json"


def test_profiles_match_real_process_names():
    pr = Profiles()
    def m(proc, title=""):
        return pr.match(TargetContext(process=proc, title=title))["name"]
    assert m("outlook.exe") == "email" and m("olk.exe") == "email"
    assert m("chrome.exe", "Mail - Alex Rivera - Outlook") == "email"
    assert m("ms-teams.exe") == "work_chat"
    assert m("claude.exe") == "prompt" and m("windowsterminal.exe") == "prompt"
    assert m("chrome.exe", "Claude") == "prompt"
    assert m("obsidian.exe") == "notes" and m("powerpnt.exe") == "slides" and m("excel.exe") == "sheet"
    assert m("signal.exe") == "personal_chat" and m("whatsapp.root.exe") == "personal_chat"
    assert m("chrome.exe", "Google Search") == "general" and m("notepad.exe") == "general"


def test_hallucination_guard():
    j = {"text": " Thank you.", "segments": [{"text": " Thank you.", "no_speech_prob": 0.2, "avg_logprob": -0.3}]}
    assert filter_result(j, 1.2)[0] == ""
    assert filter_result(j, 4.0)[0] == "Thank you."
    j2 = {"segments": [{"text": " hello", "no_speech_prob": 0.1, "avg_logprob": -0.2},
                       {"text": " Thanks for watching!", "no_speech_prob": 0.9, "avg_logprob": -1.4}]}
    text, dropped, _ = filter_result(j2, 6.0)
    assert text == "hello" and dropped == 1


def test_resampler_and_flac_round_trip():
    t = np.arange(48000) / 48000.0
    x = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    rs = Resampler(48000)
    y = np.concatenate([rs.process(x[i:i + 480]) for i in range(0, len(x), 480)])
    assert abs(len(y) - 16000) <= 2
    spec = np.abs(np.fft.rfft(y[:16000]))
    assert abs(np.argmax(spec) - 440) <= 2
    pcm = (y * 32767).astype(np.int16)
    back = decode_audio(encode_flac(pcm))
    assert np.array_equal(back[:len(pcm)], pcm[:len(back)])
    y44 = Resampler(44100).process(np.zeros(44100, np.float32))
    assert abs(len(y44) - 16000) <= 2


def test_vad_bounds_trim_silence():
    sil = np.zeros(SR, np.int16)
    rng = np.random.default_rng(0)
    t = np.arange(SR) / SR
    voice = (6000 * np.sin(2 * np.pi * 180 * t) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t)) + rng.normal(0, 300, SR)).astype(np.int16)
    pcm = np.concatenate([sil, voice, sil])
    flags = vad_frames(pcm)
    b = speech_bounds(flags)
    assert b is not None and 0.6 * SR < b[0] < 1.1 * SR and 1.9 * SR < b[1] < 2.5 * SR


def test_recorder_chunk_cut_logic():
    class S:
        def get(self, k, d=None):
            return {"recording.chunk_after_s": 1, "recording.chunk_pause_ms": 400, "recording.preroll_ms": 0}.get(k, d)
    r = Recorder(S())
    r.vad.frame = lambda fr: float(np.abs(fr.astype(np.float32)).mean()) > 1000  # deterministic stand-in
    cap = r.start("c1")
    rng = np.random.default_rng(1)
    t = np.arange(SR) / SR
    voice = (6000 * np.sin(2 * np.pi * 180 * t) + rng.normal(0, 300, SR)).astype(np.int16)
    for chunk in (voice, voice, np.zeros(SR // 2, np.int16), voice):
        for i in range(0, len(chunk), 160):
            r._append(cap, chunk[i:i + 160])
    cuts = []
    while not r.chunks.empty():
        cuts.append(r.chunks.get())
    assert len(cuts) == 1 and cuts[0][0] == "c1" and 2.0 * SR < cuts[0][2] < 2.5 * SR
    assert cap.speech_ms > 2000
