from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request

log = logging.getLogger(__name__)


class LLM:
    """Minimal client for a loopback OpenAI-compatible server (Ollama or
    llama-server). Stdlib-only and synchronous — callers wrap in
    asyncio.to_thread. The model is stateless by design; all memory lives
    in the event store."""

    def __init__(self, base_url: str, model: str, timeout_s: float = 120.0):
        assert "127.0.0.1" in base_url or "localhost" in base_url, \
            "blackbox only talks to loopback LLMs"
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s

    def available(self) -> bool:
        try:
            req = urllib.request.Request(f"{self.base_url}/models")
            with urllib.request.urlopen(req, timeout=2) as resp:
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
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            data = json.load(resp)
        return data["choices"][0]["message"]["content"]


# ---------------------------------------------------------------- filters

# Fast-path: common relative-time phrasings cost zero LLM calls. The LLM
# only sees questions these miss.
_UNIT_S = {"minute": 60, "min": 60, "hour": 3600, "hr": 3600,
           "day": 86400, "week": 604800}
_REL = re.compile(
    r"\b(?:last|past|previous)\s+(\d+)?\s*(minute|min|hour|hr|day|week)s?\b", re.I
)
_NAMED = {
    "today": 18.0, "this morning": 12.0, "tonight": 6.0,
    "overnight": 12.0, "last night": 16.0, "yesterday": 48.0,
    "this week": 168.0, "recently": 4.0,
}

_EXTRACT_SYSTEM = """You extract a search time window from questions about \
system/computer activity. Respond with ONLY a JSON object, no prose:
{"hours_back": <number>}
hours_back = how far back to search. Default 24 if the question gives no \
time hint. Examples:
"why was my fan loud two days ago" -> {"hours_back": 72}
"any disk errors" -> {"hours_back": 24}
"what did I install this month" -> {"hours_back": 720}"""


def extract_hours_back(question: str, llm: LLM | None) -> tuple[float, str]:
    """Returns (hours_back, how). Regex fast-path first; LLM for the rest;
    24h default when neither applies."""
    q = question.lower()
    if m := _REL.search(q):
        n = float(m.group(1) or 1)
        return n * _UNIT_S[m.group(2)] / 3600, "regex"
    for phrase, hours in _NAMED.items():
        if phrase in q:
            return hours, "regex"
    if llm is not None:
        try:
            raw = llm.chat(_EXTRACT_SYSTEM, question, max_tokens=50)
            if obj := _json_block(raw):
                hours = float(obj["hours_back"])
                if 0 < hours <= 24 * 365:
                    return hours, "llm"
        except Exception as exc:
            log.warning("time extraction failed (%s); defaulting to 24h", exc)
    return 24.0, "default"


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
