"""``chat/1``: run one language-model request on YOUR local Ollama, for SpaceBio's scripts.

Offered only with ``run --chat`` (or ``--chat-only``), and the core gives this work only to computers of SpaceBio's administrators.
The core sends the exact body of Ollama's ``/api/chat`` (built from public SpaceBio records); this module checks it, sends it to the
local Ollama and returns the model's text. It never contacts anything but the Ollama address on this computer, never runs a model you
did not allow (``--model``), and never acts on what the model or the core wrote: the text only goes back to the core, which checks it.
"""
from __future__ import annotations

import time
from urllib.parse import urlparse

import requests

DEFAULT_OLLAMA = "http://127.0.0.1:11434"
DEFAULT_MODELS = ("gemma3:12b",)
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
ALLOWED_KEYS = {"model", "messages", "format", "options", "stream", "keep_alive"}
MAX_PROMPT_CHARS = 200_000
TIMEOUT = 600


class ChatRefused(Exception):
    """The request is not one this program runs (a model you did not allow, a strange body)."""


class ChatFailed(Exception):
    """Ollama could not answer (not running, the model is not pulled, an error)."""


def local_url(url: str) -> str:
    """The Ollama address, which must be on this computer."""
    url = (url or DEFAULT_OLLAMA).rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "") not in LOCAL_HOSTS:
        raise ChatRefused(f"the Ollama address must be on this computer (127.0.0.1 or localhost), not {url!r}")
    return url


def check(task: dict, models: tuple | list) -> dict:
    """The payload to send to Ollama, after checking it; raises ``ChatRefused``."""
    payload = task.get("payload")
    if not isinstance(payload, dict):
        raise ChatRefused("the task has no payload")
    unknown = set(payload) - ALLOWED_KEYS
    if unknown:
        raise ChatRefused(f"unexpected fields in the payload: {', '.join(sorted(unknown))}")
    model = payload.get("model")
    if model not in models:
        raise ChatRefused(f"the model {model!r} is not allowed here (allowed: {', '.join(models)}; change with --model)")
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) and isinstance(m.get("content"), str) for m in messages):
        raise ChatRefused("the payload has no messages")
    if sum(len(m["content"]) for m in messages) > MAX_PROMPT_CHARS:
        raise ChatRefused("the prompt is too long")
    return {**payload, "stream": False}


def run(task: dict, *, ollama: str = DEFAULT_OLLAMA, models=DEFAULT_MODELS, session=None, clock=time.monotonic, threads: int | None = None) -> dict:
    """The answer to send back: ``{"content", "model", "seconds"}``. Raises ``ChatRefused`` or ``ChatFailed``.

    ``threads`` (the cores you allow) becomes Ollama's ``num_thread``: Ollama is its own program, so this is how it keeps to your budget."""
    payload = check(task, tuple(models))
    if threads:
        payload["options"] = {**(payload.get("options") if isinstance(payload.get("options"), dict) else {}), "num_thread": int(threads)}
    url = local_url(ollama)
    http = session or requests
    started = clock()
    try:
        r = http.post(f"{url}/api/chat", json=payload, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise ChatFailed(f"Ollama is not reachable at {url} ({type(exc).__name__}). Start it with: ollama serve") from exc
    if r.status_code == 404:
        raise ChatFailed(f"Ollama does not have {payload['model']}. Pull it with: ollama pull {payload['model']}")
    if r.status_code >= 400:
        raise ChatFailed(f"Ollama answered {r.status_code}")
    try:
        body = r.json()
        content = body["message"]["content"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ChatFailed("Ollama's answer could not be read") from exc
    if not isinstance(content, str) or not content.strip():
        raise ChatFailed("the model answered nothing")
    answer = {"content": content, "model": payload["model"], "seconds": round(clock() - started, 1)}
    counts = {"prompt": body.get("prompt_eval_count"), "output": body.get("eval_count")}           # Ollama's own counts of the tokens read and written
    if all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in counts.values()):
        answer["tokens"] = counts
    return answer
