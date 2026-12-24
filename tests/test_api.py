"""/query behaviour with a fixed clock, a stub embedder and a scripted LLM."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from blackbox.api import server
from blackbox.events import Event
from blackbox.pipeline import embedder
from blackbox.store import VectorStore

NOON = datetime(2026, 6, 10, 12, 0)  # a Wednesday, local time


class ScriptedLLM:
    def __init__(self, reply: str):
        self.reply = reply

    def chat(self, system: str, user: str, **kw) -> str:
        return self.reply


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "MODEL_DIR", tmp_path / "no-model")
    monkeypatch.setattr(embedder, "_model", None)
    monkeypatch.setattr(server, "time", SimpleNamespace(time=NOON.timestamp))
    store = VectorStore(tmp_path / "t.db", dim=server.cfg.embed_dim)
    monkeypatch.setattr(server, "store", store)
    monkeypatch.setattr(server, "llm", None)

    def _ask(question: str, events: list[tuple[str, datetime]] = (), llm=None, **body):
        if events:
            evs = [Event(source="t", raw=t, text=t, ts=at.timestamp()) for t, at in events]
            blobs = embedder.embed_texts([e.text for e in evs], server.cfg.embed_dim)
            asyncio.run(store.insert_batch(evs, blobs))
        monkeypatch.setattr(server, "llm", llm)
        resp = TestClient(server.app).post("/query", json={"question": question, **body})
        assert resp.status_code == 200, resp.text
        return resp.json()

    yield _ask
    store.close()


def _texts(body: dict) -> set[str]:
    return {h["text"] for h in body["hits"]}


# One event at noon on each of the last four days, and a few around today.
DAYS = [(f"disk error {n} days back", NOON - timedelta(days=n)) for n in (1, 2, 3, 4)]
TODAY = [("disk error this morning", NOON - timedelta(hours=3))]


@pytest.mark.parametrize("question, expected", [
    ("what disk errors happened yesterday", {"disk error 1 days back"}),
    ("what disk errors happened two days ago", {"disk error 2 days back"}),
    ("what disk errors happened 3 days ago", {"disk error 3 days back"}),
    ("disk errors in the last two hours", {"disk error at 11:30"}),
    ("disk errors between 8am and 10am", {"disk error this morning"}),
    ("disk errors yesterday between 11am and 1pm", {"disk error 1 days back"}),
    ("disk errors yesterday between 2pm and 3pm", set()),
    ("disk errors since yesterday",
     {"disk error 1 days back", "disk error this morning", "disk error at 11:30"}),
])
def test_question_window_selects_only_that_window(ask, question, expected):
    recent = [("disk error at 11:30", NOON - timedelta(minutes=30))]
    assert _texts(ask(question, DAYS + TODAY + recent)) == expected


@pytest.mark.parametrize("question", [
    "kernel?", "(kernel)", "was it the kernel, maybe", "kernel/wifi trouble"])
def test_keyword_next_to_punctuation_still_searches(ask, monkeypatch, question):
    events = [("kernel panic", NOON - timedelta(hours=1))]
    seen = {}
    search = server.store.search

    async def fts_only(query_embedding, **kw):
        seen.update(kw)
        return await search(query_embedding=None, **kw)

    monkeypatch.setattr(server.store, "search", fts_only)
    assert _texts(ask(question, events)) == {"kernel panic"}, seen


def test_dotted_and_slashed_tokens_match_as_phrases(ask, monkeypatch):
    events = [("connect to 10.0.0.1 failed", NOON - timedelta(hours=1)),
              ("connect to 10.9.9.1 failed", NOON - timedelta(hours=1))]
    search = server.store.search
    monkeypatch.setattr(
        server.store, "search",
        lambda query_embedding, **kw: search(query_embedding=None, **kw))
    assert _texts(ask("10.0.0.1?", events)) == {"connect to 10.0.0.1 failed"}


def test_response_flags_citations_that_were_not_retrieved(ask):
    events = [("disk error", NOON - timedelta(hours=h)) for h in (1, 2)]
    body = ask("disk error", events, llm=ScriptedLLM("Disk failed [1], [2], then [999]."))
    assert body["citations"] == {"cited": [1, 2, 999], "unretrieved": [999]}


def test_explicit_hours_override_the_question(ask):
    assert _texts(ask("disk errors yesterday", DAYS + TODAY, hours=4)) == {
        "disk error this morning"}


def test_llm_chooses_the_window_when_the_regexes_cannot(ask):
    llm = ScriptedLLM('{"start_hours_ago": 60, "end_hours_ago": 36}')
    body = ask("disk errors on Monday", DAYS + TODAY, llm=llm)
    assert body["window"]["how"] == "llm"
    assert _texts(body) == {"disk error 2 days back"}


def test_response_has_no_citation_report_without_an_answer(ask):
    assert ask("disk error")["citations"] is None
