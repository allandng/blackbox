"""A blackbox database of the synthetic week, moved so that it ends today.

    export BLACKBOX_DATA=/tmp/blackbox-demo TZ=America/New_York
    python evals/demo_db.py && blackbox api
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from blackbox.config import Config
from blackbox.pipeline.embedder import embed_texts
from blackbox.store import VectorStore
from evals.common import DIM, require_model
from evals.corpus import TZ, build


def main() -> None:
    require_model()
    cfg = Config()
    if cfg.db_path.exists():
        raise SystemExit(f"{cfg.db_path} exists; set BLACKBOX_DATA to an empty directory")
    cfg.ensure_dirs()
    events = build().events
    last = datetime.fromtimestamp(events[-1].ts, TZ)
    move = datetime.now(TZ).date() - last.date()
    for e in events:  # by calendar day, so 14:20 stays 14:20 when the clocks change
        local = datetime.fromtimestamp(e.ts, TZ) + timedelta(days=move.days)
        e.ts = local.timestamp()
    texts = sorted({e.text for e in events})
    vector = dict(zip(texts, embed_texts(texts, DIM)))
    store = VectorStore(cfg.db_path, dim=DIM)
    asyncio.run(store.insert_batch(events, [vector[e.text] for e in events]))
    print(f"{store.count()} synthetic events in {cfg.db_path}")
    store.close()


if __name__ == "__main__":
    main()
