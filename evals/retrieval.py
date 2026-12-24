"""Retrieval eval: recall@20 and MRR for the keyword leg, the vector leg and
both fused, on the questions that have an answer in the corpus. No LLM.

    python evals/retrieval.py --split dev
    python evals/retrieval.py --split dev --code ../blackbox-before   # another checkout

`--code` measures the blackbox package in that directory against the same
database and questions. Time windows come from that package's own parser, except
in the "true window" row, which is given the window a person would mean.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
K = 20
MODES = ("keyword", "vector", "hybrid", "hybrid, true window")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--split", choices=["dev", "test"], required=True)
    parser.add_argument("--code", type=Path, default=ROOT, help="checkout to measure")
    parser.add_argument("--name", default="after", help="label for this run")
    parser.add_argument("--final", action="store_true", help="required to read the test split")
    return parser.parse_args()


def windows(question: str, now: float) -> tuple[float, float]:
    from blackbox import llm
    if hasattr(llm, "extract_window"):
        w = llm.extract_window(question, None, now)
        return w.start, w.end
    hours, _ = llm.extract_hours_back(question, None)  # before Phase 1
    return now - hours * 3600, now


def measure(cases: list[dict], corpus) -> list[dict]:
    from blackbox.api.server import _fts_or
    from blackbox.pipeline.embedder import QUERY_PREFIX, embed_texts
    from blackbox.store import VectorStore
    from evals.common import DIM, stored_corpus

    embed_texts([QUERY_PREFIX + "warm up"], DIM)
    stores = {now: VectorStore(stored_corpus(corpus, now), dim=DIM)
              for now in {c["input"]["now"] for c in cases}}
    rows = []
    for case in cases:
        question, now = case["input"]["question"], case["input"]["now"]
        meta, relevant = case["meta"], set(case["meta"]["relevant_ids"])
        for mode in MODES:
            started = time.perf_counter()
            # Until `now`, not None, so the older code gets the same events.
            since, until = meta["window"] if "true" in mode else windows(question, now)
            emb = None if mode == "keyword" else embed_texts([QUERY_PREFIX + question], DIM)[0]
            words = None if mode == "vector" else _fts_or(question)
            hits = asyncio.run(stores[now].search(emb, words, since=since, until=until, k=K))
            elapsed = time.perf_counter() - started
            ranks = [r for r, h in enumerate(hits, 1) if h["id"] in relevant]
            rows.append({
                "id": case["id"], "category": case["category"], "kind": meta["kind"],
                "incident": meta["incident"], "lookalikes": meta["lookalikes"], "mode": mode,
                "recall": len(ranks) / len(relevant), "rr": 1 / ranks[0] if ranks else 0.0,
                "hits": len(hits), "ms": round(1000 * elapsed, 1)})
    return rows


def summary(rows: list[dict]) -> str:
    from evals.common import bootstrap, percentile

    def mean(key):
        return lambda rs: sum(r[key] for r in rs) / len(rs)

    lines = [f"{'mode':<21}{'n':>4}  {'recall@20 (95% interval)':<28}{'MRR (95% interval)':<28}"
             f"{'p50 ms':>7}{'p95 ms':>8}"]
    for mode in MODES:
        rs = [r for r in rows if r["mode"] == mode]
        cells = []
        for key in ("recall", "rr"):
            low, high = bootstrap(rs, mean(key))
            cells.append(f"{mean(key)(rs):.3f} ({low:.3f} to {high:.3f})")
        ms = [r["ms"] for r in rs]
        lines.append(f"{mode:<21}{len(rs):>4}  {cells[0]:<28}{cells[1]:<28}"
                     f"{percentile(ms, .5):>7.0f}{percentile(ms, .95):>8.0f}")
    return "\n".join(lines)


def main() -> int:
    args = parse_args()
    if args.split == "test" and not args.final:
        raise SystemExit("The test split is read once, at the end. Pass --final if this is that run.")
    # The measured checkout must win over ours for `blackbox`, and ours for `evals`.
    sys.path[:0] = [str(args.code.resolve()), str(ROOT)]
    import blackbox
    assert Path(blackbox.__file__).is_relative_to(args.code.resolve()), blackbox.__file__

    from evals.common import RESULTS, load_cases, machine, require_model
    from evals.corpus import build
    require_model()
    corpus = build()
    manifest = json.loads((ROOT / "evals/cases/manifest.json").read_text())
    assert corpus.sha256() == manifest["corpus_sha256"], "run evals/build_cases.py"
    cases = [c for c in load_cases(args.split) if c["meta"]["relevant_ids"]]
    out = RESULTS / f"retrieval-{args.split}-{args.name}.jsonl"
    if args.split == "test" and out.exists():
        raise SystemExit(f"{out} exists: the test split has already been read for this run")

    rows = measure(cases, corpus)
    commit = subprocess.run(["git", "-C", str(args.code), "describe", "--always", "--dirty"],
                            capture_output=True, text=True).stdout.strip()
    RESULTS.mkdir(exist_ok=True)
    header = {"run": args.name, "split": args.split, "code": commit, **machine()}
    out.write_text("".join(json.dumps(r) + "\n" for r in [header, *rows]))
    print(f"{args.name}: blackbox at {commit}, {args.split} split, {header['cpu']}, "
          f"{header['cores']} cores")
    print(summary(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
