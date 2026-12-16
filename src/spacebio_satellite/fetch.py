"""Slow requests to a rate-limited public API (task kind ``fetch/1``): the astronauts' flights from Launch Library 2.

Some public sources limit each internet address: Launch Library 2 (The Space Devs) answers 15 requests an hour. The core lends a few addresses
it wrote; this program fetches them from your address, one every ``min_interval_s`` seconds (at least a minute), honours the source's
``Retry-After``, and sends the answers as they came. It interprets nothing. It only contacts the hosts written into it (``HOSTS``), whatever the
task says, and uses almost no processor time: it mostly waits.

What leaves your computer: the public answers, how long it took and the processor time used. Nothing to install: it is on by default
(``run --no-fetch`` turns it off).
"""
from __future__ import annotations

import json
import time

import requests

from . import __version__
from .fetcher import HostGuard

KIND = "fetch/1"
HOSTS = {"ll.thespacedevs.com"}            # the only hosts this program fetches for fetch/1
MIN_INTERVAL = 60
MAX_ITEMS = 12
MAX_BYTES = 2_000_000


class FetchRefused(Exception):
    """The task asked for something this program will not do (another host, too many addresses, too fast)."""


class FetchBusy(Exception):
    """The source asked to slow down for longer than the task can wait."""


def check(task):
    """``(items, interval, max bytes)`` of a task, or ``FetchRefused``."""
    allowed = {str(h).lower() for h in task.get("allowed_hosts") or []}
    if not allowed or not allowed <= HOSTS:
        raise FetchRefused(f"this program only fetches {', '.join(sorted(HOSTS))} for this kind of work")
    guard = HostGuard(allowed)
    items = task.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
        raise FetchRefused(f"a fetch task must hold 1 to {MAX_ITEMS} addresses")
    for item in items:
        if not isinstance(item, dict) or item.get("id") in (None, "") or not isinstance(item.get("url"), str):
            raise FetchRefused("every address needs an id and a url")
        guard.check(item["url"])
    interval = task.get("min_interval_s")
    interval = max(MIN_INTERVAL, int(interval)) if isinstance(interval, (int, float)) else MIN_INTERVAL
    return items, interval, min(int(task.get("max_bytes") or MAX_BYTES), MAX_BYTES)


def get(url, max_bytes, session=None):
    """``(status, data or None, retry-after seconds or None)``. Redirects are not followed."""
    session = session or requests
    response = session.get(url, headers={"User-Agent": f"spacebio-satellite/{__version__}", "Accept": "application/json"}, timeout=(15, 60), allow_redirects=False, stream=True)
    if response.status_code == 429:
        retry = response.headers.get("Retry-After", "")
        return 429, None, int(retry) if retry.isdigit() else 900
    if response.status_code != 200:
        return response.status_code, None, None
    raw = response.raw.read(max_bytes + 1, decode_content=True)
    if len(raw) > max_bytes:
        return 413, None, None
    try:
        return 200, json.loads(raw), None
    except ValueError:
        return 502, None, None


def run(task, *, nap, stop=lambda: False, clock=time.monotonic, cpu_clock=time.process_time, getter=None, max_wait=None):
    """The body to send back: ``{"results": [{"id", "status", "data"}], "seconds", "cpu_seconds"}``. ``nap(seconds)`` waits (and wakes up on Ctrl-C)."""
    items, interval, max_bytes = check(task)
    getter = getter or get
    started, cpu_before = clock(), cpu_clock()
    results, last = [], None
    for item in items:
        if stop():
            break
        if last is not None:
            nap(max(0.0, interval - (clock() - last)))
            if stop():
                break
        last = clock()
        status, data, retry = getter(item["url"], max_bytes)
        if status == 429:
            if max_wait is not None and retry > max_wait:
                break                                              # the source wants a long pause: send what we have, the rest goes back
            nap(retry)
            last = clock()
            status, data, retry = getter(item["url"], max_bytes)
        results.append({"id": str(item["id"]), "status": status, **({"data": data} if status == 200 else {})})
    if not any(r["status"] == 200 for r in results):
        raise FetchBusy("no address could be fetched (the source is busy or refused)")
    return {"results": results, "seconds": round(clock() - started, 2), "cpu_seconds": round(max(0.0, cpu_clock() - cpu_before), 2)}
