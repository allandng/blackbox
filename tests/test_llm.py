"""Phase 2 tests. Unit: time-window extraction fast-paths and JSON parsing
(no server needed). Live (skipped if no loopback LLM): extraction via the
model and a grounded, cited answer."""
from __future__ import annotations

import subprocess
import sys

import pytest

from blackbox.config import Config
from blackbox.llm import LLM, _json_block, answer, extract_hours_back


def test_units() -> None:
    cases = [
        ("what failed in the last 3 hours", 3.0),
        ("disk errors in the past 30 minutes", 0.5),
        ("what did I run in the last 2 days", 48.0),
        ("anything weird last night", 16.0),
        ("what happened overnight", 12.0),
    ]
    for question, expected in cases:
        hours, how = extract_hours_back(question, llm=None)
        assert hours == expected and how == "regex", (question, hours, how)

    hours, how = extract_hours_back("any bluetooth problems", llm=None)
    assert (hours, how) == (24.0, "default")

    assert _json_block('Sure! {"hours_back": 72} hope that helps') == {"hours_back": 72}
    assert _json_block("no json here") is None
    print("ok  extraction fast-paths + json parsing")


@pytest.mark.parametrize("url", [
    "http://localhost.example.com/v1",
    "http://127.0.0.1.example.com/v1",
    "http://localhost@example.com/v1",
    "http://example.com/v1?via=localhost",
    "http://example.com/127.0.0.1",
    "http://10.0.0.5:11434/v1",
    "http://0.0.0.0:11434/v1",
    "ftp://127.0.0.1/v1",
    "127.0.0.1:11434/v1",
    "http://[::1/v1",
    "",
])
def test_non_loopback_url_is_rejected(url) -> None:
    with pytest.raises(ValueError):
        LLM(url, "m")


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:11434/v1",
    "http://127.0.0.2:8080",
    "http://localhost:11434/v1/",
    "http://LOCALHOST:11434/v1",
    "http://[::1]:8080/v1",
])
def test_loopback_url_is_accepted(url) -> None:
    assert LLM(url, "m").base_url == url.rstrip("/")


def test_loopback_check_survives_python_O() -> None:
    code = "from blackbox.llm import LLM; LLM('http://example.com', 'm')"
    proc = subprocess.run([sys.executable, "-O", "-c", code], capture_output=True, text=True)
    assert proc.returncode != 0 and "ValueError" in proc.stderr


def test_live() -> None:
    cfg = Config()
    llm = LLM(cfg.llm_base_url, cfg.llm_model)
    if not llm.available():
        print(f"SKIP live: no LLM at {cfg.llm_base_url}")
        return

    hours, how = extract_hours_back("what was my machine doing two days ago", llm)
    assert how == "llm" and 24.0 <= hours <= 96.0, (hours, how)
    print(f"ok  llm extraction: 'two days ago' -> {hours}h")

    context = (
        "[7] 2026-06-12 02:14:03 (unified_log/kernel) kernel logged error: "
        "disk I/O timeout on <NUM>\n"
        "[9] 2026-06-12 02:14:41 (unified_log/kernel) kernel logged error: "
        "disk I/O timeout on <NUM>"
    )
    text = answer(llm, "did anything go wrong with my disk overnight?", context)
    assert "[7]" in text or "[9]" in text, f"no citation in: {text!r}"
    print(f"ok  cited answer: {text[:120]!r}...")

    text = answer(llm, "did anything go wrong?", "")
    assert "No matching events" in text
    print("ok  empty-context refusal")


if __name__ == "__main__":
    test_units()
    test_live()
    print("ok: llm layer")
