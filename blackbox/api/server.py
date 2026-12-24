from __future__ import annotations

import asyncio
import re
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime

from fastapi import FastAPI
from pydantic import BaseModel

from ..config import Config
from ..llm import LLM, TimeWindow, answer, check_citations, extract_window
from ..pipeline.embedder import QUERY_PREFIX, embed_texts
from ..store import VectorStore

cfg = Config()
store: VectorStore | None = None
llm: LLM | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global store, llm
    store = VectorStore(cfg.db_path, dim=cfg.embed_dim)
    candidate = LLM(cfg.llm_base_url, cfg.llm_model)
    llm = candidate if await asyncio.to_thread(candidate.available) else None
    if llm is None:
        # Degraded mode: retrieval still works, /query returns events
        # without a synthesized answer.
        import logging
        logging.getLogger(__name__).warning(
            "no LLM at %s; running retrieval-only", cfg.llm_base_url
        )
    yield
    store.close()


app = FastAPI(title="blackbox", lifespan=lifespan)


class Query(BaseModel):
    question: str
    hours: float | None = None  # explicit override skips extraction
    k: int = 20


@app.post("/query")
async def query(q: Query):
    """Full loop: time-range extraction -> hybrid retrieval (vector + FTS,
    RRF) -> chronological context -> cited answer from the local LLM."""
    now = time.time()
    if q.hours is not None:
        window = TimeWindow(now - q.hours * 3600, now, "explicit")
    else:
        window = await asyncio.to_thread(extract_window, q.question, llm, now)

    emb = await asyncio.to_thread(
        embed_texts, [QUERY_PREFIX + q.question], cfg.embed_dim
    )
    hits = await store.search(
        query_embedding=emb[0],
        keywords=_fts_or(q.question),
        since=window.start,
        until=window.end,
        k=q.k,
    )
    # Chronological order with absolute timestamps: the LLM reasons over
    # time from this rendering, not from embeddings (docs/ARCHITECTURE.md rule 1).
    hits.sort(key=lambda h: h["ts"])
    context = "\n".join(
        f"[{h['id']}] {datetime.fromtimestamp(h['ts']):%Y-%m-%d %H:%M:%S} "
        f"({h['source']}/{h['proc']}) {h['text']}"
        for h in hits
    )

    answered = (
        await asyncio.to_thread(answer, llm, q.question, context)
        if llm is not None
        else None
    )
    return {
        "answer": answered,
        "citations": (None if answered is None else
                      check_citations(answered, (h["id"] for h in hits))),
        "window": asdict(window),
        "hits": hits,
        "context": context,
    }


@app.get("/stats")
async def stats():
    return {
        "events": store.count(),
        "db": str(cfg.db_path),
        "llm": f"{cfg.llm_model} @ {cfg.llm_base_url}" if llm else "unavailable",
    }


def _fts_or(question: str) -> str | None:
    """Quoted terms split the way FTS5 splits them. A word with punctuation
    inside ("10.0.0.1", "id_rsa") also searches as a phrase."""
    terms: list[str] = []
    for word in question.split():
        parts = re.findall(r"[^\W_]+", word)
        if len(parts) > 1:
            terms.append(" ".join(parts))
        terms += [p for p in parts if len(p) > 2]
    return " OR ".join(f'"{t}"' for t in dict.fromkeys(terms)) or None


def main() -> None:
    import uvicorn
    uvicorn.run(app, host=cfg.api_host, port=cfg.api_port)
