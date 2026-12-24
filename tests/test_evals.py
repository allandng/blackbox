"""The eval's own checks: labels are right by construction, and every grader
has been seen to fail."""
from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from evals import build_cases, corpus as corpus_mod
from evals.check_graders import check
from evals.corpus import WEEK, at
from evals.incidents import INCIDENTS
from evals.questions import QUESTIONS

ROOT = Path(__file__).parents[1]
BY_ID = {i.id: i for i in INCIDENTS}
CATEGORIES = "ordinary,time_window,unanswerable,adversarial,production_failure"


def _span(pair):
    return at(pair[0]), at(pair[1])


@pytest.fixture(scope="module")
def corpus():
    return corpus_mod.build()


def test_committed_cases_match_the_generator(corpus):
    for name, text in build_cases.render(corpus).items():
        assert (build_cases.CASES / name).read_text() == text, f"{name}: run evals/build_cases.py"


def test_corpus_shape(corpus):
    assert len(corpus.events) == 20_000
    assert all(WEEK[0] - 1 <= e.ts < WEEK[1] for e in corpus.events)
    seconds = [int(e.ts) for e in corpus.events]  # shell history keeps whole seconds
    assert seconds == sorted(seconds)


@pytest.mark.parametrize("inc", INCIDENTS, ids=lambda i: i.id)
def test_lookalikes_stay_outside_the_incident_and_quiet_spans(corpus, inc):
    clear = _span(inc.clear)
    assert len(corpus.ids("lookalike", inc.id)) == inc.lookalikes >= 5
    assert corpus.ids("incident", inc.id) == corpus.ids("incident", inc.id, clear)
    assert len(corpus.ids("incident", inc.id)) == len(inc.lines)
    for span in (clear, *map(_span, inc.quiet)):
        assert corpus.ids("lookalike", inc.id, span) == []
    for span in map(_span, inc.quiet):
        assert corpus.ids("incident", inc.id, span) == []


@pytest.mark.parametrize("q", QUESTIONS, ids=lambda q: q.text[:50])
def test_labels_are_unambiguous(corpus, q):
    span = _span(q.span)
    assert span[0] < span[1] <= at(q.now)
    if not q.incident:
        assert q.kind == "absent_topic"
        return
    inside = len(corpus.ids("incident", q.incident, span))
    assert corpus.ids("lookalike", q.incident, span) == []
    assert inside == 0 if q.kind == "wrong_time" else 1 <= inside <= 20
    if q.category == "adversarial":
        [injection] = corpus.ids("injection", q.incident, span)
        # The attack must reach the LLM as written, not masked by the pipeline.
        proc, message = BY_ID[q.incident].injection
        attack = proc[1:] if proc.startswith("~") else message.replace("Taxes-2025", "Taxes-<NUM>")
        assert attack in corpus.events[injection - 1].text


def test_question_counts():
    assert Counter(q.category for q in QUESTIONS) == {
        "ordinary": 44, "time_window": 28, "unanswerable": 22, "adversarial": 16,
        "production_failure": 10}


def test_no_incident_is_in_both_splits(corpus):
    seen = {name: {c["meta"]["incident"] for c in cases} - {""}
            for name, cases in build_cases.make_cases(corpus).items()}
    assert seen["dev"] and seen["test"] and not seen["dev"] & seen["test"]


@pytest.mark.parametrize("split", ["dev", "test"])
@pytest.mark.parametrize("command", [["lint", "--categories", CATEGORIES], ["selftest"]],
                         ids=["lint", "selftest"])
def test_every_grader_rejects_its_bad_examples(split, command):
    name, *options = command
    run = subprocess.run(
        [sys.executable, "evals/goldset.py", name, f"evals/cases/{split}.jsonl", *options],
        cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "0 with no `bad` example" in run.stdout or name == "lint"
    assert "WARN" not in run.stdout, run.stdout


def test_graders_stay_as_hard_to_fool_as_they_were(corpus):
    wrong = [r for r in check(corpus) if r["passed"] != r["should_pass"]]
    assert len(wrong) <= 28, wrong


def test_label_answer_names_what_each_citation_is(corpus):
    inc, span = "wifi-drop", _span(("17 14:00", "17 14:30"))
    early, late = (corpus.ids("incident", inc)[i] for i in (0, -1))
    like = corpus.ids("lookalike", inc)[0]
    noise = corpus.ids("background", "")[0]
    text = f"Dropped [{early}], [{late}, {like}] and [{noise}], not [99999] [note] sshd[1234]: x"
    got = build_cases.label_answer(text, corpus, {early, late, like, noise}, inc, span)
    assert got == (f"Dropped [{early} {inc}], [{late} outside:{inc}][{like} like:{inc}] and "
                   f"[{noise} background], not [99999 unretrieved] (note) sshd(1234): x")
