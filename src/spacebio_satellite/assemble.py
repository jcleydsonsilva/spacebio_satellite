"""Assembling an isolate from its raw reads (task kind ``assemble/1``): fastp, then SPAdes 4.3 in ``--isolate`` mode.

Most OSDR genome-sequencing studies published the authors' assemblies (``isolate/1``); a few published only the reads. A task is one sample:
its two FASTQ files (about 2 GB). This program:

1. installs the toolbox once with micromamba (SPAdes 4.3.0 and fastp 1.4.0, about 55 MB, kept);
2. downloads the reads into a temporary folder (size and md5 checked against the archive) and trims them with fastp as GeneLab does for
   shotgun metagenomes (adapters and quality, then poly-G tails);
3. assembles them with ``spades.py --isolate`` (measured: 29 minutes with 8 threads and 8 GB of memory at the peak for 110x of a 30 Mb fungus;
   about 2 hours with 2 threads), then measures ``contigs.fasta``: contigs, bases, largest contig, N50, L50, N and GC;
4. sends those numbers, fastp's counts and the SHA-256 of ``contigs.fasta``; the contigs themselves are deleted with the temporary folder.

SPAdes gave identical contigs with 8 and 2 threads (measured), so the core checks the result by lending the sample to a second computer.
Off unless you turn it on (``run --assemble``); about 12 GB of memory and 25 GB of free disk. macOS, Linux (and WSL on Windows).
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import time

import requests

from . import toolbox
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .isolate import statistics
from .metagenome import (CHUNK, DEFAULT_MAX_GB, MAX_SAMPLE_BYTES, MetagenomeFailed, MetagenomeRefused, MetagenomeSetupFailed, fastp_summary, reads_and_fastp)
from .quant import tool_env
from .unix import resource

KIND = "assemble/1"
WORKFLOW = "assemble/1"
TOOLS = {"spades": "4.3.0", "fastp": "1.4.0"}
SPADES_MEMORY_GB = 12


def supported() -> bool:
    return toolbox.supported()


def check(task, max_gb=DEFAULT_MAX_GB):
    """``(files, settings)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise MetagenomeRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    if (task.get("tools") or {}) != TOOLS:
        raise MetagenomeRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
    try:
        build = toolbox.check(task.get("toolbox"))
    except toolbox.ToolboxError as exc:
        raise MetagenomeRefused(str(exc)) from exc
    settings = task.get("settings") or {}
    if settings.get("spades_mode") != "isolate" or not settings.get("paired"):
        raise MetagenomeRefused("this program assembles paired reads with SPAdes --isolate only")
    files = task.get("files") or []
    if len(files) != 2 or not isinstance(task.get("sample"), str) or not task["sample"]:
        raise MetagenomeRefused("an assembly needs a sample name and two files (a pair)")
    if not all(f.get("url") and f.get("name") and int(f.get("bytes") or 0) > 0 for f in files) or len({f["name"] for f in files}) != 2:
        raise MetagenomeRefused("every file needs its own name, an address and a size")
    total = sum(int(f["bytes"]) for f in files)
    ceiling = min(int(max_gb * 10**9), MAX_SAMPLE_BYTES, int(task.get("max_download_bytes") or MAX_SAMPLE_BYTES))
    if total > ceiling:
        raise MetagenomeRefused(f"the sample is {total / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in [build["url"]] + [f["url"] for f in files]:
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return files, settings


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def summary(body):
    s = body.get("assembly") or {}
    return f"{s.get('contigs', 0):,} contigs, {s.get('bases', 0) / 1e6:.1f} Mb, N50 {s.get('n50', 0) / 1e3:.0f} kb, GC {s.get('gc', 0):g}%, {int((body.get('fastp') or {}).get('reads_out') or 0):,} reads kept"


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "database", "files", "fastp", "assembly", "contigs_sha256", "versions", "seconds", "cpu_seconds"}``."""
    files, settings = check(task, max_gb)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    started = clock()
    children_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        env = ensure_toolbox(task["toolbox"], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say)
    except toolbox.ToolboxError as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-assemble-") as tmp:
        sent, reports, current = reads_and_fastp(files, settings, env, tmp, guard, session, threads, subprocess_run=subprocess_run, sleep=sleep)
        out = os.path.join(tmp, "spades")
        say("SPAdes (about half an hour with 8 cores, about two hours with 2)…")
        done = subprocess_run([os.path.join(env, "bin", "spades.py"), "--isolate", "-1", current[0], "-2", current[1], "-o", out, "-t", str(threads),
                               "-m", str(SPADES_MEMORY_GB), "--tmp-dir", os.path.join(tmp, "spades-tmp")], capture_output=True, text=True, env=tool_env(env))
        if done.returncode:
            raise MetagenomeFailed(f"SPAdes failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
        contigs = os.path.join(out, "contigs.fasta")
        if not os.path.isfile(contigs):
            raise MetagenomeFailed("SPAdes made no contigs.fasta")
        stats = statistics(contigs)
        sha = _sha256(contigs)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (children.ru_utime - children_before.ru_utime) + (children.ru_stime - children_before.ru_stime)
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "database": "", "files": sent, "fastp": fastp_summary(*reports), "assembly": stats, "contigs_sha256": sha,
            "versions": [f"SPAdes {TOOLS['spades']}", f"fastp {TOOLS['fastp']}"], "seconds": round(clock() - started, 1), "cpu_seconds": round(cpu, 1)}
