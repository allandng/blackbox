"""Phase 4 tests: nettop parsing/delta logic and the anomaly digest."""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
from pathlib import Path

import pytest

os.environ["BLACKBOX_MODEL_DIR"] = "/nonexistent"  # stub embedder: mechanics only

from blackbox.collectors.netflow import NetflowCollector, flow_events, parse_nettop
from blackbox.digest import build_digest
from blackbox.events import Event
from blackbox.pipeline.embedder import embed_texts
from blackbox.store import VectorStore

DIM = 32

NETTOP_T0 = """,bytes_in,bytes_out,
launchd.1,0,0,
firefox.500,1000000,200000,
firefox.501,500000,100000,
backupd.700,10,10,
"""
NETTOP_T1 = """,bytes_in,bytes_out,
launchd.1,0,0,
firefox.500,9000000,1200000,
firefox.501,500000,100000,
backupd.700,20,15,
"""


def test_netflow_parse() -> None:
    t0, t1 = parse_nettop(NETTOP_T0), parse_nettop(NETTOP_T1)
    assert t0["firefox"] == (1_500_000, 300_000)  # pids summed per process
    events = flow_events(t0, t1, interval_s=60, min_bytes=1_000_000)
    assert len(events) == 1, events  # backupd/launchd below threshold
    ev = events[0]
    assert ev.proc == "firefox" and ev.source == "netflow"
    assert ev.meta == {"bytes_in": 8_000_000, "bytes_out": 1_000_000,
                       "interval_s": 60}
    assert "8.0 MB in" in ev.text and "1.0 MB out" in ev.text

    # counter reset (process restarted with lower totals) must not go negative
    reset = flow_events(t1, t0, interval_s=60, min_bytes=1_000_000)
    assert all(e.meta["bytes_in"] >= 0 for e in reset)
    print("ok  nettop parse + deltas + threshold + reset")


@pytest.mark.skipif(shutil.which("nettop") is None, reason="nettop exists on macOS only")
async def test_netflow_live() -> None:
    sample = await NetflowCollector()._sample()
    assert sample and all(
        isinstance(v, tuple) and len(v) == 2 for v in sample.values()
    ), "live nettop sample failed"
    print(f"ok  live nettop sample: {len(sample)} processes")


async def test_digest() -> None:
    now = time.time()
    events = []
    # prior window: quiet bluetoothd; current window: 12x error burst
    events += [Event(source="unified_log", raw="x", text="bt error",
                     proc="bluetoothd", ts=now - 30 * 3600) for _ in range(2)]
    events += [Event(source="unified_log", raw="x", text="bt error",
                     proc="bluetoothd", ts=now - 3600) for _ in range(12)]
    events += [Event(source="unified_log", raw="x", text="steady error",
                     proc="kernel", ts=now - 3600) for _ in range(4)]
    events.append(Event(source="shell", raw="x", text="user ran shell command: ls",
                        ts=now - 1800))
    events.append(Event(source="netflow", raw="x", text="flow", proc="firefox",
                        ts=now - 900,
                        meta={"bytes_in": 5_000_000, "bytes_out": 1_000_000}))

    with tempfile.TemporaryDirectory() as tmp:
        store = VectorStore(Path(tmp) / "t.db", dim=DIM)
        await store.insert_batch(events, embed_texts([e.text for e in events], DIM))
        md = build_digest(store, llm=None, hours=24.0)
        store.close()

    assert "bluetoothd: 12 events (was 2)" in md, md     # anomaly flagged
    assert "kernel" not in md.split("Anomalies")[1], md   # steady proc is not
    assert "firefox: 6.0 MB" in md, md                    # talker totaled
    assert "shell commands: 1" in md, md
    print("ok  digest: anomaly detection, talkers, counts")


if __name__ == "__main__":
    test_netflow_parse()
    asyncio.run(test_netflow_live())
    asyncio.run(test_digest())
    print("ok: phase 4")
