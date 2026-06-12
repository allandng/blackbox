# blackbox roadmap status

Tracks completion of the phases defined in ARCHITECTURE.md. One phase per
scheduled run; a phase counts as done only when its exit criterion is
verified.

## Phase 0 — Skeleton ✅ (2026-06-12)

Daemon, two collectors (unified_log via `log stream` predicate-filtered to
errors/faults; shell_history tail), size-or-age batcher, process-pool stub
embedder, SQLite store (FTS5 + vector with brute-force fallback), FastAPI
`/query` on loopback.

**Verified:** `tests/test_pipeline.py` passes (synthetic stream → queue →
batch → embed → store → hybrid search). Live 12s daemon run ingested real
unified-log errors at ~2 events/s with clean SIGTERM shutdown; `/query`
returned ranked, time-filtered context.

## Phase 1 — Real embeddings ✅ (2026-06-12)

Stub swapped for `BAAI/bge-small-en-v1.5` (384-dim) via sentence-transformers,
vendored at `models/bge-small-en-v1.5/` for offline runs:

- `model.safetensors` SHA256: `ea1d11a3f23d14fe09fc1826fc7944e89c09a634d2217d57a21dd136805ee3e8`

Same `embed_texts()` path serves daemon workers and API queries (queries get
the BGE retrieval prefix); stub remains as automatic fallback when the model
dir is absent. Drain3 template mining added as a pipeline stage
(`pipeline/canonicalize.py`) for unified-log events, with persistent state in
the data dir; hybrid FTS+vector RRF retrieval unchanged from phase 0.

**Verified:** `tests/test_pipeline.py` passes (stub path, mechanics);
`tests/test_semantic.py` passes — 4/4 zero-keyword-overlap semantic queries
rank the correct episode first, and Drain3 collapses message variants to one
cluster. Live 25s daemon run: 173 real events ingested, 173 template-mined;
a stored embedding matched the real model's output at cosine 1.0000 (stub:
-0.03), proving the worker used the vendored model.

**Deferred:** template-level embedding dedup (embed each template once,
occurrences as metadata rows) — storage optimization, not needed at current
volume. Note: first occurrence of a new template embeds with literal text
(streaming mining needs two examples to place a wildcard); accepted.

## Phase 2 — LLM loop ✅ (2026-06-12)

NL question answering grounded in retrieved events, fully local. New
`blackbox/llm.py`: stdlib-only client for any loopback OpenAI-compatible
server. Query pipeline in `/query`: time-window extraction (regex fast-path
for common phrasings, LLM fallback, 24h default) → hybrid retrieval within
the window → chronological context with absolute timestamps → cited answer.
Degrades to retrieval-only when no LLM is running.

**Divergence from blueprint (documented):** runtime is Ollama with the
already-installed `llama3.2` 3B instead of llama-server + Llama 3.1 8B
Q4_K_M — the disk had 2.9 GiB free (99% full), ruling out a 5 GB download,
and Ollama+3B was already on the machine (zero-download). The blueprint
listed both as acceptable; swap via BLACKBOX_LLM_URL / BLACKBOX_LLM_MODEL
when disk frees up.

**Verified:** `tests/test_llm.py` passes — extraction fast-paths, JSON
parsing, live LLM extraction ("two days ago" → 48h), cited grounded answer
([id] citations present), empty-context refusal. End-to-end smoke: 20s
ingest then "summarize what has been going wrong in the last 30 minutes" →
regex window 0.5h, 20 hits, correct cited summary of real system errors.

## Phase 3 — Hardening ✅ (2026-06-12)

- **Cursor-based resume**: `cursors` table in the store; shell-history
  collector persists its file offset and resumes across restarts
  (at-most-once, one-chunk loss window — documented in the collector).
- **Retention**: hourly daemon job purges events older than
  `Config.retention_days` (7d default) from events + FTS (new delete-sync
  trigger) + embeddings, then truncates the WAL.
- **Secret scrubbing**: `pipeline/scrub.py` masks AWS/GitHub/Slack/Google/
  OpenAI-style keys, JWTs, bearer tokens, `password=`/`token:` values, and
  private-key blocks in both `raw` and `text` before anything is persisted.
- **launchd agent**: `blackbox install-agent` writes
  `~/Library/LaunchAgents/com.blackbox.daemon.plist` (RunAtLoad, KeepAlive
  on crash, Nice 10). Deliberately NOT auto-enabled; enable with
  `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.blackbox.daemon.plist`.
- **Eval set**: `evals/run_eval.py` — 50 query→event pairs (25 events × 2
  paraphrases), hit@5 gate at 80%.

**Verified:** `tests/test_hardening.py` passes (scrubber precision incl.
benign text untouched; retention purges events/FTS/embeddings; cursor
resume with no re-ingest and no gap). Full suite green. Eval: **96% hit@5
(48/50)**. Live smoke: two consecutive daemon runs shared one DB — cursor
row persisted (`shell:~/.zsh_history`), db perms 0600, retention task
running. Plist written and verified, left disabled.

**Deferred:** unified-log gap backfill on restart (`log show --start`
from the last-seen cursor) — live stream only for now.

## Phase 4 — Optional (netflow, anomaly digests) ✅ (2026-06-12)

- **Netflow collector**: per-process flow *metadata* (byte counts) sampled
  from `nettop` every ~60s with jitter — no payloads, no pcap, no root.
  Deltas below 1 MB are dropped, so a quiet machine emits zero events.
  **Divergence from blueprint:** blueprint suggested a privileged pcap
  helper; `nettop` delivers the per-process story unprivileged, which fits
  the local-first/minimal-footprint posture better.
- **Anomaly digests**: `blackbox digest` (and a daily daemon task) writes
  `<data_dir>/digests/YYYY-MM-DD.md` — error counts vs the prior 24h window,
  deterministic anomaly flagging (≥3× jump and ≥10 events), top error
  sources, top network talkers, optional LLM-written narrative. Anomaly
  *detection* is code, not model output; the LLM only narrates.

**Verified:** `tests/test_phase4.py` passes — nettop CSV parsing (pids
summed per process), delta/threshold/counter-reset logic, live nettop
sample (26 processes), digest anomaly detection (12-event burst flagged,
steady process not), talker totals. Live smoke: 80s daemon run captured 4
netflow events alongside 157 unified-log events; `blackbox digest` produced
a correct digest with top talkers (Chrome 109.5 MB) and an LLM summary.

---

**Roadmap complete.** All phases 0–4 done. The hourly `blackbox-phase-runner`
scheduled task has nothing left to do and should be disabled.

Remaining deferred items (tracked above): template-level embedding dedup,
unified-log gap backfill on restart.
