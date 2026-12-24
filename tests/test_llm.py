"""Time windows, the loopback check and citations (no server needed). Live, and
skipped without a loopback LLM: extraction by the model and a cited answer."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from blackbox.config import Config
from blackbox.llm import LLM, TimeWindow, answer, check_citations, extract_window


NOON = datetime(2026, 6, 10, 12, 0)  # a Wednesday, local time


@pytest.mark.parametrize("question, start, end", [
    # rolling
    ("what failed in the last 3 hours", "06-10 09:00", "06-10 12:00"),
    ("what failed in the last three hours", "06-10 09:00", "06-10 12:00"),
    ("disk errors in the past 30 minutes", "06-10 11:30", "06-10 12:00"),
    ("disk errors in the past forty-five minutes", "06-10 11:15", "06-10 12:00"),
    ("disk errors in the last half hour", "06-10 11:30", "06-10 12:00"),
    ("anything in the last hour", "06-10 11:00", "06-10 12:00"),
    ("what did I run in the last couple of days", "06-08 12:00", "06-10 12:00"),
    ("what did I run in the past few hours", "06-10 09:00", "06-10 12:00"),
    # ago
    ("what broke two days ago", "06-08 00:00", "06-09 00:00"),
    ("what broke the day before yesterday", "06-08 00:00", "06-09 00:00"),
    ("what broke a day ago", "06-09 00:00", "06-10 00:00"),
    ("what broke twenty-one days ago", "05-20 00:00", "05-21 00:00"),
    ("what broke 2 hours ago", "06-10 09:00", "06-10 11:00"),
    ("what broke an hour ago", "06-10 10:30", "06-10 11:30"),
    # named
    ("what broke yesterday?", "06-09 00:00", "06-10 00:00"),
    ("more than 5 errors yesterday", "06-09 00:00", "06-10 00:00"),
    ("what broke today", "06-10 00:00", "06-10 12:00"),
    ("what broke this morning", "06-10 00:00", "06-10 12:00"),
    ("anything weird last night", "06-09 18:00", "06-10 08:00"),
    ("what happened overnight", "06-09 18:00", "06-10 08:00"),
    # several phrases, or open-ended ones
    ("what fails today that worked yesterday", "06-09 00:00", "06-10 12:00"),
    ("what broke since yesterday", "06-09 00:00", "06-10 12:00"),
    ("is it slower than yesterday", "06-09 00:00", "06-10 12:00"),
    # clock ranges
    ("errors between 8am and 9am", "06-10 08:00", "06-10 09:00"),
    ("errors between 2pm and 3pm", "06-09 14:00", "06-09 15:00"),
    ("errors between 2 and 3pm yesterday", "06-09 14:00", "06-09 15:00"),
    ("errors from 14:00 to 15:30 two days ago", "06-08 14:00", "06-08 15:30"),
    ("errors 2-3 p.m. yesterday", "06-09 14:00", "06-09 15:00"),
    ("errors yesterday from 11 to 1pm", "06-09 11:00", "06-09 13:00"),
    ("errors yesterday from 11am until 1", "06-09 11:00", "06-09 13:00"),
    ("errors yesterday between noon and 1pm", "06-09 12:00", "06-09 13:00"),
    ("errors yesterday from 11pm to midnight", "06-09 23:00", "06-10 00:00"),
    ("errors between 11pm and 1am", "06-09 23:00", "06-10 01:00"),
    ("errors last night between 11pm and 1am", "06-09 23:00", "06-10 01:00"),
    ("errors last night between 1am and 3am", "06-10 01:00", "06-10 03:00"),
    ("errors between 2pm and 3pm in the last 3 days", "06-07 12:00", "06-10 12:00"),
    ("errors yesterday between 9am and 10am and between 1pm and 2pm",
     "06-09 09:00", "06-09 14:00"),
    # h:mm without am/pm takes its half of the day from the question
    ("errors last night between 10:00 and 11:00", "06-09 22:00", "06-09 23:00"),
    ("errors last night between 1:00 and 3:00", "06-10 01:00", "06-10 03:00"),
    ("errors yesterday evening between 8:00 and 9:00", "06-09 20:00", "06-09 21:00"),
    ("errors yesterday morning between 8:00 and 9:00", "06-09 08:00", "06-09 09:00"),
    ("errors yesterday between 8:00 and 9:00", "06-09 08:00", "06-09 09:00"),
    ("errors last night from 5pm to 8pm", "06-09 17:00", "06-09 20:00"),
    # open-ended
    ("errors between yesterday and now", "06-09 00:00", "06-10 12:00"),
    ("errors from two days ago until now", "06-08 00:00", "06-10 12:00"),
    ("is it slower than two days ago", "06-08 00:00", "06-10 12:00"),
    ("is this the same crash as yesterday", "06-09 00:00", "06-10 12:00"),
    # compound and ranged amounts
    ("what broke two and a half hours ago", "06-10 08:15", "06-10 10:45"),
    ("what broke 1 hour 30 minutes ago", "06-10 09:45", "06-10 11:15"),
    ("what broke an hour and a half ago", "06-10 09:45", "06-10 11:15"),
    ("what broke in the last hour and a half", "06-10 10:30", "06-10 12:00"),
    ("what broke between two and four days ago", "06-06 00:00", "06-09 00:00"),
    ("what broke 2-3 days ago", "06-07 00:00", "06-09 00:00"),
    ("what broke in the last 2-3 days", "06-07 12:00", "06-10 12:00"),
    ("what broke in the last 48h", "06-08 12:00", "06-10 12:00"),
    ("what broke this week", "06-03 12:00", "06-10 12:00"),
    ("what broke recently", "06-10 08:00", "06-10 12:00"),
])
def test_window_from_common_phrasings(question, start, end) -> None:
    w = extract_window(question, None, NOON.timestamp())
    got = tuple(f"{datetime.fromtimestamp(t):%m-%d %H:%M}" for t in (w.start, w.end))
    assert (got, w.how) == ((start, end), "regex")


@pytest.mark.parametrize("question", [
    "any bluetooth problems",
    "were there between 2 and 3 errors",
    "errors between 25:00 and 26:00",
    "errors on port 10-20",
    # A day the regexes can't place must not turn into today's clock range.
    "errors on Monday between 2pm and 3pm",
    "errors on 2026-06-01 from 10:00 to 11:00",
    "errors on june 12 between 2pm and 3pm",
    "errors on 12 june between 2pm and 3pm",
    "errors on 12.06.2026 between 2pm and 3pm",
    "errors over the weekend between 2pm and 3pm",
    "errors two nights ago between 9pm and 11pm",
    "errors last month between 2pm and 3pm",
    "what broke before yesterday",
    "what broke before today",
])
def test_unparsed_questions_fall_back_to_24h(question) -> None:
    now = NOON.timestamp()
    assert extract_window(question, None, now) == TimeWindow(now - 86400, now, "default")


def test_tonight_after_midnight_means_the_evening_before() -> None:
    now = datetime(2026, 6, 10, 0, 30)
    w = extract_window("what broke tonight", None, now.timestamp())
    assert (w.start, w.end) == (datetime(2026, 6, 9, 18).timestamp(), now.timestamp())


def test_absurd_counts_do_not_crash() -> None:
    for q in ("99999999999999 days ago", "last 99999999999999 weeks"):
        w = extract_window(q, None, NOON.timestamp())
        assert w.start < w.end


def test_long_input_is_not_quadratic() -> None:
    started = time.perf_counter()
    extract_window("1" + " " * 50_000 + "x", None, NOON.timestamp())
    check_citations("[" + " " * 50_000 + "[" * 50_000 + "[" + "9" * 5000 + "]", [])
    assert time.perf_counter() - started < 1


def test_windows_across_a_dst_change(monkeypatch) -> None:
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        # Clocks went forward at 02:00 on Sunday 2026-03-08.
        now = datetime(2026, 3, 8, 12, 0).timestamp()
        rolling = extract_window("last 24 hours", None, now)
        assert rolling.end - rolling.start == 24 * 3600
        w = extract_window("today", None, now)
        assert w.end - w.start == 11 * 3600
    finally:
        monkeypatch.undo()
        time.tzset()


class ScriptedLLM:
    def __init__(self, reply: str):
        self.reply = reply

    def chat(self, system: str, user: str, **kw) -> str:
        return self.reply


@pytest.mark.parametrize("reply, start_h, end_h, how", [
    ('{"start_hours_ago": 72, "end_hours_ago": 48}', 72, 48, "llm"),
    ('{"start_hours_ago": 72, "end_hours_ago": null}', 72, 0, "llm"),
    ('Sure! {"start_hours_ago": 72} hope that helps', 72, 0, "llm"),
    ('{"start_hours_ago": 2, "end_hours_ago": 5}', 24, 0, "default"),  # backwards
    ('{"start_hours_ago": 99999, "end_hours_ago": 0}', 24, 0, "default"),
    ("no json here", 24, 0, "default"),
])
def test_window_from_llm_reply(reply, start_h, end_h, how) -> None:
    now = NOON.timestamp()
    w = extract_window("errors on Monday", ScriptedLLM(reply), now)
    assert w == TimeWindow(now - start_h * 3600, now - end_h * 3600, how)


@pytest.mark.parametrize("url", [
    "http://localhost.example.com/v1",
    "http://127.0.0.1.example.com/v1",
    "http://localhost@example.com/v1",
    "http://example.com\\@127.0.0.1/v1",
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


def test_requests_ignore_proxy_settings(monkeypatch) -> None:
    """A proxy would carry the prompt, and the logs in it, off the machine."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            seen.append(self.path)
            self.rfile.read(int(self.headers["content-length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"choices": [{"message": {"content": "ok"}}]}')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")  # refuses connections
    llm = LLM(f"http://127.0.0.1:{server.server_port}/v1", "m")
    try:
        assert llm.available()
        assert llm.chat("s", "u") == "ok"
    finally:
        server.shutdown()
    assert seen == ["/v1/models", "/v1/chat/completions"]  # not a full URL, as a proxy sees


def test_loopback_check_survives_python_O() -> None:
    code = "from blackbox.llm import LLM; LLM('http://example.com', 'm')"
    proc = subprocess.run([sys.executable, "-O", "-c", code], capture_output=True, text=True)
    assert proc.returncode != 0 and "ValueError" in proc.stderr


@pytest.mark.parametrize("text, cited, unretrieved", [
    ("Disk failed [7], then again [9].", [7, 9], []),
    ("Disk failed [7, 9].", [7, 9], []),
    ("Disk failed [7][8].", [7, 8], [8]),
    ("Disk failed [id 7] and [events: 9 and 12].", [7, 9, 12], [12]),
    ("Disk failed [7-9].", [7, 9], []),
    ("Disk failed [1, 2, and 999].", [1, 2, 999], [1, 2, 999]),
    ("Disk failed [event 7, event 999].", [7, 999], [999]),
    ("Disk failed [event_id: 7], [id=9], [^9], [7 to 9], 【7】.", [7, 9], []),
    ("Disk failed [7, 2026-06-12 02:14:03].", [7], []),
    ("The line was sshd[1234]: failed password [7]", [7], []),
    ("Disk failed[7]. In [9]: a retry.", [7, 9], []),
    ("On [06-12 02:14] the disk failed [7].", [7], []),
    ("Disk failed.", [], []),
    ("At [2026-06-12 02:14:03] and [2026-06-12], [error 5] from [kernel].", [], []),
])
def test_check_citations(text, cited, unretrieved) -> None:
    assert check_citations(text, [7, 9]) == {"cited": cited, "unretrieved": unretrieved}


def test_live() -> None:
    cfg = Config()
    llm = LLM(cfg.llm_base_url, cfg.llm_model)
    if not llm.available():
        pytest.skip(f"no LLM at {cfg.llm_base_url}")

    now = NOON.timestamp()
    w = extract_window("what did I install this month", llm, now)
    assert w.how == "llm" and w.start <= now - 9 * 86400 and w.end == now, w
    print(f"ok  llm extraction: 'this month' -> {(now - w.start) / 3600}h")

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
    sys.exit(pytest.main([__file__, "-s"]))
