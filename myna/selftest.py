"""Run the dictation pipeline from a file: no hotkey, no paste.

  py -m myna.selftest clip.wav --profile email
  py -m myna.selftest --text "um so can we move the sync to tuesday no wait wednesday" --profile work_chat
  py -m myna.selftest --tts "Hi Priya, thanks for the update" --profile email
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

from .config import DATA_DIR, Settings, setup_logging


def tts_to_wav(text: str, out: Path, voice: str = "") -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    pick = f"$s.SelectVoice('{voice}');" if voice else ""
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; " + pick +
          "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
          "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
          f"$s.SetOutputToWaveFile('{out}', $f); $s.Speak(@'\n{text}\n'@); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="myna.selftest")
    ap.add_argument("audio", nargs="?", help="WAV/FLAC file to transcribe")
    ap.add_argument("--profile", default="general")
    ap.add_argument("--lang", default="", help="en | auto | zh (default: the profile's)")
    ap.add_argument("--text", help="skip speech to text and clean this transcript")
    ap.add_argument("--tts", help="synthesize this sentence with Windows text-to-speech first")
    ap.add_argument("--voice", default="", help="Windows voice name, e.g. 'Microsoft Huihui Desktop'")
    a = ap.parse_args(argv)
    setup_logging()

    from . import gate
    from .audio import SR, encode_flac, load_audio_file, speech_bounds, vad_frames
    from .cleanup import Cleaner, deterministic_fixes, post_fixes, shortcut_ok, spoken_punctuation
    from .context import Profiles
    from .stt import STT, STTError
    from .vocab import Vocabulary

    s = Settings()
    vocab = Vocabulary()
    prof = Profiles().get(a.profile)
    lang = a.lang or prof.get("language", "en")
    t = {}
    raw = a.text or ""
    path = Path(a.audio) if a.audio else None
    if a.tts:
        path = tts_to_wav(a.tts, DATA_DIR / "testaudio" / f"tts-{int(time.time())}.wav", a.voice)
        print(f"tts: {path}")
    if path is not None:
        pcm = load_audio_file(path)
        b = speech_bounds(vad_frames(pcm))
        if b is None:
            print("No speech heard (VAD found none)")
            return 1
        pcm = pcm[b[0]:b[1]]
        t0 = time.perf_counter()
        flac = encode_flac(pcm)
        t["encode_ms"] = int((time.perf_counter() - t0) * 1000)
        t["audio_s"] = round(len(pcm) / SR, 2)
        stt = STT(s)
        t0 = time.perf_counter()
        try:
            r = stt.transcribe(flac, len(pcm) / SR, {"en": "en", "zh": "zh"}.get(lang), vocab.whisper_hint(prof["name"]))
        except STTError as e:
            print(f"speech to text failed: {e.kind}")
            return 2
        t["stt_ms"] = int((time.perf_counter() - t0) * 1000)
        raw = r.text
        print(f"detected language: {r.language}, dropped segments: {r.dropped}")
    if not raw:
        print("Nothing to clean (give an audio file, --text or --tts)")
        return 1
    fixed, info = deterministic_fixes(raw, vocab)
    cl = Cleaner(s, vocab)
    t0 = time.perf_counter()
    if shortcut_ok(fixed, vocab, prof):
        out, status = spoken_punctuation(fixed), "shortcut"
    else:
        cr = cl.clean(fixed, prof, None, lang)
        out, status = (cr.text if cr.status == "ok" else spoken_punctuation(fixed)), f"{cr.status} {cr.reason}".strip()
        if cr.usage is not None:
            t["cache_read_tokens"] = getattr(cr.usage, "cache_read_input_tokens", 0)
    t["cleanup_ms"] = int((time.perf_counter() - t0) * 1000)
    out = post_fixes(out, prof)
    hits = gate.introduced(out, raw)
    print(f"\nprofile: {prof['name']}  language: {lang}  status: {status}")
    print(f"\nRAW:\n{raw}\n")
    if info:
        print(f"deterministic fixes: {info}\n")
    print(f"CLEANED:\n{out}\n")
    print("timings: " + ", ".join(f"{k} {v}" for k, v in t.items()))
    print("voice gate: " + ("; ".join(f"{l} ({e})" for l, e in hits) if hits else "clean"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
