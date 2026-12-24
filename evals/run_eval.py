"""Retrieval eval: 50 canned Q->event pairs (25 events x 2 paraphrases).

Measures hit@5 for hybrid retrieval over a realistic synthetic corpus with
the real embedding model. Queries deliberately avoid the exact tokens of
their target where possible, so the vector leg has to carry them. Gate:
>= 80% hit@5 (Phase 3 exit criterion regression set — extend over time).

Run: .venv/bin/python evals/run_eval.py
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from blackbox.pipeline.embedder import MODEL_DIR, QUERY_PREFIX, embed_texts
from blackbox.store import VectorStore

DIM = 384

# (event text as stored, [two query paraphrases])
CASES: list[tuple[str, list[str]]] = [
    ("user ran shell command: git push origin main",
     ["did I publish my code changes", "when did I upload commits to the remote repo"]),
    ("user ran shell command: git rebase -i HEAD~5",
     ["was I rewriting commit history", "did I squash my recent commits"]),
    ("user ran shell command: docker compose up -d postgres",
     ["did I start the database container", "when did postgres come up in docker"]),
    ("user ran shell command: docker build -t api:latest .",
     ["was I building a container image", "did I create a new docker image for the api"]),
    ("user ran shell command: npm install express",
     ["did I add a javascript web framework dependency", "what node packages did I install"]),
    ("user ran shell command: pytest tests/ -x --lf",
     ["was I running the python test suite", "did I re-run failing tests"]),
    ("user ran shell command: pip install -e '.[ml]'",
     ["did I install python machine learning extras", "what did I add to my python environment"]),
    ("user ran shell command: ssh deploy@prod-web-01",
     ["did I log into a remote server", "when did I connect to production"]),
    ("user ran shell command: brew upgrade",
     ["did I update my homebrew packages", "when did I last upgrade installed software via brew"]),
    ("user ran shell command: kubectl rollout restart deployment/api",
     ["did I restart anything in the cluster", "was there a kubernetes deployment bounce"]),
    ("kernel logged error: disk I/O timeout on <NUM>",
     ["problems with storage hardware acting slow", "was my ssd having trouble"]),
    ("bluetoothd logged error: connection to peripheral <HEX> dropped",
     ["wireless headphones keep disconnecting", "bluetooth device dropouts"]),
    ("airportd logged error: roamed to BSSID <HEX> due to weak signal",
     ["was my wifi unstable", "did my laptop switch access points"]),
    ("powerd logged error: battery level critical at <NUM> percent",
     ["did my laptop almost die on battery", "low power warnings"]),
    ("kernel logged error: CPU thermal throttling engaged",
     ["was my machine overheating", "why did everything get slow and hot"]),
    ("backupd logged error: failed to mount volume <*> at <HEX>",
     ["did my time machine backup fail", "problems attaching the backup drive"]),
    ("sandboxd logged error: deny file-read-data /Users/<*>/.ssh/id_rsa by process <*>",
     ["did an app try to read my private keys", "any blocked attempts to access credentials"]),
    ("mDNSResponder logged error: DNS resolution timeout for <*>",
     ["was name lookup failing", "couldn't resolve hostnames"]),
    ("neagent logged error: VPN tunnel negotiation failed with <IP>",
     ["did my vpn have trouble connecting", "secure tunnel setup failures"]),
    ("PrintJobMgr logged error: job <NUM> failed, printer unreachable",
     ["why didn't my document print", "printer connection problems"]),
    ("coreaudiod logged error: audio device <*> sample rate mismatch",
     ["sound glitches or crackling", "problems with my speakers or mic"]),
    ("loginwindow logged error: authentication failed for user <*>",
     ["failed attempts to unlock my mac", "wrong password entries at login"]),
    ("softwareupdated logged error: update download stalled at <NUM> percent",
     ["did the os update get stuck", "macos upgrade not finishing"]),
    ("socketfilterfw logged error: blocked incoming connection from <IP> to port <NUM>",
     ["did the firewall stop anything", "incoming network connections that were denied"]),
    ("appleh13camerad logged error: camera arbiter timeout for client <*>",
     ["was my webcam misbehaving", "video device not responding during calls"]),
]


async def run() -> None:
    if not MODEL_DIR.is_dir():
        raise SystemExit(f"FAIL: no embedding model at {MODEL_DIR}")
    now = time.time()
    texts = [t for t, _ in CASES]
    events = []
    from blackbox.events import Event
    for i, text in enumerate(texts):
        source = "shell" if text.startswith("user ran") else "unified_log"
        events.append(Event(source=source, raw=text, text=text, ts=now - i * 60))

    with tempfile.TemporaryDirectory() as tmp:
        store = VectorStore(Path(tmp) / "eval.db", dim=DIM)
        await store.insert_batch(events, embed_texts(texts, DIM))

        hits_at_5, misses = 0, []
        total = sum(len(qs) for _, qs in CASES)
        for target, queries in CASES:
            for query in queries:
                emb = embed_texts([QUERY_PREFIX + query], DIM)[0]
                results = await store.search(emb, keywords=None, k=5)
                if any(r["text"] == target for r in results):
                    hits_at_5 += 1
                else:
                    misses.append((query, target, results[0]["text"]))
        store.close()

    score = hits_at_5 / total
    print(f"hit@5: {hits_at_5}/{total} = {score:.0%}")
    for query, target, got in misses:
        print(f"  MISS {query!r}\n       want: {target!r}\n       top1: {got!r}")
    assert score >= 0.80, f"hit@5 {score:.0%} below 80% gate"
    print("ok: eval gate passed")


if __name__ == "__main__":
    asyncio.run(run())
