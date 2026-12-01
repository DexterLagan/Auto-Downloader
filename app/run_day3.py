"""Day 3: run the 20 cases against a model in dry-run mode (choose a link, do not download).

Usage:  runtime\\python\\python.exe -m app.run_day3 <model.gguf> <label>
Results are written to results/day3-<label>.json
"""
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from .chooser import find_file
from .day3_cases import CASES
from .fetcher import Session
from .llm import LlamaServer
from .config import REPO_ROOT


def main(model_file, label, only=None):
    (REPO_ROOT / "data").mkdir(exist_ok=True)
    (REPO_ROOT / "results").mkdir(exist_ok=True)
    rows, t_all = [], time.time()
    with LlamaServer(model_file) as llm:
        for i, (title, start, expected) in enumerate(CASES, 1):
            if only and i not in only:
                continue
            domain = urlparse(start).hostname
            s = Session([domain])
            try:
                out = find_file(llm, s, title, start)
                got = out.link.filename if out.link else None
                ok = (got == expected) if expected else (out.result == "give_up")
                row = {"n": i, "title": title, "expected": expected, "got": got, "result": out.result, "ok": ok,
                       "steps": len(out.steps), "seconds": round(out.seconds, 1),
                       "prompt_tokens": out.prompt_tokens, "completion_tokens": out.completion_tokens,
                       "blocked": len(s.allow.blocked_log), "trace": out.steps}
            except Exception as e:  # keep going; an error is a miss
                row = {"n": i, "title": title, "expected": expected, "got": None, "ok": False, "error": repr(e)}
            finally:
                s.close()
            rows.append(row)
            print(f"{i:2} {'OK ' if row['ok'] else 'MISS'} {title[:42]:42} -> {row.get('got')}  "
                  f"({row.get('steps')} steps, {row.get('seconds')} s)", flush=True)
    hits = sum(r["ok"] for r in rows)
    first, held = [r for r in rows if r["n"] <= 20], [r for r in rows if r["n"] > 20]
    print(f"first 20: {sum(r['ok'] for r in first)}/{len(first)}   held-out: {sum(r['ok'] for r in held)}/{len(held)}")
    summary = {"model": model_file, "label": label, "hits": hits, "total": len(rows),
               "first20": [sum(r["ok"] for r in first), len(first)], "heldout": [sum(r["ok"] for r in held), len(held)],
               "wall_seconds": round(time.time() - t_all), "model_seconds": round(sum(r.get("seconds", 0) for r in rows)),
               "rows": rows}
    Path(REPO_ROOT / "results" / f"day3-{label}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\n{label}: {hits}/{len(rows)} correct, {summary['wall_seconds']} s wall")


if __name__ == "__main__":
    only = {int(x) for x in sys.argv[3].split(",")} if len(sys.argv) > 3 else None
    main(sys.argv[1], sys.argv[2], only)
