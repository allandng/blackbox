from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from pathlib import Path

from .llm import LLM
from .store import VectorStore

log = logging.getLogger(__name__)

# A process is anomalous when its error volume jumped vs the previous
# window. Deterministic code decides WHAT is anomalous; the LLM only
# narrates. Thresholds: at least MIN_EVENTS now and RATIO x the prior count.
RATIO = 3.0
MIN_EVENTS = 10


def _counts_by_proc(store: VectorStore, since: float, until: float) -> dict[str, int]:
    rows = store.db.execute(
        "SELECT proc, count(*) FROM events "
        "WHERE source = 'unified_log' AND ts >= ? AND ts < ? GROUP BY proc",
        (since, until),
    ).fetchall()
    return dict(rows)


def build_digest(store: VectorStore, llm: LLM | None, hours: float = 24.0) -> str:
    """Render a markdown 'what changed' digest for the last `hours`,
    comparing against the window before it."""
    now = time.time()
    since = now - hours * 3600
    curr = _counts_by_proc(store, since, now)
    prior = _counts_by_proc(store, since - hours * 3600, since)

    anomalies = sorted(
        (
            (proc, n, prior.get(proc, 0))
            for proc, n in curr.items()
            if n >= MIN_EVENTS and n >= RATIO * max(prior.get(proc, 0), 1)
        ),
        key=lambda x: -x[1],
    )

    shell = store.db.execute(
        "SELECT count(*) FROM events WHERE source = 'shell' AND ts >= ?", (since,)
    ).fetchone()[0]
    top_errors = store.db.execute(
        "SELECT proc, count(*) c FROM events WHERE source = 'unified_log' "
        "AND ts >= ? GROUP BY proc ORDER BY c DESC LIMIT 5", (since,)
    ).fetchall()
    talkers = store.db.execute(
        "SELECT proc, meta FROM events WHERE source = 'netflow' AND ts >= ?",
        (since,),
    ).fetchall()
    by_talker: dict[str, int] = {}
    for proc, meta in talkers:
        m = json.loads(meta)
        by_talker[proc] = by_talker.get(proc, 0) + m.get("bytes_in", 0) + m.get("bytes_out", 0)
    top_talkers = sorted(by_talker.items(), key=lambda x: -x[1])[:5]

    day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    lines = [
        f"# blackbox digest — {day} (last {hours:.0f}h)",
        "",
        f"- shell commands: {shell}",
        f"- log events: {sum(curr.values())} (prior window: {sum(prior.values())})",
        "",
        "## Top error sources",
        *(f"- {proc or 'unknown'}: {c}" for proc, c in top_errors),
    ]
    if top_talkers:
        lines += ["", "## Top network talkers",
                  *(f"- {p}: {b / 1e6:.1f} MB" for p, b in top_talkers)]
    if anomalies:
        lines += ["", "## Anomalies (error volume jumped vs prior window)",
                  *(f"- {proc}: {n} events (was {was})" for proc, n, was in anomalies)]
    else:
        lines += ["", "_No anomalies: no process tripled its error volume._"]

    skeleton = "\n".join(lines)
    if llm is not None and llm.available():
        try:
            narrative = llm.chat(
                "You write a 2-4 sentence ops summary of a daily system "
                "telemetry digest. Plain language, no speculation beyond "
                "the data, lead with anomalies if any.",
                skeleton,
                max_tokens=200,
            )
            skeleton += f"\n\n## Summary\n{narrative.strip()}\n"
        except Exception as exc:
            log.warning("digest narrative failed (%s); stats-only digest", exc)
    return skeleton


def write_digest(store: VectorStore, llm: LLM | None, data_dir: Path,
                 hours: float = 24.0) -> Path:
    text = build_digest(store, llm, hours)
    out_dir = data_dir / "digests"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{datetime.now():%Y-%m-%d}.md"
    path.write_text(text)
    return path


async def daily_digest_loop(store: VectorStore, llm: LLM | None,
                            data_dir: Path) -> None:
    """Daemon task: one digest per day. Runs the first pass an hour after
    startup (so there's data), then every 24h."""
    await asyncio.sleep(3600)
    while True:
        try:
            path = await asyncio.to_thread(write_digest, store, llm, data_dir)
            log.info("digest written: %s", path)
        except Exception:
            log.exception("digest failed")
        await asyncio.sleep(24 * 3600)
