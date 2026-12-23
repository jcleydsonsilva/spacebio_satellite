"""ChIP-seq, CUT&RUN and CUT&Tag reads (task kind ``chipseq/1``): from one sample's reads to where its DNA fragments lie on the genome.

Several space-biology studies asked where a protein or a histone mark sits on the genome, and published only the reads. A task is one sample (an
immunoprecipitation or its control): one FASTQ file, or two for paired reads. This program:

1. installs the toolbox once with micromamba (bowtie2 2.5.5, fastp 1.4.0, numpy; kept);
2. downloads the organism's genome once (Ensembl, checked by SHA-256) and builds bowtie2's index from it (kept: about 0.2 GB and two minutes
   for Arabidopsis; 4 GB and about half an hour for human or mouse);
3. downloads the reads into a temporary folder (size and md5 checked against the archive) and trims them with fastp;
4. aligns them with bowtie2 (``--very-sensitive``, end to end) and keeps the positions of the reads that map once, outside the mitochondrion and
   the plastid, one per position (``workflows/chipseq_tags.py``);
5. sends those positions (compressed, usually 5 to 60 MB), their SHA-256, and the counts of every step. The reads and the alignments are deleted
   with the temporary folder, and no sequence is sent.

The peaks, their reproducibility and the comparisons are the core's work: they need the controls and every replicate. The positions do not depend
on the number of threads, so the core checks a result by lending the sample to a second computer and comparing the SHA-256.
Off unless you turn it on (``run --chipseq``). macOS, Linux (and WSL on Windows).
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import zlib

import requests

from . import toolbox
from .amplicon import AmpliconFailed, fetch_reads
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .metagenome import CHUNK, DEFAULT_MAX_GB, MAX_SAMPLE_BYTES, MetagenomeFailed, MetagenomeRefused, MetagenomeSetupFailed
from .quant import QuantFailed, QuantRefused, download, download_md5, tool_env
from .unix import resource

KIND = "chipseq/1"
WORKFLOW = "chipseq/1"
KIND2 = "chipseq/2"              # chipseq/1 plus: bowtie2 --sensitive when the task says (long reads), and a run as NCBI's .sra file (fasterq-dump)
WORKFLOW2 = "chipseq/2"
PRESETS = ("very-sensitive", "sensitive")
TOOLS = {"bowtie2": "2.5.5", "fastp": "1.4.0"}
MAX_GENOME_BYTES = 1_200 * 10**6
MAX_TAGS = 30_000_000
MAX_INSERT = 1000


def supported() -> bool:
    return toolbox.supported()


def check(task, max_gb=DEFAULT_MAX_GB):
    """``(files, genome, settings)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") not in (WORKFLOW, WORKFLOW2):
        raise MetagenomeRefused(f"this program runs only its own workflows ({WORKFLOW}, {WORKFLOW2}), not {task.get('workflow')!r}")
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
    if not 0 <= int(settings.get("mapq", -1)) <= 42 or not 0 < int(settings.get("max_tags") or 0) <= MAX_TAGS or not 15 <= int(settings.get("length_required") or 0) <= 100:
        raise MetagenomeRefused("the task's settings are not ones this program runs")
    newer = task["workflow"] == WORKFLOW2
    if settings.get("preset", "very-sensitive") not in (PRESETS if newer else PRESETS[:1]):
        raise MetagenomeRefused("the task asks for a bowtie2 preset this workflow does not have")
    files, layout = task.get("files") or [], task.get("layout")
    sra = [f for f in files if f.get("format") == "sra"]
    if sra and (not newer or len(files) != 1 or len(sra[0].get("md5") or "") != 32):
        raise MetagenomeRefused("an NCBI run is one .sra file with its md5, and only in chipseq/2")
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


def ensure_genome(genome, env, cache, guard, session, threads, *, subprocess_run=subprocess.run, say=lambda text: None):
    """The prefix of the genome's bowtie2 index, built once on this computer from Ensembl's FASTA (checked by SHA-256)."""
    folder = os.path.join(toolbox.spaceless(os.path.join(cache, "genomes")), f"{genome['key']}-{genome['sha256'][:16]}")
    prefix, ready = os.path.join(folder, "genome"), os.path.join(folder, "spacebio-ready.json")
    if os.path.isfile(ready):
        return prefix
    os.makedirs(folder, exist_ok=True)
    packed, fasta = os.path.join(folder, "genome.fa.gz"), os.path.join(folder, "genome.fa")
    say(f"downloading the genome {genome['key']} once ({int(genome.get('bytes') or 0) / 1e6:.0f} MB, checked)")
    try:
        download(genome["url"], packed, guard, session, genome["sha256"], MAX_GENOME_BYTES)
    except (QuantFailed, QuantRefused) as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    try:
        with gzip.open(packed, "rb") as src, open(fasta, "wb") as dst:
            shutil.copyfileobj(src, dst, CHUNK)
        say("building bowtie2's index of the genome once (minutes for a small genome, about half an hour for human or mouse)")
        done = subprocess_run([os.path.join(env, "bin", "bowtie2-build"), "--threads", str(threads), "-q", fasta, prefix], capture_output=True, text=True, env=tool_env(env))
        if done.returncode:
            raise MetagenomeSetupFailed(f"bowtie2-build failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
    finally:
        for path in (packed, fasta):
            if os.path.exists(path):
                os.remove(path)
    with open(ready, "w") as fh:
        json.dump({"genome": genome["key"], "sha256": genome["sha256"], "made": time.time()}, fh)
    return prefix


def fastp_summary(report):
    before, after = report["summary"]["before_filtering"], report["summary"]["after_filtering"]
    out = {"reads_in": int(before["total_reads"]), "reads_out": int(after["total_reads"]), "q30_in": before.get("q30_rate"), "q30_out": after.get("q30_rate"),
           "gc_out": after.get("gc_content"), "duplication_rate": (report.get("duplication") or {}).get("rate"),
           "adapter_trimmed_reads": (report.get("adapter_cutting") or {}).get("adapter_trimmed_reads")}
    return {k: v for k, v in out.items() if v is not None}


def _align(index, reads, paired, config_path, tmp, env, threads, popen, preset="very-sensitive"):
    """bowtie2 piped into ``chipseq_tags.py``: the alignments are never written to disk."""
    bin_dir = os.path.join(env, "bin")
    command = [os.path.join(bin_dir, "bowtie2"), "--" + (preset if preset in PRESETS else "very-sensitive"), "--seed", "0", "--no-unal", "-p", str(threads), "-x", index]
    command += ["-1", reads[0], "-2", reads[1], "-X", str(MAX_INSERT), "--no-mixed", "--no-discordant", "--dovetail"] if paired else ["-U", reads[0]]
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows", "chipseq_tags.py")
    tags, stats = os.path.join(tmp, "sample.tags"), os.path.join(tmp, "sample.json")
    with open(os.path.join(tmp, "bowtie2.log"), "w+") as log, open(os.path.join(tmp, "tags.log"), "w+") as said:
        aligner = popen(command, stdout=subprocess.PIPE, stderr=log, env=tool_env(env))
        reader = popen([os.path.join(bin_dir, "python"), "-I", script, config_path, tags, stats], stdin=aligner.stdout, stdout=said, stderr=said, env=tool_env(env))
        aligner.stdout.close()                                         # so that bowtie2 stops if the reader dies
        failed = reader.wait()
        bad = aligner.wait()
        for code, fh, name in ((failed, said, "the positions could not be read from the alignments"), (bad, log, "bowtie2 failed")):
            if code:
                fh.seek(0)
                raise MetagenomeFailed(f"{name}: {fh.read().strip()[-300:]}")
    with open(stats) as fh, open(tags, "rb") as packed:
        return packed.read(), json.load(fh)


def _from_sra(f, tmp, paired, guard, session, env, threads, subprocess_run, say):
    """``(fastq files, [what was read of the .sra file])``: the file is downloaded (size and md5 checked), turned into FASTQ by fasterq-dump
    (one file, or one per mate) and deleted. Its reads are counted in the FASTQ: both mates of a pair."""
    sra, out = os.path.join(tmp, "run.sra"), os.path.join(tmp, "fastq")
    try:
        md5 = download_md5(f["url"], sra, guard, session, f["md5"], int(f.get("bytes") or 0))
    except (QuantFailed, QuantRefused, requests.RequestException, OSError) as exc:
        raise MetagenomeFailed(f"{f['name']}: {exc}") from exc
    say("fasterq-dump…")
    done = subprocess_run([os.path.join(env, "bin", "fasterq-dump"), "--split-3", "--skip-technical", "--threads", str(min(threads, 16)), "--outdir", out,
                           "--temp", os.path.join(tmp, "fastq-tmp"), sra], capture_output=True, text=True, env=tool_env(env))
    if done.returncode:
        raise MetagenomeFailed(f"fasterq-dump failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
    os.remove(sra)
    names = sorted(os.listdir(out))
    mates = [os.path.join(out, n) for n in names if n.endswith(("_1.fastq", "_2.fastq"))] if paired else [os.path.join(out, n) for n in names if n.endswith(".fastq")]
    if len(mates) != (2 if paired else 1):
        raise MetagenomeFailed(f"fasterq-dump wrote {', '.join(names) or 'nothing'}, not the {'two mates' if paired else 'reads'} of the run")
    for extra in set(os.path.join(out, n) for n in names) - set(mates):           # reads without their mate (--split-3) are not used
        os.remove(extra)
    counts = []
    for path in mates:
        with open(path, "rb") as fh:
            counts.append(sum(1 for _ in fh) // 4)
    if paired and counts[0] != counts[1]:
        raise MetagenomeFailed("the two mates fasterq-dump wrote hold different numbers of reads")
    return mates, [{"name": f["name"], "md5": md5, "bytes": int(f.get("bytes") or 0), "reads": sum(counts)}]


def summary(body):
    a = body.get("alignment") or {}
    return f"{a.get('mapped', 0):,} mapped, {a.get('distinct', 0):,} positions of reads that map once, {a.get('kept', 0):,} sent"


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, popen=subprocess.Popen, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "database", "files", "fastp", "alignment", "tags", "tags_sha256", "versions", "seconds", "cpu_seconds"}``."""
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
    paired = task["layout"] == "PAIRED"
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-chipseq-") as tmp:
        raw, sent = [], []
        if files[0].get("format") == "sra":                        # NCBI: the run's .sra file, checked by md5, turned into FASTQ, then deleted
            raw, sent = _from_sra(files[0], tmp, paired, guard, session, env, threads, subprocess_run, say)
        for i, f in enumerate(files if not raw else [], 1):
            path = os.path.join(tmp, f"R{i}.fastq.gz")
            try:
                sent.append(fetch_reads(f, path, guard, session, sleep=sleep))
            except AmpliconFailed as exc:
                raise MetagenomeFailed(str(exc)) from exc
            raw.append(path)
        trimmed, report = [os.path.join(tmp, f"trimmed_R{i}.fastq.gz") for i in range(1, len(raw) + 1)], os.path.join(tmp, "fastp.json")
        command = [os.path.join(env, "bin", "fastp"), "--in1", raw[0], "--out1", trimmed[0]]
        if paired:
            command += ["--in2", raw[1], "--out2", trimmed[1], "--detect_adapter_for_pe"]
        command += ["--length_required", str(int(settings["length_required"])), "--thread", str(min(threads, 16)), "--compression", "1", "--json", report,
                    "--html", os.path.join(tmp, "fastp.html")]
        done = subprocess_run(command, capture_output=True, text=True, env=tool_env(env))
        if done.returncode:
            raise MetagenomeFailed(f"fastp failed: {(done.stderr or '').strip()[-300:]}")
        for path in raw:
            os.remove(path)
        with open(report) as fh:
            trim = fastp_summary(json.load(fh))
        config_path = os.path.join(tmp, "config.json")
        with open(config_path, "w") as fh:
            json.dump({"layout": task["layout"], "mapq": int(settings["mapq"]), "max_tags": int(settings["max_tags"]), "chromosomes": genome["chromosomes"],
                       "organelles": genome.get("organelles") or []}, fh)
        say("bowtie2…")
        tags, alignment = _align(index, trimmed, paired, config_path, tmp, env, threads, popen, settings.get("preset", "very-sensitive"))
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (children.ru_utime - children_before.ru_utime) + (children.ru_stime - children_before.ru_stime)
    return {"workflow": task["workflow"], "tools": dict(TOOLS), "database": genome["key"], "files": sent, "fastp": trim, "alignment": alignment,
            "tags": base64.b64encode(zlib.compress(tags, 6)).decode(), "tags_sha256": hashlib.sha256(tags).hexdigest(),
            "versions": [f"bowtie2 {TOOLS['bowtie2']}", f"fastp {TOOLS['fastp']}", f"genome {genome['key']}"],
            "seconds": round(clock() - started, 1), "cpu_seconds": round(cpu, 1)}
