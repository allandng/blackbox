from __future__ import annotations

import abc
import asyncio
import logging
from collections.abc import AsyncIterator

from ..events import Event

log = logging.getLogger(__name__)


class Collector(abc.ABC):
    """A source of events. Subclasses implement `stream()` as an async
    generator that yields Events, blocking on I/O (never busy-polling).

    `run()` pumps the stream into the shared bounded queue. The `await
    queue.put(...)` is the backpressure point: if the embedder falls behind,
    every collector pauses here instead of buffering unboundedly.
    """

    name: str = "collector"

    # Drop-tolerant sources set this True: on a full queue they sample
    # (drop) instead of stalling, so a noisy source can't starve others.
    drop_when_full: bool = False

    @abc.abstractmethod
    def stream(self) -> AsyncIterator[Event]: ...

    async def run(self, queue: asyncio.Queue[Event]) -> None:
        backoff = 1.0
        while True:
            try:
                async for event in self.stream():
                    if self.drop_when_full:
                        try:
                            queue.put_nowait(event)
                        except asyncio.QueueFull:
                            log.debug("%s: queue full, dropped event", self.name)
                    else:
                        await queue.put(event)
                    backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: stream died, restarting in %.0fs", self.name, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)
