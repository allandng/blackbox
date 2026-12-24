from __future__ import annotations

import logging
from pathlib import Path

from ..events import Event

log = logging.getLogger(__name__)


class Canonicalizer:
    """Template-mines log-like events with Drain3 so message variants embed
    identically (docs/ARCHITECTURE.md rule 2).

    Rewrites `event.text` to use the mined template (variables -> <*>) and
    records the cluster id in meta; `event.raw` is untouched, so exact
    values stay findable via FTS. Mining state persists to disk so cluster
    ids are stable across restarts. No-op when drain3 isn't installed —
    the collectors' regex masking still applies.

    Streaming caveat: the first occurrence of a new template is stored with
    its literal text (a wildcard needs two examples to exist). Cluster ids
    are still correct from the start; one literal embedding per template is
    the accepted cost of not re-embedding history.
    """

    # Sources whose text is machine-generated and worth templating. Shell
    # commands are human-typed; templating would erase their meaning.
    SOURCES = {"unified_log"}

    def __init__(self, state_dir: Path):
        self._miner = self._build_miner(state_dir)

    @staticmethod
    def _build_miner(state_dir: Path):
        try:
            from drain3 import TemplateMiner
            from drain3.file_persistence import FilePersistence
            from drain3.template_miner_config import TemplateMinerConfig
        except ImportError:
            log.info("drain3 not installed; template mining disabled")
            return None
        config = TemplateMinerConfig()
        config.profiling_enabled = False
        persistence = FilePersistence(str(state_dir / "drain3_state.json"))
        return TemplateMiner(persistence, config)

    def apply(self, event: Event) -> None:
        if self._miner is None or event.source not in self.SOURCES:
            return
        # Mine the already-masked rendering, not raw: the regex masks
        # (<IP>, <HEX>...) pre-collapse variables drain would otherwise
        # need many examples to spot.
        result = self._miner.add_log_message(event.text)
        event.meta["template_id"] = result["cluster_id"]
        event.text = result["template_mined"]
