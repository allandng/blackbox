# blackbox

100% local system telemetry and log analyzer for macOS. A background daemon
ingests your unified log (errors/faults), shell history, and per-process
network flow metadata; embeds everything with a local model; and lets you ask
questions like *"what has been going wrong in the last 2 hours?"* answered by
a local LLM with citations into the actual events. Nothing ever leaves your
machine. See [ARCHITECTURE.md](ARCHITECTURE.md) for the full blueprint and
design rationale.

- **Ingestion**: single asyncio daemon — streaming collectors, bounded-queue
  backpressure, secret scrubbing, Drain3 template mining, batched embedding
  in a niced worker process. Idles at ~0% CPU.
- **Storage**: one SQLite file — metadata, FTS5 keyword index, and vectors
  (sqlite-vec when available, brute-force fallback otherwise), hybrid
  retrieval fused with RRF. 7-day retention by default.
- **Inference**: any loopback OpenAI-compatible server (Ollama, llama-server).
  Time windows are extracted from the question and applied as SQL *before*
  vector search; the LLM reasons over chronologically rendered events.
- **Digests**: daily "what changed" markdown note with deterministic anomaly
  detection (error-volume jumps), top talkers, and an LLM-written summary.

## Quick start

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[ml]'

# fetch the embedding model once (~130 MB); verify against the SHA256
# pinned in ROADMAP_STATUS.md if you care about supply chain
python -c "from sentence_transformers import SentenceTransformer as S; \
           S('BAAI/bge-small-en-v1.5').save('models/bge-small-en-v1.5')"

blackbox daemon        # terminal 1: ingest logs + shell + netflow
blackbox api           # terminal 2: query API on 127.0.0.1:8377

curl -s localhost:8377/query -H 'content-type: application/json' \
     -d '{"question": "what has been going wrong in the last 2 hours?"}'

blackbox digest        # write today's anomaly digest now
```

Answers are synthesized by a local LLM (any loopback OpenAI-compatible
server; defaults to Ollama's `llama3.2` at `127.0.0.1:11434`, override with
`BLACKBOX_LLM_URL`/`BLACKBOX_LLM_MODEL`). Without one, `/query` degrades to
retrieval-only. To run the daemon at login: `blackbox install-agent`, then
the `launchctl bootstrap` command it prints.

Real semantic search needs the ml extras and the vendored model
(`pip install -e '.[ml]'`; weights live in `models/bge-small-en-v1.5/`,
hash-pinned in [ROADMAP_STATUS.md](ROADMAP_STATUS.md)). Without them the
pipeline still runs end-to-end on a deterministic stub embedder, with
retrieval quality coming from the FTS5 leg only.

## Layout

```
blackbox/
├── ARCHITECTURE.md          # blueprint + roadmap
├── pyproject.toml
├── blackbox/
│   ├── __main__.py          # CLI: daemon / api / install-agent
│   ├── config.py
│   ├── events.py            # the Event model (ts is metadata, never embedded)
│   ├── daemon.py            # collectors → queue → scrub → canonicalize → embed → store
│   ├── llm.py               # loopback LLM client, time extraction, cited answers
│   ├── digest.py            # daily anomaly digest (deterministic detection + LLM narrative)
│   ├── agent.py             # launchd plist writer (never auto-enables)
│   ├── collectors/
│   │   ├── base.py          # Collector ABC; backpressure + restart policy
│   │   ├── shell_history.py # tail HISTFILE (cursor resume, EOF-start)
│   │   ├── unified_log.py   # `log stream --style ndjson` subprocess
│   │   └── netflow.py       # per-process flow metadata via nettop (no root)
│   ├── pipeline/
│   │   ├── batcher.py       # flush on size-or-age
│   │   ├── canonicalize.py  # Drain3 template mining (unified-log events)
│   │   ├── scrub.py         # secret masking before persistence
│   │   └── embedder.py      # ProcessPoolExecutor; bge-small with stub fallback
│   ├── store/
│   │   └── vectorstore.py   # SQLite + sqlite-vec + FTS5, hybrid RRF search
│   └── api/
│       └── server.py        # FastAPI /query (loopback only)
├── models/                  # vendored embedding weights (offline, hash-pinned)
├── evals/
│   └── run_eval.py          # 50-question retrieval eval, hit@5 ≥ 80% gate
└── tests/
    ├── test_pipeline.py     # end-to-end: synthetic stream → store → search
    ├── test_semantic.py     # semantic retrieval quality (real model)
    ├── test_retrieval.py    # time filter inside both legs, both vector backends
    ├── test_api.py          # /query: windows, keywords, citation report
    ├── test_llm.py          # time extraction, loopback check, citations
    ├── test_hardening.py    # scrubbing, retention, cursor resume
    └── test_phase4.py       # netflow deltas, digest anomaly detection
```

## Privacy & security posture

Shell history and logs are sensitive. The database lives under
`~/.local/share/blackbox/` with `0600` perms; recognizable secret formats
(cloud keys, tokens, JWTs, private keys) are masked **before** persistence;
the API and LLM client are loopback-only by construction; network telemetry
is flow *metadata* only (per-process byte counts — no payloads, no
addresses). Run it air-gapped: after the one-time model fetch, no code path
makes a non-loopback connection.

## License

MIT — see [LICENSE](LICENSE).
