"""The time window must filter inside both retrieval legs, on both vector
backends. Filtering after top-k lets similar events outside the window use up
every candidate slot."""
from __future__ import annotations

import asyncio
import struct

import pytest

from blackbox.events import Event
from blackbox.store import VectorStore

NOW = 1_780_000_000.0
HOUR = 3600.0
QUERY = struct.pack("4f", 1, 0, 0, 0)

LEGS = {
    "vector": (QUERY, None),
    "fts": (None, '"disk"'),
    "hybrid": (QUERY, '"disk"'),
}


def _vec(cosine: float) -> bytes:
    return struct.pack("4f", cosine, (1 - cosine**2) ** 0.5, 0, 0)


@pytest.fixture(params=["sqlite-vec", "brute-force"])
def store(request, tmp_path, monkeypatch):
    if request.param == "brute-force":
        monkeypatch.setattr(VectorStore, "_try_load_sqlite_vec", lambda self: False)
    s = VectorStore(tmp_path / "t.db", dim=4)
    if request.param == "sqlite-vec" and not s._vec:
        pytest.skip("this Python cannot load sqlite extensions")
    yield s
    s.close()


def _insert(store: VectorStore, rows: list[tuple[str, float, float]]) -> None:
    """rows: (text, ts, cosine similarity to QUERY)"""
    events = [Event(source="t", raw=text, text=text, ts=ts) for text, ts, _ in rows]
    asyncio.run(store.insert_batch(events, [_vec(c) for *_, c in rows]))


def _search(store: VectorStore, leg: str, **kw) -> list[dict]:
    emb, keywords = LEGS[leg]
    return asyncio.run(store.search(emb, keywords, **kw))


# Shorter text scores higher in BM25, so "disk timeout" outranks the longer
# in-window line in the FTS leg as well as in the vector leg.
def _decoys(first_ts: float) -> list[tuple[str, float, float]]:
    return [("disk timeout", first_ts - i, 0.99) for i in range(65)]


def _targets(first_ts: float) -> list[tuple[str, float, float]]:
    return [(f"disk timeout again number {i}", first_ts - i, 0.90) for i in range(5)]


@pytest.mark.parametrize("leg", LEGS)
def test_older_lookalikes_do_not_crowd_out_the_window(store, leg):
    _insert(store, _decoys(NOW - 24 * HOUR) + _targets(NOW - HOUR))
    hits = _search(store, leg, since=NOW - 2 * HOUR)
    assert sum("again" in h["text"] for h in hits) == 5
    assert len(hits) == 5


@pytest.mark.parametrize("leg", LEGS)
def test_newer_lookalikes_do_not_crowd_out_the_window(store, leg):
    _insert(store, _targets(NOW - 25 * HOUR) + _decoys(NOW - HOUR))
    hits = _search(store, leg, since=NOW - 26 * HOUR, until=NOW - 24 * HOUR)
    assert sum("again" in h["text"] for h in hits) == 5
    assert len(hits) == 5


@pytest.mark.parametrize("leg", LEGS)
def test_window_includes_start_and_excludes_end(store, leg):
    _insert(store, [("disk at start", NOW - HOUR, 0.9), ("disk at end", NOW, 0.9)])
    hits = _search(store, leg, since=NOW - HOUR, until=NOW)
    assert [h["text"] for h in hits] == ["disk at start"]


@pytest.mark.parametrize("leg", LEGS)
def test_best_match_comes_first_and_k_is_respected(store, leg):
    # Inserted worst first and stamped newest-worst, so neither row order nor
    # recency gives the right answer.
    rows = [("disk" + " filler" * n, NOW - 60 * (9 - n), 1 - n / 10) for n in range(8, -1, -1)]
    _insert(store, rows)
    hits = _search(store, leg, since=NOW - HOUR, until=NOW, k=3)
    assert [h["text"].count("filler") for h in hits] == [0, 1, 2]


def test_event_found_by_both_legs_beats_the_top_of_one_leg(store):
    _insert(store, [("alpha", NOW - 3, 0.99), ("disk beta", NOW - 2, 0.90),
                    ("disk", NOW - 1, 0.10)])
    hits = _search(store, "hybrid", since=NOW - HOUR, until=NOW)
    assert hits[-1]["text"] == "alpha"
