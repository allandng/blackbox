"""Phase 1 exit criterion: semantic queries return relevant episodes.

Requires the vendored model (models/bge-small-en-v1.5) and drain3 — skips
with a message otherwise. Embeds a corpus of NL-rendered events where the
right answer shares no keywords with the query, so only real semantic
similarity can rank it first.
"""
from __future__ import annotations

import asyncio
import tempfile
import time
from pathlib import Path

from blackbox.events import Event
from blackbox.pipeline.canonicalize import Canonicalizer
from blackbox.pipeline.embedder import MODEL_DIR, QUERY_PREFIX, embed_texts

DIM = 384

CORPUS = [
    "user ran shell command: git push origin main",
    "kernel logged error: disk I/O timeout on <NUM>",
    "bluetoothd logged error: connection to peripheral <HEX> dropped",
    "user ran shell command: docker compose up -d postgres",
    "WindowServer logged error: display configuration changed unexpectedly",
    "user ran shell command: rm -rf node_modules && npm install",
]

# (query with no keyword overlap with its target, expected corpus index)
QUERIES = [
    ("problems with storage hardware acting slow", 1),
    ("wireless headphones keep disconnecting", 2),
    ("did I start the database recently", 3),
    ("reinstalled javascript dependencies from scratch", 5),
]


async def _run() -> None:
    if not MODEL_DIR.is_dir():
        print(f"SKIP: no model at {MODEL_DIR}")
        return

    from blackbox.store import VectorStore

    now = time.time()
    events = [
        Event(source="test", raw=t, text=t, ts=now - i)
        for i, t in enumerate(CORPUS)
    ]
    with tempfile.TemporaryDirectory() as tmp:
        store = VectorStore(Path(tmp) / "test.db", dim=DIM)
        await store.insert_batch(events, embed_texts(CORPUS, DIM))

        correct = 0
        for query, expected in QUERIES:
            emb = embed_texts([QUERY_PREFIX + query], DIM)[0]
            hits = await store.search(emb, keywords=None, k=1)
            got = hits[0]["text"]
            ok = got == CORPUS[expected]
            correct += ok
            print(f"{'ok ' if ok else 'MISS'} {query!r} -> {got!r}")
        assert correct == len(QUERIES), f"{correct}/{len(QUERIES)} semantic hits"
        store.close()

    # Drain3: message variants must collapse to one template/cluster.
    with tempfile.TemporaryDirectory() as tmp:
        canon = Canonicalizer(Path(tmp))
        if canon._miner is None:
            print("SKIP: drain3 not installed")
            return
        variants = [
            "backupd logged error: failed to mount volume Photos at <HEX>",
            "backupd logged error: failed to mount volume Music at <HEX>",
            "backupd logged error: failed to mount volume Work at <HEX>",
        ]
        ids, texts = set(), []
        for v in variants:
            ev = Event(source="unified_log", raw=v, text=v, proc="backupd")
            canon.apply(ev)
            ids.add(ev.meta["template_id"])
            texts.append(ev.text)
        assert len(ids) == 1, f"expected 1 cluster, got {ids}"
        # Streaming semantics: the first occurrence is stored before a
        # second variant exists, so only events 2+ are guaranteed to share
        # the stabilized <*> template.
        assert texts[1] == texts[2] and "<*>" in texts[1], texts
        print(f"ok  drain3 collapsed variants -> {texts[1]!r} (1 cluster)")

    print("ok: semantic retrieval + template mining")


if __name__ == "__main__":
    asyncio.run(_run())
