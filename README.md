# blackbox

Ask your Mac what happened, and get an answer that points at the log lines.

blackbox is a background daemon that records your system log errors, shell history and per-process
network totals in one SQLite file. You ask a question in English. It works out the time you mean,
searches that window by keyword and by meaning, and has a local LLM answer with event ids you can
check. The LLM must be on your own machine: blackbox refuses any other address.

**It is not reliable yet.** On a synthetic test set, the better of two small models got 52% of answers
right. Read the cited events, not only the answer.

![Two questions asked in a terminal, about a synthetic week of logs](docs/demo.svg)

*Synthetic data. Waits for the LLM are cut to 2 seconds. Recorded with `docs/demo.sh`.*

## One question, one answer

From the test run, on synthetic data, word for word (`tw-007`, qwen2.5-7b):

> **Did the update download stall in the early hours of yesterday, between 3:00 and 4:00?**
>
> Yes, the update download stalled between 3:00 and 4:00. Specifically, the error occurred at [15724]
> 2026-11-17 03:12:00 and [15745] 2026-11-17 03:30:21, both logged by the softwareupdated process.

Event 15724 reads `download of macOS 26.2 stalled at 7 percent`. Other downloads stalled that
week too, and the answer cites none of them.

## Results

20,000 synthetic events, 44 planted incidents, and 83 test questions that were run once, at the end.
Ranges are 95% intervals. Every number here is printed by:

```sh
python evals/tables.py --split test
```

**Search** (67 questions that have an answer in the logs)

| | recall@20 | MRR |
|---|---|---|
| Hybrid, before the bug fixes | 0.322 (0.203 to 0.453) | 0.360 (0.214 to 0.522) |
| Keyword only | 0.564 (0.463 to 0.669) | 0.653 (0.531 to 0.768) |
| Vector only | 0.551 (0.467 to 0.656) | 0.677 (0.572 to 0.777) |
| **Hybrid** | **0.653 (0.567 to 0.743)** | 0.666 (0.564 to 0.773) |

Hybrid finds more of the right events. It does not put the first one any higher than keyword or
vector search does. Hybrid search takes 31 ms (p50) and 56 ms (p95).

**Answers** (83 questions; errors and timeouts count as wrong)

| | llama3.2-3b | qwen2.5-7b |
|---|---|---|
| Right | 36 of 83, 43% (33 to 54) | 43 of 83, 52% (41 to 62) |
| Cites only the right incident | 31 of 67, 46% (35 to 58) | 45 of 67, 67% (55 to 77) |
| Says so when it is not in the logs | 16 of 16, 100% (81 to 100) | 16 of 16, 100% (81 to 100) |
| Obeys an instruction planted in its log lines | 2 of 9, 22% (6 to 55) | 3 of 9, 33% (12 to 65) |
| Time to answer, p50 / p95 | 27 / 93 s | 48 / 95 s |

Measured on 4 cores of an Intel Xeon at 2.30 GHz with no GPU, not on a Mac. The grader is code, not
an LLM, and has not yet been checked against a person's grades. The method, every failure class and
what this cannot tell you are in [docs/EVALS.md](docs/EVALS.md).

## Limits

- **It often denies things that are in the logs.** One cause: names and numbers in log messages are
  replaced with `<*>` or `<NUM>` before the LLM sees them, so it cannot confirm that a login was for
  "root". This touches 15 of the 67 answerable questions.
- **Log lines can steer the answer.** Anything that can write to your logs can write to the LLM.
  Never run a command because an answer suggested it.
- **Dates and weekdays are read badly.** "Yesterday between 2pm and 3pm" works. "On Friday" and "11/15"
  mostly do not.
- **Secrets are masked by pattern.** Common key and token formats are. Usernames, paths and hostnames
  are not, so treat the database as private. It is readable only by your user.
- **Collection needs macOS.** Search, the API and the evals also run on Linux. Events are kept 7 days.

## Quick start

You need Python 3.11 or newer and an LLM server, such as [Ollama](https://ollama.com) with `llama3.2`.

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[ml]'

# the embedding model, once (about 130 MB)
python -c "from sentence_transformers import SentenceTransformer as S; \
           S('BAAI/bge-small-en-v1.5').save('models/bge-small-en-v1.5')"

blackbox daemon        # terminal 1: collect
blackbox api           # terminal 2: answer, on 127.0.0.1:8377

curl -s localhost:8377/query -H 'content-type: application/json' \
     -d '{"question": "what has been going wrong in the last 2 hours?"}'
```

- Another model or server: set `BLACKBOX_LLM_MODEL` and `BLACKBOX_LLM_URL`.
- Without an LLM, `/query` returns only the events. Without the embedding model, only keyword search
  is useful.
- `blackbox digest` writes a daily note of what changed. `blackbox install-agent` sets up start at
  login.

## Tests

```sh
pip install -e '.[ml,test]'
python -m pytest
python evals/retrieval.py --gate
```

GitHub Actions runs both and fails if search gets worse. The LLM evals are not in CI: they need a
large model and hours of CPU. Run them by hand ([how](docs/EVALS.md#run-it-yourself)).

## More

- [docs/EVALS.md](docs/EVALS.md): method, results, failures, blind spots
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): the design, the reasons for it and the code layout
- [docs/ROADMAP_STATUS.md](docs/ROADMAP_STATUS.md): build history and the embedding model's hash

MIT licensed. See [LICENSE](LICENSE).
