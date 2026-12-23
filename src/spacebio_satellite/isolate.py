"""Isolate genomes (task kind ``isolate/1``): what one assembled genome holds, with Bakta and AMRFinderPlus.

Many NASA OSDR genome-sequencing studies (microbes isolated on the International Space Station and in spacecraft assembly facilities)
published the assembled contigs of every isolate, but nothing about what is in them. A task is one such assembly, a FASTA file of a few
megabytes. This program:

1. downloads the assembly into a temporary folder (checking its size against the archive's) and measures it: contigs, bases, largest
   contig, N50, L50, GC;
2. for a bacterium, installs the toolbox once with micromamba (Bakta 1.12 and AMRFinderPlus 4.2, about 350 MB, kept) and the databases once
   (Bakta's light database, 1.3 GB, checked against its md5; AMRFinderPlus's of 29 October 2026, 43 files each checked against its SHA-256,
   0.13 GB; about 3.8 GB on disk in all), then runs Bakta (genes, tRNAs, rRNAs, CRISPR arrays...) and AMRFinderPlus (resistance, stress and
   virulence genes found in the nucleotides);
3. for a fungus (Bakta annotates bacteria) sends the statistics only, and needs no toolbox and no database;
4. sends the numbers and the resistance rows (not the annotation itself), and deletes the assembly.

Bakta and AMRFinderPlus give the same answer on every computer and with any number of threads, so the core checks your result by lending the
same genome to someone else. Off unless you turn it on (``run --isolates``); about 4 GB of memory. macOS (Apple silicon or Intel) and
Linux on x86 (Bakta has no build for Linux on ARM, and on Windows use WSL).

What leaves your computer: the numbers above, the SHA-256 and size of the file read, how long it took and the processor time used.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time

import requests

from . import toolbox
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .metagenome import (CHUNK, DB_TRIES, MetagenomeFailed, MetagenomeRefused, MetagenomeSetupFailed, _Hashing)
from .quant import QuantFailed, QuantRefused, _get, download, tool_env
from .unix import resource

KIND = "isolate/1"
WORKFLOW = "isolate/1"
TOOLS = {"bakta": "1.12.2", "amrfinderplus": "4.2.22"}
PLATFORMS = ("osx-arm64", "osx-64", "linux-64")           # Bakta needs blast 2.17, which has no Linux ARM build
MAX_ASSEMBLY_BYTES = 150 * 10**6
MAX_DATABASE_BYTES = 4 * 10**9
MAX_AMR_FILE_BYTES = 200 * 10**6
GROUPS = ("bacteria", "fungi")
AMR_NAME = re.compile(r"^[A-Za-z0-9_.+-]{1,120}$")
BAKTA_MEMBER = re.compile(r"^db-light/([A-Za-z0-9_.+-]{1,120})$")
SUMMARY = {"cds": "CDSs", "trna": "tRNAs", "tmrna": "tmRNAs", "rrna": "rRNAs", "ncrna": "ncRNAs", "ncrna_region": "ncRNA regions", "crispr": "CRISPR arrays",
           "sorf": "sORFs", "gap": "gaps", "pseudogene": "pseudogenes", "hypothetical": "hypotheticals", "orit": "oriTs", "oric": "oriCs", "oriv": "oriVs"}
AMR_COLUMNS = {"contig": "Contig id", "start": "Start", "stop": "Stop", "strand": "Strand", "symbol": "Element symbol", "name": "Element name", "type": "Type",
               "subtype": "Subtype", "klass": "Class", "subclass": "Subclass", "method": "Method", "coverage": "% Coverage of reference", "identity": "% Identity to reference"}


def supported() -> bool:
    return toolbox.platform_key() in PLATFORMS


def check(task, max_mb=MAX_ASSEMBLY_BYTES // 10**6):
    """``(file, group, database)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise MetagenomeRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    group = task.get("group")
    if group not in GROUPS:
        raise MetagenomeRefused("the task names no group (bacteria or fungi)")
    files = task.get("files") or []
    if len(files) != 1 or not isinstance(task.get("sample"), str) or not task["sample"]:
        raise MetagenomeRefused("a genome needs a name and one file")
    f = files[0]
    if not f.get("url") or not f.get("name") or int(f.get("bytes") or 0) <= 0:
        raise MetagenomeRefused("the file needs a name, an address and a size")
    ceiling = min(int(max_mb) * 10**6, MAX_ASSEMBLY_BYTES, int(task.get("max_download_bytes") or MAX_ASSEMBLY_BYTES))
    if int(f["bytes"]) > ceiling:
        raise MetagenomeRefused(f"the assembly is {int(f['bytes']) / 1e6:.0f} MB, over your {ceiling / 1e6:.0f} MB limit")
    urls = [f["url"]]
    db = None
    if group == "bacteria":
        if (task.get("tools") or {}) != TOOLS:
            raise MetagenomeRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
        try:
            build = toolbox.check(task.get("toolbox"))
        except toolbox.ToolboxError as exc:
            raise MetagenomeRefused(str(exc)) from exc
        db = task.get("database") or {}
        bakta, amr = db.get("bakta") or {}, db.get("amrfinder") or {}
        if not db.get("key") or not bakta.get("url") or len(bakta.get("md5") or "") != 32 or not str(db["key"]).replace("_", "").replace("-", "").replace("+", "").replace(".", "").isalnum():
            raise MetagenomeRefused("the task names no Bakta database (or one without checksum)")
        files_ = amr.get("files") or {}
        if not amr.get("version") or not str(amr.get("url") or "").startswith("https://") or not files_ or "version.txt" not in files_ or "AMR.LIB" not in files_:
            raise MetagenomeRefused("the task does not name AMRFinderPlus's database and its files")
        if not all(AMR_NAME.match(n) and len(str(v.get("sha256") or "")) == 64 and 0 < int(v.get("bytes") or 0) <= MAX_AMR_FILE_BYTES for n, v in files_.items()):
            raise MetagenomeRefused("an AMRFinderPlus database file has no name, size or checksum")
        urls += [build["url"], bakta["url"], amr["url"]]
    elif task.get("tools") or task.get("database") or task.get("toolbox"):
        raise MetagenomeRefused("a fungal genome needs no tool and no database")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in urls:
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return f, group, db


# ------------------------------------------------------------------------------------------------ the assembly
def fetch_assembly(f, path, guard, session, tries=3, sleep=time.sleep):
    """The FASTA to ``path`` (as served), refused unless its size is the archive's: ``{"name", "md5", "sha256", "bytes"}``."""
    want, md5 = int(f["bytes"]), (f.get("md5") or "").lower()
    for attempt in range(1, tries + 1):
        sha, md, size = hashlib.sha256(), hashlib.md5(), 0
        try:
            with _get(f["url"], guard, session, timeout=(20, 300)) as response, open(path, "wb") as fh:
                for chunk in response.iter_content(CHUNK):
                    size += len(chunk)
                    if size > want:
                        raise MetagenomeFailed(f"{f['name']} is larger than the archive says")
                    sha.update(chunk)
                    md.update(chunk)
                    fh.write(chunk)
        except MetagenomeFailed:
            raise
        except (requests.RequestException, OSError, QuantFailed) as exc:
            if attempt == tries:
                raise MetagenomeFailed(f"could not download {f['name'][:60]}: {type(exc).__name__}") from exc
            sleep(min(60, 5 * attempt))
            continue
        if size != want:
            if attempt == tries:
                raise MetagenomeFailed(f"the download of {f['name']} stopped early ({size} of {want} bytes)")
            sleep(min(60, 5 * attempt))
            continue
        if md5 and md.hexdigest() != md5:
            os.remove(path)
            raise MetagenomeFailed(f"{f['name']} is not the archive's (md5 differs); nothing is sent")
        return {"name": f["name"], "md5": md.hexdigest(), "sha256": sha.hexdigest(), "bytes": size}
    raise MetagenomeFailed(f"could not download {f['name'][:60]}")


def open_fasta(path):
    with open(path, "rb") as fh:
        gz = fh.read(2) == b"\x1f\x8b"
    return gzip.open(path, "rt", errors="replace") if gz else open(path, "r", errors="replace")


def statistics(path):
    """``{"contigs", "bases", "largest", "n50", "l50", "n_bases", "gc"}`` of a FASTA (plain or gzipped). GC is a percentage of the A, C, G and T."""
    lengths, current, gc, acgt, n = [], 0, 0, 0, 0
    with open_fasta(path) as fh:
        for line in fh:
            if line.startswith(">"):
                if current:
                    lengths.append(current)
                current = 0
                continue
            seq = line.strip().upper()
            current += len(seq)
            g, c, a, t, nn = (seq.count(x) for x in "GCATN")
            gc += g + c
            acgt += g + c + a + t
            n += nn
    if current:
        lengths.append(current)
    if not lengths:
        raise MetagenomeFailed("the file holds no sequence (is it a FASTA?)")
    lengths.sort(reverse=True)
    bases, running = sum(lengths), 0
    n50 = l50 = 0
    for i, length in enumerate(lengths, 1):
        running += length
        if running * 2 >= bases:
            n50, l50 = length, i
            break
    return {"contigs": len(lengths), "bases": bases, "largest": lengths[0], "n50": n50, "l50": l50, "n_bases": n, "gc": round(100.0 * gc / acgt, 2) if acgt else 0.0}


# ------------------------------------------------------------------------------------------------ the databases
def _fetch_bakta(db, folder, guard, session):
    """Bakta's light database, streamed from its tar.xz (never stored whole) into ``folder``: every file except the tar's own AMRFinderPlus folder
    (2024: too old for the program's version, replaced by the pinned one). Returns the names written; the tar's md5 is checked."""
    written = []
    with _get(db["url"], guard, session, timeout=(20, 300)) as response:
        stream = _Hashing(response, MAX_DATABASE_BYTES)
        with tarfile.open(fileobj=stream, mode="r|xz") as archive:
            for member in archive:
                m = BAKTA_MEMBER.match(member.name.lstrip("./"))
                if not member.isfile() or not m:                          # directories, the old AMRFinderPlus folder, anything oddly named
                    continue
                with archive.extractfile(member) as src, open(os.path.join(folder, m.group(1) + ".part"), "wb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK)
                written.append(m.group(1))
        stream.drain()
    if stream.md5.hexdigest() != db["md5"]:
        for name in written:
            os.remove(os.path.join(folder, name + ".part"))
        raise MetagenomeSetupFailed("Bakta's database differs from the one the task names (md5); nothing was used")
    return written


def ensure_database(db, env, cache, guard, session, *, say=lambda text: None, sleep=time.sleep, subprocess_run=subprocess.run):
    """The folder holding Bakta's light database with the pinned AMRFinderPlus database inside it, made once."""
    tag = hashlib.sha256((db["key"] + db["bakta"]["md5"]).encode()).hexdigest()[:16]
    folder = os.path.join(toolbox.spaceless(os.path.join(cache, "database")), f"{db['key'].split('+')[0]}-{tag}")
    ready = os.path.join(folder, "spacebio-ready.json")
    if os.path.isfile(ready):
        return folder
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder, exist_ok=True)
    say(f"downloading Bakta's light database once ({int(db['bakta'].get('bytes') or 0) / 1e9:.1f} GB, checked; kept for the next tasks)")
    for attempt in range(1, DB_TRIES + 1):
        try:
            written = _fetch_bakta(db["bakta"], folder, guard, session)
            break
        except (requests.RequestException, OSError, tarfile.TarError, QuantFailed) as exc:
            if attempt == DB_TRIES:
                raise MetagenomeSetupFailed(f"Bakta's database could not be downloaded: {type(exc).__name__}: {str(exc)[:200]}") from exc
            sleep(30 * attempt)
    if "bakta.db" not in written:
        raise MetagenomeSetupFailed("Bakta's database does not hold bakta.db")
    for name in written:
        os.replace(os.path.join(folder, name + ".part"), os.path.join(folder, name))
    amr = db["amrfinder"]
    target = os.path.join(folder, "amrfinderplus-db", amr["version"])
    os.makedirs(target, exist_ok=True)
    say(f"downloading AMRFinderPlus's database {amr['version']} ({sum(int(v['bytes']) for v in amr['files'].values()) / 1e6:.0f} MB, every file checked)")
    for name, info in sorted(amr["files"].items()):
        for attempt in range(1, DB_TRIES + 1):
            try:
                download(amr["url"].rstrip("/") + "/" + name, os.path.join(target, name), guard, session, info["sha256"], int(info["bytes"]) + 1)
                break
            except (requests.RequestException, OSError, QuantFailed, QuantRefused) as exc:
                if attempt == DB_TRIES:
                    raise MetagenomeSetupFailed(f"AMRFinderPlus's {name} could not be downloaded: {type(exc).__name__}: {str(exc)[:200]}") from exc
                sleep(10 * attempt)
    indexed = subprocess_run([os.path.join(env, "bin", "amrfinder_index"), target], capture_output=True, text=True, env=tool_env(env))
    if indexed.returncode:
        raise MetagenomeSetupFailed(f"amrfinder_index failed: {(indexed.stderr or indexed.stdout or '').strip()[-300:]}")
    os.symlink(amr["version"], os.path.join(folder, "amrfinderplus-db", "latest"))
    with open(ready, "w") as fh:
        json.dump({"database": db["key"], "bakta_md5": db["bakta"]["md5"], "made": time.time()}, fh)
    return folder


# ------------------------------------------------------------------------------------------------ the tools
def parse_bakta_summary(text):
    """Bakta's ``<prefix>.txt`` summary as ``{"cds": n, ...}`` (every key of ``SUMMARY``), or raise ``MetagenomeFailed``."""
    values = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if value.strip().isdigit():
            values[key.strip()] = int(value.strip())
    missing = [k for k, label in SUMMARY.items() if label not in values]
    if missing:
        raise MetagenomeFailed("Bakta's summary lacks " + ", ".join(SUMMARY[k] for k in missing))
    return {k: values[label] for k, label in SUMMARY.items()}


def parse_amr(text):
    """AMRFinderPlus's table as rows with the keys the core wants."""
    lines = [line.rstrip("\n") for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    header = lines[0].split("\t")
    try:
        at = {key: header.index(label) for key, label in AMR_COLUMNS.items()}
    except ValueError as exc:
        raise MetagenomeFailed(f"AMRFinderPlus's table has an unexpected header ({exc})") from exc
    rows = []
    for line in lines[1:]:
        cells = line.split("\t")
        if len(cells) < len(header):
            raise MetagenomeFailed("an AMRFinderPlus row is shorter than its header")
        row = {k: cells[i] for k, i in at.items()}
        try:
            row.update({"start": int(row["start"]), "stop": int(row["stop"]), "coverage": float(row["coverage"]), "identity": float(row["identity"])})
        except ValueError as exc:
            raise MetagenomeFailed("an AMRFinderPlus position or percentage is not a number") from exc
        rows.append(row)
    return rows


def summary(body):
    s = body.get("assembly") or {}
    text = f"{s.get('contigs', 0)} contigs, {s.get('bases', 0) / 1e6:.1f} Mb, N50 {s.get('n50', 0) / 1e3:.0f} kb, GC {s.get('gc', 0):g}%"
    if body.get("annotation"):
        text += f", {body['annotation']['cds']:,} genes, {len(body.get('amr') or [])} resistance/stress/virulence hit(s)"
    return text


def run(task, *, cache, api=None, threads=None, max_gb=None, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "group", "database", "files", "assembly", "annotation", "amr", "versions", "seconds", "cpu_seconds"}``.
    ``max_gb`` is accepted for symmetry with the other kinds; the assembly's ceiling is ``MAX_ASSEMBLY_BYTES``."""
    f, group, db = check(task)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    started = clock()
    children_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    annotation = amr = None
    env = folder = None
    if group == "bacteria":
        try:
            env = ensure_toolbox(task["toolbox"], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say)
        except toolbox.ToolboxError as exc:
            raise MetagenomeSetupFailed(str(exc)) from exc
        folder = ensure_database(db, env, cache, guard, session, say=say, sleep=sleep, subprocess_run=subprocess_run)
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-isolate-") as tmp:
        raw = os.path.join(tmp, "assembly.download")
        sent = fetch_assembly(f, raw, guard, session, sleep=sleep)
        stats = statistics(raw)
        if group == "bacteria":
            fasta = os.path.join(tmp, "assembly.fasta")
            with open_fasta(raw) as src, open(fasta, "w") as dst:
                shutil.copyfileobj(src, dst, CHUNK)
            say("Bakta…")
            out = os.path.join(tmp, "bakta")
            done = subprocess_run([os.path.join(env, "bin", "bakta"), "--db", folder, "--threads", str(threads), "--output", out, "--prefix", "genome",
                                   "--skip-plot", "--force", fasta], capture_output=True, text=True, env=tool_env(env))
            if done.returncode:
                raise MetagenomeFailed(f"Bakta failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
            with open(os.path.join(out, "genome.txt")) as fh:
                annotation = parse_bakta_summary(fh.read())
            say("AMRFinderPlus…")
            table = os.path.join(tmp, "amr.tsv")
            done = subprocess_run([os.path.join(env, "bin", "amrfinder"), "-n", fasta, "-d", os.path.join(folder, "amrfinderplus-db", "latest"), "--plus", "--threads", str(threads),
                                   "-o", table], capture_output=True, text=True, env=tool_env(env))
            if done.returncode:
                raise MetagenomeFailed(f"AMRFinderPlus failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
            with open(table) as fh:
                amr = parse_amr(fh.read())
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (children.ru_utime - children_before.ru_utime) + (children.ru_stime - children_before.ru_stime)
    versions = [f"Bakta {TOOLS['bakta']}", f"AMRFinderPlus {TOOLS['amrfinderplus']}", f"database {db['key']}"] if group == "bacteria" else []
    return {"workflow": WORKFLOW, "tools": dict(TOOLS) if group == "bacteria" else {}, "group": group, "database": db["key"] if group == "bacteria" else "",
            "files": [sent], "assembly": stats, "annotation": annotation, "amr": amr, "versions": versions,
            "seconds": round(clock() - started, 1), "cpu_seconds": round(cpu, 1)}
