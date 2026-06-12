from __future__ import annotations

import json
import time
from dataclasses import dataclass, field


@dataclass(slots=True)
class Event:
    """One canonicalized telemetry event.

    `text` is what gets embedded — a natural-language rendering with NO
    timestamps or volatile identifiers in it (those live in metadata so
    near-identical events embed near-identically). `raw` keeps the exact
    original for the FTS index and for display.
    """

    source: str               # "shell" | "unified_log" | "netflow" | ...
    raw: str                  # exact original line/record
    text: str                 # canonical NL rendering (the embedded string)
    ts: float = field(default_factory=time.time)  # epoch seconds
    proc: str = ""            # originating process/subsystem, if known
    meta: dict = field(default_factory=dict)

    def meta_json(self) -> str:
        return json.dumps(self.meta, separators=(",", ":"), default=str)
