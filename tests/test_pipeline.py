"""End-to-end pipeline test with a synthetic collector: proves the
stream -> queue -> batch -> embed (process pool) -> store path works and
that hybrid search returns the right events."""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path

# Force the stub embedder regardless of vendored models: this test checks
# pipeline mechanics at dim=64; test_semantic.py covers the real model.
os.environ["BLACKBOX_MODEL_DIR"] = "/nonexistent"

from blackbox.collectors.base import Collector
from blackbox.events import Event
from blackbox.pipeline import Batcher, Embedder
from blackbox.pipeline.embedder import embed_texts
from blackbox.store import VectorStore

DIM = 64  # small for test speed


class SyntheticCollector(Collector):
    name = "synthetic"

    def __init__(self, events: list[Event]):
        self._events = events

    async def stream(self) -> AsyncIterator[Event]:
        for e in self._events:
            yield e
            await asyncio.sleep(0)  # yield control like a real stream
        await asyncio.sleep(3600)   # then idle like a real stream


async def test_pipeline_end_to_end() -> None:
    now = time.time()
    events = [
        Event(source="shell", raw=": 0:0;git push", proc="git",
              text="user ran shell command: git push origin main", ts=now - 60),
        Event(source="shell", raw=": 0:0;rm -rf build", proc="rm",
              text="user ran shell command: rm -rf build", ts=now - 30),
        Event(source="unified_log", raw="disk I/O timeout on disk0", proc="kernel",
              text="kernel logged error: disk I/O timeout on <NUM>", ts=now - 10),
    ]

    with tempfile.TemporaryDirectory() as tmp:
        store = VectorStore(Path(tmp) / "test.db", dim=DIM)
        embedder = Embedder(dim=DIM, workers=1)
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=16)

        async def flush(batch: list[Event]) -> None:
            embs = await embedder.embed([e.text for e in batch])
            await store.insert_batch(batch, embs)

        batcher = Batcher(queue, sink=flush, max_events=2, max_age_s=0.2)
        tasks = [
            asyncio.create_task(SyntheticCollector(events).run(queue)),
            asyncio.create_task(batcher.run()),
        ]
        for _ in range(50):
            if store.count() == len(events):
                break
            await asyncio.sleep(0.1)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

        assert store.count() == 3, f"expected 3 events, got {store.count()}"

        # FTS leg finds exact tokens
        hits = await store.search(None, '"disk"', k=5)
        assert hits and hits[0]["proc"] == "kernel", hits

        # vector leg returns top-k; stub embeddings guarantee an exact text
        # match ranks first
        emb = embed_texts(["user ran shell command: git push origin main"], DIM)[0]
        hits = await store.search(emb, None, k=3)
        assert hits and "git push" in hits[0]["text"], hits

        # time filter excludes old events
        hits = await store.search(None, '"shell"', since=now - 40, k=5)
        assert all(h["ts"] >= now - 40 for h in hits), hits

        embedder.shutdown()
        store.close()
    print("ok: pipeline end-to-end (ingest -> embed -> store -> hybrid search)")


if __name__ == "__main__":
    asyncio.run(test_pipeline_end_to_end())
