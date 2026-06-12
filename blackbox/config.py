from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Config:
    data_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("BLACKBOX_DATA", Path.home() / ".local/share/blackbox")
        )
    )

    # Backpressure boundary: collectors block when this fills.
    queue_size: int = 4096

    # Batcher: flush when either threshold is hit.
    batch_max_events: int = 64
    batch_max_age_s: float = 2.0

    # Embedding worker processes. One is plenty for log volumes; the point of
    # the pool is isolation from the event loop, not parallelism.
    embed_workers: int = 1
    embed_dim: int = 384  # matches bge-small / the stub

    api_host: str = "127.0.0.1"  # loopback only — never expose
    api_port: int = 8377

    # Local LLM (OpenAI-compatible: Ollama or llama-server). Loopback only.
    llm_base_url: str = os.environ.get("BLACKBOX_LLM_URL", "http://127.0.0.1:11434/v1")
    llm_model: str = os.environ.get("BLACKBOX_LLM_MODEL", "llama3.2")

    # Events older than this are purged by the daemon's retention job.
    retention_days: float = 7.0

    @property
    def db_path(self) -> Path:
        return self.data_dir / "blackbox.db"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.data_dir, 0o700)
