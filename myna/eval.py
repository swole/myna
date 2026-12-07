"""Eval runner: py -m myna.eval [--no-judge] [--only ID] [--dictation-only | --command-only]

Deterministic checks first, then an Opus judge (faithful, voice 1-5, format). Prints the estimated cost
before any paid call, a results table, and the pass rates. Results also land in %LOCALAPPDATA%\\Myna\\evals.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from .config import DATA_DIR, EVALS_DIR, PROMPTS_DIR, Settings, get_key, setup_logging

NAME_CASES = {"names-core", "names-company", "names-multiword", "names-forced", "thai-honorific", "japanese-honorific",
              "own-name"}
JUDGE_SCHEMA = {"type": "object", "properties": {"faithful": {"type": "boolean"}, "voice": {"type": "integer"},
                                                 "format_ok": {"type": "boolean"}, "extra": {"type": "boolean"},
                                                 "reason": {"type": "string"}},
                "required": ["faithful", "voice", "format_ok", "extra", "reason"], "additionalProperties": False}


def load(path) -> list[dict]:
    out = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
    except FileNotFoundError:
        pass
    return out


def _absent(token: str, text: str) -> bool:
    if re.fullmatch(r"[A-Za-z]+", token):
        return not re.search(rf"\b{re.escape(token)}\b", text, re.I)
    return token not in text


def single_newline_ok(text: str) -> bool:
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.split("\n")
        if len(lines) > 1 and not all(re.match(r"\s*(?:[-*•]|\d+[.)])\s", ln) for ln in lines[1:]):
            return False
    return True


def checks(case: dict, out: str) -> list[str]:
    fails = []
    for tok in case.get("must_contain", []):
        if tok not in out:
            fails.append(f"missing {tok!r}")
    if case.get("must_contain_any") and not any(t in out for t in case["must_contain_any"]):
        fails.append(f"none of {case['must_contain_any']}")
    for tok in case.get("must_not_contain", []):
        if not _absent(tok, out):
            fails.append(f"has {tok!r}")
    if "must_not_end_with" in case and out.endswith(case["must_not_end_with"]):
        fails.append(f"ends with {case['must_not_end_with']!r}")
    if "exact" in case and out.strip() != case["exact"]:
        fails.append(f"not exactly {case['exact']!r}")
    if case.get("check") == "no_single_newline_in_paragraph" and not single_newline_ok(out):
        fails.append("line break inside a paragraph")
    if "—" in out or re.search(r"(?<= )--(?= )", out):
        fails.append("em dash")
    if case.get("profile") == "prompt":
        filler = r"\b(?:um|uh|like|okay so|so)\b"
        core = re.sub(filler, "", case.get("raw", ""), flags=re.I)
        if len(out) < 0.6 * len(core):
            fails.append("faithful profile lost too much text")
    return fails


def estimate(cases: list, cmd_cases: list, judge: bool, sys_tokens: int) -> tuple[float, float]:
    from .cleanup import est_tokens
    n = len(cases)
    per = sum(est_tokens(c.get("raw", "")) for c in cases)
    haiku = (sys_tokens * 0.125 + sys_tokens * n * 0.01 + (per + 120 * n) * 0.10 + per * 1.3 * 0.50) / 1e6
    opus_cmd = (len(cmd_cases) * (sys_tokens * 0.2 + 600 * 4.0 + 300 * 20.0) + sys_tokens * 5.0) / 1e6
    judge_cost = (n * (900 * 4.0 + 150 * 20.0)) / 1e6 if judge else 0.0
    return haiku + opus_cmd, judge_cost


def run_dictation(case, ctx):
    from .cleanup import deterministic_fixes, post_fixes, shortcut_ok, spoken_punctuation
    prof = ctx.profiles.get(case.get("profile", "general"))
    lang = case.get("lang") or prof.get("language", "en")
    fixed, _ = deterministic_fixes(case["raw"], ctx.vocab)
    t0 = time.perf_counter()
    if shortcut_ok(fixed, ctx.vocab, prof):
        out, status = spoken_punctuation(fixed), "shortcut"
    else:
        cr = ctx.cleaner.clean(fixed, prof, None, lang)
        out, status = (cr.text, "ok") if cr.status == "ok" else (spoken_punctuation(fixed), f"raw:{cr.reason}")
    return post_fixes(out, prof), status, int((time.perf_counter() - t0) * 1000)


def run_command(case, ctx):
    from .cleanup import deterministic_fixes
    instr, _ = deterministic_fixes(case["instruction"], ctx.vocab)
    prof = ctx.profiles.get(case.get("profile", "general"))
    t0 = time.perf_counter()
    r = ctx.commander.run(instr, case.get("selection", ""), "", None, prof)
    ms = int((time.perf_counter() - t0) * 1000)
    if r.status != "ok":
        return {"action": "error", "text": r.reason}, ms
    return {"action": r.action, "text": r.text}, ms


def command_checks(case: dict, res: dict) -> list[str]:
    fails = []
    if res["action"] != case.get("expect_action", res["action"]):
        fails.append(f"action {res['action']} (wanted {case['expect_action']})")
    out = res.get("text") or ""
    for tok in case.get("must_contain", []):
        if tok not in out:
            fails.append(f"missing {tok!r}")
    if case.get("must_contain_any") and not any(t in out for t in case["must_contain_any"]):
        fails.append(f"none of {case['must_contain_any']}")
    for tok in case.get("must_not_contain", []):
        if not _absent(tok, out):
            fails.append(f"has {tok!r}")
    if "—" in out:
        fails.append("em dash")
    return fails


def judge(case: dict, out: str, ctx) -> dict | None:
    cl = ctx.cleaner.client()
    if cl is None:
        return None
    sysmsg = (PROMPTS_DIR / "judge_system.md").read_text(encoding="utf-8")
    extra = case.get("judge") or (f"The output should match this edited version closely: {case['expected']}" if case.get("expected") else "")
    user = f"<profile>{case.get('profile', 'general')}</profile>\n<raw>\n{case.get('raw', '')}\n</raw>\n<output>\n{out}\n</output>"
    if extra:
        user += f"\n<check>{extra}</check>"
    try:
        r = cl.with_options(timeout=60.0, max_retries=2).beta.messages.create(
            model="claude-opus-5-5", max_tokens=1500, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            system=[{"type": "text", "text": sysmsg, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}})
        from . import net
        net.log_usage("judge", "claude-opus-5-5", r.usage)
        if r.stop_reason in ("refusal", "max_tokens"):
            return None
        return json.loads("".join(b.text for b in r.content if getattr(b, "type", "") == "text"))
    except Exception as e:
        print(f"  judge failed on {case['id']}: {type(e).__name__}")
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="myna.eval")
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--only", help="run one case id")
    ap.add_argument("--dictation-only", action="store_true")
    ap.add_argument("--command-only", action="store_true")
    a = ap.parse_args(argv)
    setup_logging()
    if not get_key("anthropic"):
        print("No Anthropic key: add one in Myna > Settings > Keys, then run again.")
        return 2
    from .cleanup import Cleaner, est_tokens
    from .command import Commander
    from .context import Profiles
    from .vocab import Vocabulary
    s = Settings()
    vocab = Vocabulary()
    cleaner = Cleaner(s, vocab)
    ctx = SimpleNamespace(s=s, vocab=vocab, cleaner=cleaner, profiles=Profiles(),
                          commander=Commander(s, cleaner))
    cases = [] if a.command_only else load(EVALS_DIR / "cases.jsonl")
    cmd_cases = [] if a.dictation_only else load(EVALS_DIR / "command_cases.jsonl")
    if a.only:
        cases = [c for c in cases if c["id"] == a.only]
        cmd_cases = [c for c in cmd_cases if c["id"] == a.only]
    run_cost, judge_cost = estimate(cases, cmd_cases, not a.no_judge, est_tokens(cleaner.system_text()))
    print(f"{len(cases)} dictation cases, {len(cmd_cases)} command cases. "
          f"Estimated cost: US${run_cost:.2f} to run" + ("" if a.no_judge else f" + US${judge_cost:.2f} for the judge"))
    rows, t0 = [], time.time()
    if cases:
        cleaner.clean("warm the cache", ctx.profiles.get("general"), None, "en")
        with ThreadPoolExecutor(4) as ex:
            outs = list(ex.map(lambda c: run_dictation(c, ctx), cases))
        for case, (out, status, ms) in zip(cases, outs):
            fails = checks(case, out)
            verdict = None if a.no_judge else judge(case, out, ctx)
            if verdict:
                if not verdict.get("faithful"):
                    fails.append("judge: not faithful")
                if not verdict.get("format_ok"):
                    fails.append("judge: format")
                if not verdict.get("extra", True):
                    fails.append("judge: check failed")
            rows.append({"id": case["id"], "kind": "dictation", "pass": not fails, "fails": fails, "status": status,
                         "ms": ms, "out": out, "judge": verdict})
    for case in cmd_cases:
        res, ms = run_command(case, ctx)
        fails = command_checks(case, res)
        rows.append({"id": case["id"], "kind": "command", "pass": not fails, "fails": fails, "status": res["action"],
                     "ms": ms, "out": res.get("text", ""), "judge": None})
    w = max([len(r["id"]) for r in rows] + [4])
    print()
    for r in rows:
        mark = "PASS" if r["pass"] else "FAIL"
        voice = f" voice {r['judge']['voice']}" if r.get("judge") else ""
        print(f"{mark}  {r['id']:<{w}}  {r['ms']:>5} ms  {r['status']:<10}{voice}  {' '.join(r['out'].split())[:70]}")
        for f in r["fails"]:
            print(f"      - {f}")
    n = len(rows)
    passed = sum(r["pass"] for r in rows)
    names = [r for r in rows if r["id"] in NAME_CASES]
    voices = [r["judge"]["voice"] for r in rows if r.get("judge")]
    print(f"\nPassed {passed}/{n} ({100 * passed / max(1, n):.0f}%). Names {sum(r['pass'] for r in names)}/{len(names)}."
          + (f" Mean voice {sum(voices) / len(voices):.1f}/5." if voices else "") + f" {time.time() - t0:.0f} s.")
    out_dir = DATA_DIR / "evals"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
