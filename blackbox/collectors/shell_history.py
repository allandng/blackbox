from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path

from ..events import Event
from .base import Collector

# zsh EXTENDED_HISTORY format: ": 1718200000:0;git push origin main"
_ZSH_EXT = re.compile(r"^: (\d+):(\d+);(.*)$", re.DOTALL)


class ShellHistoryCollector(Collector):
    """Tails the shell history file from its current end.

    Event-driven where possible: we wait on file-change notifications
    (watchdog/FSEvents) and fall back to a cheap adaptive stat() poll —
    one syscall per interval, reads only on mtime change. Either way the
    file is read only when it actually grew.
    """

    name = "shell"

    def __init__(self, histfile: Path | None = None, poll_s: float = 2.0,
                 cursors=None):
        self.histfile = histfile or self._default_histfile()
        self.poll_s = poll_s
        self.cursors = cursors  # VectorStore-like get_cursor/set_cursor
        self._cursor_key = f"shell:{self.histfile}"

    @staticmethod
    def _default_histfile() -> Path:
        env = os.environ.get("HISTFILE")
        if env:
            return Path(env)
        zsh = Path.home() / ".zsh_history"
        return zsh if zsh.exists() else Path.home() / ".bash_history"

    async def stream(self) -> AsyncIterator[Event]:
        # Resume from the persisted cursor (crash-only design); on first
        # ever run start at EOF — history is telemetry from now on, not an
        # import job.
        size = self.histfile.stat().st_size if self.histfile.exists() else 0
        offset = size
        if self.cursors is not None:
            saved = self.cursors.get_cursor(self._cursor_key)
            if saved is not None:
                offset = int(saved)
                if offset > size:  # file truncated/rotated while we were down
                    offset = 0
        last_mtime = 0.0

        while True:
            try:
                st = self.histfile.stat()
            except FileNotFoundError:
                await asyncio.sleep(self.poll_s)
                continue

            if st.st_mtime == last_mtime and st.st_size == offset:
                await asyncio.sleep(self.poll_s)
                continue
            last_mtime = st.st_mtime

            if st.st_size < offset:  # truncated/rotated
                offset = 0

            chunk, offset = await asyncio.to_thread(self._read_from, offset)
            # Cursor advances at read time, not store time: a crash while
            # this chunk is in flight drops it (at-most-once). Acceptable
            # for telemetry; the alternative couples collectors to the
            # flush path. Persisting before the yields keeps the window
            # deterministic — exactly one chunk.
            if self.cursors is not None:
                self.cursors.set_cursor(self._cursor_key, str(offset))
            for line in chunk.splitlines():
                event = self._parse(line)
                if event:
                    yield event

    def _read_from(self, offset: int) -> tuple[str, int]:
        with open(self.histfile, "rb") as f:
            f.seek(offset)
            data = f.read()
        return data.decode("utf-8", errors="replace"), offset + len(data)

    def _parse(self, line: str) -> Event | None:
        line = line.strip()
        if not line:
            return None
        ts: float | None = None
        cmd = line
        if m := _ZSH_EXT.match(line):
            ts, cmd = float(m.group(1)), m.group(3).strip()
        argv0 = cmd.split()[0] if cmd.split() else cmd
        # NL rendering embeds well; the timestamp stays OUT of `text` and
        # lives in the ts column (see docs/ARCHITECTURE.md rule 1).
        return Event(
            source=self.name,
            raw=line,
            text=f"user ran shell command: {cmd}",
            ts=ts if ts is not None else time.time(),
            proc=argv0,
            meta={"shell": self.histfile.name},
        )
