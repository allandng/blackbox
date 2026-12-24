"""Shared by the eval runners: the stored corpus, the cases, and intervals."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import random
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from evals.corpus import TZ

EVALS = Path(__file__).parent
CACHE = EVALS / ".cache"
RESULTS = EVALS / "results"
DIM = 384

# blackbox reads "yesterday" in the machine's time zone; the corpus has its own.
os.environ["TZ"] = str(TZ)
time.tzset()


def require_model() -> None:
    """The stub embedder would give numbers that mean nothing."""
    from blackbox.pipeline.embedder import MODEL_DIR
    if not (MODEL_DIR / "model.safetensors").is_file():
        raise SystemExit(f"FAIL: no embedding model at {MODEL_DIR} (see README quick start)")


def load_cases(split: str) -> list[dict]:
    path = EVALS / "cases" / f"{split}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def stored_corpus(corpus, now: float) -> Path:
    """A blackbox database of every event before `now`, built once and cached.
    Later events are absent, as they would be if the question were asked then."""
    from blackbox.pipeline.embedder import embed_texts
    from blackbox.store import VectorStore

    key = corpus.sha256()[:12]
    path = CACHE / f"{key}-{int(now)}.db"
    if path.exists():
        return path
    CACHE.mkdir(exist_ok=True)
    texts = sorted({e.text for e in corpus.events})
    vectors = CACHE / f"{key}.vectors"
    if not vectors.exists():
        print(f"embedding {len(texts)} distinct texts for {len(corpus.events)} events", flush=True)
        vectors.write_bytes(b"".join(embed_texts(texts, DIM)))
    blob, size = vectors.read_bytes(), 4 * DIM
    vector = {t: blob[i * size:(i + 1) * size] for i, t in enumerate(texts)}
    events = [e for e in corpus.events if e.ts < now]
    partial = path.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    store = VectorStore(partial, dim=DIM)
    asyncio.run(store.insert_batch(events, [vector[e.text] for e in events]))
    last = store.db.execute("SELECT max(id), count(*) FROM events").fetchone()
    assert last == (len(events), len(events)), "ids must follow corpus order"
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    store.close()
    partial.rename(path)
    return path


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p * (len(ordered) - 1)))]


def bootstrap(rows: list[dict], stat: Callable[[list[dict]], float],
              draws: int = 5000) -> tuple[float, float]:
    """95% interval for a mean, resampling whole incidents: questions about one
    incident succeed and fail together."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["incident"]].append(row)
    keys, rng = sorted(groups), random.Random(0)
    stats = sorted(
        stat([r for k in rng.choices(keys, k=len(keys)) for r in groups[k]]) for _ in range(draws))
    return stats[int(0.025 * draws)], stats[int(0.975 * draws) - 1]


def machine() -> dict:
    cpu = platform.processor() or platform.machine()
    try:
        cpu = next(line.split(":", 1)[1].strip() for line in open("/proc/cpuinfo")
                   if line.startswith("model name"))
    except (OSError, StopIteration):
        pass
    return {"cpu": cpu, "cores": os.cpu_count(), "os": f"{platform.system()} {platform.machine()}",
            "python": platform.python_version(), "sqlite": sqlite3.sqlite_version}
