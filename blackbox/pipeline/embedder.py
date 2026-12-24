from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import struct
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

log = logging.getLogger(__name__)

# Vendored model weights (air gap: downloaded once, hash-pinned in
# docs/ROADMAP_STATUS.md). BLACKBOX_MODEL_DIR overrides; point it at a
# nonexistent path to force the stub.
MODEL_DIR = Path(
    os.environ.get(
        "BLACKBOX_MODEL_DIR",
        Path(__file__).resolve().parents[2] / "models" / "bge-small-en-v1.5",
    )
)

# BGE retrieval asymmetry: queries get this prefix, documents do not.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

_model = None  # per-process singleton (embed worker, or the API process)


def _load_model():
    global _model
    if _model is None and MODEL_DIR.is_dir():
        from sentence_transformers import SentenceTransformer

        log.info("loading embedding model from %s", MODEL_DIR)
        _model = SentenceTransformer(str(MODEL_DIR), device="cpu")
    return _model


def embed_texts(texts: list[str], dim: int) -> list[bytes]:
    """Embed to L2-normalized float32 blobs. Uses the vendored model when
    present, else the deterministic stub (keeps the pipeline runnable with
    zero ML deps). May be CPU-heavy — call from a worker, not the loop."""
    model = _load_model()
    if model is None:
        return _stub_batch(texts, dim)
    vecs = model.encode(
        texts, normalize_embeddings=True, batch_size=32, show_progress_bar=False
    )
    if len(vecs[0]) != dim:
        raise ValueError(
            f"model produces {len(vecs[0])}-dim vectors but store is {dim}-dim; "
            "re-embed or fix Config.embed_dim"
        )
    return [struct.pack(f"{dim}f", *v) for v in vecs]


def _stub_batch(texts: list[str], dim: int) -> list[bytes]:
    """Deterministic hash-based pseudo-embeddings with the same contract as
    the real model, so everything runs end-to-end without ML deps."""
    out = []
    for text in texts:
        vec = []
        seed = text.encode()
        for i in range(dim):
            h = hashlib.blake2b(seed, digest_size=8, salt=i.to_bytes(8, "little"))
            vec.append(int.from_bytes(h.digest(), "little") / 2**64 - 0.5)
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        out.append(struct.pack(f"{dim}f", *(x / norm for x in vec)))
    return out


def _init_worker() -> None:
    """Runs once per worker process: deprioritize, cap threads, warm the
    model so the first batch doesn't pay load latency."""
    try:
        os.nice(10)
    except OSError:
        pass
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    try:
        _load_model()
    except Exception:
        log.exception("model load failed; falling back to stub embeddings")


class Embedder:
    """Async facade over a process pool.

    Embedding is the only CPU-heavy stage in the daemon; running it in a
    separate (niced) process keeps the event loop responsive and sidesteps
    the GIL entirely. One worker is sufficient at log volumes.
    """

    def __init__(self, dim: int = 384, workers: int = 1):
        self.dim = dim
        self._pool = ProcessPoolExecutor(max_workers=workers, initializer=_init_worker)

    async def embed(self, texts: list[str]) -> list[bytes]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._pool, embed_texts, texts, self.dim)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
