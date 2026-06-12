from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator

from ..events import Event
from .base import Collector


def parse_nettop(csv: str) -> dict[str, tuple[int, int]]:
    """nettop -P -L 1 -x -J bytes_in,bytes_out ->
    {process_name: (bytes_in, bytes_out)} (totals since boot)."""
    totals: dict[str, tuple[int, int]] = {}
    for line in csv.splitlines():
        parts = line.split(",")
        if len(parts) < 3 or not parts[0]:
            continue  # header / blank name
        name = parts[0].rsplit(".", 1)[0]  # "firefox.123" -> "firefox"
        try:
            b_in, b_out = int(parts[1]), int(parts[2])
        except ValueError:
            continue  # header row
        prev = totals.get(name, (0, 0))
        totals[name] = (prev[0] + b_in, prev[1] + b_out)  # sum a proc's pids
    return totals


def flow_events(
    prev: dict[str, tuple[int, int]],
    curr: dict[str, tuple[int, int]],
    interval_s: float,
    min_bytes: int,
) -> list[Event]:
    """Delta two samples into per-process flow summary events. Quiet
    processes (< min_bytes moved) emit nothing — volume stays tiny."""
    events = []
    now = time.time()
    for name, (b_in, b_out) in curr.items():
        p_in, p_out = prev.get(name, (b_in, b_out))
        d_in, d_out = b_in - p_in, b_out - p_out
        if d_in < 0 or d_out < 0:  # counter reset (proc restarted)
            d_in, d_out = b_in, b_out
        if d_in + d_out < min_bytes:
            continue
        mb_in, mb_out = d_in / 1e6, d_out / 1e6
        events.append(Event(
            source="netflow",
            raw=f"{name} bytes_in={d_in} bytes_out={d_out} interval={interval_s:.0f}s",
            # NL rendering, no numbers that vary per sample beyond coarse
            # magnitude: keeps near-identical flow events embedding together.
            text=f"process {name} transferred about {mb_in:.1f} MB in and "
                 f"{mb_out:.1f} MB out over the last minute",
            ts=now,
            proc=name,
            meta={"bytes_in": d_in, "bytes_out": d_out, "interval_s": interval_s},
        ))
    return events


class NetflowCollector(Collector):
    """Flow *metadata* only — per-process byte counts sampled from `nettop`
    (no payloads, no pcap, no elevated privileges). One short-lived
    subprocess per interval; deltas below min_bytes are dropped, so a
    quiet machine emits zero events."""

    name = "netflow"
    drop_when_full = True

    def __init__(self, interval_s: float = 60.0, min_bytes: int = 1_000_000):
        self.interval_s = interval_s
        self.min_bytes = min_bytes

    async def _sample(self) -> dict[str, tuple[int, int]]:
        proc = await asyncio.create_subprocess_exec(
            "nettop", "-P", "-L", "1", "-x", "-J", "bytes_in,bytes_out",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate()
        return parse_nettop(out.decode("utf-8", errors="replace"))

    async def stream(self) -> AsyncIterator[Event]:
        prev = await self._sample()
        while True:
            # Jitter so periodic work never phase-aligns with other timers.
            await asyncio.sleep(self.interval_s + random.uniform(-3, 3))
            curr = await self._sample()
            for event in flow_events(prev, curr, self.interval_s, self.min_bytes):
                yield event
            prev = curr
