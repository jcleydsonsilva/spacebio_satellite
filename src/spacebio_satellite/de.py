"""Gene expression comparisons (task kind ``de/1``): differential expression of a study that published only its read counts.

The core lends one study: the address of its public counts table (NASA OSDR or NCBI GEO), the table's SHA-256, and the comparisons to make
(which sample columns are the test group and which the control, e.g. spaceflight vs ground control). This program downloads the table from
the allowed hosts only, checks it is the same file, and runs DESeq2 (pydeseq2, at the exact version the core names) on every comparison.
The core re-computes a sample of them before loading anything.

It needs pydeseq2, so it is an optional extra:

    pip install "spacebio-satellite[expression]"

What leaves your computer: the comparison results (one row of numbers per gene), how long it took and the processor time used.
The table is deleted when the task ends.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import tempfile
import time

import requests

from . import __version__
from .fetcher import HostGuard, MAX_REDIRECTS

KIND = "de/1"
INSTALL_HINT = 'install the extra: pip install "spacebio-satellite[expression]" (pydeseq2 and its scientific libraries, about 300 MB)'
MAX_FILE_BYTES = 1024 * 1024 * 1024        # never more than 1 GB, whatever the task says
MAX_CONTRASTS = 48
CHUNK = 1024 * 1024


class DeRefused(Exception):
    """The task asked for something this program will not do (another engine, a host it does not trust, a file too big)."""


class DeFailed(Exception):
    """The work could not be done here (pydeseq2 missing, the download failed, the file changed, out of memory...)."""


def installed() -> bool:
    return importlib.util.find_spec("pydeseq2") is not None


def check(task):
    """The engine and design of a task, or ``DeRefused``."""
    from . import de_engine

    eng = task.get("engine") or {}
    if eng.get("name") != de_engine.ENGINE or eng.get("version") != de_engine.ENGINE_VERSION:
        raise DeRefused(f"this program runs {de_engine.ENGINE} {de_engine.ENGINE_VERSION}, not {eng.get('name')} {eng.get('version')}")
    file = task.get("file") or {}
    if not file.get("url") or not file.get("sha256"):
        raise DeRefused("the task names no table (or no checksum)")
    HostGuard(task.get("allowed_hosts") or []).check(file["url"])
    contrasts = (task.get("design") or {}).get("contrasts")
    if not isinstance(contrasts, list) or not 0 < len(contrasts) <= MAX_CONTRASTS:
        raise DeRefused(f"a study must hold 1 to {MAX_CONTRASTS} comparisons")
    for c in contrasts:
        if not isinstance(c, dict) or not c.get("id") or not isinstance(c.get("test"), list) or not isinstance(c.get("ref"), list):
            raise DeRefused("every comparison needs an id, test columns and control columns")
    return task["design"]


def download(task, path, session=None):
    """The table, from the allowed hosts only (redirects too), within the size limit; returns its SHA-256."""
    guard = HostGuard(task.get("allowed_hosts") or [])
    limit = min(int(task.get("max_file_bytes") or MAX_FILE_BYTES), MAX_FILE_BYTES)
    session = session or requests.Session()
    url = task["file"]["url"]
    for _ in range(MAX_REDIRECTS + 1):
        guard.check(url)
        try:
            response = session.get(url, headers={"User-Agent": f"spacebio-satellite/{__version__}"}, stream=True, timeout=(15, 120), allow_redirects=False)
        except requests.RequestException as exc:
            raise DeFailed(f"the table could not be downloaded: {type(exc).__name__}") from exc
        if response.is_redirect:
            url = requests.compat.urljoin(url, response.headers.get("Location", ""))
            continue
        break
    else:
        raise DeFailed("too many redirects")
    if response.status_code != 200:
        raise DeFailed(f"the source answered {response.status_code}")
    digest, size = hashlib.sha256(), 0
    with open(path, "wb") as fh:
        for chunk in response.iter_content(CHUNK):
            size += len(chunk)
            if size > limit:
                raise DeRefused(f"the table is over {limit // (1024 * 1024)} MB")
            digest.update(chunk)
            fh.write(chunk)
    return digest.hexdigest()


def run(task, *, threads=None, clock=time.monotonic, cpu_clock=time.process_time, session=None, workdir=None):
    """The body to send back: ``{"results", "engine", "sha256", "seconds", "cpu_seconds"}``."""
    if not installed():
        raise DeFailed(f"this computer cannot compute gene expression: {INSTALL_HINT}")
    design = check(task)
    from . import de_engine

    started, cpu_before = clock(), cpu_clock()
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-de-") as tmp:
        path = os.path.join(tmp, "table")
        sha = download(task, path, session=session)
        if sha != task["file"]["sha256"]:
            raise DeFailed("the table at the source is not the one this study was designed on (it changed); the task goes back")
        try:
            done = de_engine.run_job(path, design, threads=max(1, int(threads or 1)), clock=clock)
        except MemoryError as exc:
            raise DeFailed("out of memory") from exc
        except ValueError as exc:
            raise DeFailed(f"the comparisons could not be computed: {exc}") from exc
    return {"results": done["results"], "engine": {"name": de_engine.ENGINE, "version": de_engine.ENGINE_VERSION}, "sha256": sha,
            "seconds": round(clock() - started, 2), "cpu_seconds": round(max(0.0, cpu_clock() - cpu_before), 2)}
