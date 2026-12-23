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
from urllib.parse import urlparse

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


# ------------------------------------------------------------------------------------------------------------ fetch/2: the weekly collections
# SpaceBio's weekly job reads public research databases (NASA OSDR, NCBI GEO, PRIDE Archive, ProteomeXchange, Europe PMC, Grants.gov, USAspending, Crossref, DataCite, Wikidata). With
# ``fetch/2`` the core lends up to 30 of those requests, written in full (method, address, parameters, body); this program makes them from
# your address and sends the answers back as text, as they came. It only asks the hosts below, whatever the task says, at most once a
# second per host (once a minute for Launch Library), follows redirects only inside those hosts, and never sends anything of yours.
COLLECT_KIND = "fetch/2"
COLLECT_HOSTS = {"visualization.osdr.nasa.gov", "eutils.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov", "api.grants.gov", "api.usaspending.gov",
                 "api.crossref.org", "api.datacite.org", "query.wikidata.org", "www.wikidata.org", "en.wikipedia.org", "ll.thespacedevs.com",
                 "www.ebi.ac.uk", "ftp.pride.ebi.ac.uk", "proteomecentral.proteomexchange.org"}      # the PRIDE Archive and ProteomeXchange; offered as fetch/3, so an older program is never lent it
HOST_FLOOR = {"ll.thespacedevs.com": 60}                       # seconds; any other host: COLLECT_FLOOR
COLLECT_FLOOR = 1.0
COLLECT_MAX_ITEMS = 40
COLLECT_MAX_BYTES = 8_000_000


def check_collect(task, allowed=None):
    """``(items, {host: interval}, max bytes)`` of a fetch/2 task, or ``FetchRefused``."""
    pinned = COLLECT_HOSTS if allowed is None else set(allowed)
    hosts = {str(h).lower() for h in task.get("allowed_hosts") or []}
    if not hosts or not hosts <= pinned:
        raise FetchRefused("this program only asks the public research databases written into it for this kind of work")
    guard = HostGuard(hosts)
    items = task.get("items")
    if not isinstance(items, list) or not items or len(items) > COLLECT_MAX_ITEMS:
        raise FetchRefused(f"a collection task must hold 1 to {COLLECT_MAX_ITEMS} requests")
    for item in items:
        if not isinstance(item, dict) or item.get("id") in (None, "") or item.get("method") not in ("GET", "POST") or not isinstance(item.get("url"), str):
            raise FetchRefused("every request needs an id, a method (GET or POST) and an address")
        guard.check(item["url"])
        if not isinstance(item.get("params", []), list) or not all(isinstance(p, list) and len(p) == 2 for p in item.get("params", [])):
            raise FetchRefused("parameters must be [name, value] pairs")
    asked = task.get("min_interval_s") if isinstance(task.get("min_interval_s"), dict) else {}
    intervals = {h: max(HOST_FLOOR.get(h, COLLECT_FLOOR), float(asked.get(h, 0) or 0)) for h in hosts}
    return items, intervals, min(int(task.get("max_bytes") or COLLECT_MAX_BYTES), COLLECT_MAX_BYTES)


def ask(item, hosts, max_bytes, session=None):
    """``(status, text, retry-after or None)`` of one request. Redirects are followed only inside ``hosts``; status 0 when the network failed."""
    session = session or requests.Session()
    kwargs = {"params": [tuple(p) for p in item.get("params") or []] or None, "timeout": (15, 90), "stream": True,
              "headers": {"User-Agent": f"spacebio-satellite/{__version__}", "Accept": "application/json, text/plain, */*"}}
    if isinstance(item.get("data"), list):
        kwargs["data"] = [tuple(p) for p in item["data"]]
    elif isinstance(item.get("data"), str):
        kwargs["data"] = item["data"].encode("utf-8")
    if "json" in item:
        kwargs["json"] = item["json"]
    try:
        response = session.request(item["method"], item["url"], allow_redirects=True, **kwargs)
    except requests.RequestException:
        return 0, "", None
    guard = HostGuard(hosts)
    try:
        for hop in [*response.history, response]:
            guard.check(hop.url)
    except Exception:
        return 0, "", None
    if response.status_code == 429:
        retry = response.headers.get("Retry-After", "")
        return 429, "", int(retry) if retry.isdigit() else 300
    raw = response.raw.read(max_bytes + 1, decode_content=True)
    if len(raw) > max_bytes:
        return 413, "", None
    return response.status_code, raw.decode(response.encoding or "utf-8", "replace"), None


def run_collect(task, *, nap, stop=lambda: False, clock=time.monotonic, cpu_clock=time.process_time, asker=None, max_wait=None, allowed=None):
    """The body to send back: ``{"results": [{"id", "status", "text"}], "seconds", "cpu_seconds"}``."""
    items, intervals, max_bytes = check_collect(task, allowed)
    asker = asker or ask
    hosts = set(intervals)
    started, cpu_before, last, results = clock(), cpu_clock(), {}, []
    for item in items:
        if stop():
            break
        host = (urlparse(item["url"]).hostname or "").lower()
        if host in last:
            nap(max(0.0, intervals[host] - (clock() - last[host])))
            if stop():
                break
        last[host] = clock()
        status, text, retry = asker(item, hosts, max_bytes)
        if status == 429:
            if max_wait is not None and retry > max_wait:
                break
            nap(retry)
            last[host] = clock()
            status, text, retry = asker(item, hosts, max_bytes)
        results.append({"id": str(item["id"]), "status": status, "text": text if status != 429 else ""})
    if not results:
        raise FetchBusy("no request could be made")
    return {"results": results, "seconds": round(clock() - started, 2), "cpu_seconds": round(max(0.0, cpu_clock() - cpu_before), 2)}
