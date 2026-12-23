"""Shotgun metagenomics on smaller computers (task kind ``kraken/1``): who lives in one sample, with Kraken2.

The same samples as ``metagenome/1`` (studies NASA GeneLab did not process), profiled as step 19 of GeneLab's GL-DPPD-7107-B: Kraken2 2.1.6
with the PlusPFP database capped at 8 GB (bacteria, archaea, viruses, plasmids, human, protozoa, fungi and plants). MetaPhlAn needs about
24 GB of memory; this needs about 12 GB. This program:

1. installs the toolbox once with micromamba (fastp and Kraken2, about 250 MB, kept);
2. downloads Kraken2's database once (5.5 GB, checked against its md5 and each of its three files' md5) and keeps its three files
   (about 8.6 GB);
3. downloads the sample's reads into a temporary folder, checking each file against the archive, and runs fastp twice (as ``metagenome/1``);
4. runs Kraken2 on the two filtered files, as GeneLab does (each mate classified on its own);
5. sends back Kraken2's report (how many reads went to each taxon) and fastp's summary, and deletes the reads.

Kraken2 gives the same report on every computer, so the core checks your result by lending the same sample to someone else. Off unless you
turn it on (``run --kraken``); ``--metagenome-max-gb`` sets the largest sample you take. macOS and Linux (on Windows, use WSL).

What leaves your computer: the report, fastp's summary (reads in and kept, quality, duplication), the size, md5 and read count of each file
read, how long it took and the processor time used.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tarfile
import tempfile
import time

import requests

from . import toolbox
from .amplicon import AmpliconFailed
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .metagenome import (CHUNK, DB_TRIES, DEFAULT_MAX_GB, MAX_SAMPLE_BYTES, MetagenomeFailed, MetagenomeRefused, MetagenomeSetupFailed,
                         _fetch_tar, fastp_summary, reads_and_fastp)
from .quant import tool_env
from .unix import resource

KIND = "kraken/1"
WORKFLOW = "kraken/1"
TOOLS = {"kraken2": "2.1.6", "fastp": "1.4.0"}
FILES = ("hash.k2d", "opts.k2d", "taxo.k2d")
MAX_DATABASE_BYTES = 12 * 10**9


def supported() -> bool:
    return toolbox.supported()


def check(task, max_gb=DEFAULT_MAX_GB):
    """``(files, database, settings)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise MetagenomeRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    if (task.get("tools") or {}) != TOOLS:
        raise MetagenomeRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
    try:
        build = toolbox.check(task.get("toolbox"))
    except toolbox.ToolboxError as exc:
        raise MetagenomeRefused(str(exc)) from exc
    db = task.get("database") or {}
    sums = db.get("files") or {}
    if not db.get("key") or not db.get("url") or len(db.get("md5") or "") != 32 or not str(db["key"]).replace("_", "").isalnum():
        raise MetagenomeRefused("the task names no Kraken2 database (or one without checksum)")
    if sorted(sums) != sorted(FILES) or not all(len(str(v)) == 32 for v in sums.values()):
        raise MetagenomeRefused("the task does not give the md5 of the database's three files")
    if (task.get("settings") or {}).get("paired"):
        raise MetagenomeRefused("this program classifies each mate on its own, as GeneLab does (not --paired)")
    files = task.get("files") or []
    if not 1 <= len(files) <= 2 or not isinstance(task.get("sample"), str) or not task["sample"]:
        raise MetagenomeRefused("a sample needs a name and one or two files")
    if not all(f.get("url") and f.get("name") and int(f.get("bytes") or 0) > 0 for f in files) or len({f["name"] for f in files}) != len(files):
        raise MetagenomeRefused("every file needs its own name, an address and a size")
    total = sum(int(f["bytes"]) for f in files)
    ceiling = min(int(max_gb * 10**9), MAX_SAMPLE_BYTES, int(task.get("max_download_bytes") or MAX_SAMPLE_BYTES))
    if total > ceiling:
        raise MetagenomeRefused(f"the sample is {total / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in [build["url"], db["url"]] + [f["url"] for f in files]:
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return files, db, task.get("settings") or {}


def _md5(path):
    digest = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_database(db, cache, guard, session, *, say=lambda text: None, sleep=time.sleep):
    """The folder holding Kraken2's three database files, made once from the published tar (streamed, never stored whole), the tar and each
    file checked against the task."""
    folder = os.path.join(toolbox.spaceless(os.path.join(cache, "database")), f"{db['key']}-{db['md5'][:16]}")
    ready = os.path.join(folder, "spacebio-ready.json")
    if os.path.isfile(ready):
        return folder
    os.makedirs(folder, exist_ok=True)
    say(f"downloading Kraken2's database once ({int(db.get('bytes') or 0) / 1e9:.1f} GB, checked; kept for the next tasks)")
    for attempt in range(1, DB_TRIES + 1):
        try:
            written, measured = _fetch_tar({"url": db["url"], "md5": db["md5"]}, folder, guard, session, lambda n: n in FILES, MAX_DATABASE_BYTES, mode="r|gz")
            break
        except (requests.RequestException, OSError, tarfile.TarError, AmpliconFailed) as exc:
            if attempt == DB_TRIES:
                raise MetagenomeSetupFailed(f"Kraken2's database could not be downloaded: {type(exc).__name__}: {str(exc)[:200]}") from exc
            sleep(30 * attempt)
    if sorted(written) != sorted(FILES):
        raise MetagenomeSetupFailed("Kraken2's database does not hold hash.k2d, opts.k2d and taxo.k2d")
    for name in FILES:
        path = os.path.join(folder, name + ".part")
        if _md5(path) != db["files"][name]:
            for other in FILES:
                if os.path.exists(os.path.join(folder, other + ".part")):
                    os.remove(os.path.join(folder, other + ".part"))
            raise MetagenomeSetupFailed(f"Kraken2's {name} differs from the one the task names (md5); nothing was used")
    for name in FILES:
        os.replace(os.path.join(folder, name + ".part"), os.path.join(folder, name))
    with open(ready, "w") as fh:
        json.dump({"database": db["key"], "tar": measured, "made": time.time()}, fh)
    return folder


def summary(body):
    rows = [line.split("\t") for line in (body.get("report") or "").splitlines() if line.strip()]
    species = sum(1 for r in rows if len(r) >= 6 and r[3] == "S")
    unclassified = next((int(r[1]) for r in rows if len(r) >= 6 and r[3] == "U"), 0)
    kept = int((body.get("fastp") or {}).get("reads_out") or 0)
    share = f", {100 * (kept - unclassified) / kept:.0f}% classified" if kept else ""
    return f"{species} species{share}, {kept:,} reads kept"


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "database", "files", "fastp", "report", "versions", "seconds", "cpu_seconds"}``."""
    files, db, settings = check(task, max_gb)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    started = clock()
    children_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        env = ensure_toolbox(task["toolbox"], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say)
    except toolbox.ToolboxError as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    folder = ensure_database(db, cache, guard, session, say=say, sleep=sleep)
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-kraken-") as tmp:
        sent, reports, current = reads_and_fastp(files, settings, env, tmp, guard, session, threads, subprocess_run=subprocess_run, sleep=sleep)
        report_path = os.path.join(tmp, "report.tsv")
        cmd = [os.path.join(env, "bin", "kraken2"), "--db", folder, "--gzip-compressed", "--threads", str(threads), "--use-names",
               "--output", os.path.join(tmp, "reads.kraken2"), "--report", report_path] + current      # each mate on its own, as GeneLab (no --paired)
        if settings.get("confidence"):
            cmd[1:1] = ["--confidence", str(float(settings["confidence"]))]
        say("Kraken2…")
        done = subprocess_run(cmd, capture_output=True, text=True, env=tool_env(env))
        if done.returncode:
            raise MetagenomeFailed(f"Kraken2 failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
        with open(report_path) as fh:
            report = fh.read()
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (children.ru_utime - children_before.ru_utime) + (children.ru_stime - children_before.ru_stime)
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "database": db["key"], "files": sent, "fastp": fastp_summary(*reports), "report": report,
            "versions": [f"Kraken2 {TOOLS['kraken2']}", f"fastp {TOOLS['fastp']}", f"database {db['key']}"],
            "seconds": round(clock() - started, 1), "cpu_seconds": round(cpu, 1)}
