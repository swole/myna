"""Prompt-echo guard: Whisper copying vocabulary names out of its prompt onto soft, trailing or silent audio.

Modelled on two real dictations into an AI chat app (prompt profile, a long name hint); the names here are
invented stand-ins with the same shape:
- 31 s, chunked. The speaker said "...once I mark it off, just please note that it's" and the transcript ended
  "...just please K'Plodapa, Nangu, Jardim, M.A. I know that it's". Replaying the first chunk with the hint
  gave "...just please K'Arm, Bapak, Nus, Pimpa, Nus, Pimpa, Nus." (and once "Akulab Marchetta, Mijra, Tali, ...");
  without it "...just please um". no_speech_prob was 0.000 on the bad segment every time.
- 15 s of near-silence. The transcript was 40 looping names ("Pagant, RDN, Wajib, ..., Jaj, Batsch, Jaj,
  Batsch"); without the hint Whisper gives its stock phantom "Thank you."
"""
from types import SimpleNamespace

import numpy as np

from myna.audio import FRAME, SR, is_silent
from myna.stt import STT, STTError, STTResult, find_echo, repair_echo

HINT = "Priya, Jordan, Maya, K'Ploy, Nok, Fah, K'Arm, Pim, Toey, Leo Marchetti, Build, Measure, Learn"
HEAD = ("Can you mark it as done if I tick it off? Because there's a lot of stuff here that you don't have the "
        "context on. You don't know it's done. But once I mark it off, just please")
PLAIN = ("can you mark it as done if i tick it off because there's a lot of stuff here that you don't have the "
         "context on you don't know it's done but once i mark it off just please um")
RAW_SOFT = HEAD + " K'Plodapa, Nangu, Jardim, M.A. I know that it's"
REPLAY_A = HEAD + " K'Arm, Bapak, Nus, Pimpa, Nus, Pimpa, Nus, Pimpa, Nus."
REPLAY_B = HEAD + " Akulab Marchetta, Mijra, Tali, Mijra, Tali, Mijre, Tama, Jawa, Tali, Mifaz, Ski, Nabi, Taji, Tali."
RAW_SILENT = ("Pagant, RDN, Wajib, Kouns, Jatka, Jaj, Batsch, Sino, Jaj, Batsch, Jaj, Batsch, Datsa, Jaj, Batsch, "
              "Dr. Mojola, Jaj, Batsch, Jaj, Busch, Jaj. Batsch, Jaj…")


def test_finds_the_runs():
    span = find_echo(RAW_SOFT, HINT)
    assert span and RAW_SOFT[span[0]:span[1]] == "K'Plodapa, Nangu, Jardim, M.A."
    for text in (REPLAY_A, REPLAY_B, RAW_SILENT):
        assert find_echo(text, HINT), text


def test_ignores_ordinary_speech_and_unprompted_text():
    for text in [HEAD, "Yeah, I mean, I get it.", "Loop in Priya, Jordan and Maya on the QBR deck.",
                 "So, first, second, third.", "Hi P'Fah, thanks for the update."]:
        assert find_echo(text, HINT) is None, text
    assert find_echo(RAW_SOFT, "") is None and find_echo(RAW_SOFT, None) is None


def test_repair_swaps_in_what_the_unprompted_pass_heard():
    for text in (REPLAY_A, REPLAY_B):
        out, n = repair_echo(text, PLAIN)
        assert n == 1 and out == HEAD + " um", out
    out, n = repair_echo(RAW_SOFT, PLAIN + " note that it's")
    assert n == 1 and "Plodapa" not in out and "Jardim" not in out
    assert out.startswith("Can you mark it as done if I tick it off?") and out.endswith("I know that it's")


def test_repair_of_a_loop_on_silence_gives_nothing():
    assert repair_echo(RAW_SILENT, " Thank you.") == ("", 2)
    out, n = repair_echo(RAW_SILENT, "ok so the launch one is done")
    assert n and out == "ok so the launch one is done"


def test_repair_keeps_lists_the_speaker_really_said():
    said = "Can you cc Priya, Jordan, Maya, Sam on the launch thread?"
    assert repair_echo(said, "can you cc preeya jordon my uh and sam on the launch thread") == (said, 0)
    framework = "The loop is Build, Measure, Learn for next quarter."
    assert repair_echo(framework, "the loop is build measure learn for next quarter") == (framework, 0)
    days = "Okay, Monday, Tuesday, Wednesday all work."
    assert repair_echo(days, "okay monday tuesday wednesday all work") == (days, 0)
    thai = "K'Ploy, K'Arm, Toey."  # all of it a list: kept when the plain pass hears the names too
    assert repair_echo(thai, "khun ploy khun arm toey") == (thai, 0)


class FakeProvider:
    def __init__(self, prompted: str, plain):
        self.prompted, self.plain, self.calls = prompted, plain, []

    def transcribe(self, flac, audio_s, language, prompt, timeout):
        self.calls.append(prompt)
        if prompt is None:
            if isinstance(self.plain, Exception):
                raise self.plain
            return STTResult(self.plain, "en", audio_s, "fake")
        return STTResult(self.prompted, "en", audio_s, "fake")


def stt_with(provider, **settings):
    stt = STT.__new__(STT)
    stt.s = SimpleNamespace(get=lambda k, d=None: settings.get(k, d))
    stt.groq = provider
    return stt


def test_transcribe_repairs_an_echoed_chunk(monkeypatch):
    monkeypatch.setattr("myna.stt.net.log_usage", lambda *a, **k: None)
    fake = FakeProvider(REPLAY_A, PLAIN)
    res = stt_with(fake).transcribe(b"", 29.9, "en", HINT)
    assert res.text == HEAD + " um" and res.dropped == 1
    assert fake.calls == [HINT, None]
    fake = FakeProvider(RAW_SILENT, "Thank you.")
    assert stt_with(fake).transcribe(b"", 15.4, "en", HINT).text == ""


def test_transcribe_skips_the_check_on_clean_text_and_when_off(monkeypatch):
    monkeypatch.setattr("myna.stt.net.log_usage", lambda *a, **k: None)
    fake = FakeProvider(HEAD, PLAIN)
    assert stt_with(fake).transcribe(b"", 29.9, "en", HINT).text == HEAD
    assert fake.calls == [HINT]  # no second call
    fake = FakeProvider(REPLAY_A, PLAIN)
    assert stt_with(fake, **{"stt.echo_guard": False}).transcribe(b"", 29.9, "en", HINT).text == REPLAY_A


def test_dead_mic_is_silent_but_one_soft_word_is_not():
    rng = np.random.default_rng(0)
    dead = rng.integers(-2, 3, 15 * SR).astype(np.int16)  # the near-silent clip: +/-1 flicker, loudest 100 ms at 13 RMS
    dead[5 * SR:5 * SR + 800] = rng.integers(-40, 41, 800)
    assert is_silent(dead) and is_silent(np.zeros(0, np.int16)) and is_silent(np.zeros(500, np.int16))
    word = dead.copy()
    t = np.arange(int(0.25 * SR)) / SR
    word[9 * SR:9 * SR + len(t)] = (300 * np.sin(2 * np.pi * 180 * t)).astype(np.int16)  # a quiet "yes"
    assert not is_silent(word)


class ProcessStub:
    """Just enough of Myna for _process: a capture in, the STT call (if any) and the result out."""

    def __init__(self, pcm, settings=None):
        from myna.app import Myna
        self.process = Myna._process.__get__(self)
        self._whisper_lang = Myna._whisper_lang
        cfg = settings or {}
        self.s = SimpleNamespace(get=lambda k, d=None: cfg.get(k, d))
        self.pending = SimpleNamespace(finalize=lambda *a: None)
        self.vocab = SimpleNamespace(whisper_hint=lambda *a: HINT)
        self.calls = []
        self.stt = SimpleNamespace(transcribe=lambda flac, s, lang, hint: self.calls.append(s) or STTResult("Hello there.", "en"))
        self.finished = None
        vad = [True] * (len(pcm) // FRAME)
        self.cap = SimpleNamespace(pcm=lambda: pcm, cut_at=0, vad=vad)

    def _meta(self, sess):
        return {}

    def _finish_text(self, sess, raw, detected, t):
        self.finished = (raw, detected)
        return SimpleNamespace(status="ok", text=raw)

    def run(self):
        sess = SimpleNamespace(cap=self.cap, chunk_futs=[], language="en", profile={"name": "prompt"}, sid="x")
        return self.process(sess)


def test_process_skips_stt_on_a_dead_mic():
    dead = np.random.default_rng(1).integers(-2, 3, 15 * SR).astype(np.int16)
    st = ProcessStub(dead)
    assert st.run().status == "empty" and st.calls == []
    t = np.arange(2 * SR) / SR
    st = ProcessStub((600 * np.sin(2 * np.pi * 200 * t)).astype(np.int16))
    assert st.run().status == "ok" and len(st.calls) == 1 and st.finished == ("Hello there.", "en")
    st = ProcessStub(dead, {"stt.silence_rms": 0})  # off
    st.run()
    assert len(st.calls) == 1


def test_transcribe_keeps_text_when_the_check_call_fails(monkeypatch):
    monkeypatch.setattr("myna.stt.net.log_usage", lambda *a, **k: None)
    fake = FakeProvider(REPLAY_A, STTError("rate_limit"))
    assert stt_with(fake).transcribe(b"", 29.9, "en", HINT).text == REPLAY_A
