from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from datetime import datetime

from ..events import Event
from .base import Collector

# Mask volatile tokens so near-identical messages canonicalize to the same
# embedded text (poor man's Drain3 — replaced by real template mining in
# phase 1).
_MASKS = [
    (re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b"), "<IP>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<HEX>"),
    (re.compile(r"\b[0-9a-fA-F-]{36}\b"), "<UUID>"),
    (re.compile(r"\b\d{4,}\b"), "<NUM>"),
]


def canonicalize(msg: str) -> str:
    for pattern, token in _MASKS:
        msg = pattern.sub(token, msg)
    return msg


class UnifiedLogCollector(Collector):
    """Streams the macOS unified log via `log stream --style ndjson`.

    Pure push: the OS subprocess blocks until events exist; we never poll.
    Filtered to errors/faults to keep volume sane — widen the predicate as
    retention/templating mature. Drop-tolerant: under pressure we'd rather
    sample syslog than stall shell-history ingestion.
    """

    name = "unified_log"
    drop_when_full = True

    # 16 = Error, 17 = Fault. (`log stream --level` only widens verbosity —
    # default/info/debug — it cannot narrow to errors; a predicate can.)
    def __init__(self, predicate: str = "messageType == 16 OR messageType == 17"):
        self.predicate = predicate

    async def stream(self) -> AsyncIterator[Event]:
        proc = await asyncio.create_subprocess_exec(
            "log", "stream", "--style", "ndjson", "--predicate", self.predicate,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdout is not None
        try:
            async for raw_line in proc.stdout:
                event = self._parse(raw_line)
                if event:
                    yield event
            raise RuntimeError("log stream exited")  # base.run() restarts us
        finally:
            if proc.returncode is None:
                proc.terminate()

    def _parse(self, raw_line: bytes) -> Event | None:
        try:
            rec = json.loads(raw_line)
        except json.JSONDecodeError:
            return None
        msg = rec.get("eventMessage", "")
        if not msg:
            return None
        proc_name = rec.get("processImagePath", "").rsplit("/", 1)[-1] or "unknown"
        ts = self._parse_ts(rec.get("timestamp", ""))
        return Event(
            source=self.name,
            raw=msg,
            text=f"{proc_name} logged {rec.get('messageType', 'event').lower()}: "
                 f"{canonicalize(msg)}",
            ts=ts,
            proc=proc_name,
            meta={"subsystem": rec.get("subsystem", ""), "type": rec.get("messageType", "")},
        )

    @staticmethod
    def _parse_ts(stamp: str) -> float:
        # "2026-06-12 03:14:15.926535-0700"
        try:
            return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S.%f%z").timestamp()
        except ValueError:
            import time
            return time.time()
