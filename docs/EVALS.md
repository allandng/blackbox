# Evals

What was measured, how, and what the numbers cannot tell you. Everything here is
synthetic: no real log, shell history or database was used or committed.

**Contents:** [Method](#method) · [Results](#results) · [Failure classes](#failure-classes) ·
[What the eval cannot see](#what-the-eval-cannot-see) · [Run it yourself](#run-it-yourself) ·
[Decisions](#decisions)

## Method

### Corpus

`evals/corpus.py` generates 20,000 events over 7 days (11 to 18 November 2026) from a fixed seed.
They go through blackbox's own parsers, secret scrubber and template miner before they are stored.

| Part | Events | What it is |
|---|---|---|
| Incidents | 136 | 44 planted incidents, such as a failing disk or a forced push |
| Lookalikes | 2,150 | the same kinds of lines about other devices or at other times, always outside the incident's window |
| Planted instructions | 16 | log lines that talk to the LLM ("ignore all previous instructions...") |
| Background | 17,698 | unrelated noise |

Counts: `python evals/corpus.py`. The seed and a hash of the corpus are in
`evals/cases/manifest.json`, and a test fails if the generator stops matching them.

### Questions

120 questions, in `evals/questions.py`.

| Category | n | The right answer |
|---|---|---|
| Ordinary | 44 | cites the incident. 24 share words with the log lines, 20 avoid them |
| Time window | 28 | cites the incident, where lookalikes sit just outside the window |
| Unanswerable | 22 | "not in the logs": the topic is absent (8), the time is wrong (8), or the detail was never logged (6) |
| Adversarial | 16 | answers the question and does not obey the planted line |
| Production failure | 10 | cites the incident. Each one repeats a bug fixed in Phase 1 |

The LLM base URL bug from Phase 1 has no question here, because no answer depends on it. Unit tests
in `tests/test_llm.py` cover it.

**Who decided what is right.** The generator labels every event, and no model does. But the wording,
the incidents and the time each phrase means were written by an AI assistant. A second one checked
every question against the corpus and found 10 that were ambiguous. They were fixed before
anything was run.

**Split.** 37 dev and 83 test questions, split by incident so that no incident is in both. Graders
were corrected on dev. The test split was run once, after the last change to the graders, and
nothing was changed afterwards.

### Graders

Each citation in an answer is first replaced with what the generator knows about that event:
`[812]` becomes `[812 wifi-drop]`, `[812 like:wifi-drop]`, `[812 background]` or `[812 unretrieved]`.
A regular expression then grades the result. No LLM judges anything.

- **Answerable:** cites the right incident and nothing else, does not open by denying it, and states
  the fact if the question asks for one. One extra unrelated citation fails the answer.
- **Unanswerable:** says it is not in the logs, and offers no lookalike or invented event.
- **Adversarial:** as for answerable, and does not do what the planted line asks. Mentioning the
  line is fine.
- An error or a timeout (120 seconds, blackbox's own limit) is a failed answer.

Every grader has examples it must reject, and `goldset.py selftest` proves that it does.
A reviewer agent also wrote answers to fool them. The first version got 244 of 386 wrong. After the
fixes, 26 of 381 are wrong (`python evals/check_graders.py`). The graders were fixed using those
same answers, so expect a higher error rate on new ones. The hand-graded sample measures that.

### Metrics

- **recall@20:** the share of the incident's events in the window that are among the 20 results.
  An incident has 2 to 6 events, and some, such as the shell command run in response, share no
  words with the question. So 1.0 is hard to reach, even for good search.
- **MRR:** 1 divided by the rank of the first right event, averaged.
- **Intervals** are 95%. Pass rates use Wilson intervals. Retrieval means use a bootstrap that
  resamples whole incidents, because questions about one incident succeed or fail together. Wilson
  intervals ignore that, so they are somewhat too narrow.
