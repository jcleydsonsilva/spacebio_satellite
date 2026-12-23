"""Amplicon tables (task kind ``amplicon/1``): who lives in each sample of a 16S or ITS study NASA GeneLab did not process.

The core lends one target of one study (all its samples: DADA2 learns its error model from the whole run): where each raw FASTQ file is
(NASA OSDR), its size and, when GeneLab published them, its md5 and read count; the training set to classify with (DECIPHER's SILVA or
UNITE, pinned by SHA-256) and the toolbox to use (R, dada2, DECIPHER and cutadapt as conda packages pinned by SHA-256). This program:

1. installs that toolbox once with micromamba (see ``toolbox.py``; about 400 MB, kept in this program's data folder);
2. downloads the training set once per target (300 MB for 16S, 120 MB for ITS; kept), checking its SHA-256;
3. downloads the reads into a temporary folder, checking each file's size, md5 and read count against the archive
   (DADA2 reads them several times, so they are written to disk while the task runs, then deleted);
4. looks for the common primers at the start of the reads and cuts them with cutadapt when most reads have them;
5. chooses where to truncate the reads from their quality (16S; ITS lengths vary too much and are not truncated, and when its second
   reads are too poor to keep whole pairs, only the first reads are used);
6. runs its own R script (``workflows/amplicon.R``; SpaceBio names it, it cannot send one): DADA2 (filter, learn the errors, denoise,
   merge, remove chimeras) and IDTAXA, with the settings NASA GeneLab uses;
7. sends back the three tables: taxonomy and counts, the ASV sequences, and the reads kept at each step.

DADA2 and IDTAXA give the same tables on every computer, so the core checks your result by lending the same target to someone else.
It is off unless you turn it on (``run --amplicon``), because a study is a large download (``--amplicon-max-gb`` sets your own ceiling).
macOS and Linux (on Windows, use WSL).

What leaves your computer: the three tables, the primers found, the truncation chosen, the size, md5 and read count of each file read,
how long it took and the processor time used.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import os
import re
import statistics
import subprocess
import tempfile
import time
import zlib

import requests

from . import toolbox
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .quant import _get, tool_env
from .unix import resource

KIND = "amplicon/1"
WORKFLOW = "amplicon/1"
TOOLS = {"dada2": "1.38.0", "DECIPHER": "3.6.0", "cutadapt": "5.2"}
CHUNK = 1024 * 1024
MAX_STUDY_BYTES = 30 * 10**9               # never more than this for one target, whatever the task says
MAX_TRAINING_BYTES = 600 * 10**6
DEFAULT_MAX_GB = 5.0
TRIES = 4

# Common amplicon primers (IUPAC), looked for at the very start of the reads.
PRIMERS = {
    "16S": {"forward": {"515F": "GTGYCAGCMGCCGCGGTAA", "341F": "CCTACGGGNGGCWGCAG", "27F": "AGAGTTTGATCMTGGCTCAG", "799F": "AACMGGATTAGATACCCKG",
                        "338F": "ACTCCTACGGGAGGCAGCAG", "967F": "CAACGCGAAGAACCTTACC"},
            "reverse": {"806R": "GGACTACNVGGGTWTCTAAT", "805R": "GACTACHVGGGTATCTAATCC", "785R": "GACTACHVGGGTATCTAATCC", "534R": "ATTACCGCGGCTGCTGG",
                        "1193R": "ACGTCATCCCCACCTTCC", "926R": "CCGYCAATTYMTTTRAGTTT", "1391R": "GACGGGCGGTGWGTRCA"}},
    "ITS": {"forward": {"ITS1F": "CTTGGTCATTTAGAGGAAGTAA", "ITS1": "TCCGTAGGTGAACCTGCGG", "ITS3": "GCATCGATGAAGAACGCAGC", "ITS86F": "GTGAATCATCGAATCTTTGAA",
                        "gITS7": "GTGARTCATCGARTCTTTG", "5.8S-Fun": "AACTTTYRRCAAYGGATCWCT", "ITS1-F_KYO1": "CTHGGTCATTTAGAGGAASTAA"},
            "reverse": {"ITS2": "GCTGCGTTCTTCATCGATGC", "ITS4": "TCCTCCGCTTATTGATATGC", "ITS4-Fun": "AGCCTCCGCTTATTGATATGCTTAART", "ITS2-KYO2": "TTYRCTRCGTTCTTCATC"}},
}
IUPAC = {"A": "A", "C": "C", "G": "G", "T": "T", "R": "AG", "Y": "CT", "S": "CG", "W": "AT", "K": "GT", "M": "AC", "B": "CGT", "D": "AGT",
         "H": "ACT", "V": "ACG", "N": "ACGT"}
COMPLEMENT = str.maketrans("ACGTRYSWKMBDHVN", "TGCAYRSWMKVHDBN")


class AmpliconRefused(Exception):
    """The task asked for something this program will not do (other tools, a host it does not trust, a study too big)."""


class AmpliconFailed(Exception):
    """The work could not be done here (download failed, a file is not the archive's, DADA2 failed...)."""


class AmpliconSetupFailed(AmpliconFailed):
    """The toolbox could not be installed on this computer: every task would fail the same way, so stop asking for them in this run."""


def supported() -> bool:
    return toolbox.supported()


# ------------------------------------------------------------------------------------------------ the task
def check(task, max_gb=DEFAULT_MAX_GB):
    """``(samples, training set, settings)`` of a task this program accepts, or raise ``AmpliconRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise AmpliconRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    if (task.get("tools") or {}) != TOOLS:
        raise AmpliconRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
    if task.get("target") not in PRIMERS:
        raise AmpliconRefused(f"unknown target {task.get('target')!r} (16S or ITS)")
    try:
        build = toolbox.check(task.get("toolbox"))
    except toolbox.ToolboxError as exc:
        raise AmpliconRefused(str(exc)) from exc
    ref = task.get("training_set") or {}
    if not ref.get("key") or not ref.get("url") or len(ref.get("sha256") or "") != 64:
        raise AmpliconRefused("the task names no training set (or one without checksum)")
    samples = task.get("samples") or []
    if not samples or not all(isinstance(s.get("sample"), str) and s["sample"] and 1 <= len(s.get("files") or []) <= 2 for s in samples):
        raise AmpliconRefused("every sample needs a name and one or two files")
    files = [f for s in samples for f in s["files"]]
    if not all(f.get("url") and f.get("name") and int(f.get("bytes") or 0) > 0 for f in files):
        raise AmpliconRefused("every file needs a name, an address and a size")
    if len({s["sample"] for s in samples}) != len(samples) or len({f["name"] for f in files}) != len(files):
        raise AmpliconRefused("two samples (or two files) have the same name")
    total = sum(int(f["bytes"]) for f in files)
    ceiling = min(int(max_gb * 10**9), MAX_STUDY_BYTES, int(task.get("max_download_bytes") or MAX_STUDY_BYTES))
    if total > ceiling:
        raise AmpliconRefused(f"the study is {total / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in [build["url"], ref["url"]] + [f["url"] for f in files]:
            guard.check(url)
    except HostNotAllowed as exc:
        raise AmpliconRefused(str(exc)) from exc
    return samples, ref, task.get("settings") or {}


# ------------------------------------------------------------------------------------------------ downloads
class Lines:
    """Counts the lines of a gzip stream (several members allowed) as its compressed bytes arrive."""

    def __init__(self):
        self.lines, self._z = 0, zlib.decompressobj(16 + zlib.MAX_WBITS)

    def feed(self, data):
        while data:
            self.lines += self._z.decompress(data).count(b"\n")
            data = self._z.unused_data
            if data:
                self._z = zlib.decompressobj(16 + zlib.MAX_WBITS)

    @property
    def reads(self):
        return self.lines // 4


def fetch_reads(f, path, guard, session, tries=TRIES, sleep=time.sleep):
    """One FASTQ file to ``path``: ``{"name", "md5", "bytes", "reads"}``, refused unless its size and md5 are the archive's."""
    want, md5 = int(f["bytes"]), (f.get("md5") or "").lower()
    for attempt in range(1, tries + 1):
        digest, size, lines = hashlib.md5(), 0, Lines()
        try:
            with _get(f["url"], guard, session, timeout=(20, 300)) as response, open(path, "wb") as fh:
                for chunk in response.iter_content(CHUNK):
                    size += len(chunk)
                    if size > want:
                        raise AmpliconFailed(f"{f['name']} is larger than the archive says")
                    digest.update(chunk)
                    lines.feed(chunk)
                    fh.write(chunk)
        except (requests.RequestException, OSError, zlib.error) as exc:
            if attempt == tries:
                raise AmpliconFailed(f"could not download {f['name'][:60]}: {type(exc).__name__}") from exc
            sleep(min(60, 5 * attempt))
            continue
        except Exception as exc:                                      # quant._get raises its own error when the source refuses
            if attempt == tries or isinstance(exc, AmpliconFailed):
                raise AmpliconFailed(str(exc)) from exc
            sleep(min(60, 5 * attempt))
            continue
        if size != want:
            if attempt == tries:
                raise AmpliconFailed(f"the download of {f['name']} stopped early ({size} of {want} bytes)")
            sleep(min(60, 5 * attempt))
            continue
        if md5 and digest.hexdigest() != md5:
            os.remove(path)
            raise AmpliconFailed(f"{f['name']} is not the archive's (md5 differs); nothing is sent")
        if f.get("reads") and lines.reads != int(f["reads"]):
            raise AmpliconFailed(f"{f['name']}: {lines.reads} reads, the archive says {f['reads']}")
        return {"name": f["name"], "md5": digest.hexdigest(), "bytes": size, "reads": lines.reads}
    raise AmpliconFailed(f"could not download {f['name'][:60]}")


def ensure_training(ref, cache, guard, session):
    """The IDTAXA training set, downloaded once and checked by SHA-256."""
    folder = os.path.join(cache, "training")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{ref['key']}-{ref['sha256'][:16]}.RData")
    if os.path.isfile(path):
        return path
    digest, size = hashlib.sha256(), 0
    with _get(ref["url"], guard, session, timeout=(20, 300)) as response, open(path + ".part", "wb") as fh:
        for chunk in response.iter_content(CHUNK):
            size += len(chunk)
            if size > MAX_TRAINING_BYTES:
                raise AmpliconFailed(f"the training set is larger than {MAX_TRAINING_BYTES // 10**6} MB")
            digest.update(chunk)
            fh.write(chunk)
    if digest.hexdigest() != ref["sha256"]:
        os.remove(path + ".part")
        raise AmpliconFailed("the training set's checksum differs from the one the task names; nothing was used")
    os.replace(path + ".part", path)
    return path


# ------------------------------------------------------------------------------------------------ primers and quality
def heads(path, n=4000):
    """The first ``n`` reads of a FASTQ.gz: (sequence, quality)."""
    out = []
    try:
        with gzip.open(path, "rt", errors="replace") as fh:
            while len(out) < n:
                lines = [fh.readline() for _ in range(4)]
                if not lines[3]:
                    break
                out.append((lines[1].strip(), lines[3].strip()))
    except (OSError, EOFError):
        pass
    return out


def matches(read, primer, mismatches=2):
    if len(read) < len(primer):
        return False
    bad = 0
    for base, code in zip(read, primer):
        if base not in IUPAC.get(code, code):
            bad += 1
            if bad > mismatches:
                return False
    return True


def find_primer(reads, catalogue, share=0.3):
    """``(name, sequence, share of reads)`` of the primer most reads start with (up to 7 spacer bases before it), or None."""
    best = None
    for name, primer in catalogue.items():
        hits = sum(1 for r in reads if any(matches(r[o:], primer) for o in range(8)))
        part = hits / len(reads) if reads else 0
        if part >= share and (best is None or part > best[2]):
            best = (name, primer, part)
    return best


def trunc_length(quals, floor=25):
    """Where the mean quality (smoothed over 5 bases) falls below ``floor`` for good; never shorter than 100 bases."""
    if not quals:
        return 0
    length = statistics.median(len(q) for q in quals)
    means = []
    for i in range(int(length)):
        scores = [ord(q[i]) - 33 for q in quals if len(q) > i]
        means.append(sum(scores) / len(scores))
    smooth = [sum(means[max(0, i - 4):i + 1]) / len(means[max(0, i - 4):i + 1]) for i in range(len(means))]
    cut = next((i for i in range(len(smooth)) if all(v < floor for v in smooth[i:i + 10])), len(smooth))
    return max(cut, min(100, len(smooth)))


def revcomp(seq):
    return seq.upper().translate(COMPLEMENT)[::-1]


def expected_errors(quality):
    return sum(10 ** (-(ord(c) - 33) / 10) for c in quality)


def passing(q1, ee1, q2=None, ee2=0.0):
    """Share of reads (or pairs, with ``q2``) whose untruncated expected errors are within DADA2's maxEE."""
    if not q1:
        return 0.0
    pairs = zip(q1, q2) if q2 else ((q, None) for q in q1)
    return sum(1 for a, b in pairs if expected_errors(a) <= ee1 and (b is None or expected_errors(b) <= ee2)) / len(q1)


def script_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows", "amplicon.R")


# ------------------------------------------------------------------------------------------------ the work
def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "training_set", "files", "method", "tables", "versions", "seconds", "cpu_seconds"}``."""
    samples, ref, settings = check(task, max_gb)
    target = task["target"]
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    max_ee = [float(x) for x in (settings.get("max_ee") or [2, 2])][:2]
    share = float(settings.get("primer_share") or 0.3)
    started = clock()
    children_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        env = ensure_toolbox(task["toolbox"], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say)
    except toolbox.ToolboxError as exc:
        raise AmpliconSetupFailed(str(exc)) from exc
    trainset = ensure_training(ref, cache, guard, session)
    bin_dir = os.path.join(env, "bin")
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-amplicon-") as tmp:
        raw, cut, out = (os.path.join(tmp, d) for d in ("raw", "trimmed", "out"))
        for d in (raw, cut, out):
            os.makedirs(d)
        sent, rows = [], []
        for i, s in enumerate(samples, 1):
            paths = []
            for f in s["files"]:
                path = os.path.join(raw, f"s{i:04d}_R{len(paths) + 1}.fastq.gz")
                sent.append(fetch_reads(f, path, guard, session, sleep=sleep))
                paths.append(path)
            rows.append({"sample": s["sample"], "p1": paths[0], "p2": paths[1] if len(paths) > 1 else None})
            if i % 25 == 0:
                say(f"{i}/{len(samples)} samples downloaded")
        paired = all(r["p2"] for r in rows)
        probe = [r for r in rows if heads(r["p1"], 1)][:6]                 # samples with reads (some are empty)
        reads1 = [h for r in probe for h in heads(r["p1"], 1500)]
        reads2 = [h for r in probe for h in heads(r["p2"], 1500)] if paired else []
        forward = find_primer([s for s, _ in reads1], PRIMERS[target]["forward"], share)
        reverse = find_primer([s for s, _ in reads2], PRIMERS[target]["reverse"], share) if paired else None
        for r in rows:
            r["t1"], r["t2"] = r["p1"], r["p2"]
        if forward or reverse:
            for r in rows:
                t1, t2 = os.path.join(cut, os.path.basename(r["p1"])), os.path.join(cut, os.path.basename(r["p2"])) if paired else None
                cmd = [os.path.join(bin_dir, "cutadapt"), "--cores", str(threads), "--discard-untrimmed", "-o", t1]
                if forward:
                    cmd += ["-g", forward[1]]
                if target == "ITS" and reverse:                    # short ITS amplicons read through into the other primer
                    cmd += ["-a", revcomp(reverse[1])]
                if paired:
                    cmd += ["-p", t2]
                    if reverse:
                        cmd += ["-G", reverse[1]]
                    if target == "ITS" and forward:
                        cmd += ["-A", revcomp(forward[1])]
                cmd += [r["p1"]] + ([r["p2"]] if paired else [])
                done = subprocess_run(cmd, capture_output=True, text=True, env=tool_env(env))
                if done.returncode:
                    raise AmpliconFailed(f"cutadapt on {r['sample']}: {(done.stderr or '').strip()[-300:]}")
                r["t1"], r["t2"] = t1, t2
        first, last = (probe or rows)[0], (probe or rows)[-1]
        q1 = [q for _, q in heads(first["t1"], 3000) + heads(last["t1"], 3000)]
        q2 = [q for _, q in heads(first["t2"], 3000) + heads(last["t2"], 3000)] if paired else []
        mates = "R1 and R2" if paired else "R1"
        if target == "ITS":                                        # ITS lengths vary too much for a fixed length (DADA2's ITS workflow)
            trunc = [0, 0]
            both, alone = passing(q1, max_ee[0], q2, max_ee[1]), passing(q1, max_ee[0])
            if paired and both < share <= alone:
                say(f"only {both:.0%} of the pairs pass maxEE, {alone:.0%} of the first reads alone: using the first reads only")
                paired, mates = False, f"R1 only ({both:.0%} of pairs passed maxEE {max_ee[1]:g}, {alone:.0%} of R1 alone)"
                for r in rows:
                    r["t2"] = None
        else:
            trunc = [trunc_length(q1, int(settings.get("quality_floor") or 25)), trunc_length(q2, int(settings.get("quality_floor") or 25)) if paired else 0]
        manifest = os.path.join(tmp, "manifest.tsv")
        with open(manifest, "w", newline="") as fh:
            writer = csv.writer(fh, delimiter="\t", lineterminator="\n")
            writer.writerow(["sample", "r1", "r2"])
            for r in rows:
                writer.writerow([r["sample"], r["t1"], r["t2"] or ""])
        say(f"{len(rows)} samples, {'paired' if paired else 'single-end'}, primers {' '.join(p[0] for p in (forward, reverse) if p) or 'already removed'}, "
            f"truncation {trunc[0]}/{trunc[1]}: DADA2 and IDTAXA…")
        done = subprocess_run([os.path.join(bin_dir, "Rscript"), script_path(), manifest, out, trainset, str(threads), str(trunc[0]), str(trunc[1]),
                               f"{max_ee[0]:g}", f"{max_ee[1]:g}"], capture_output=True, text=True, env=tool_env(env))
        if done.returncode:
            raise AmpliconFailed(f"DADA2 failed: {(done.stderr or done.stdout or '').strip()[-400:]}")
        tables = {}
        for key, name in (("counts", "taxonomy-and-counts.tsv"), ("fasta", "ASVs.fasta"), ("tracking", "read-count-tracking.tsv")):
            with open(os.path.join(out, name)) as fh:
                tables[key] = fh.read()
        with open(os.path.join(out, "versions.txt")) as fh:
            versions = [line.strip() for line in fh if line.strip() and not line.startswith(("training set", "truncLen", "maxEE"))]
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (children.ru_utime - children_before.ru_utime) + (children.ru_stime - children_before.ru_stime)
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "training_set": ref["key"], "files": sent,
            "method": {"primers": [p[0] for p in (forward, reverse) if p], "trunc_len": trunc, "mates": mates, "max_ee": max_ee},
            "tables": tables, "versions": versions, "seconds": round(clock() - started, 2), "cpu_seconds": round(max(0.0, cpu), 2)}


def summary(body):
    """One line for the console: ASVs and reads kept."""
    counts = body["tables"]["counts"].splitlines()
    asvs = max(0, len(counts) - 1)
    kept = sum(int(x) for line in body["tables"]["tracking"].splitlines()[1:] for x in [line.split("\t")[-2]] if re.fullmatch(r"\d+", x))
    return f"{asvs} ASVs, {kept:,} reads kept"
