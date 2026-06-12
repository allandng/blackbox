from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from ..events import Event

log = logging.getLogger(__name__)


class Batcher:
    """Drains the ingest queue and flushes batches downstream.

    Flush policy: whichever comes first of `max_events` or `max_age_s` since
    the first event in the batch. This amortizes embedding calls and SQLite
    transactions (the two per-event costs) while bounding latency for
    sparse periods.
    """

    def __init__(
        self,
        queue: asyncio.Queue[Event],
        sink: Callable[[list[Event]], Awaitable[None]],
        max_events: int = 64,
        max_age_s: float = 2.0,
    ):
        self.queue = queue
        self.sink = sink
        self.max_events = max_events
        self.max_age_s = max_age_s

    async def run(self) -> None:
        while True:
            batch = [await self.queue.get()]  # block until there's work
            deadline = asyncio.get_running_loop().time() + self.max_age_s
            while len(batch) < self.max_events:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    batch.append(
                        await asyncio.wait_for(self.queue.get(), timeout=remaining)
                    )
                except TimeoutError:
                    break
            try:
                await self.sink(batch)
            except Exception:
                log.exception("flush of %d events failed; batch dropped", len(batch))
