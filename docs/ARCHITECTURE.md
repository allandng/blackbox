# blackbox — Architectural Blueprint

> This is the plan from before the code was written, kept for its reasoning. Only the
> [code layout](#code-layout) at the end describes the code as it is. The code differs in
> places: the default model is Llama 3.2 3B through Ollama, each log line is stored as its own event
> (no "episodes"), and every event is embedded, not every template. What it does and how well is in the
> [README](../README.md) and [EVALS.md](EVALS.md).

A 100% local, air-gapped telemetry and log analyzer: a daemon ingests system
logs, shell history, and (optionally) network metadata; embeds them into a
local vector store; and exposes a natural-language query interface backed by a
quantized local LLM. Nothing leaves the machine. No network egress, ever.

```
┌─────────────────────────────────────────────────────────────────────┐
│                        INGESTION DAEMON (asyncio)                   │
│                                                                     │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐               │
│  │ unified_log  │  │ shell_history│  │ net_flow     │   collectors  │
│  │ (subprocess  │  │ (file tail + │  │ (optional,   │   = async     │
│  │  stream)     │  │  fsevents)   │  │  pcap meta)  │   generators  │
│  └──────┬───────┘  └──────┬───────┘  └──────┬───────┘               │
│         └────────────┬────┴─────────────────┘                       │
│                      ▼                                              │
│            bounded asyncio.Queue  ◄── backpressure boundary         │
│                      ▼                                              │
│         canonicalizer (Drain3 templating, PII scrub)                │
│                      ▼                                              │
│         batcher (flush on size N or age T, whichever first)         │
│                      ▼                                              │
│         embedder (ProcessPoolExecutor — OFF the event loop)         │
│                      ▼                                              │
└──────────────────────┼──────────────────────────────────────────────┘
                       ▼
        ┌──────────────────────────────┐
        │  STORAGE: SQLite (one file)  │
        │  • events table (metadata)   │
        │  • FTS5 index (keyword)      │
        │  • sqlite-vec (embeddings)   │
        └──────────────┬───────────────┘
                       ▼
        ┌──────────────────────────────┐      ┌────────────────────┐
        │  QUERY API (FastAPI)         │◄────►│ llama.cpp server   │
        │  NL → filter extraction →    │      │ (Llama 3.1 8B Q4 / │
        │  hybrid retrieval → answer   │      │  Mistral 7B, Metal)│
        └──────────────────────────────┘      └────────────────────┘
```

---

## 1. Ingestion daemon: concurrency design

**Decision: a single asyncio event loop for all I/O, with CPU work exiled to a
process pool.** Not threads-per-source, not multiprocess-per-source.

Why this shape:

- **Log ingestion is I/O-bound and bursty.** One event loop multiplexes dozens
  of sources at near-zero idle cost. A sleeping coroutine costs nothing; a
  polling thread costs a wakeup every interval.
- **Stream, don't poll.** Every collector that *can* block on a kernel- or
  OS-provided stream should:
  - macOS unified log: `log stream --style ndjson` as a subprocess; we read
    its stdout asynchronously. The OS pushes events to us — zero polling.
  - Shell history: tail the history file, woken by FSEvents/kqueue
    (`watchdog` library), not by a sleep loop. Fallback: poll `stat()` at an
    adaptive interval (cheap — one syscall) and only read on mtime change.
  - Network (optional, requires elevated privileges): capture *flow metadata*
    only (src/dst/port/bytes via a pcap subprocess or `nettop -P -L`),
    never payloads. Payload capture explodes storage and adds little to
    "what was my system doing" queries.
- **Backpressure via one bounded `asyncio.Queue`.** Collectors `await
  queue.put(...)` — if downstream (embedding) falls behind, collectors
  naturally pause instead of ballooning memory. For drop-tolerant sources
  (noisy syslog), use `put_nowait` with a sampling fallback on `QueueFull`.
- **No CPU spikes:**
  - Embedding is the only CPU-heavy stage. It runs in a `ProcessPoolExecutor`
    (1 worker is enough) so the event loop never stalls and the GIL never
    contends. The worker process can be `nice`d (+10) and the embedding
    runtime capped to 1–2 threads — embedding throughput needs are tiny
    (hundreds of events/min, not millions).
  - **Batching amortizes everything.** The batcher flushes on `max(64 events,
    2s age)`. Embedding 64 texts in one call is ~10× cheaper than 64 calls;
    one SQLite transaction per batch instead of per event.
  - Add jitter to any timed flush/poll so periodic work from multiple sources
    doesn't phase-align into a synchronized spike.
- **Crash-only design.** The daemon persists a per-source cursor (file offset,
  last event timestamp) in SQLite. On restart it resumes from the cursor; no
  separate shutdown bookkeeping to get wrong.

## 2. Vector storage: embedded, single-file

**Decision: SQLite + `sqlite-vec` + FTS5, one database file.**

| Option | Verdict |
|---|---|
| **SQLite + sqlite-vec + FTS5** | **Chosen.** Zero-server, one file, transactional, and — decisive for logs — metadata filtering, keyword search, and vector search in *one SQL query*. |
| LanceDB | Strong runner-up. Embedded, columnar, versioned. Better if you outgrow ~5–10M vectors. Heavier dependency (Arrow). |
| Chroma (embedded) | Fine for prototypes; weaker hybrid/metadata story, more moving parts. |
| Qdrant / Weaviate | Excellent but a *service* — overkill for one machine, against the air-gapped-minimalism grain. |
| FAISS | An index, not a database. You'd rebuild persistence, metadata, and deletes yourself. |

Why hybrid (FTS5 + vector) is non-negotiable for this domain: log queries are
bimodal. "What was misbehaving last night?" is semantic (vector). "Show me
everything that touched port 5432" or "errors mentioning `EACCES`" is *exact
token* — embeddings are bad at PIDs, error codes, paths, and hex. Retrieval
runs both and fuses with Reciprocal Rank Fusion (RRF).

Scale sanity check: a busy dev machine produces ~50–200k *canonicalized*
events/day. With 384-dim float32 vectors that's ~150 MB/day of embeddings
worst-case, far less after template deduplication (below). Brute-force scan in
sqlite-vec handles low millions of vectors in tens of ms — no ANN index needed
for a long time. Partition by day (or use the time pre-filter) and retention
becomes `DELETE WHERE ts < ?`.

**Embedding model:** a small local model — `bge-small-en-v1.5` or
`nomic-embed-text` (384/768-dim), run via `llama.cpp` (GGUF) or
`sentence-transformers`. Pull weights once before air-gapping; pin the file
hash. Never change the model without re-embedding everything.

## 3. Chunking & embedding strategy for structured data

The central trap: **logs are not prose.** Embedding raw lines one-by-one gives
you millions of near-identical vectors and no narrative context. Three rules:

**Rule 1 — Timestamps and IDs go in metadata columns, never in embedding
text.** A timestamp inside the embedded string is semantic noise that makes
identical events look different and pollutes similarity. Temporal reasoning is
handled *structurally*: the query planner extracts a time range from the
user's question and applies it as a SQL `WHERE ts BETWEEN` *before* vector
search. The LLM reasons over timestamps because retrieved context is rendered
with human-readable times — not because the embedding encoded them.

**Rule 2 — Canonicalize before embedding (template mining).** Run lines
through Drain3 (or regex masking as a first pass): `Connection from
192.168.1.7 port 49152` → `Connection from <IP> port <NUM>`. Then:
- Embed each unique *template* once; store occurrences as cheap metadata rows
  pointing at the template vector. 10–100× storage/compute reduction.
- The masked variables (`192.168.1.7`) are preserved in the raw text and FTS
  index, so exact search still finds them.

**Rule 3 — Chunk into episodes, not lines.** The retrievable unit should be a
self-contained little story:
- **Shell:** one command = one event, rendered as natural language: `user ran
  'git push origin main' in ~/blackbox (zsh)` — embeddings of NL renderings
  cluster far better than raw command strings. If exit codes/duration are
  available (zsh hooks), include them: "…which failed with exit 128".
- **System logs:** group by (subsystem/process, 60s tumbling window) into a
  digest event: "kernel reported 14 'disk I/O timeout' events between 02:14
  and 02:15". The digest is embedded; member lines stay queryable via FTS.
- **Network:** one flow summary per (process, dest, minute).

Each stored event carries: `ts` (epoch), `source`, `host`, `proc`,
`template_id`, `raw` (exact original), `text` (the NL rendering that was
embedded), `meta` (JSON). Retrieval returns `text` + timestamp to the LLM.

**Query-time pipeline** (this is where "reasoning over time" actually lives):
1. NL question → small structured-extraction call to the local LLM (or regex
   fast-path): `{time_range, sources?, keywords?}`.
2. SQL pre-filter on time/source → candidate set.
3. Vector search + FTS5 within candidates → RRF fusion → top-k (~20).
4. Render top-k chronologically with absolute timestamps → context block →
   answer with the chat model, citing event ids.

## 4. Inference layer

- **Runtime:** `llama.cpp` `llama-server` (Metal-accelerated on this M-series
  machine), exposing an OpenAI-compatible endpoint on localhost. Ollama is an
  acceptable convenience wrapper, but llama.cpp directly = fewer moving parts
  and pinnable, hash-verified GGUF files for the air gap.
- **Model:** Llama 3.1 8B Instruct `Q4_K_M` (~4.9 GB) — best
  quality/footprint for log summarization + the structured-extraction step.
  Fallback for tighter RAM: Qwen2.5-7B or Mistral 7B Q4.
- **API:** FastAPI on `127.0.0.1` only. It is an *orchestrator* — retrieval
  planning, hybrid search, context assembly — not a proxy. Keep the LLM
  stateless; all memory lives in SQLite.

## Security posture (it's an air-gapped *security* tool — act like it)

- Shell history and logs are extremely sensitive. The SQLite file lives under
  `~/.local/share/blackbox/` with `0600` perms.
- PII/secret scrubbing in the canonicalizer (regexes for tokens, AWS keys,
  bearer headers) *before* anything is persisted.
- API binds to loopback only; no auth needed beyond that, but no `0.0.0.0`.
- All model weights vendored and hash-pinned; the app makes zero outbound
  connections by construction (worth enforcing with a Little Snitch rule).

## Roadmap

| Phase | Scope | Exit criterion |
|---|---|---|
| **0 — Skeleton** (this repo) | Daemon, 2 collectors (unified log, shell history), batcher, hash-embedder stub, sqlite-vec store, `/query` endpoint with FTS-only retrieval | `blackbox daemon` runs all day at <1% CPU; events queryable by keyword |
| **1 — Real embeddings** | Swap stub for bge-small (GGUF), template mining via Drain3, hybrid RRF retrieval | Semantic queries ("what went wrong overnight?") return relevant episodes |
| **2 — LLM loop** | llama-server integration, time-range extraction, chronological context assembly, citations | End-to-end NL Q&A grounded in retrieved events |
| **3 — Hardening** | Cursor-based resume, retention/compaction job, secret scrubbing, launchd agent, eval set of 50 canned Q&A pairs | Survives reboot; 7-day retention steady-state under 2 GB |
| **4 — Optional** | Flow-metadata collector (privileged helper), anomaly digests (daily "what changed" summary pushed to a local note) | — |

## Code layout

```
blackbox/
├── __main__.py          # CLI: daemon / api / digest / install-agent
├── config.py
├── events.py            # the Event model (ts is metadata, never embedded)
├── daemon.py            # collectors → queue → scrub → canonicalize → embed → store
├── llm.py               # loopback LLM client, time extraction, cited answers
├── digest.py            # daily anomaly digest
├── agent.py             # launchd plist writer (never auto-enables)
├── collectors/          # shell history, unified log, per-process network totals
├── pipeline/            # batching, template mining, secret masking, embedding
├── store/vectorstore.py # SQLite + sqlite-vec + FTS5, hybrid RRF search
└── api/server.py        # FastAPI /query (loopback only)
evals/                   # see EVALS.md
tests/
```
