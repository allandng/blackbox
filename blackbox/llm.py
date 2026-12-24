from __future__ import annotations

import json
import logging
import math
import re
import urllib.error
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from ipaddress import ip_address
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

# Never through a proxy: http_proxy would carry the logs off this machine.
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LLM:
    """Minimal client for a loopback OpenAI-compatible server (Ollama or
    llama-server). Stdlib-only and synchronous — callers wrap in
    asyncio.to_thread. The model is stateless by design; all memory lives
    in the event store."""

    def __init__(self, base_url: str, model: str, timeout_s: float = 120.0):
        _require_loopback(base_url)
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s

    def available(self) -> bool:
        try:
            req = urllib.request.Request(f"{self.base_url}/models")
            with _direct.open(req, timeout=2) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError):
            return False

    def chat(self, system: str, user: str, max_tokens: int = 700,
             temperature: float = 0.1) -> str:
        body = json.dumps({
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }).encode()
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={"content-type": "application/json"},
        )
        with _direct.open(req, timeout=self.timeout_s) as resp:
            data = json.load(resp)
        return data["choices"][0]["message"]["content"]


def _require_loopback(url: str) -> None:
    """Raises ValueError unless the URL's host is this machine."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        loopback = host == "localhost" or ip_address(host).is_loopback
    except ValueError:  # some other name
        loopback = False
    # urllib and urlsplit can disagree about what userinfo leaves as the host.
    if parts.scheme not in ("http", "https") or "@" in parts.netloc or not loopback:
        raise ValueError(f"blackbox only talks to loopback LLMs, not {url!r}")


# ---------------------------------------------------------------- filters

@dataclass(frozen=True)
class TimeWindow:
    """Epoch seconds, start <= ts < end. `how` records which path chose it."""
    start: float
    end: float
    how: str


# Common phrasings cost zero LLM calls. The LLM only sees questions these miss.
_NUMBERS: dict[str, float] = {w: n for n, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split(), 1)}
for _n, _tens in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2):
    _NUMBERS |= {f"{_tens} {w}": _n * 10 + _NUMBERS[w] for w in list(_NUMBERS)[:9]}
    _NUMBERS[_tens] = _n * 10
_NUMBERS |= {"a": 1, "an": 1, "couple": 2, "few": 3, "half": 0.5, "half a": 0.5, "half an": 0.5}
_COUNT = (r"(?:a\s+)?(\d+(?:\.\d+)?|"
          + "|".join(w.replace(" ", r"[\s-]")
                     for w in sorted(_NUMBERS, key=len, reverse=True))
          + r")(?:\s+of)?")
_UNIT = r"(minute|min|hour|hr|day|week|[mhdw])s?\b"
_UNIT_S = {"minute": 60, "min": 60, "m": 60, "hour": 3600, "hr": 3600, "h": 3600,
           "day": 86400, "d": 86400, "week": 604800, "w": 604800}
_HALF = r"(\s+and\s+a\s+half)?"
_FROM = rf"(?:(\d+)\s*[-–]\s*|{_COUNT}\s+(?:to|and|or)\s+(?!(?:a\s+)?half))?"  # "2-3 days"
_REST = rf"{_UNIT}{_HALF}(?:,?\s+(?:and\s+)?{_COUNT}\s*{_UNIT})?"  # "hour 30 minutes"
_LAST = re.compile(rf"\b(?:last|past|previous)\s+(?:{_FROM}{_COUNT}{_HALF}\s*)?{_REST}")
_AGO = re.compile(rf"\b{_FROM}{_COUNT}{_HALF}\s*{_REST}\s+ago\b")
_NAMED = re.compile(r"\b(today|this morning|tonight|overnight|last night|"
                    r"yesterday|this week|recently)\b")
_NAMED_ROLLING_H = {"this week": 168, "recently": 4}
# "since yesterday" and "worse than yesterday" also need everything up to now.
_UP_TO_NOW = re.compile(
    r"\bsince\b|\b(?:until|till|to|and)\s+now\b"
    r"|\b(?:than|as|vs\.?|compared\s+(?:to|with))\s+(?:the\s+)?"
    rf"(?:yesterday|last|this|{_COUNT}\s*{_UNIT}\s+ago)\b")
_BEFORE = re.compile(r"\b(?:before|prior\s+to)\s+(?:today|yesterday|last|this)\b")

_CLOCK = r"(noon|midnight|\d{1,2}(?::\d{2})?)(?![\d:])\s*([ap]\.?m\b\.?)?"
_CLOCK_RANGE = re.compile(
    rf"\bbetween\s+{_CLOCK}\s+and\s+{_CLOCK}(?![\w:])"
    rf"|(?<![\w:.-]){_CLOCK}\s*(?:to|until|till|-|–)\s*{_CLOCK}(?![\w:-])")
# Days the regexes cannot place. A clock range next to one of these must not be
# read as today's.
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
          r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_OTHER_DAY = re.compile(
    r"\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|weekend|nights?\s+ago|months?"
    r"|\d{4}-\d{2}-\d{2}|\d{1,2}[/.]\d{1,2}[/.]\d{2,4}|\d{1,2}/\d{1,2}"
    rf"|{_MONTH}\s+\d{{1,2}}|\d{{1,2}}(?:st|nd|rd|th)|\d{{1,2}}\s+{_MONTH})\b")

_EXTRACT_SYSTEM = """You extract a search time window from questions about \
system/computer activity. Respond with ONLY a JSON object, no prose:
{"start_hours_ago": <number>, "end_hours_ago": <number>}
start_hours_ago = how long ago the window begins. end_hours_ago = how long ago \
it ends, 0 for now. Use 24 and 0 if the question gives no time hint. Examples:
"why was my fan loud five days ago" -> {"start_hours_ago": 132, "end_hours_ago": 108}
"any disk errors" -> {"start_hours_ago": 24, "end_hours_ago": 0}
"what did I install this month" -> {"start_hours_ago": 720, "end_hours_ago": 0}"""


def extract_window(question: str, llm: LLM | None, now: float) -> TimeWindow:
    """Regexes first; LLM for the rest; the last 24h when neither applies.
    Days and clock times are local."""
    if span := _regex_window(question.lower(), now):
        return TimeWindow(*span, "regex")
    if llm is not None:
        try:
            local = f"{datetime.fromtimestamp(now):%A %Y-%m-%d %H:%M}"
            raw = llm.chat(_EXTRACT_SYSTEM, f"Current time: {local}\n{question}",
                           max_tokens=50)
            if obj := _json_block(raw):
                start_h = float(obj["start_hours_ago"])
                end_h = float(obj.get("end_hours_ago") or 0)
                if 0 <= end_h < start_h <= 24 * 365:
                    return TimeWindow(now - start_h * 3600, now - end_h * 3600, "llm")
        except Exception as exc:
            log.warning("time extraction failed (%s); defaulting to 24h", exc)
    return TimeWindow(now - 86400, now, "default")


Span = tuple[float, float]  # epoch seconds, end exclusive


def _regex_window(q: str, now: float) -> Span | None:
    """The span covering every time phrase in the question, or None."""
    q = " ".join(q.split())  # runs of spaces make the regexes quadratic
    q = q.replace("day before yesterday", "2 days ago")
    if _BEFORE.search(q):
        return None
    today = datetime.fromtimestamp(now).date()
    rolling: list[Span] = []
    days: list[tuple[date, Span]] = []  # keeps the date, to place clock ranges
    for m in _LAST.finditer(q):
        rolling.append((now - _amount(*m.groups())[1], now))
    for m in _AGO.finditer(q):
        shortest, longest = _amount(*m.groups())
        if m[5] in ("day", "d") and shortest >= 86400:
            first = today - timedelta(days=math.ceil(longest / 86400))
            last = today - timedelta(days=int(shortest / 86400))
            days.append((first, (_at(first, 0), _at(last, 24))))
        else:  # "3 hours ago" is approximate: allow half as much either side
            rolling.append((now - 1.5 * longest, now - 0.5 * shortest))
    for phrase in _NAMED.findall(q):
        if phrase in _NAMED_ROLLING_H:
            rolling.append((now - _NAMED_ROLLING_H[phrase] * 3600, now))
        else:
            days.append(_named_day(phrase, today, now))

    clocks = _clock_ranges(q)
    if clocks and not rolling and len(days) <= 1:
        if not days and _OTHER_DAY.search(q):
            return None
        placed = [_place_clock_range(*c, days[0] if days else None, today, now)
                  for c in clocks]
        return min(s for s, _ in placed), max(e for _, e in placed)
    spans = rolling + [span for _, span in days]
    if not spans:
        return None
    end = now if _UP_TO_NOW.search(q) else max(e for _, e in spans)
    return min(s for s, _ in spans), end


def _at(day: date, hours: float) -> float:
    """Epoch time of a local wall-clock hour; hours may pass 24."""
    return (datetime.combine(day, dtime()) + timedelta(hours=hours)).timestamp()


def _named_day(phrase: str, today: date, now: float) -> tuple[date, Span]:
    yesterday = today - timedelta(days=1)
    if phrase == "yesterday":
        return yesterday, (_at(yesterday, 0), _at(today, 0))
    if phrase in ("last night", "overnight"):
        return yesterday, (_at(yesterday, 18), min(now, _at(today, 8)))
    if phrase == "tonight":  # the most recent evening, so it works after midnight
        day = today if now >= _at(today, 18) else yesterday
        return day, (_at(day, 18), now)
    if phrase == "this morning":
        return today, (_at(today, 0), min(now, _at(today, 12)))
    return today, (_at(today, 0), now)


def _number(word: str) -> float:
    word = re.sub(r"[\s-]+", " ", word)
    n = _NUMBERS[word] if word in _NUMBERS else float(word)
    return min(n, 3650)  # keeps absurd counts inside datetime's range


def _amount(from_digits, from_word, count, half, unit, unit_half,
            count2, unit2) -> tuple[float, float]:
    """Shortest and longest seconds a _LAST or _AGO match can mean. They differ
    only for ranges such as "2-3 days"."""
    size = _UNIT_S[unit]
    amount = (_number(count or "a") + (0.5 if half or unit_half else 0)) * size
    others = []
    if start := from_digits or from_word:
        others.append(_number(start) * size)
    if unit2:
        second = _number(count2) * _UNIT_S[unit2]
        if _UNIT_S[unit2] < size:  # "1 hour 30 minutes"
            amount += second
        else:  # "two hours and four hours"
            others.append(second)
    return min([amount, *others]), max([amount, *others])


def _clock_ranges(q: str) -> list[tuple[float, float]]:
    """Hours from midnight for each "between 2pm and 3pm" or "14:00-15:30". The
    end passes 24 when the range crosses midnight."""
    found = []
    for m in _CLOCK_RANGE.finditer(q):
        t1, ap1, t2, ap2 = m.groups()[:4] if m[1] else m.groups()[4:]
        guess = bool(ap1 or ap2 or {t1, t2} & {"noon", "midnight"})
        if not guess and ":" not in t1 + t2:
            continue  # "between 2 and 3 errors"
        if guess:
            # With am/pm on one side only, the shortest reading wins: "11 to
            # 1pm" is 11am, "10pm to 2" ends at 2am.
            options = _clock_hours(t1, ap1 or "ap"), _clock_hours(t2, ap2 or "ap")
        else:
            options = _clock_hours(t1, _half_of_day(q, t1)), _clock_hours(t2, _half_of_day(q, t2))
        ranges = [(start, start + ((end - start) % 24 or 24))
                  for start in options[0] for end in options[1]]
        if ranges:
            found.append(min(ranges, key=lambda r: r[1] - r[0]))
    return found


def _half_of_day(q: str, clock: str) -> str:
    """"a", "p", or "" (24-hour clock) for an h:mm time without am/pm."""
    if re.search(r"\b(?:afternoon|evening)\b", q):
        return "p"
    if re.search(r"\bmorning\b", q):
        return "a"
    if re.search(r"\b(?:last night|tonight|overnight)\b", q):
        return "p" if 6 <= int(clock.split(":")[0]) <= 11 else "a"
    return ""


def _clock_hours(text: str, halves: str) -> list[float]:
    """Hours of the day this clock time could mean, given the halves of the day
    to try ("a", "p", "ap" or a literal "pm"); empty if it is not a time."""
    if text in ("noon", "midnight"):
        return [12.0 if text == "noon" else 0.0]
    hour, minute = int(text.split(":")[0]), int(text.partition(":")[2] or 0)
    if hour > 23 or minute > 59:
        return []
    if not 1 <= hour <= 12 or not halves:
        return [hour + minute / 60]
    return [hour % 12 + (12 if h == "p" else 0) + minute / 60
            for h in halves if h in "ap"]


def _place_clock_range(start: float, end: float, named: tuple[date, Span] | None,
                       today: date, now: float) -> Span:
    """Put a clock range on the day the question names, else on its most recent
    occurrence."""
    if named is not None:
        day, (earliest, _) = named
        if start < 12 and _at(day, start) < earliest:  # "last night between 1am and 3am"
            day += timedelta(days=1)
    else:
        day = today if _at(today, start) <= now else today - timedelta(days=1)
    return _at(day, start), _at(day, end)


def _json_block(text: str) -> dict | None:
    """Pull the first {...} out of model output that may have prose around it."""
    if m := re.search(r"\{.*?\}", text, re.DOTALL):
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    return None


# ----------------------------------------------------------------- answer

_ANSWER_SYSTEM = """You are blackbox, a local system-telemetry analyst. \
Answer the user's question using ONLY the numbered events provided. Each \
event line starts with [id] and a timestamp. Rules:
- Cite event ids inline like [42] for every claim.
- Mention concrete times when relevant.
- If the events don't answer the question, say so plainly — never invent \
events.
- Be concise: a short paragraph, plus a brief list only if several distinct \
findings need separating."""


def answer(llm: LLM, question: str, context: str) -> str:
    if not context.strip():
        return ("No matching events were recorded in the searched time "
                "window, so I can't answer that from local telemetry.")
    user = f"Events:\n{context}\n\nQuestion: {question}"
    return llm.chat(_ANSWER_SYSTEM, user)


BRACKETS = re.compile(r"(\w?)[\[【]([^\[\]【】]{1,200})[\]】](:?)")
_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}|\d{1,2}-\d{1,2}(?=\s+\d{1,2}:)|\d{1,2}:\d{2}(?::\d{2})?")
_ID_WORDS = re.compile(r"\b(?:events?|ids?|event_ids?|and|to)\b", re.I)
_ID_LIST = re.compile(r"[\d\s,;&#:=^–-]*\d[\d\s,;&#:=^–-]*")


def check_citations(text: str, retrieved_ids: Iterable[int]) -> dict[str, list[int]]:
    """The event ids an answer cites, and those among them the model was never
    shown. A range counts as its two endpoints.

    This checks that a cited event exists, not that it supports the claim. A
    quoted "HTTP [404]" looks the same as a citation and counts as one."""
    found = {n for m in BRACKETS.finditer(text) for n in bracket_ids(m)}
    return {"cited": sorted(found),
            "unretrieved": sorted(found - set(retrieved_ids))}


def bracket_ids(match: re.Match) -> list[int]:
    """The event ids in one bracketed group, or [] if it is not a citation."""
    before, inside, colon = match.groups()
    if before and colon:  # a quoted log prefix: "sshd[1234]:"
        return []
    ids = _ID_WORDS.sub(" ", _TIMESTAMP.sub(" ", inside))
    return [int(n) for n in re.findall(r"\d+", ids)] if _ID_LIST.fullmatch(ids) else []
