from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import struct
from pathlib import Path

log = logging.getLogger(__name__)

from ..events import Event

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY,
    ts      REAL NOT NULL,
    source  TEXT NOT NULL,
    proc    TEXT NOT NULL DEFAULT '',
    raw     TEXT NOT NULL,
    text    TEXT NOT NULL,
    meta    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_source_ts ON events(source, ts);

CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
    raw, text, content='events', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
    INSERT INTO events_fts(rowid, raw, text) VALUES (new.id, new.raw, new.text);
END;
CREATE TRIGGER IF NOT EXISTS events_ad AFTER DELETE ON events BEGIN
    INSERT INTO events_fts(events_fts, rowid, raw, text)
    VALUES ('delete', old.id, old.raw, old.text);
END;

-- Per-source resume positions (file offsets, last-seen timestamps).
CREATE TABLE IF NOT EXISTS cursors (
    source TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""


class VectorStore:
    """SQLite + FTS5 + vectors: metadata, keyword, and semantic search in one
    transactional file.

    Vector leg has two modes:
      - sqlite-vec virtual table (preferred; needs an interpreter built with
        --enable-loadable-sqlite-extensions)
      - plain BLOB column + brute-force cosine scan in Python (fallback;
        zero native deps, fine for low millions of small vectors — and the
        candidate set is usually time-pre-filtered anyway)

    All calls funnel through asyncio.to_thread; a single writer connection
    in WAL mode is plenty at log volumes.
    """

    def __init__(self, path: Path, dim: int = 384):
        self.dim = dim
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;" + _SCHEMA
        )
        self._vec = self._try_load_sqlite_vec()
        if self._vec:
            self.db.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS events_vec "
                f"USING vec0(embedding float[{dim}])"
            )
        else:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS embeddings "
                "(id INTEGER PRIMARY KEY REFERENCES events(id), embedding BLOB)"
            )
        self.db.commit()
        os.chmod(path, 0o600)  # shell history + logs: owner-only
        self._lock = asyncio.Lock()

    def _try_load_sqlite_vec(self) -> bool:
        if not hasattr(self.db, "enable_load_extension"):
            log.info("interpreter lacks sqlite extension loading; "
                     "using brute-force vector scan")
            return False
        try:
            import sqlite_vec
            self.db.enable_load_extension(True)
            sqlite_vec.load(self.db)
            self.db.enable_load_extension(False)
            return True
        except Exception as exc:
            log.info("sqlite-vec unavailable (%s); using brute-force scan", exc)
            return False

    async def insert_batch(self, events: list[Event], embeddings: list[bytes]) -> None:
        async with self._lock:  # serialize writers; SQLite has one anyway
            await asyncio.to_thread(self._insert_batch, events, embeddings)

    def _insert_batch(self, events: list[Event], embeddings: list[bytes]) -> None:
        vec_table = ("INSERT INTO events_vec (rowid, embedding) VALUES (?, ?)"
                     if self._vec else
                     "INSERT INTO embeddings (id, embedding) VALUES (?, ?)")
        with self.db:  # one transaction per batch, not per event
            for ev, emb in zip(events, embeddings, strict=True):
                cur = self.db.execute(
                    "INSERT INTO events (ts, source, proc, raw, text, meta) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (ev.ts, ev.source, ev.proc, ev.raw, ev.text, ev.meta_json()),
                )
                self.db.execute(vec_table, (cur.lastrowid, emb))

    async def search(
        self,
        query_embedding: bytes | None,
        keywords: str | None,
        since: float | None = None,
        until: float | None = None,
        k: int = 20,
    ) -> list[dict]:
        """Hybrid retrieval: vector + FTS5 candidate lists fused with
        Reciprocal Rank Fusion, then time-filtered. Either leg may be None."""
        return await asyncio.to_thread(
            self._search, query_embedding, keywords, since, until, k
        )

    def _search(self, emb, keywords, since, until, k) -> list[dict]:
        ranks: dict[int, float] = {}
        RRF_K = 60
        if emb is not None:
            for rank, rowid in enumerate(self._vector_candidates(emb, k * 3)):
                ranks[rowid] = ranks.get(rowid, 0) + 1 / (RRF_K + rank)
        if keywords:
            rows = self.db.execute(
                "SELECT rowid FROM events_fts WHERE events_fts MATCH ? "
                "ORDER BY rank LIMIT ?",
                (keywords, k * 3),
            ).fetchall()
            for rank, (rowid,) in enumerate(rows):
                ranks[rowid] = ranks.get(rowid, 0) + 1 / (RRF_K + rank)
        if not ranks:
            return []

        ids = sorted(ranks, key=ranks.get, reverse=True)
        placeholders = ",".join("?" * len(ids))
        clauses, params = [f"id IN ({placeholders})"], list(ids)
        if since is not None:
            clauses.append("ts >= ?")
            params.append(since)
        if until is not None:
            clauses.append("ts <= ?")
            params.append(until)
        rows = self.db.execute(
            f"SELECT id, ts, source, proc, raw, text FROM events "
            f"WHERE {' AND '.join(clauses)}",
            params,
        ).fetchall()
        rows.sort(key=lambda r: ranks[r[0]], reverse=True)
        return [
            dict(zip(("id", "ts", "source", "proc", "raw", "text"), r))
            for r in rows[:k]
        ]

    def _vector_candidates(self, emb: bytes, n: int) -> list[int]:
        if self._vec:
            rows = self.db.execute(
                "SELECT rowid FROM events_vec WHERE embedding MATCH ? "
                "ORDER BY distance LIMIT ?",
                (emb, n),
            ).fetchall()
            return [r[0] for r in rows]
        # Brute-force: embeddings are L2-normalized, so dot product = cosine.
        q = struct.unpack(f"{self.dim}f", emb)
        scored = []
        for rowid, blob in self.db.execute("SELECT id, embedding FROM embeddings"):
            v = struct.unpack(f"{self.dim}f", blob)
            scored.append((sum(a * b for a, b in zip(q, v)), rowid))
        scored.sort(reverse=True)
        return [rowid for _, rowid in scored[:n]]

    def get_cursor(self, source: str) -> str | None:
        row = self.db.execute(
            "SELECT value FROM cursors WHERE source = ?", (source,)
        ).fetchone()
        return row[0] if row else None

    def set_cursor(self, source: str, value: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO cursors (source, value) VALUES (?, ?) "
                "ON CONFLICT(source) DO UPDATE SET value = excluded.value",
                (source, value),
            )

    async def purge_older_than(self, days: float) -> int:
        async with self._lock:
            return await asyncio.to_thread(self._purge, days)

    def _purge(self, days: float) -> int:
        import time
        cutoff = time.time() - days * 86400
        with self.db:
            if self._vec:
                self.db.execute(
                    "DELETE FROM events_vec WHERE rowid IN "
                    "(SELECT id FROM events WHERE ts < ?)", (cutoff,))
            else:
                self.db.execute(
                    "DELETE FROM embeddings WHERE id IN "
                    "(SELECT id FROM events WHERE ts < ?)", (cutoff,))
            cur = self.db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
        # Hand reclaimed WAL pages back to the OS; the db file itself
        # shrinks only on VACUUM, but stops growing once retention is hit.
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return cur.rowcount

    def count(self) -> int:
        return self.db.execute("SELECT count(*) FROM events").fetchone()[0]

    def close(self) -> None:
        self.db.close()
