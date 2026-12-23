"""Small RNA-seq reads (task kind ``mirna/1``): from one sample's reads to the counts of its microRNAs.

Several space-biology studies sequenced microRNAs and published only the reads. A task is one sample, one FASTQ file. This program:

1. installs the ``chipseq-1`` toolbox once with micromamba (it has fastp 1.4.0; the one ``--chipseq`` uses, kept);
2. downloads the reads into a temporary folder (size checked, and md5 when the archive gives one) and cuts the adapter with fastp;
3. matches the reads to the hairpins of miRBase that came with the task (``mirna_counting.py``: Python alone, no aligner and no genome);
4. sends how many reads each microRNA has, the lengths of the reads and what the others were. No sequence is sent; the reads are deleted.

The comparisons between the groups of the study are the core's work: they need every sample. The counts are the same on every computer, so the
core checks a result by lending the sample to a second one. Off unless you turn it on (``run --mirna``). macOS, Linux (and WSL on Windows).
"""
from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import zlib

import requests

from . import mirna_counting, toolbox
from .amplicon import AmpliconFailed, fetch_reads
from .chipseq import fastp_summary
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .metagenome import DEFAULT_MAX_GB, MAX_SAMPLE_BYTES, MetagenomeFailed, MetagenomeRefused, MetagenomeSetupFailed
from .quant import tool_env
from .unix import resource

KIND = "mirna/1"
WORKFLOW = "mirna/1"
TOOLS = {"fastp": "1.4.0", "counting": mirna_counting.VERSION}
MAX_REFERENCE = 20_000_000


def supported() -> bool:
    return toolbox.supported()


def hairpins_of(reference) -> list:
    """The hairpins of the task, checked by their SHA-256."""
    try:
        opened = zlib.decompressobj(31)
        raw = opened.decompress(base64.b64decode(reference["hairpins"], validate=True), MAX_REFERENCE)
        if opened.unconsumed_tail or hashlib.sha256(raw).hexdigest() != reference["sha256"]:
            raise ValueError("another SHA-256")
        hairpins = json.loads(raw)
        whole = hairpins and all(isinstance(name, str) and re.fullmatch(r"[ACGTN]+", sequence) and all(isinstance(m, str) and 0 <= a < b <= len(sequence) for m, a, b in matures)
                                 for name, sequence, matures in hairpins)
    except (KeyError, TypeError, ValueError, binascii.Error, zlib.error) as exc:
        raise MetagenomeRefused(f"the task's hairpins cannot be read ({exc})") from exc
    if not whole:
        raise MetagenomeRefused("the task's hairpins cannot be read")
    return hairpins


def check(task, max_gb=DEFAULT_MAX_GB):
    """``(file, hairpins, settings)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise MetagenomeRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    if (task.get("tools") or {}) != TOOLS:
        raise MetagenomeRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
    try:
        build = toolbox.check(task.get("toolbox"))
    except toolbox.ToolboxError as exc:
        raise MetagenomeRefused(str(exc)) from exc
    settings = task.get("settings") or {}
    if not re.fullmatch(r"[ACGT]{10,80}", str(settings.get("adapter") or "")) or settings.get("length_required") != mirna_counting.SHORTEST:
        raise MetagenomeRefused("the task's settings are not ones this program runs")
    files = task.get("files") or []
    if task.get("layout") != "SINGLE" or len(files) != 1 or not isinstance(task.get("sample"), str) or not task["sample"]:
        raise MetagenomeRefused("a sample needs a name and one file of single reads")
    f = files[0]
    if not f.get("url") or not f.get("name") or int(f.get("bytes") or 0) <= 0:
        raise MetagenomeRefused("the file needs a name, an address and a size")
    ceiling = min(int(max_gb * 10**9), MAX_SAMPLE_BYTES, int(task.get("max_download_bytes") or MAX_SAMPLE_BYTES))
    if int(f["bytes"]) > ceiling:
        raise MetagenomeRefused(f"the sample is {int(f['bytes']) / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in (build["url"], f["url"]):
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return f, hairpins_of(task.get("reference") or {}), settings


def summary(body):
    tally = body.get("tally") or {}
    return f"{len(body.get('counts') or {}):,} microRNAs, {tally.get('mirna', 0):,} of {tally.get('reads', 0):,} reads"


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "database", "files", "fastp", "counts", "tally", "lengths", "versions", "seconds", "cpu_seconds"}``."""
    f, hairpins, settings = check(task, max_gb)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    started, own_before, children_before = clock(), resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        env = ensure_toolbox(task["toolbox"], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say)
    except toolbox.ToolboxError as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-mirna-") as tmp:
        raw, trimmed, report = (os.path.join(tmp, n) for n in ("reads.fastq.gz", "trimmed.fastq.gz", "fastp.json"))
        try:
            sent = fetch_reads(f, raw, guard, session, sleep=sleep)
        except AmpliconFailed as exc:
            raise MetagenomeFailed(str(exc)) from exc
        done = subprocess_run([os.path.join(env, "bin", "fastp"), "--in1", raw, "--out1", trimmed, "--adapter_sequence", settings["adapter"], "--length_required", str(settings["length_required"]),
                               "--thread", str(min(threads, 16)), "--compression", "1", "--json", report, "--html", os.path.join(tmp, "fastp.html")], capture_output=True, text=True, env=tool_env(env))
        if done.returncode:
            raise MetagenomeFailed(f"fastp failed: {(done.stderr or '').strip()[-300:]}")
        os.remove(raw)
        with open(report) as fh:
            trim = fastp_summary(json.load(fh))
        say("counting the microRNAs…")
        with gzip.open(trimmed, "rt", encoding="ascii", errors="replace") as fh:
            result = mirna_counting.count(fh, mirna_counting.Reference(hairpins))
    own, children = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = sum(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime for before, after in ((own_before, own), (children_before, children)))
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "database": task["reference"]["key"], "files": [sent], "fastp": trim, **result,
            "versions": [f"fastp {TOOLS['fastp']}", f"counting {TOOLS['counting']}", str(task["reference"]["key"])[:80]], "seconds": round(clock() - started, 1), "cpu_seconds": round(cpu, 1)}
