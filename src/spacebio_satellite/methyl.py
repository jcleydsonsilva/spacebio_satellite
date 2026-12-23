"""Bisulfite sequencing reads (task kind ``methyl/1``): from one sequencing run to how many reads say each CpG is methylated.

Several space-biology studies measured DNA methylation and published only the reads. A task is one run. This program:

1. installs the ``methyl-1`` toolbox once with micromamba (Trim Galore 0.6.11, Bismark 0.25.1, bowtie2 2.5.5, samtools 1.25; kept);
2. downloads the organism's genome once (Ensembl, checked by SHA-256) and prepares Bismark's two indexes from it (kept: about 0.6 GB for
   Arabidopsis; about 12 GB, and an hour or two of work, for a mouse);
3. downloads the reads into a temporary folder (size and md5 checked) and trims them with Trim Galore (``--rrbs`` for reduced representation);
4. aligns them with Bismark; for whole-genome libraries, one read is kept of those that begin at the same place (in RRBS every fragment
   begins at a cut, so all are kept);
5. counts the methylated and unmethylated reads of every CpG with Bismark's extractor and sends the counts (compressed), their SHA-256 and the
   numbers of every step. The reads and the alignments are deleted with the temporary folder, and no sequence is sent.

The comparisons between the groups of the study are the core's work: they need every sample. The counts do not depend on the number of threads,
so the core checks a result by lending the run to a second computer. Off unless you turn it on (``run --methylation``). macOS, Linux (and WSL).
"""
from __future__ import annotations

import base64
import glob
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zlib

import requests

from . import toolbox
from .amplicon import AmpliconFailed, fetch_reads
from .chipseq import MAX_GENOME_BYTES, _from_sra
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .metagenome import CHUNK, DEFAULT_MAX_GB, MAX_SAMPLE_BYTES, MetagenomeFailed, MetagenomeRefused, MetagenomeSetupFailed
from .quant import QuantFailed, QuantRefused, download, tool_env
from .unix import resource

KIND = "methyl/1"
WORKFLOW = "methyl/1"
TOOLS = {"bismark": "0.25.1", "bowtie2": "2.5.5", "trim-galore": "0.6.11"}
LIBRARIES = ("rrbs", "wgbs")
STRANDS = {"directional": [], "non_directional": ["--non_directional"], "pbat": ["--pbat"]}
MAX_SITES = 45_000_000


def supported() -> bool:
    return toolbox.supported()


def check(task, max_gb=DEFAULT_MAX_GB):
    """``(files, genome, settings)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise MetagenomeRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    if (task.get("tools") or {}) != TOOLS:
        raise MetagenomeRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
    try:
        build = toolbox.check(task.get("toolbox"))
    except toolbox.ToolboxError as exc:
        raise MetagenomeRefused(str(exc)) from exc
    genome = task.get("genome") or {}
    if not str(genome.get("key") or "").replace("-", "").isalnum() or not genome.get("url") or len(genome.get("sha256") or "") != 64:
        raise MetagenomeRefused("the task names no genome (or one without checksum)")
    chromosomes = genome.get("chromosomes") or []
    if not chromosomes or not all(isinstance(c, list) and len(c) == 2 and isinstance(c[0], str) and c[0] and isinstance(c[1], int) and 0 < c[1] < 2**32 for c in chromosomes):
        raise MetagenomeRefused("the task does not say which chromosomes to keep")
    settings = task.get("settings") or {}
    if settings.get("library") not in LIBRARIES or settings.get("strands") not in STRANDS or not isinstance(settings.get("max_sites"), int) or not 0 < settings["max_sites"] <= MAX_SITES:
        raise MetagenomeRefused("the task's settings are not ones this program runs")
    files, layout = task.get("files") or [], task.get("layout")
    sra = [f for f in files if f.get("format") == "sra"]
    if sra and (len(files) != 1 or len(sra[0].get("md5") or "") != 32):
        raise MetagenomeRefused("an NCBI run is one .sra file with its md5")
    if layout not in ("SINGLE", "PAIRED") or len(files) != (1 if sra or layout == "SINGLE" else 2) or not isinstance(task.get("sample"), str) or not task["sample"]:
        raise MetagenomeRefused("a sample needs a name and one file, or two when its reads are paired")
    if not all(f.get("url") and f.get("name") and int(f.get("bytes") or 0) > 0 for f in files) or len({f["name"] for f in files}) != len(files):
        raise MetagenomeRefused("every file needs its own name, an address and a size")
    total = sum(int(f["bytes"]) for f in files)
    ceiling = min(int(max_gb * 10**9), MAX_SAMPLE_BYTES, int(task.get("max_download_bytes") or MAX_SAMPLE_BYTES))
    if total > ceiling:
        raise MetagenomeRefused(f"the sample is {total / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in [build["url"], genome["url"]] + [f["url"] for f in files]:
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return files, genome, settings


def _tool(env, name, args, subprocess_run, failed=MetagenomeFailed, cwd=None):
    done = subprocess_run([os.path.join(env, "bin", name), *args], capture_output=True, text=True, env=tool_env(env), cwd=cwd)
    if done.returncode:
        raise failed(f"{name} failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
    return done


def ensure_genome(genome, env, cache, guard, session, threads, *, subprocess_run=subprocess.run, say=lambda text: None):
    """The folder of the genome with Bismark's indexes, made once on this computer from Ensembl's FASTA (checked by SHA-256)."""
    folder = os.path.join(toolbox.spaceless(os.path.join(cache, "bismark")), f"{genome['key']}-{genome['sha256'][:16]}")
    ready = os.path.join(folder, "spacebio-ready.json")
    if os.path.isfile(ready):
        return folder
    shutil.rmtree(folder, ignore_errors=True)                                  # an index left half made
    os.makedirs(folder)
    packed = os.path.join(folder, "genome.download")
    say(f"downloading the genome {genome['key']} once ({int(genome.get('bytes') or 0) / 1e6:.0f} MB, checked)")
    try:
        download(genome["url"], packed, guard, session, genome["sha256"], MAX_GENOME_BYTES)
    except (QuantFailed, QuantRefused) as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    with gzip.open(packed, "rb") as src, open(os.path.join(folder, "genome.fa"), "wb") as dst:       # Bismark reads it again at every run
        shutil.copyfileobj(src, dst, CHUNK)
    os.remove(packed)
    say("preparing Bismark's indexes of the genome once (minutes for a small genome, an hour or two for a mouse)")
    _tool(env, "bismark_genome_preparation", ["--bowtie2", *(["--parallel", str(threads // 2)] if threads >= 4 else []), folder], subprocess_run, MetagenomeSetupFailed)
    with open(ready, "w") as fh:
        json.dump({"genome": genome["key"], "sha256": genome["sha256"], "made": time.time()}, fh)
    return folder


def report_numbers(text) -> dict:
    """Of Bismark's report: the reads (or pairs) it looked at, those with one best place, and the calls outside CpGs, nearly all of which should
    be unmethylated in an animal: they tell whether the bisulfite worked."""
    def number(pattern):
        found = re.search(pattern + r"[^\t\n]*:\s*(\d+)", text)
        if not found:
            raise MetagenomeFailed("Bismark's report cannot be read")
        return int(found.group(1))
    return {"analysed": number(r"Sequence(?:s| pairs) analysed in total"), "unique": number(r"Number of (?:paired-end )?alignments with a unique best hit"),
            "chh_methylated": number("Total methylated C's in CHH context"), "chh_unmethylated": number("Total (?:unmethylated C's|C to T conversions) in CHH context")}


def _one(folder, pattern, what):
    found = sorted(glob.glob(os.path.join(folder, pattern)))
    if len(found) != 1:
        raise MetagenomeFailed(f"{what} is not where it should be")
    return found[0]


def summary(body):
    a = body.get("alignment") or {}
    return f"{a.get('unique', 0):,} of {a.get('analysed', 0):,} reads with one best place, {a.get('sites', 0):,} positions of CpGs counted"


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "database", "files", "fastp" (the reads before and after the trimming), "alignment", "sites",
    "sites_sha256", "versions", "seconds", "cpu_seconds"}``."""
    files, genome, settings = check(task, max_gb)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    started = clock()
    children_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        env = ensure_toolbox(task["toolbox"], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say)
    except toolbox.ToolboxError as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    index = ensure_genome(genome, env, cache, guard, session, threads, subprocess_run=subprocess_run, say=say)
    paired, strands, rrbs = task["layout"] == "PAIRED", STRANDS[settings["strands"]], settings["library"] == "rrbs"
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-methyl-") as tmp:
        raw, sent = [], []
        if files[0].get("format") == "sra":
            raw, sent = _from_sra(files[0], tmp, paired, guard, session, env, threads, subprocess_run, say)
        for i, f in enumerate(files if not raw else [], 1):
            path = os.path.join(tmp, f"R{i}.fastq.gz")
            try:
                sent.append(fetch_reads(f, path, guard, session, sleep=sleep))
            except AmpliconFailed as exc:
                raise MetagenomeFailed(str(exc)) from exc
            raw.append(path)
        say("Trim Galore…")
        trim = ["--basename", "run", "--gzip", "--output_dir", tmp, "--cores", str(min(4, threads)), *(["--rrbs"] if rrbs else []),
                *(["--non_directional"] if rrbs and settings["strands"] == "non_directional" else []), *(["--paired"] if paired else []), *raw]
        _tool(env, "trim_galore", trim, subprocess_run)
        for path in raw:
            os.remove(path)
        trimmed = [os.path.join(tmp, n) for n in (("run_val_1.fq.gz", "run_val_2.fq.gz") if paired else ("run_trimmed.fq.gz",))]
        say("Bismark…")
        out = os.path.join(tmp, "bismark")
        _tool(env, "bismark", ["--genome", index, "--bowtie2", *(["-p", str(max(2, threads // 2))] if threads >= 4 else []), *strands, "--temp_dir", os.path.join(tmp, "work"), "-o", out,
                               *(["-1", trimmed[0], "-2", trimmed[1]] if paired else trimmed)], subprocess_run)
        with open(_one(out, "*_report.txt", "Bismark's report")) as fh:
            numbers = report_numbers(fh.read())
        for path in trimmed:
            os.remove(path)
        bam = _one(out, "*.bam", "Bismark's alignment")
        numbers["duplicates"] = 0
        if not rrbs and numbers["unique"]:
            said = _tool(env, "deduplicate_bismark", ["--paired" if paired else "--single", "--output_dir", out, bam], subprocess_run)
            found = re.search(r"Total number duplicated alignments removed:\s*(\d+)", (said.stdout or "") + (said.stderr or ""))
            if not found:
                raise MetagenomeFailed("what deduplicate_bismark said cannot be read")
            numbers["duplicates"] = int(found.group(1))
            os.remove(bam)
            bam = _one(out, "*.deduplicated.bam", "the alignment without duplicates")
        if not numbers["unique"]:
            raise MetagenomeFailed("no read of this run has one best place on the genome")
        say("counting the CpGs…")
        calls = os.path.join(tmp, "calls")
        _tool(env, "bismark_methylation_extractor", ["--paired-end" if paired else "--single-end", *(["--no_overlap"] if paired else []), "--comprehensive", "--bedGraph", "--gzip",
                                                     *(["--parallel", str(threads // 3)] if threads >= 6 else []), "-o", calls, bam], subprocess_run)
        config, sites, stats = (os.path.join(tmp, n) for n in ("config.json", "run.sites", "sites.json"))
        with open(config, "w") as fh:
            json.dump({"chromosomes": genome["chromosomes"], "max_sites": settings["max_sites"]}, fh)
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows", "methyl_counts.py")
        _tool(env, "python", ["-I", script, config, _one(calls, "*.bismark.cov.gz", "the counts of the CpGs"), sites, stats], subprocess_run)
        with open(stats) as fh, open(sites, "rb") as packed:
            numbers.update(json.load(fh))
            raw_sites = packed.read()
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (children.ru_utime - children_before.ru_utime) + (children.ru_stime - children_before.ru_stime)
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "database": genome["key"], "files": sent,
            "fastp": {"reads_in": sum(f["reads"] for f in sent), "reads_out": numbers["analysed"] * (2 if paired else 1)}, "alignment": numbers,
            "sites": base64.b64encode(zlib.compress(raw_sites, 6)).decode(), "sites_sha256": hashlib.sha256(raw_sites).hexdigest(),
            "versions": [*(f"{k} {v}" for k, v in TOOLS.items()), f"genome {genome['key']}"], "seconds": round(clock() - started, 1), "cpu_seconds": round(cpu, 1)}
