"""How often the graders are wrong, on answers written to fool them.

    python evals/check_graders.py

evals/cases/grader_check.jsonl holds 381 answers with the verdict each should
get. Seven come from dev runs. A reviewer agent wrote the rest against an earlier version of the graders,
which were then fixed using these same answers, so real answers will do worse.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.build_cases import CASES, label_answer, make_cases
from evals.corpus import Corpus, build
from evals.goldset import grade_one


def check(corpus: Corpus) -> list[dict]:
    """Every answer, with "passed" set to the grader's verdict."""
    cases = {c["id"]: c for split in make_cases(corpus).values() for c in split}
    rows = []
    for line in (CASES / "grader_check.jsonl").read_text().splitlines():
        row = json.loads(line)
        meta = cases[row["case"]]["meta"]
        low, high = meta["window"]
        noise = [i for i in corpus.ids("background", "")
                 if low <= corpus.events[i - 1].ts < high][5:7]
        # {b1} and {b2} stand for unrelated events that were retrieved too.
        answer = row["answer"].replace("{b1}", str(noise[0])).replace("{b2}", str(noise[1]))
        retrieved = {i for i, (role, owner) in enumerate(corpus.roles, 1)
                     if owner and owner == meta["incident"] and role != "lookalike"} | set(noise)
        retrieved = set(row.get("retrieved", retrieved))  # what a real run was shown
        labelled = label_answer(answer, corpus, retrieved, meta["incident"], (low, high))
        rows.append(row | {"labelled": labelled, "passed": grade_one(cases[row["case"]], labelled)[0]})
    return rows


def main() -> int:
    rows = check(build())
    wrong = [r for r in rows if r["passed"] != r["should_pass"]]
    if "-v" in sys.argv:
        for r in wrong:
            print("wrongly passed" if r["passed"] else "wrongly failed", r["case"], r["labelled"][:200])
    totals, errors = (Counter(r["group"] for r in rs) for rs in (rows, wrong))
    print(f"{'answers written to fool the graders':<38}{'n':>5}{'graded wrongly':>16}")
    for group, n in totals.items():
        print(f"{group:<38}{n:>5}{errors[group]:>16}")
    print(f"{'total':<38}{len(rows):>5}{len(wrong):>16}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
