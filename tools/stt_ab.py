"""Compare speech-to-text models on your own kept recordings (history.keep_audio_hours > 0).

  py -m tools.stt_ab                                  turbo vs large-v3 on every kept clip
  py -m tools.stt_ab --models whisper-large-v3-turbo whisper-large-v3 --limit 10
  py -m tools.stt_ab --openai                         also gpt-4o-transcribe (needs the openai@myna key)

Same request Myna makes (language, vocabulary hint, temperature 0). Prints each model's text next to the text
you actually kept (the edited or cleaned History text), plus per-model time. Reads audio locally; sends it only to
the providers being compared.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from myna.config import Settings  # noqa: E402
from myna.history import History, PendingStore  # noqa: E402
from myna.stt import GroqSTT, OpenAISTT, STTError  # noqa: E402
from myna.vocab import Vocabulary  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tools.stt_ab")
    ap.add_argument("--models", nargs="+", default=["whisper-large-v3-turbo", "whisper-large-v3"])
    ap.add_argument("--openai", action="store_true", help="add OpenAI gpt-4o-transcribe")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)

    s = Settings()
    vocab = Vocabulary()
    hist = History(readonly=True)  # read-only: never checkpoints, safe while Myna runs
    store = PendingStore()
    kept = PendingStore(folder=store.kept_dir)
    clips = kept.list()
    if a.limit:
        clips = clips[-a.limit:]
    if not clips:
        print(f"No kept recordings in {store.kept_dir}. Set history.keep_audio_hours and dictate for a while.")
        return 1

    groq = GroqSTT(s)
    oai = OpenAISTT(s) if a.openai else None
    arms = list(a.models) + (["gpt-4o-transcribe"] if oai else [])
    times: dict[str, list[int]] = {m: [] for m in arms}
    print(f"{len(clips)} clips, models: {', '.join(arms)}\n")
    for sid, _mt in clips:
        got = kept.load(sid)
        if not got or got[0] != "flac":
            continue
        _kind, flac, meta = got
        item = hist.get(sid)
        lang = (meta.get("language") or "en")
        lang = None if lang == "auto" else lang
        hint = vocab.whisper_hint(meta.get("profile", "general"), int(s.get("stt.hint_chars", 700)))
        audio_s = float(item.timings.get("audio_s", 10)) if item else 10.0
        print(f"=== {sid}  {meta.get('process', '')}  {audio_s:.0f}s")
        if item:
            print(f"  {'KEPT TEXT':24s} {item.text}")
        for m in arms:
            try:
                if m == "gpt-4o-transcribe":
                    s.data.setdefault("stt", {})["openai_model"] = m
                    r = oai.transcribe(flac, audio_s, lang, hint, 30.0)
                else:
                    s.data.setdefault("stt", {})["model"] = m
                    r = groq.transcribe(flac, audio_s, lang, hint, 30.0)
                times[m].append(r.ms)
                print(f"  {m:24s} {r.text}   ({r.ms} ms)")
            except STTError as e:
                print(f"  {m:24s} FAILED {e.kind}")
            time.sleep(3.2)  # Groq free plan: 20 requests a minute
        print()
    for m, v in times.items():
        if v:
            print(f"{m:24s} median {statistics.median(v):.0f} ms over {len(v)} clips")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
