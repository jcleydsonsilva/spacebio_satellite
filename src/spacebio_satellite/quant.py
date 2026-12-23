"""Raw reads (task kind ``quant/1``): gene counts of one sequencing run of a study that published only its FASTQ files.

The core lends one run: where its reads are (ENA, NASA OSDR or the SRA, with the md5 of every file), the reference transcriptome to use
(Ensembl, pinned by SHA-256) and the toolbox to use (Salmon, sra-tools and Snakemake as conda packages pinned by SHA-256). This program:

1. installs that toolbox once with micromamba (see ``toolbox.py``; about 80-150 MB, kept in this program's data folder);
2. downloads the reference files once per organism, checking each SHA-256 (the index built from them is kept too: about 1 GB for human);
3. streams the reads from ENA or OSDR straight into Salmon, computing their md5 on the way: **they are never written to your disk**
   (a run only in the SRA is a ``.sra`` file: it is written to a temporary folder, checked, turned into FASTQ and deleted);
4. runs its own Snakemake workflow (``workflows/quant.smk``; SpaceBio names it, it cannot send one): ``quant/1`` gives the reads to Salmon,
   ``quant/2`` first to fastp, which trims them and writes a quality report (kept here), then what fastp kept (a temporary compressed file) to Salmon;
5. refuses the result if an md5 differs from the archive's, and otherwise sends the gene counts back.

Salmon 2 gives the same numbers on every computer, so the core checks your result by lending the same run to someone else and comparing.

It is off unless you turn it on (``run --raw-reads``), because one run is a large download (from under 1 GB to 20 GB; ``--raw-reads-max-gb``
sets your own ceiling). macOS and Linux (on Windows, use WSL).

What leaves your computer: the gene counts (one number per gene), Salmon's summary (reads processed, mapping rate, library type), fastp's
summary (quant/2: reads in and kept, quality, adapters, duplication), the md5s,
how long it took and the processor time used.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time

import requests

from . import __version__, toolbox
from .fetcher import HostGuard, MAX_REDIRECTS
from .unix import resource

KIND = "quant/1"
WORKFLOWS = ("quant/1", "quant/2")          # quant/1: Salmon on the raw reads; quant/2: fastp first (trimming and the reads QC report), then Salmon
ENGINE = "salmon"
ENGINE_VERSION = "2.13.0"
TRIM = "fastp"
TRIM_VERSION = "1.4.0"
CHUNK = 1024 * 1024
MAX_RUN_BYTES = 50 * 10**9                 # never more than this for one run, whatever the task says
MAX_REFERENCE_BYTES = 500 * 10**6
DEFAULT_MAX_GB = 5.0


class QuantRefused(Exception):
    """The task asked for something this program will not do (another engine, a host it does not trust, a run too big)."""


class QuantFailed(Exception):
    """The work could not be done here (download failed, checksum differs, Salmon failed...)."""


def platform_key() -> str:
    return toolbox.platform_key()


def supported() -> bool:
    """The toolboxes have builds for macOS and Linux (Intel and ARM). On Windows, run the program inside WSL."""
    return toolbox.supported()


# ------------------------------------------------------------------------------------------------ guarded downloads
def _get(url, guard, session, timeout=(20, 120)):
    """A streaming GET that follows redirects only to allowed hosts."""
    for _ in range(MAX_REDIRECTS + 1):
        guard.check(url)
        try:
            response = session.get(url, headers={"User-Agent": f"spacebio-satellite/{__version__}"}, stream=True, timeout=timeout, allow_redirects=False)
        except requests.RequestException as exc:
            raise QuantFailed(f"could not download {url.rsplit('/', 1)[-1][:60]}: {type(exc).__name__}") from exc
        if response.is_redirect:
            url = requests.compat.urljoin(url, response.headers.get("Location", ""))
            response.close()
            continue
        if response.status_code != 200:
            response.close()
            raise QuantFailed(f"{url.rsplit('/', 1)[-1][:60]}: the source answered {response.status_code}")
        return response
    raise QuantFailed("too many redirects")


def download(url, path, guard, session, sha256, limit):
    """A file to ``path``, refused unless its SHA-256 is the one the task names."""
    digest, size = hashlib.sha256(), 0
    with _get(url, guard, session) as response, open(path, "wb") as fh:
        for chunk in response.iter_content(CHUNK):
            size += len(chunk)
            if size > limit:
                raise QuantRefused(f"{url.rsplit('/', 1)[-1]} is larger than {limit // 10**6} MB")
            digest.update(chunk)
            fh.write(chunk)
    if digest.hexdigest() != sha256:
        os.remove(path)
        raise QuantFailed(f"{url.rsplit('/', 1)[-1]}: checksum differs from the one the task names; nothing was used")


def download_md5(url, path, guard, session, md5, size):
    """A file the archive describes by md5 (an SRA run), refused unless both match. Returns the md5."""
    digest, got = hashlib.md5(), 0
    with _get(url, guard, session, timeout=(20, 300)) as response, open(path, "wb") as fh:
        for chunk in response.iter_content(CHUNK):
            got += len(chunk)
            if got > MAX_RUN_BYTES:
                raise QuantRefused("the SRA file is larger than this program accepts")
            digest.update(chunk)
            fh.write(chunk)
    if digest.hexdigest() != md5.lower() or (size and got != size):
        os.remove(path)
        raise QuantFailed("the SRA file downloaded is not the archive's (md5 or size differs); nothing is sent")
    return digest.hexdigest()


# ------------------------------------------------------------------------------------------------ the task, the toolbox and the reference
def is_sra(lent):
    return any(f.get("format") == "sra" for f in lent.get("files") or [])


def check(task, max_gb=DEFAULT_MAX_GB):
    eng = task.get("engine") or {}
    if eng.get("name") != ENGINE or eng.get("version") != ENGINE_VERSION:
        raise QuantRefused(f"this program runs {ENGINE} {ENGINE_VERSION}, not {eng.get('name')} {eng.get('version')}")
    if task.get("workflow") not in WORKFLOWS:
        raise QuantRefused(f"this program runs only its own workflows ({', '.join(WORKFLOWS)}), not {task.get('workflow')!r}")
    if task["workflow"] == "quant/2":
        trim = task.get("trim") or {}
        if trim.get("name") != TRIM or trim.get("version") != TRIM_VERSION:
            raise QuantRefused(f"this program trims with {TRIM} {TRIM_VERSION}, not {trim.get('name')} {trim.get('version')}")
    try:
        build = toolbox.check(task.get("toolbox"))
    except toolbox.ToolboxError as exc:
        raise QuantRefused(str(exc)) from exc
    ref = task.get("reference") or {}
    if not ref.get("key") or not ref.get("transcripts") or not all(len(f.get("sha256") or "") == 64 for f in ref["transcripts"]):
        raise QuantRefused("the task names no reference (or a file without checksum)")
    run = task.get("run") or {}
    files = run.get("files") or []
    if run.get("layout") not in ("SINGLE", "PAIRED") or not files or not all(len(f.get("md5") or "") == 32 for f in files):
        raise QuantRefused("the run has no layout, no files or a file without md5")
    if is_sra(run):
        if len(files) != 1:
            raise QuantRefused("an SRA run is one .sra file")
    elif len(files) > 2 or (run["layout"] == "PAIRED") != (len(files) == 2):
        raise QuantRefused("a run is one file (single-end) or two (paired-end)")
    total = sum(int(f.get("bytes") or 0) for f in files)
    ceiling = min(int(max_gb * 10**9), MAX_RUN_BYTES, int(task.get("max_download_bytes") or MAX_RUN_BYTES))
    if total > ceiling:
        raise QuantRefused(f"the run is {total / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    mirrors = [m for f in files for m in (f.get("mirrors") or []) if isinstance(m, str)]
    for url in [build["url"]] + [f["url"] for f in ref["transcripts"]] + [f["url"] for f in files] + mirrors:
        guard.check(url)
    return ref, run


def ensure_reference(ref, cache, guard, session):
    """The reference files, downloaded once (each checked by SHA-256) next to the index the workflow builds from them."""
    stamp = hashlib.sha256("".join(f["sha256"] for f in ref["transcripts"]).encode()).hexdigest()[:16]
    home = os.path.join(cache, "references", f"{ref['key']}-{stamp}")
    os.makedirs(home, exist_ok=True)
    paths = []
    for i, f in enumerate(ref["transcripts"]):
        path = os.path.join(home, f"part{i}.fa.gz")
        if not os.path.isfile(path):
            download(f["url"], path + ".part", guard, session, f["sha256"], MAX_REFERENCE_BYTES)
            os.replace(path + ".part", path)
        paths.append(path)
    return home, paths


def workflow_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows", "quant.smk")


def snakemake_args(env, config_path, workdir, threads):
    return [os.path.join(env, "bin", "snakemake"), "--snakefile", workflow_path(), "--directory", workdir, "--configfile", config_path,
            "--cores", str(threads), "--rerun-triggers", "mtime", "--quiet", "all", "--nolock", "all"]


def tool_env(env):
    """The environment's programs first on PATH, and nothing of the user's own conda or Python setup."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("CONDA", "MAMBA", "PYTHON", "VIRTUAL_ENV"))}
    clean["PATH"] = os.path.join(env, "bin") + os.pathsep + clean.get("PATH", "/usr/bin:/bin")
    return clean


# ------------------------------------------------------------------------------------------------ streaming the reads
class Feeder(threading.Thread):
    """Downloads one file of the run into a named pipe Salmon reads, computing its md5 and size on the way.

    A file may have mirrors (OSDR's copy of an ENA file, same md5): the next one is tried only when a source fails before
    its first byte, since Salmon cannot take back what it already read."""

    def __init__(self, url, fifo, guard, session, mirrors=()):
        super().__init__(daemon=True)
        self.urls, self.fifo, self.guard, self.session = [url, *mirrors], fifo, guard, session
        self.md5, self.size, self.error, self.source = hashlib.md5(), 0, None, url

    def run(self):
        """The pipe is opened first: if the download then fails, closing it gives Salmon an end of file instead of a wait that never ends."""
        try:
            with open(self.fifo, "wb") as pipe:
                for url in self.urls:
                    self.source, self.error = url, None
                    try:
                        with _get(url, self.guard, self.session, timeout=(20, 300)) as response:
                            for chunk in response.iter_content(CHUNK):
                                self.md5.update(chunk)
                                self.size += len(chunk)
                                pipe.write(chunk)
                        return
                    except (QuantFailed, requests.RequestException) as exc:
                        self.error = str(exc)[:200] or type(exc).__name__
                        if self.size:                        # Salmon already read part of it: no going back
                            return
        except BrokenPipeError:
            self.error = self.error or "Salmon stopped reading"
        except OSError as exc:
            self.error = self.error or (str(exc)[:200] or type(exc).__name__)

    def unblock(self):
        """If Salmon died before opening the pipe, the open() above waits for a reader forever: be that reader."""
        if self.is_alive():
            try:
                fd = os.open(self.fifo, os.O_RDONLY | os.O_NONBLOCK)
                os.close(fd)
            except OSError:
                pass


def read_genes(path):
    """``(genes, num_reads)`` from Salmon's ``quant.genes.sf``, in its order."""
    genes, reads = [], []
    with open(path) as fh:
        header = fh.readline().rstrip("\n").split("\t")
        name, count = header.index("Name"), header.index("NumReads")
        for line in fh:
            cells = line.rstrip("\n").split("\t")
            genes.append(cells[name])
            reads.append(float(cells[count]))
    return genes, reads


def read_meta(out):
    meta = {}
    try:
        with open(os.path.join(out, "aux_info", "meta_info.json")) as fh:
            info = json.load(fh)
        meta.update({k: info.get(k) for k in ("num_processed", "num_mapped", "percent_mapped", "library_types", "frag_length_mean") if k in info})
        with open(os.path.join(out, "lib_format_counts.json")) as fh:
            lib = json.load(fh)
        meta.update({k: lib.get(k) for k in ("expected_format", "compatible_fragment_ratio") if k in lib})
    except (OSError, ValueError):
        pass
    return meta


def read_trim(path, paired):
    """The summary of fastp's report (``fastp.json``) the core checks and keeps: reads (pairs, for paired-end runs) in and out, and quality."""
    with open(path) as fh:
        report = json.load(fh)
    summary, mates = report["summary"], 2 if paired else 1
    before, after = summary["before_filtering"], summary["after_filtering"]
    kept = report.get("filtering_result") or {}
    out = {"reads_in": int(before["total_reads"]) // mates, "reads_out": int(after["total_reads"]) // mates,
           "bases_in": int(before["total_bases"]), "bases_out": int(after["total_bases"]),
           "q30_in": before.get("q30_rate"), "q30_out": after.get("q30_rate"), "gc_out": after.get("gc_content"),
           "mean_length_in": before.get("read1_mean_length"), "mean_length_out": after.get("read1_mean_length"),
           "adapter_trimmed_reads": (report.get("adapter_cutting") or {}).get("adapter_trimmed_reads", 0),
           "adapter_trimmed_bases": (report.get("adapter_cutting") or {}).get("adapter_trimmed_bases", 0),
           "low_quality_reads": kept.get("low_quality_reads"), "too_short_reads": kept.get("too_short_reads"),
           "too_many_n_reads": kept.get("too_many_N_reads"), "duplication_rate": (report.get("duplication") or {}).get("rate"),
           "insert_size_peak": (report.get("insert_size") or {}).get("peak") if paired else None}
    return {k: v for k, v in out.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def keep_report(src, cache, accession):
    """fastp's HTML report stays on this computer (``<data>/quant/reports/<run>.fastp.html``): it is never sent."""
    folder = os.path.join(cache, "reports")
    os.makedirs(folder, exist_ok=True)
    name = "".join(c for c in str(accession) if c.isalnum() or c in "-_.") or "run"
    dest = os.path.join(folder, f"{name}.fastp.html")
    try:
        with open(src, "rb") as fh, open(dest, "wb") as out:
            out.write(fh.read())
    except OSError:
        return ""
    return dest


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        popen=subprocess.Popen, ensure_toolbox=toolbox.ensure, say=lambda text: None):
    """The body to send back: ``{"engine", "reference", "md5", "genes", "num_reads", "meta", "seconds", "cpu_seconds"}``."""
    ref, lent = check(task, max_gb)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    started = clock()
    children_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        env = ensure_toolbox(task["toolbox"], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say)
    except toolbox.ToolboxError as exc:
        raise QuantFailed(str(exc)) from exc
    ref_dir, transcripts = ensure_reference(ref, cache, guard, session)
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-quant-") as tmp:
        out = os.path.join(tmp, "out")
        trimming = task.get("workflow") == "quant/2"
        config = {"ref_dir": ref_dir, "transcripts": transcripts, "out": out, "threads": threads, "layout": lent["layout"], "trim": trimming,
                  "salmon_args": (task.get("engine") or {}).get("args") or ["--libType", "A"]}
        feeders, md5s = [], []
        if is_sra(lent):                                           # SRA only: the .sra file is written here (checked by md5), then turned into FASTQ
            f = lent["files"][0]
            sra = os.path.join(tmp, "run.sra")
            md5s.append(download_md5(f["url"], sra, guard, session, f["md5"], int(f.get("bytes") or 0)))
            config["sra"] = sra
        else:                                                      # ENA / OSDR: streamed through named pipes, never written
            fifos = []
            for i, _f in enumerate(lent["files"]):
                path = os.path.join(tmp, f"reads_{i + 1}.fastq.gz")
                os.mkfifo(path)
                fifos.append(path)
            feeders = [Feeder(f["url"], fifo, guard, session, [m for m in f.get("mirrors") or [] if isinstance(m, str)]) for f, fifo in zip(lent["files"], fifos)]
            config["reads"] = fifos
        config_path = os.path.join(tmp, "config.json")
        with open(config_path, "w") as fh:
            json.dump(config, fh)
        for feeder in feeders:
            feeder.start()
        process = popen(snakemake_args(env, config_path, tmp, threads), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=tool_env(env))
        log, _ = process.communicate()
        for feeder in feeders:
            feeder.unblock()
            feeder.join(timeout=60)
        for feeder in feeders:                                     # a failed download explains a failed workflow: say that first
            if feeder.error:                                       # when the workflow itself failed, its own error says why the reads stopped
                why = f" ({(log or '').strip()[-400:]})" if process.returncode != 0 and (log or "").strip() else ""
                raise QuantFailed(f"the reads could not be read to the end: {feeder.error}{why}")
        if process.returncode != 0:
            raise QuantFailed(f"the workflow failed: {(log or '').strip()[-400:]}")
        for feeder, f in zip(feeders, lent["files"]):
            if feeder.md5.hexdigest() != f["md5"].lower():
                raise QuantFailed("the reads downloaded are not the archive's (md5 differs); nothing is sent")
            if f.get("bytes") and feeder.size != int(f["bytes"]):
                raise QuantFailed(f"the download stopped early ({feeder.size} of {f['bytes']} bytes)")
            md5s.append(feeder.md5.hexdigest())
        genes, num_reads = read_genes(os.path.join(out, "salmon", "quant.genes.sf"))
        meta = read_meta(os.path.join(out, "salmon"))
        report = ""
        if trimming:
            try:
                meta["trim"] = read_trim(os.path.join(out, "fastp.json"), lent["layout"] == "PAIRED")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise QuantFailed(f"fastp's report could not be read: {exc}") from exc
            report = keep_report(os.path.join(out, "fastp.html"), cache, lent.get("accession"))
            if report:
                say(f"reads QC report (fastp): {report}")
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (children.ru_utime - children_before.ru_utime) + (children.ru_stime - children_before.ru_stime)
    body = {"engine": {"name": ENGINE, "version": ENGINE_VERSION}, "reference": ref["key"], "md5": md5s, "workflow": task.get("workflow"),
            "genes": genes, "num_reads": num_reads, "meta": meta, "seconds": round(clock() - started, 2), "cpu_seconds": round(max(0.0, cpu), 2)}
    if trimming:
        body["trim"] = {"name": TRIM, "version": TRIM_VERSION}
    return body
