"""Shotgun metagenomics (task kind ``metagenome/1``): who lives in one sample of a study NASA GeneLab did not process.

The core lends one sample: where its raw FASTQ files are (NASA OSDR; GeneLab already removed the human reads), their size and, when GeneLab
published them, their md5 and read count; MetaPhlAn's database (pinned by SHA-256) and the toolbox to use (fastp, bowtie2 and MetaPhlAn 4.1.0
as conda packages pinned by SHA-256). This program:

1. installs that toolbox once with micromamba (see ``toolbox.py``; about 850 MB, kept);
2. downloads MetaPhlAn's database and its prebuilt bowtie2 index once (3.3 GB and 23 GB, as ``metaphlan --install`` does), checking
   each against the task, and keeps only what MetaPhlAn reads (about 22 GB; nothing is built here);
3. downloads the sample's reads into a temporary folder, checking each file's size, md5 and read count against the archive;
4. runs fastp twice (quality and adapters, then poly-G tails) and MetaPhlAn on what fastp kept, with the settings of GeneLab's
   GL-DPPD-7107-B pipeline;
5. sends back MetaPhlAn's profile (the share of each species) and fastp's summary, and deletes the reads.

MetaPhlAn gives the same profile on every computer, so the core checks your result by lending the same sample to someone else. MetaPhlAn
keeps its index in memory: only a computer with about 24 GB of memory and 40 GB of free disk is lent these samples. Off unless you turn it on
(``run --metagenome``); ``--metagenome-max-gb`` sets the largest sample you take. macOS and Linux (on Windows, use WSL).

What leaves your computer: the profile, fastp's summary (reads in and kept, quality, duplication), the size, md5 and read count of each file
read, how long it took and the processor time used.
"""
from __future__ import annotations

import bz2
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time

import requests

from . import toolbox
from .amplicon import AmpliconFailed, fetch_reads
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .quant import _get, tool_env
from .unix import resource

KIND = "metagenome/1"
WORKFLOW = "metagenome/1"
TOOLS = {"metaphlan": "4.1.0", "bowtie2": "2.5.5", "fastp": "1.4.0"}
CHUNK = 1024 * 1024
MAX_SAMPLE_BYTES = 20 * 10**9              # never more than this for one sample, whatever the task says
MAX_DATABASE_BYTES = 6 * 10**9
MAX_INDEX_BYTES = 40 * 10**9
DEFAULT_MAX_GB = 5.0
DB_TRIES = 3


class MetagenomeRefused(Exception):
    """The task asked for something this program will not do (other tools, a host it does not trust, a sample too big)."""


class MetagenomeFailed(Exception):
    """The work could not be done here (download failed, a file is not the archive's, MetaPhlAn failed...)."""


class MetagenomeSetupFailed(MetagenomeFailed):
    """The toolbox or the database could not be set up on this computer: stop asking for these tasks in this run."""


def supported() -> bool:
    return toolbox.supported()


# ------------------------------------------------------------------------------------------------ the task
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
    index = db.get("index") or {}
    if not db.get("key") or not db.get("url") or len(db.get("sha256") or "") != 64 or not str(db["key"]).replace("_", "").isalnum():
        raise MetagenomeRefused("the task names no MetaPhlAn database (or one without checksum)")
    if not index.get("url") or not (len(index.get("md5") or "") == 32 or len(index.get("sha256") or "") == 64):
        raise MetagenomeRefused("the task names no prebuilt bowtie2 index (or one without checksum)")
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
        for url in [build["url"], db["url"], index["url"]] + [f["url"] for f in files]:
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return files, db, task.get("settings") or {}


# ------------------------------------------------------------------------------------------------ MetaPhlAn's database
class _Hashing:
    """A file-like view of an HTTP response that hashes (md5 and SHA-256) and counts what is read through it."""

    def __init__(self, response, limit):
        self._chunks, self._buffer = response.iter_content(CHUNK), b""
        self.md5, self.sha256, self.size, self.limit = hashlib.md5(), hashlib.sha256(), 0, limit

    def read(self, n=-1):
        while n < 0 or len(self._buffer) < n:
            chunk = next(self._chunks, b"")
            if not chunk:
                break
            self.size += len(chunk)
            if self.size > self.limit:
                raise MetagenomeSetupFailed(f"a database file is larger than {self.limit // 10**9} GB")
            self.md5.update(chunk)
            self.sha256.update(chunk)
            self._buffer += chunk
        if n < 0:
            out, self._buffer = self._buffer, b""
        else:
            out, self._buffer = self._buffer[:n], self._buffer[n:]
        return out

    def drain(self):
        while self.read(CHUNK):
            pass


def _fetch_tar(part, folder, guard, session, keep, limit, mode="r|"):
    """Streams one tar of the database into ``folder`` (never written whole: the index tar is 23 GB), keeping only the members ``keep(name)``
    names (written as ``<name>.part``), and checks the tar's md5 and SHA-256 against ``part``. Returns the names written and the tar's
    measured ``{"md5", "sha256", "bytes"}``."""
    written = []
    with _get(part["url"], guard, session, timeout=(20, 300)) as response:
        stream = _Hashing(response, limit)
        with tarfile.open(fileobj=stream, mode=mode) as archive:
            for member in archive:
                name = os.path.basename(member.name)
                if not member.isfile() or name != member.name.lstrip("./").split("/")[-1] or not keep(name):
                    continue
                with archive.extractfile(member) as src, open(os.path.join(folder, name + ".part"), "wb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK)
                written.append(name)
        stream.drain()                                                 # the tar's end blocks count in its checksum
    good = (not part.get("md5") or stream.md5.hexdigest() == part["md5"]) and (not part.get("sha256") or stream.sha256.hexdigest() == part["sha256"])
    if not good or not (part.get("md5") or part.get("sha256")):
        for name in written:
            os.remove(os.path.join(folder, name + ".part"))
        raise MetagenomeSetupFailed(f"{part['url'].rsplit('/', 1)[-1]} differs from the one the task names (checksum); nothing was used")
    return written, {"md5": stream.md5.hexdigest(), "sha256": stream.sha256.hexdigest(), "bytes": stream.size}


def ensure_database(db, cache, guard, session, *, say=lambda text: None, sleep=time.sleep):
    """The folder holding MetaPhlAn's database as ``metaphlan --install`` leaves it, made once: the markers' files (pkl, viral sequences) from
    the database tar and the prebuilt bowtie2 index from the index tar, each tar checked against the task. Nothing is built here."""
    key = db["key"]
    index = db.get("index") or {}
    folder = os.path.join(toolbox.spaceless(os.path.join(cache, "database")), f"{key}-{db['sha256'][:16]}")
    ready = os.path.join(folder, "spacebio-ready.json")
    if os.path.isfile(ready):
        return folder
    os.makedirs(folder, exist_ok=True)
    parts = [("the markers", db, lambda n: n in {f"{key}.pkl", f"{key}_VSG.fna.bz2", f"{key}_VINFO.csv"}, {f"{key}.pkl", f"{key}_VSG.fna.bz2", f"{key}_VINFO.csv"}, MAX_DATABASE_BYTES),
             ("the bowtie2 index", index, lambda n: n.startswith(key + ".") and n.endswith(".bt2l"), None, MAX_INDEX_BYTES)]
    measured = {}
    for label, part, keep, expected, limit in parts:
        say(f"downloading MetaPhlAn's {label} once ({int(part.get('bytes') or 0) / 1e9:.1f} GB, checked; kept for the next tasks)")
        for attempt in range(1, DB_TRIES + 1):
            try:
                written, measured[label] = _fetch_tar(part, folder, guard, session, keep, limit)
                break
            except (requests.RequestException, OSError, tarfile.TarError, AmpliconFailed) as exc:
                if attempt == DB_TRIES:
                    raise MetagenomeSetupFailed(f"MetaPhlAn's {label} could not be downloaded: {type(exc).__name__}: {str(exc)[:200]}") from exc
                sleep(30 * attempt)
        if (expected and set(written) != expected) or (not expected and len(written) < 6):
            raise MetagenomeSetupFailed(f"MetaPhlAn's {label} does not hold the expected files")
        for name in written:
            os.replace(os.path.join(folder, name + ".part"), os.path.join(folder, name))
    with bz2.open(os.path.join(folder, f"{key}_VSG.fna.bz2"), "rb") as src, open(os.path.join(folder, f"{key}_VSG.fna"), "wb") as dst:
        shutil.copyfileobj(src, dst, CHUNK)                            # MetaPhlAn reads the viral sequences with --add_viruses
    os.remove(os.path.join(folder, f"{key}_VSG.fna.bz2"))
    with open(ready, "w") as fh:
        json.dump({"database": key, "markers": measured["the markers"], "index": measured["the bowtie2 index"], "made": time.time()}, fh)
    return folder


# ------------------------------------------------------------------------------------------------ fastp and MetaPhlAn
def fastp_summary(first, second):
    """What is sent of fastp's two reports: reads in (the first pass) and kept (the second), both mates counted."""
    before, after = first.get("summary", {}).get("before_filtering", {}), second.get("summary", {}).get("after_filtering", {})
    out = {"reads_in": int(before.get("total_reads") or 0), "reads_out": int(after.get("total_reads") or 0),
           "q30_in": before.get("q30_rate"), "q30_out": after.get("q30_rate"), "gc_out": after.get("gc_content"),
           "duplication_rate": (first.get("duplication") or {}).get("rate"),
           "adapter_trimmed_reads": (first.get("adapter_cutting") or {}).get("adapter_trimmed_reads")}
    return {k: v for k, v in out.items() if v is not None}


def reads_and_fastp(files, settings, env, tmp, guard, session, threads, *, subprocess_run=subprocess.run, sleep=time.sleep):
    """Downloads the sample's reads into ``tmp`` (each file checked against the archive) and runs fastp twice as GeneLab's GL-DPPD-7107-B does
    (adapters and quality, then poly-G tails). Returns ``(what was read of each file, fastp's two reports, the filtered files)``."""
    bin_dir = os.path.join(env, "bin")
    quality, length = str(int(settings.get("qualified_quality_phred") or 20)), str(int(settings.get("length_required") or 50))
    raw, sent = [], []
    for i, f in enumerate(files, 1):
        path = os.path.join(tmp, f"R{i}.fastq.gz")
        try:
            sent.append(fetch_reads(f, path, guard, session, sleep=sleep))
        except AmpliconFailed as exc:
            raise MetagenomeFailed(str(exc)) from exc
        raw.append(path)
    paired = len(raw) == 2
    reports = []
    current = raw
    for step, extra in ((1, ["--disable_trim_poly_g"]), (2, ["--trim_poly_g"])):
        outs = [os.path.join(tmp, f"pass{step}_R{i}.fastq.gz") for i in range(1, len(raw) + 1)]
        cmd = [os.path.join(bin_dir, "fastp"), "--in1", current[0], "--out1", outs[0]]
        if paired:
            cmd += ["--in2", current[1], "--out2", outs[1], "--detect_adapter_for_pe"]
        report = os.path.join(tmp, f"pass{step}.json")
        cmd += ["--qualified_quality_phred", quality, "--length_required", length, "--thread", str(min(threads, 16)), "--json", report,
                "--html", os.path.join(tmp, f"pass{step}.html")] + extra
        done = subprocess_run(cmd, capture_output=True, text=True, env=tool_env(env))
        if done.returncode:
            raise MetagenomeFailed(f"fastp failed: {(done.stderr or '').strip()[-300:]}")
        with open(report) as fh:
            reports.append(json.load(fh))
        for old in current:
            os.remove(old)
        current = outs
    return sent, reports, current


def normalise(profile):
    """MetaPhlAn's profile without the lines that name this computer's folders (its command line): the database line, the reads processed,
    the column header and the clade rows."""
    keep = []
    for line in profile.splitlines():
        if line.startswith("#") and not (line.startswith("#mpa_v") or "reads processed" in line or line.startswith("#clade_name")):
            continue
        keep.append(line)
    return "\n".join(keep) + "\n"


def summary(body):
    lines = [line for line in (body.get("profile") or "").splitlines() if line and not line.startswith("#")]
    species = sum(1 for line in lines if "|s__" in line.split("\t")[0] and "|t__" not in line.split("\t")[0])
    return f"{species} species, {int((body.get('fastp') or {}).get('reads_out') or 0):,} reads kept"


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "database", "files", "fastp", "profile", "versions", "seconds", "cpu_seconds"}``."""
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
    bin_dir = os.path.join(env, "bin")
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-metagenome-") as tmp:
        sent, reports, current = reads_and_fastp(files, settings, env, tmp, guard, session, threads, subprocess_run=subprocess_run, sleep=sleep)
        combined = os.path.join(tmp, "combined.fastq.gz")
        with open(combined, "wb") as out:                              # GeneLab gives MetaPhlAn both mates in one file
            for path in current:
                with open(path, "rb") as src:
                    shutil.copyfileobj(src, out, CHUNK)
                os.remove(path)
        profile_path = os.path.join(tmp, "profile.txt")
        cmd = [os.path.join(bin_dir, "metaphlan"), combined, "--input_type", "fastq", "--bowtie2db", folder, "--index", db["key"], "--offline",
               "--nproc", str(threads), "--sample_id", task["sample"], "--bowtie2out", os.path.join(tmp, "mapped.bowtie2.bz2"), "-o", profile_path]
        if settings.get("unclassified_estimation", True):
            cmd.append("--unclassified_estimation")
        if settings.get("add_viruses", True):
            cmd.append("--add_viruses")
        say("MetaPhlAn…")
        done = subprocess_run(cmd, capture_output=True, text=True, env={**tool_env(env), "TMPDIR": tmp})
        if done.returncode:
            raise MetagenomeFailed(f"MetaPhlAn failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
        with open(profile_path) as fh:
            profile = normalise(fh.read())
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (children.ru_utime - children_before.ru_utime) + (children.ru_stime - children_before.ru_stime)
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "database": db["key"], "files": sent, "fastp": fastp_summary(*reports), "profile": profile,
            "versions": [f"MetaPhlAn {TOOLS['metaphlan']}", f"bowtie2 {TOOLS['bowtie2']}", f"fastp {TOOLS['fastp']}", f"database {db['key']}"],
            "seconds": round(clock() - started, 1), "cpu_seconds": round(cpu, 1)}
