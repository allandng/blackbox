#!/usr/bin/env python3
"""A golden dataset for any model task: lint it, run it, grade it, read it.

    goldset.py lint      CASES
    goldset.py selftest  CASES
    goldset.py run       CASES --cmd "python predict.py" --out outputs.jsonl
    goldset.py grade     CASES outputs.jsonl --out results.jsonl
    goldset.py report    results.jsonl
    goldset.py compare   base-results.jsonl new-results.jsonl
    goldset.py add-failure CASES --input ... --bad-output ... --grader '{...}' --source ...
    goldset.py size      --rate 0.85 --margin 0.05

A case is one JSON object per line:

    {"id": "hp-001", "category": "happy_path", "input": "...",
     "grader": {"type": "json", "expected": {"tool": "create_event"}},
     "source": "written", "good": ["..."], "bad": ["..."]}

`run` knows nothing about models. It starts the command once per case, writes
the case input to its stdin, and takes its stdout as the output. Any model that
can be called from a script can be scored.

Grader types: exact, contains, regex, json, judge. Any grader may add `forbid`,
a list of strings that must not appear in the output. `judge` cases are not
scored here: pass verdicts in with `grade --judgments`.

Standard library only. Python 3.11+.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shlex
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from statistics import NormalDist

CATEGORIES = ("happy_path", "edge_case", "adversarial", "production_failure")
GRADERS = ("exact", "contains", "regex", "json", "judge")
Z95 = NormalDist().inv_cdf(0.975)


# ---------------------------------------------------------------- files

def read_jsonl(path: str) -> list[dict]:
    rows = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            sys.exit(f"{path}:{number}: not valid JSON ({error.msg})")
        if not isinstance(row, dict):
            sys.exit(f"{path}:{number}: each line must be a JSON object")
        row["_line"] = number
        rows.append(row)
    return rows


def write_jsonl(path: str, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps({k: v for k, v in row.items() if k != "_line"}, ensure_ascii=False) + "\n")


def text_or_file(value: str) -> str:
    """`@path` reads the file. Anything else is the text itself."""
    return Path(value[1:]).read_text(encoding="utf-8") if value.startswith("@") else value


def as_text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------- grading

def squash(text: str) -> str:
    return " ".join(text.casefold().split())


def extract_json(text: str):
    """The JSON value in a model output: the whole text, a fenced block, or the first object or array."""
    text = text.strip()
    try:
        return True, json.loads(text)
    except json.JSONDecodeError:
        pass
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        try:
            return True, json.loads(fence.group(1))
        except json.JSONDecodeError:
            pass
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char in "{[":
            try:
                return True, decoder.raw_decode(text[index:])[0]
            except json.JSONDecodeError:
                continue
    return False, None


def subset(expected, actual, path: str = "") -> str | None:
    """None when every part of `expected` is present in `actual`, else where it first differs."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return f"{path or 'value'}: expected an object"
        for key, value in expected.items():
            if key not in actual:
                return f"{path}{key}: missing"
            problem = subset(value, actual[key], f"{path}{key}.")
            if problem:
                return problem
        return None
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            return f"{path or 'value'}: expected a list of {len(expected)}"
        for index, value in enumerate(expected):
            problem = subset(value, actual[index], f"{path}{index}.")
            if problem:
                return problem
        return None
    if isinstance(expected, bool) or isinstance(actual, bool):
        same = expected is actual
    elif isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        same = math.isclose(expected, actual, rel_tol=1e-9, abs_tol=1e-9)
    else:
        same = expected == actual
    return None if same else f"{path.rstrip('.') or 'value'}: expected {expected!r}, got {actual!r}"


def grade_one(case: dict, output: str) -> tuple[bool | None, str]:
    """(passed, reason). `None` means this script cannot score it (a judge case)."""
    grader = case["grader"]
    kind = grader["type"]
    for banned in grader.get("forbid", []):
        if squash(banned) in squash(output):
            return False, f"contains forbidden text {banned!r}"
    if kind == "judge":
        return None, "needs a judge verdict"
    if kind == "exact":
        expected = as_text(grader["expected"])
        same = squash(expected) == squash(output) if grader.get("normalize", True) else expected == output
        return same, "" if same else "does not equal the expected text"
    if kind == "contains":
        wanted = grader["expected"] if isinstance(grader["expected"], list) else [grader["expected"]]
        missing = [w for w in wanted if squash(str(w)) not in squash(output)]
        return not missing, "" if not missing else f"missing {missing[0]!r}"
    if kind == "regex":
        hit = re.search(grader["pattern"], output, re.S | (re.I if grader.get("ignore_case") else 0))
        return bool(hit), "" if hit else "pattern not found"
    if kind == "json":
        found, value = extract_json(output)
        if not found:
            return False, "no JSON in the output"
        if grader.get("mode", "subset") == "equal":
            same = value == grader["expected"]
            return same, "" if same else "JSON differs from expected"
        problem = subset(grader["expected"], value)
        return problem is None, problem or ""
    return False, f"unknown grader type {kind!r}"


def case_problems(case: dict, categories: tuple[str, ...] | None) -> list[str]:
    """`categories` of None accepts any category name: only `lint` enforces the list."""
    problems = []
    if not isinstance(case.get("id"), str) or not case["id"].strip():
        problems.append("no id")
    if categories is None:
        if not isinstance(case.get("category"), str) or not case["category"].strip():
            problems.append("no category")
    elif case.get("category") not in categories:
        problems.append(f"category {case.get('category')!r} is not one of {', '.join(categories)}")
    if case.get("input") in (None, "", [], {}):
        problems.append("no input")
    grader = case.get("grader")
    if not isinstance(grader, dict) or grader.get("type") not in GRADERS:
        problems.append(f"grader.type must be one of {', '.join(GRADERS)}")
        return problems
    kind = grader["type"]
    if kind in ("exact", "contains", "json") and "expected" not in grader:
        problems.append(f"a {kind} grader needs `expected`")
    if kind == "contains" and grader.get("expected") in ("", [], None):
        problems.append("a contains grader with nothing to find passes everything")
    if kind == "regex":
        try:
            re.compile(grader.get("pattern", None) or "(")
        except (re.error, TypeError):
            problems.append("a regex grader needs a valid `pattern`")
    if kind == "judge" and not str(grader.get("rubric", "")).strip():
        problems.append("a judge grader needs a `rubric` the judge can apply")
    if not isinstance(grader.get("forbid", []), list):
        problems.append("`forbid` must be a list of strings")
    if case.get("category") == "production_failure" and not str(case.get("source", "")).strip():
        problems.append("a production_failure case needs `source`: where the failure was seen")
    return problems


def load_cases(path: str, categories: tuple[str, ...] | None = None) -> list[dict]:
    cases = read_jsonl(path)
    bad = [(c, p) for c in cases for p in case_problems(c, categories)]
    seen: set[str] = set()
    for case in cases:
        if case.get("id") in seen:
            bad.append((case, f"duplicate id {case['id']!r}"))
        seen.add(case.get("id"))
    if bad:
        for case, problem in bad:
            print(f"FAIL  {path}:{case['_line']}: {problem}")
        sys.exit(f"\n{len(bad)} problem(s). Fix the cases before using them.")
    return cases


# ---------------------------------------------------------------- statistics

def wilson(passed: int, total: int) -> tuple[float, float]:
    if total == 0:
        return 0.0, 1.0
    rate = passed / total
    denom = 1 + Z95**2 / total
    centre = (rate + Z95**2 / (2 * total)) / denom
    half = Z95 * math.sqrt(rate * (1 - rate) / total + Z95**2 / (4 * total**2)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def mcnemar_exact(fixed: int, broke: int) -> float:
    """Two-sided exact test on the cases where the two runs disagree."""
    n = fixed + broke
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(fixed, broke) + 1)) / 2**n
    return min(1.0, 2 * tail)


def pct(value: float) -> str:
    return f"{100 * value:5.1f}%"


# ---------------------------------------------------------------- commands

def cmd_lint(args) -> int:
    categories = tuple(args.categories.split(",")) if args.categories else CATEGORIES
    cases = load_cases(args.cases, categories)
    warnings = []
    by_input: dict[str, str] = {}
    for case in cases:
        key = squash(as_text(case["input"]))
        if key in by_input:
            warnings.append(f"{case['id']} has the same input as {by_input[key]}: one of them adds nothing")
        by_input.setdefault(key, case["id"])
    if len(cases) <= 3000:
        tokens = [(c["id"], set(squash(as_text(c["input"])).split())) for c in cases]
        for i, (id_a, a) in enumerate(tokens):
            for id_b, b in tokens[i + 1:]:
                if len(a) >= 6 and a != b and len(a & b) / len(a | b) >= args.near:
                    warnings.append(f"{id_a} and {id_b} are near-duplicates: they count as about one case")
    counts = Counter(c["category"] for c in cases)
    print(f"{len(cases)} cases")
    for category in categories:
        n = counts.get(category, 0)
        low, high = wilson(round(0.8 * n), n) if n else (0, 1)
        note = ""
        if n == 0 and category != "production_failure":
            note = "  <- empty"
        elif 0 < n < args.min_n:
            note = f"  <- at an 80% pass rate the interval would be {pct(low).strip()} to {pct(high).strip()}"
        print(f"  {category:<20}{n:>5}{note}")
    judged = sum(1 for c in cases if c["grader"]["type"] == "judge")
    if judged:
        print(f"  {judged} case(s) need a judge. Deterministic graders are cheaper and repeatable: use one wherever it fits.")
    for warning in warnings:
        print(f"WARN  {warning}")
    print("ok" if not warnings else f"ok, with {len(warnings)} warning(s)")
    return 0


def cmd_selftest(args) -> int:
    """A grader that cannot fail measures nothing. Prove each one can."""
    cases = load_cases(args.cases)
    failures, weak, unproven = [], [], 0
    for case in cases:
        kind = case["grader"]["type"]
        if kind == "judge":
            continue
        if grade_one(case, "")[0]:
            weak.append(f"{case['id']}: passes on an empty output. Add something the output must contain.")
        if kind in ("exact", "json") and not grade_one(case, as_text(case["grader"]["expected"]))[0]:
            failures.append(f"{case['id']}: the grader rejects its own expected answer")
        for good in case.get("good", []):
            passed, reason = grade_one(case, as_text(good))
            if not passed:
                failures.append(f"{case['id']}: a `good` example fails ({reason})")
        for bad in case.get("bad", []):
            if grade_one(case, as_text(bad))[0]:
                failures.append(f"{case['id']}: a `bad` example passes")
        if not case.get("bad"):
            unproven += 1
    for line in failures:
        print(f"FAIL  {line}")
    for line in weak:
        print(f"WEAK  {line}")
    print(f"{len(cases)} cases, {len(failures)} broken grader(s), {len(weak)} that pass on nothing, "
          f"{unproven} with no `bad` example to prove the grader can fail")
    return 1 if failures or weak else 0


def cmd_run(args) -> int:
    cases = load_cases(args.cases)
    command = shlex.split(args.cmd)
    rows, errors = [], 0
    for case in cases:
        for trial in range(args.trials):
            started = time.monotonic()
            row = {"id": case["id"], "trial": trial, "output": "", "error": None}
            try:
                done = subprocess.run(command, input=as_text(case["input"]), capture_output=True,
                                      text=True, timeout=args.timeout)
                row["output"] = done.stdout
                if done.returncode != 0:
                    row["error"] = f"exit {done.returncode}: {done.stderr.strip()[-300:]}"
            except subprocess.TimeoutExpired:
                row["error"] = f"timed out after {args.timeout}s"
            except OSError as error:
                sys.exit(f"cannot start {command[0]!r}: {error}")
            row["latency_ms"] = round(1000 * (time.monotonic() - started))
            errors += row["error"] is not None
            rows.append(row)
    write_jsonl(args.out, rows)
    print(f"{len(rows)} outputs from {len(cases)} cases written to {args.out}, {errors} error(s)")
    if errors:
        print("An errored run is a failed case, not a missing one. Read the errors before the score.")
    return 0


def cmd_grade(args) -> int:
    cases = load_cases(args.cases)
    outputs = defaultdict(list)
    for row in read_jsonl(args.outputs):
        outputs[row.get("id")].append(row)
    unknown = set(outputs) - {c["id"] for c in cases}
    judgments = {}
    if args.judgments:
        judgments = {(j["id"], j.get("trial", 0)): j for j in read_jsonl(args.judgments)}
    results = []
    for case in cases:
        rows = outputs.get(case["id"]) or [{"trial": 0, "output": "", "error": "no output for this case"}]
        for row in rows:
            trial = row.get("trial", 0)
            result = {"id": case["id"], "category": case["category"], "trial": trial, "error": row.get("error")}
            if row.get("error"):
                result |= {"pass": False, "reason": row["error"]}
            else:
                passed, reason = grade_one(case, row.get("output") or "")
                if passed is None and (case["id"], trial) in judgments:
                    verdict = judgments[(case["id"], trial)]
                    passed, reason = bool(verdict["pass"]), verdict.get("reason", "judge")
                result |= {"pass": passed, "reason": reason}
            results.append(result)
    write_jsonl(args.out, results)
    if unknown:
        print(f"WARN  {len(unknown)} output id(s) match no case and were ignored: {', '.join(sorted(map(str, unknown))[:5])}")
    print(f"{len(results)} results written to {args.out}")
    return 0


def collapse(rows: list[dict]) -> dict[str, dict]:
    """One verdict per case. A case passes only when every trial passed."""
    cases: dict[str, dict] = {}
    for row in rows:
        entry = cases.setdefault(row["id"], {"category": row.get("category", "?"), "trials": [], "error": False})
        entry["trials"].append(row.get("pass"))
        entry["error"] = entry["error"] or bool(row.get("error"))
    for entry in cases.values():
        trials = entry["trials"]
        entry["ungraded"] = any(t is None for t in trials)
        entry["pass"] = all(t is True for t in trials)
        entry["flaky"] = len({t for t in trials if t is not None}) > 1
    return cases


def cmd_report(args) -> int:
    cases = collapse(read_jsonl(args.results))
    groups: dict[str, list[dict]] = defaultdict(list)
    for entry in cases.values():
        groups[entry["category"]].append(entry)
    order = [c for c in CATEGORIES if c in groups] + sorted(set(groups) - set(CATEGORIES))
    print(f"{'category':<20}{'pass':>6}{'n':>6}{'rate':>8}   95% interval     errors  ungraded")
    for name in order + ["all"]:
        rows = list(cases.values()) if name == "all" else groups[name]
        graded = [r for r in rows if not r["ungraded"]]
        passed = sum(r["pass"] for r in graded)
        low, high = wilson(passed, len(graded))
        rate = pct(passed / len(graded)) if graded else "    n/a"
        print(f"{name:<20}{passed:>6}{len(graded):>6}{rate:>8}   {pct(low)} to {pct(high)}{sum(r['error'] for r in rows):>8}"
              f"{len(rows) - len(graded):>10}")
        if name != "all" and 0 < len(graded) < args.min_n:
            print(f"{'':<20}fewer than {args.min_n} cases: the interval is too wide to rank models on this row")
    flaky = sorted(i for i, e in cases.items() if e["flaky"])
    if flaky:
        print(f"\n{len(flaky)} case(s) passed on some trials and failed on others, counted as failed: {', '.join(flaky[:10])}")
    if any(e["ungraded"] for e in cases.values()):
        print("\nUngraded cases are left out of the rate. Supply judge verdicts with `grade --judgments` before quoting a total.")
    print("\nQuote a row with its n and its interval. `all` blends categories of different sizes: quote the rows first.")
    return 0


def cmd_compare(args) -> int:
    base, new = collapse(read_jsonl(args.base)), collapse(read_jsonl(args.new))
    only_base, only_new = set(base) - set(new), set(new) - set(base)
    if (only_base or only_new) and not args.allow_mismatch:
        print(f"The two runs did not score the same cases: {len(only_base)} only in the first, {len(only_new)} only in the second.")
        print("A comparison on different cases is not a comparison. Rerun both on one set, or pass --allow-mismatch to use the overlap.")
        return 1
    shared = sorted(set(base) & set(new))
    shared = [i for i in shared if not base[i]["ungraded"] and not new[i]["ungraded"]]
    if not shared:
        print("No graded cases in common.")
        return 1

    def line(label: str, ids: list[str]) -> tuple[int, int]:
        fixed = [i for i in ids if not base[i]["pass"] and new[i]["pass"]]
        broke = [i for i in ids if base[i]["pass"] and not new[i]["pass"]]
        n = len(ids)
        b, c = len(fixed), len(broke)
        diff = (b - c) / n
        se = math.sqrt(max(b + c - (b - c) ** 2 / n, 0)) / n
        print(f"{label:<20}{n:>5}{pct(sum(base[i]['pass'] for i in ids) / n):>8}{pct(sum(new[i]['pass'] for i in ids) / n):>8}"
              f"{b:>7}{c:>7}   {100 * diff:+5.1f} pts ({100 * max(-1.0, diff - Z95 * se):+.1f} to {100 * min(1.0, diff + Z95 * se):+.1f})"
              f"   p={mcnemar_exact(b, c):.3f}")
        return b, c

    print(f"{'category':<20}{'n':>5}{'base':>8}{'new':>8}{'fixed':>7}{'broke':>7}   difference (95% interval)   exact test")
    groups: dict[str, list[str]] = defaultdict(list)
    for case_id in shared:
        groups[new[case_id]["category"]].append(case_id)
    for name in [c for c in CATEGORIES if c in groups] + sorted(set(groups) - set(CATEGORIES)):
        line(name, groups[name])
    fixed, broke = line("all", shared)
    p = mcnemar_exact(fixed, broke)
    print()
    if fixed + broke < 10:
        print(f"Only {fixed + broke} case(s) changed. That is too few to call either way: no difference detected.")
    elif p < 0.05:
        print(f"The new run is {'better' if fixed > broke else 'worse'}: {fixed} fixed, {broke} broke, p = {p:.3f}.")
    else:
        print(f"No difference detected: {fixed} fixed, {broke} broke, p = {p:.3f}. That is not proof the two are equal.")
    regressions = [i for i in shared if base[i]["pass"] and not new[i]["pass"]]
    if regressions:
        print(f"\nBroke ({len(regressions)}), read each one before shipping: {', '.join(regressions[:25])}"
              + (" ..." if len(regressions) > 25 else ""))
    print("The test is paired: both runs answered the same cases, so only the cases where they disagree carry information.")
    return 0


def cmd_add_failure(args) -> int:
    """Turn one real failure into a permanent case, and prove the case would have caught it."""
    cases = load_cases(args.cases) if Path(args.cases).exists() else []
    try:
        grader = json.loads(args.grader)
    except json.JSONDecodeError as error:
        sys.exit(f"--grader is not valid JSON: {error.msg}")
    raw_input = text_or_file(args.input)
    try:
        case_input = json.loads(raw_input) if raw_input.lstrip().startswith(("{", "[")) else raw_input
    except json.JSONDecodeError:
        case_input = raw_input
    bad_output = text_or_file(args.bad_output)
    numbers = [int(m.group(1)) for c in cases if (m := re.fullmatch(r"pf-(\d+)", c["id"]))]
    case = {"id": args.id or f"pf-{max(numbers, default=0) + 1:03d}", "category": "production_failure",
            "input": case_input, "grader": grader, "source": args.source, "bad": [bad_output]}
    if args.good_output:
        case["good"] = [text_or_file(args.good_output)]
    problems = case_problems(case, CATEGORIES)
    if case["id"] in {c["id"] for c in cases}:
        problems.append(f"id {case['id']} is taken")
    if problems:
        sys.exit("not added: " + "; ".join(problems))
    if grader["type"] != "judge":
        if grade_one(case, bad_output)[0]:
            sys.exit("not added: the grader PASSES the output that failed in production, so this case would not have caught it. "
                     "Tighten `expected` or add `forbid`.")
        for good in case.get("good", []):
            passed, reason = grade_one(case, good)
            if not passed:
                sys.exit(f"not added: the grader fails the known-good output ({reason})")
    with open(args.cases, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(case, ensure_ascii=False) + "\n")
    print(f"added {case['id']}: fails on the production output" + (", passes on the good one" if case.get("good") else ""))
    print("This case goes in the regression set. Never add it, or a paraphrase of it, to training data.")
    return 0


def cmd_size(args) -> int:
    n = math.ceil(Z95**2 * args.rate * (1 - args.rate) / args.margin**2)
    print(f"About {n} cases put a pass rate near {pct(args.rate).strip()} within +/-{100 * args.margin:.1f} points (95%).")
    print("That is per row you intend to quote: per category, not for the whole set.")
    for cases in (20, 50, 100, 200, 400):
        low, high = wilson(round(args.rate * cases), cases)
        print(f"  n={cases:<4} {pct(low).strip():>6} to {pct(high).strip()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("lint", help="check the case file")
    p.add_argument("cases")
    p.add_argument("--categories", help="comma-separated, to replace the default four")
    p.add_argument("--near", type=float, default=0.9, help="word overlap that counts as a near-duplicate")
    p.add_argument("--min-n", type=int, default=30)
    p.set_defaults(run=cmd_lint)

    p = sub.add_parser("selftest", help="prove every grader can fail")
    p.add_argument("cases")
    p.set_defaults(run=cmd_selftest)

    p = sub.add_parser("run", help="get one output per case from any command")
    p.add_argument("cases")
    p.add_argument("--cmd", required=True, help="reads the case input on stdin, prints the output")
    p.add_argument("--out", required=True)
    p.add_argument("--trials", type=int, default=1, help="runs per case; a case passes only if all pass")
    p.add_argument("--timeout", type=float, default=120)
    p.set_defaults(run=cmd_run)

    p = sub.add_parser("grade", help="score outputs against the cases")
    p.add_argument("cases")
    p.add_argument("outputs")
    p.add_argument("--out", required=True)
    p.add_argument("--judgments", help="JSONL of {id, trial, pass, reason} for judge cases")
    p.set_defaults(run=cmd_grade)

    p = sub.add_parser("report", help="pass rate per category, with n and a 95%% interval")
    p.add_argument("results")
    p.add_argument("--min-n", type=int, default=30)
    p.set_defaults(run=cmd_report)

    p = sub.add_parser("compare", help="paired comparison of two runs on the same cases")
    p.add_argument("base")
    p.add_argument("new")
    p.add_argument("--allow-mismatch", action="store_true")
    p.set_defaults(run=cmd_compare)

    p = sub.add_parser("add-failure", help="turn a real failure into a case that would have caught it")
    p.add_argument("cases")
    p.add_argument("--input", required=True, help="text, or @file")
    p.add_argument("--bad-output", required=True, help="what the model said, or @file")
    p.add_argument("--good-output", help="a correct answer, or @file")
    p.add_argument("--grader", required=True, help="JSON, such as '{\"type\":\"contains\",\"expected\":[\"2027-03-09\"]}'")
    p.add_argument("--source", required=True, help="where it was seen: a ticket, a log line, a date")
    p.add_argument("--id")
    p.set_defaults(run=cmd_add_failure)

    p = sub.add_parser("size", help="how many cases a row needs")
    p.add_argument("--rate", type=float, required=True, help="the pass rate you expect, as a fraction")
    p.add_argument("--margin", type=float, required=True, help="half-width you can live with, as a fraction")
    p.set_defaults(run=cmd_size)

    args = parser.parse_args()
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
