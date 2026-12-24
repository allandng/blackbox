from __future__ import annotations

import asyncio
import logging
import signal

from .collectors import (Collector, NetflowCollector, ShellHistoryCollector,
                         UnifiedLogCollector)
from .config import Config
from .digest import daily_digest_loop
from .events import Event
from .llm import LLM
from .pipeline import Batcher, Canonicalizer, Embedder
from .pipeline.scrub import scrub
from .store import VectorStore

log = logging.getLogger("blackbox.daemon")


class Daemon:
    """Wires collectors -> bounded queue -> batcher -> embedder -> store.

    Single event loop for all I/O; the only CPU-heavy stage (embedding)
    lives in the Embedder's worker process. See docs/ARCHITECTURE.md §1.
    """

    def __init__(self, cfg: Config, collectors: list[Collector] | None = None):
        self.cfg = cfg
        cfg.ensure_dirs()
        self.queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=cfg.queue_size)
        self.embedder = Embedder(dim=cfg.embed_dim, workers=cfg.embed_workers)
        self.store = VectorStore(cfg.db_path, dim=cfg.embed_dim)
        self.canonicalizer = Canonicalizer(cfg.data_dir)
        self.collectors = collectors or [
            ShellHistoryCollector(cursors=self.store),
            UnifiedLogCollector(),
            NetflowCollector(),
        ]

    async def _flush(self, batch: list[Event]) -> None:
        for event in batch:
            scrub(event)  # secrets must die before canonicalize/persist
            self.canonicalizer.apply(event)
        embeddings = await self.embedder.embed([e.text for e in batch])
        await self.store.insert_batch(batch, embeddings)
        log.info("flushed %d events (total %d)", len(batch), self.store.count())

    async def _retention_loop(self) -> None:
        """Purge events past retention every hour. Keeps the database at a
        bounded steady-state size instead of growing forever."""
        while True:
            try:
                deleted = await self.store.purge_older_than(self.cfg.retention_days)
                if deleted:
                    log.info("retention: purged %d events older than %.1fd",
                             deleted, self.cfg.retention_days)
            except Exception:
                log.exception("retention pass failed")
            await asyncio.sleep(3600)

    async def run(self) -> None:
        batcher = Batcher(
            self.queue,
            sink=self._flush,
            max_events=self.cfg.batch_max_events,
            max_age_s=self.cfg.batch_max_age_s,
        )
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)

        tasks = [asyncio.create_task(c.run(self.queue), name=c.name)
                 for c in self.collectors]
        tasks.append(asyncio.create_task(batcher.run(), name="batcher"))
        tasks.append(asyncio.create_task(self._retention_loop(), name="retention"))
        tasks.append(asyncio.create_task(
            daily_digest_loop(self.store, LLM(self.cfg.llm_base_url, self.cfg.llm_model),
                              self.cfg.data_dir),
            name="digest"))
        log.info("blackbox daemon up: %d collectors -> %s",
                 len(self.collectors), self.cfg.db_path)

        await stop.wait()
        log.info("shutting down")
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.embedder.shutdown()
        self.store.close()
