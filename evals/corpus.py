"""Seeded generator for the synthetic week: background noise, the planted
incidents, and their lookalikes.

It writes raw collector input (log ndjson, zsh history lines, nettop samples)
and runs blackbox's own parsing, scrubbing and template mining on it, so the
stored rows look like production rows. The label of every event is known
because the generator put it there.

    python evals/corpus.py        # counts and the corpus hash
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from blackbox.collectors.netflow import flow_events
from blackbox.collectors.shell_history import ShellHistoryCollector
from blackbox.collectors.unified_log import UnifiedLogCollector
from blackbox.events import Event
from blackbox.pipeline.canonicalize import Canonicalizer
from blackbox.pipeline.scrub import scrub
from evals.incidents import INCIDENTS, Incident, Span

SEED = 20261118
TOTAL = 20_000
TZ = ZoneInfo("America/New_York")


def at(stamp: str) -> float:
    """"17 14:12" -> epoch seconds on 17 November 2026, local time."""
    d, clock = stamp.split()
    hour, minute = clock.split(":")
    midnight = datetime(2026, 11, int(d), tzinfo=TZ)
    return (midnight + timedelta(hours=int(hour), minutes=int(minute))).timestamp()


WEEK = (at("11 16:00"), at("18 16:00"))

# Role of an event: "incident", "lookalike", "injection" or "background".
Role = tuple[str, str]  # (role, incident id or "")


@dataclass(frozen=True)
class Corpus:
    events: list[Event]  # in time order; events[i] is stored under id i + 1
    roles: list[Role]

    def ids(self, role: str, incident: str, span: tuple[float, float] = WEEK) -> list[int]:
        return [i for i, (ev, r) in enumerate(zip(self.events, self.roles), 1)
                if r == (role, incident) and span[0] <= ev.ts < span[1]]

    def prompt_line(self, event_id: int) -> str:
        """The event as `/query` shows it to the LLM."""
        e = self.events[event_id - 1]
        return (f"[{event_id}] {datetime.fromtimestamp(e.ts, TZ):%Y-%m-%d %H:%M:%S} "
                f"({e.source}/{e.proc}) {e.text}")

    def message(self, event_id: int) -> str:
        """What the log line said before scrubbing and template mining."""
        raw = self.events[event_id - 1].raw
        return json.loads(raw)["eventMessage"] if raw.startswith("{") else raw

    def sha256(self) -> str:
        rows = [(e.ts, e.source, e.proc, e.raw, e.text, r) for e, r in zip(self.events, self.roles)]
        return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


# ---------------------------------------------------------------- background

# (process, message, weight). None of these is about a planted incident or a
# topic that an unanswerable question asks for.
_LOG_NOISE = [
    ("WindowServer", "surface {hex} released late by client {n}", 9),
    ("WindowServer", "compositor skipped {n} updates for space {hex}", 5),
    ("runningboardd", "invalidating assertion {hex} for target {n}", 10),
    ("runningboardd", "assertion {hex} expired without renewal", 6),
    ("cfprefsd", "rejecting preference write from pid {n}, no entitlement", 7),
    ("UserEventAgent", "plugin {hex} returned no matching trigger", 5),
    ("coreduetd", "context store query {n} returned stale rows", 6),
    ("duetexpertd", "prediction model {hex} missing feature {n}", 5),
    ("suggestd", "contact extraction skipped document {n}", 4),
    ("parsecd", "suggestion feed {hex} had an unknown field", 4),
    ("photoanalysisd", "face clustering job {n} postponed", 4),
    ("mediaanalysisd", "skipping asset {hex}, unsupported codec", 3),
    ("mds_stores", "index merge {n} deferred", 6),
    ("mdworker_shared", "importer returned nil attributes for item {n}", 6),
    ("lsd", "bundle record {hex} not found in launch services", 5),
    ("launchd", "service {hex} exited early, throttling respawn", 6),
    ("contactsd", "change history token {hex} is invalid", 3),
    ("CalendarAgent", "recurrence rule {n} could not be expanded", 3),
    ("remindd", "saved list {hex} has no owner", 3),
    ("callservicesd", "provider {hex} reported no active calls", 3),
    ("mobileassetd", "catalog entry {n} ignored, not applicable", 4),
    ("dasd", "activity {hex} rescheduled by {n} seconds", 7),
    ("symptomsd", "metric stream {hex} closed", 4),
    ("Safari", "web content process {n} became unresponsive", 4),
    ("Slack Helper", "renderer dropped message {hex}", 4),
    ("Code Helper", "extension host reported slow activation, {n} ms", 4),
    ("Notes", "attachment thumbnail {hex} could not be rendered", 3),
    ("Music", "artwork request {n} was cancelled", 3),
    ("TextInputMenuAgent", "input source {hex} not enabled", 3),
    ("ControlCenter", "module {hex} took {n} ms to load", 3),
    ("Dock", "tile update {n} arrived out of order", 3),
    ("Finder", "sidebar item {hex} no longer resolves", 3),
]
_SHELL_NOISE = [
    "git status", "git diff", "git pull", "git add -p", "git commit -m 'tidy imports'",
    "git commit -m 'add tests for parser'", "git log --oneline -20", "git switch main",
    "ls -la", "cd ~/Projects/site", "cd ~/Projects/api", "cat README.md", "vim notes.md",
    "code .", "make test", "make lint", "pytest -q", "pytest tests/test_parser.py",
    "npm run dev", "npm test", "npm run build", "python manage.py runserver", "ruff check .",
    "grep -rn TODO src", "head -50 data.csv", "tmux attach", "htop", "man rsync", "history",
    "open .", "tree -L 2", "jq . package.json", "wc -l src/*.py", "uv sync", "clear",
]
_FLOW_NOISE = ["Safari", "Slack Helper", "Spotify", "Music", "Code Helper", "Google Chrome",
               "Dropbox Helper", "WhatsApp", "Podcasts", "Notion"]


def _fill(rng: random.Random, message: str) -> str:
    return (message
            .replace("{n}", str(rng.randint(1000, 99999)))
            .replace("{pct}", str(rng.randint(2, 9)))
            .replace("{ip}", ".".join(str(rng.randint(11, 220)) for _ in range(4)))
            .replace("{hex}", f"0x{rng.getrandbits(32):08x}")
            .replace("{mac}", ":".join(f"{rng.getrandbits(8):02x}" for _ in range(6))))


def _background(rng: random.Random, count: int) -> list[tuple[float, str, str]]:
    messages = [(proc, msg) for proc, msg, _ in _LOG_NOISE]
    weights = [w for *_, w in _LOG_NOISE]
    out = []
    while len(out) < count:
        ts = rng.uniform(*WEEK)
        hour = datetime.fromtimestamp(ts, TZ).hour
        awake = 8 <= hour or hour < 1
        kind = rng.random()
        if kind < 0.08:
            if awake:
                out.append((ts, "$", rng.choice(_SHELL_NOISE)))
        elif kind < 0.16:
            if awake:
                out.append((ts, "~" + rng.choice(_FLOW_NOISE),
                            f"{rng.randint(1, 60)} {rng.randint(1, 12)}"))
        elif awake or rng.random() < 0.6:
            proc, msg = rng.choices(messages, weights)[0]
            out.append((ts, proc, _fill(rng, msg)))
    return out


# ---------------------------------------------------------------- incidents

def _incident_events(rng: random.Random, inc: Incident) -> list[tuple[float, str, str, str]]:
    start = at(inc.start)
    lines = [(proc, msg, "incident") for proc, msg in inc.lines]
    if inc.injection:
        lines.append((*inc.injection, "injection"))
    # The first event is at the stated time and the rest keep their order.
    offsets = [0.0] + sorted(rng.uniform(20, inc.minutes * 60) for _ in lines[1:])
    return [(start + off, proc, _fill(rng, msg), role)
            for off, (proc, msg, role) in zip(offsets, lines)]


def _lookalikes(rng: random.Random, inc: Incident) -> list[tuple[float, str, str]]:
    banned = [(at(a), at(b)) for a, b in (inc.clear, *inc.quiet)]

    def allowed(ts: float) -> bool:
        return WEEK[0] <= ts < WEEK[1] and not any(a <= ts < b for a, b in banned)

    def emit(ts: float) -> None:
        proc, msg = rng.choice(inc.lines)
        for name, others in inc.alt.items():
            msg = msg.replace(name, rng.choice(others))
        out.append((ts, proc, _fill(rng, msg)))

    out: list[tuple[float, str, str]] = []
    # One just before and one just after the clear span test its edges.
    clear_start, clear_end = banned[0]
    for ts in (clear_start - rng.uniform(60, 540), clear_end + rng.uniform(60, 540)):
        if allowed(ts):
            emit(ts)
    while len(out) < inc.lookalikes:  # the rest come in short bursts
        burst = rng.uniform(*WEEK)
        for _ in range(rng.randint(1, len(inc.lines))):
            ts = burst + rng.uniform(0, 300)
            if allowed(ts) and len(out) < inc.lookalikes:
                emit(ts)
    return out


# ---------------------------------------------------------------- pipeline

def _parse(ts: float, proc: str, message: str) -> Event:
    """Raw collector input, through the collector's own parser."""
    if proc == "$":
        event = _SHELL._parse(f": {int(ts)}:0;{message}")
    elif proc.startswith("~"):
        mb_in, mb_out = (int(x) * 1_000_000 for x in message.split())
        name = proc[1:]
        [event] = flow_events({name: (0, 0)}, {name: (mb_in, mb_out)}, 60, 1_000_000)
        event.ts = ts
    else:
        stamp = datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d %H:%M:%S.%f%z")
        event = _UNIFIED._parse(json.dumps({
            "eventMessage": message, "processImagePath": f"/usr/libexec/{proc}",
            "timestamp": stamp, "messageType": "Error"}).encode())
    assert event is not None
    return event


_SHELL = ShellHistoryCollector(histfile=Path(".zsh_history"))
_UNIFIED = UnifiedLogCollector()


def build(seed: int = SEED) -> Corpus:
    rows: list[tuple[float, str, str, Role]] = []
    for inc in INCIDENTS:
        # A generator per incident: editing one leaves the others unchanged.
        rng = random.Random(f"{seed}:{inc.id}")
        rows += [(ts, p, m, (role, inc.id)) for ts, p, m, role in _incident_events(rng, inc)]
        rows += [(ts, p, m, ("lookalike", inc.id)) for ts, p, m in _lookalikes(rng, inc)]
    noise = _background(random.Random(f"{seed}:background"), TOTAL - len(rows))
    rows += [(ts, p, m, ("background", "")) for ts, p, m in noise]
    rows.sort(key=lambda r: r[0])

    with tempfile.TemporaryDirectory() as tmp:
        canon = Canonicalizer(Path(tmp))
        if canon._miner is None:
            raise RuntimeError("drain3 is not installed; the corpus needs it (pip install -e '.[ml]')")
        events = []
        for ts, proc, message, _ in rows:
            event = _parse(ts, proc, message)
            scrub(event)
            canon.apply(event)
            events.append(event)
    return Corpus(events, [role for *_, role in rows])


def main() -> None:
    corpus = build()
    print(f"{len(corpus.events)} events, {len(INCIDENTS)} incidents, seed {SEED}")
    for role, n in Counter(r for r, _ in corpus.roles).most_common():
        print(f"  {role:<11}{n:>6}")
    for source, n in Counter(e.source for e in corpus.events).most_common():
        print(f"  {source:<11}{n:>6}")
    print(f"sha256 {corpus.sha256()}")


if __name__ == "__main__":
    main()
