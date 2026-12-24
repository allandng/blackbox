"""Phase 3 tests: secret scrubbing, retention purge (events + FTS +
embeddings), and shell-history cursor resume."""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
from pathlib import Path

os.environ["BLACKBOX_MODEL_DIR"] = "/nonexistent"  # stub embedder: mechanics only

from blackbox.collectors.shell_history import ShellHistoryCollector
from blackbox.events import Event
from blackbox.pipeline.embedder import embed_texts
from blackbox.pipeline.scrub import scrub_text
from blackbox.store import VectorStore

DIM = 32


def test_scrub() -> None:
    cases = [
        ("aws configure set key AKIAIOSFODNN7EXAMPLE", "<AWS_KEY>"),
        ("git clone https://ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/x/y",
         "<GITHUB_TOKEN>"),
        ("curl -H 'Authorization: Bearer sOmEtOkEnVaLuE12345678'", "Bearer <TOKEN>"),
        ("export OPENAI_API_KEY=sk-proj-abc123def456ghi789jkl", "<API_KEY>"),
        ("mysql -u root --password=hunter2secret", "password=<REDACTED>"),
        ("token: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r"
         "_wW1gFWFOEjXk", "<JWT>"),
    ]
    for dirty, expect in cases:
        clean = scrub_text(dirty)
        assert expect in clean, (dirty, clean)
    benign = "user ran shell command: git push origin main"
    assert scrub_text(benign) == benign
    print("ok  scrubber masks tokens, leaves benign text alone")


async def test_retention() -> None:
    now = time.time()
    old = [Event(source="t", raw=f"old event {i}", text=f"old event {i}",
                 ts=now - 10 * 86400) for i in range(5)]
    new = [Event(source="t", raw=f"new event {i}", text=f"new event {i}",
                 ts=now) for i in range(3)]
    with tempfile.TemporaryDirectory() as tmp:
        store = VectorStore(Path(tmp) / "t.db", dim=DIM)
        events = old + new
        await store.insert_batch(events, embed_texts([e.text for e in events], DIM))
        assert store.count() == 8

        deleted = await store.purge_older_than(7.0)
        assert deleted == 5 and store.count() == 3, (deleted, store.count())
        # FTS must not serve ghosts of purged rows
        hits = await store.search(None, '"old"', k=10)
        assert hits == [], hits
        # embeddings purged too, whichever vector backend loaded
        table = "events_vec" if store._vec else "embeddings"
        n_emb = store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        assert n_emb == 3, n_emb
        store.close()
    print("ok  retention purges events + fts + embeddings")


async def test_cursor_resume() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        hist = Path(tmp) / "history"
        hist.write_text(": 1718000000:0;old command\n")
        store = VectorStore(Path(tmp) / "t.db", dim=DIM)

        async def collect_once(n_expected: int) -> list[str]:
            coll = ShellHistoryCollector(histfile=hist, poll_s=0.05, cursors=store)
            got: list[str] = []
            async def consume():
                async for ev in coll.stream():
                    got.append(ev.text)
                    if len(got) >= n_expected:
                        break
            try:
                await asyncio.wait_for(consume(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
            return got

        # First run starts at EOF: the pre-existing line is not ingested,
        # and appended lines are.
        task = asyncio.ensure_future(collect_once(1))
        await asyncio.sleep(0.2)
        with open(hist, "a") as f:
            f.write(": 1718000001:0;first new command\n")
        got = await task
        assert got == ["user ran shell command: first new command"], got

        # "Restart": a fresh collector resumes from the persisted cursor —
        # no re-ingest of what run 1 consumed, picks up what landed while down.
        with open(hist, "a") as f:
            f.write(": 1718000002:0;typed while daemon was down\n")
        got = await collect_once(1)
        assert got == ["user ran shell command: typed while daemon was down"], got
        store.close()
    print("ok  cursor resume: no re-ingest, no gap")


if __name__ == "__main__":
    test_scrub()
    asyncio.run(test_retention())
    asyncio.run(test_cursor_resume())
    print("ok: hardening")
