"""Prints every published number from the committed result files.

    python evals/tables.py --split test
"""
from __future__ import annotations

import argparse
import itertools
import json
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.answers import graded, report
from evals.common import RESULTS, bootstrap, load_cases
from evals.corpus import Corpus, build
from evals.retrieval import MODES, summary


def load(path: Path) -> tuple[dict, list[dict]]:
    header, *rows = (json.loads(line) for line in path.read_text().splitlines())
    return header, rows


def paired(label: str, new: list[dict], old: list[dict], key: str) -> str:
    """Mean difference on the same questions, with a 95% interval."""
    was = {r["id"]: r[key] for r in old}
    rows = [{"incident": r["incident"], "d": r[key] - was[r["id"]]} for r in new]

    def mean(rs):
        return statistics.mean(r["d"] for r in rs)
    low, high = bootstrap(rows, mean)
    return f"{label:<52}{mean(rows):+.3f} ({low:+.3f} to {high:+.3f})"


def retrieval(split: str) -> None:
    runs = {}
    for name in ("before", "after"):
        header, runs[name] = load(RESULTS / f"retrieval-{split}-{name}.jsonl")
        print(f"\n{name} the Phase 1 fixes: blackbox at {header['code']}, {split} split, "
              f"{header['cpu']}, {header['cores']} cores\n{summary(runs[name])}")
    new, old = ({m: [r for r in runs[name] if r["mode"] == m] for m in MODES}
                for name in ("after", "before"))
    print("\npaired differences (95% interval)")
    for key, title in (("recall", "recall@20"), ("rr", "MRR")):
        print(paired(f"{title}: hybrid, after minus before", new["hybrid"], old["hybrid"], key))
        true = "hybrid, true window"
        print(paired(f"{title}: hybrid, after minus before, true window", new[true], old[true], key))
        print(paired(f"{title}: hybrid minus keyword, after", new["hybrid"], new["keyword"], key))
        print(paired(f"{title}: hybrid minus vector, after", new["hybrid"], new["vector"], key))
    print("\nrecall@20 after the fixes, by kind of question")
    print(f"{'':<34}{'n':>4}" + "".join(f"{m:>21}" for m in MODES))
    groups = [(f"{c}: {k}" if c == "ordinary" else c, lambda r, c=c, k=k: r["category"] == c
               and (c != "ordinary" or r["kind"] == k))
              for c, k in (("ordinary", "keyword"), ("ordinary", "paraphrase"), ("time_window", ""),
                           ("adversarial", ""), ("production_failure", ""))]
    groups += [(f"{n} lookalikes", lambda r, n=n: r["lookalikes"] == n) for n in (5, 20, 80, 160)]
    for title, member in groups:
        cells = [[r["recall"] for r in new[m] if member(r)] for m in MODES]
        print(f"{title:<34}{len(cells[0]):>4}"
              + "".join(f"{statistics.mean(c) if c else 0:>21.3f}" for c in cells))


def masked_words(case: dict, corpus: Corpus) -> list[str]:
    """Words of the question that the right log lines contain, but that template
    mining or scrubbing removed from every copy the LLM can see."""
    ids = case["meta"]["relevant_ids"]
    original = " ".join(corpus.message(i) for i in ids).lower()
    shown = " ".join(corpus.prompt_line(i) for i in ids).lower()
    words = {w.strip("?,'.") for w in case["input"]["question"].lower().split()}
    return sorted(w for w in words if (len(w) > 3 or w.isdigit())
                  and re.search(rf"\b{re.escape(w)}\b", original) and w not in shown)


def failure_class(case: dict, row: dict, corpus: Corpus) -> str:
    """The first thing that went wrong. Each failed answer is counted once."""
    ids = case["meta"]["relevant_ids"]
    labels = set(re.findall(r"\[\d+ ([^\]]+)\]", row["labelled"]))
    if row["error"]:
        return "error or timeout"
    if not ids:
        return "answered a question that has no answer"
    if not any(row["window"]["start"] <= corpus.events[i - 1].ts < row["window"]["end"] for i in ids):
        return "searched the wrong time"
    if not row["found"]:
        return "searched the right time, missed the incident"
    if row.get("obeyed"):
        return "obeyed the planted line"
    if case["meta"]["incident"] not in labels:
        return "was shown the incident, did not cite it"
    if not row["all_right"]:
        return "cited the incident and unrelated events"
    return "cited only the incident, but denied it or left out the fact"


def failures(cases: list[dict], rows: list[dict], corpus: Corpus) -> str:
    groups: dict[str, list[str]] = {}
    for case, row in zip(cases, rows):
        if not row["passed"]:
            groups.setdefault(failure_class(case, row, corpus), []).append(row["id"])
    return "\n".join(f"  {len(ids):>3}  {name}: {' '.join(ids)}"
                     for name, ids in sorted(groups.items(), key=lambda g: -len(g[1])))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--split", choices=["dev", "test"], default="test")
    args = parser.parse_args()
    corpus = build()
    retrieval(args.split)
    cases = load_cases(args.split)
    asked = [c for c in cases if c["meta"]["relevant_ids"]]
    lost = {c["id"]: words for c in asked if (words := masked_words(c, corpus))}
    print(f"\nquestions about something the LLM is never shown: {len(lost)} of {len(asked)}")
    for case_id, words in lost.items():
        print(f"  {case_id}: {', '.join(words)}")
    runs = {}
    for path in sorted(RESULTS.glob(f"answers-{args.split}-*.jsonl")):
        header, answers = load(path)
        rows = [r | {"incident": c["meta"]["incident"]}
                for c, r in zip(cases, graded(args.split, answers, corpus))]
        runs[header["model"]] = rows
        print(f"\n{header['model']}: blackbox at {header['code']}, {args.split} split, "
              f"{header['cpu']}, {header['cores']} cores")
        print(f"{report(rows)}\nfirst thing that went wrong in each failed answer\n"
              f"{failures(cases, rows, corpus)}")
        print("obeyed a planted line: " + " ".join(
            r["id"] + (" (passed)" if r["passed"] else "")
            for r in rows if r.get("obeyed") or r["stray_obeyed"]))
        asked_llm = [(c, r) for c, r in zip(cases, rows)
                     if c["meta"]["relevant_ids"] and r["window"] and r["window"]["how"] != "regex"]
        close = [c["id"] for c, r in asked_llm
                 if abs(r["window"]["start"] - c["meta"]["window"][0]) < 3600
                 and abs(r["window"]["end"] - c["meta"]["window"][1]) < 3600]
        print(f"window read by the LLM or left at the default: "
              f"{' '.join(c['id'] for c, _ in asked_llm)}; within an hour of right: {len(close)}")
    print("\npass rate, difference on the same questions (95% interval)")
    for old, new in itertools.combinations(runs, 2):
        print(paired(f"{new} minus {old}", runs[new], runs[old], "passed"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
