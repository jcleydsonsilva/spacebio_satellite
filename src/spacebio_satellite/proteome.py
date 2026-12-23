"""Mass spectrometry proteomics (task kind ``proteome/1``): from the raw files of one study to a table of its proteins.

Hundreds of studies of the PRIDE Archive, MassIVE and jPOST published the instrument's files and no table that can be compared. A task is one whole
study (or one of its parts): the share of false identifications and the tracing of a peptide from run to run need every run. This program:

1. installs two toolboxes once with micromamba (kept): Sage, MS2Rescore and Percolator's relatives (``proteome-1``), and ThermoRawFileParser
   (``thermoraw-1``; on a Mac with an Apple chip it is the Intel build, which needs Rosetta: Thermo's library has no other);
2. downloads the proteins of the organism from SpaceBio and the two small files of MS2PIP's model (checked by SHA-256; kept);
3. takes the raw files one at a time: downloads it in parts (PRIDE's server cuts long downloads), checks its size and SHA-1, converts it to mzML
   and deletes it. The mzML says which analyser and fragmentation were used; a run that is not data-dependent is refused;
4. searches every run with Sage (peptides, their areas traced between runs, or the reporter ions of the labels);
5. scores the matches again with MS2Rescore: how well the spectrum (MS2PIP) and the retention time (DeepLC) agree with what is predicted;
6. counts false discoveries at 1% for spectra, peptides and proteins, and joins the peptides into proteins (``workflows/proteome_table.py``).

It sends the table of proteins, the numbers of every run and what the files said of the instrument. No spectrum is sent; everything downloaded for the
task is deleted. The comparisons between the groups are the core's work. Off unless you turn it on (``run --proteomics``). macOS, Linux (and WSL).

ThermoRawFileParser reads the files with Thermo Fisher's RawFileReader library: "RawFileReader reading tool. Copyright (c) 2016 by Thermo Fisher
Scientific, Inc. All rights reserved." It comes with the package from bioconda, under Thermo's own licence; SpaceBio does not distribute it.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import platform
import re
import subprocess
import shutil
import tempfile
import threading
import time
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import requests

from . import __version__, toolbox
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .metagenome import CHUNK, MetagenomeFailed, MetagenomeRefused, MetagenomeSetupFailed
from .quant import MAX_REDIRECTS, QuantFailed, QuantRefused, download, tool_env
from .unix import resource

KIND = "proteome/1"
WORKFLOW = "proteome/1"
TOOLS = {"sage": "0.14.7", "ms2rescore": "4.0.2", "thermorawfileparser": "2.0.0.dev", "table": "1"}
FEW_MATCHES = 500                # a run with fewer may leave nothing to train or calibrate on (a blank): the study goes on without it
SPARE_BYTES = 3 * 10**9          # beside the spectra: the matches, the predictions and room for the computer
DEFAULT_MAX_GB = 20.0
MAX_STUDY_BYTES = 200 * 10**9
MAX_FASTA_BYTES = 200 * 10**6
PART = 32 * 2**20
STREAMS = 4
DECOY, CONTAMINANT = "rev_", "Cont_"

ENZYMES = {"trypsin": {"cleave_at": "KR", "restrict": "P"}, "lys-c": {"cleave_at": "K", "restrict": "P"}, "chymotrypsin": {"cleave_at": "FWYL", "restrict": "P"}}
CYSTEINE = {"carbamidomethyl": (57.021465, "U:Carbamidomethyl"), "methylthio": (45.987721, "U:Methylthio"), "none": None}
LABELS = {"lfq": None, "tmt6": ("Tmt6", 229.162932, "U:TMT6plex", 6), "tmt10": ("Tmt10", 229.162932, "U:TMT6plex", 10), "tmt11": ("Tmt11", 229.162932, "U:TMT6plex", 11),
          "tmt16": ("Tmt16", 304.207146, "U:TMTpro", 16), "tmt18": ("Tmt18", 304.207146, "U:TMTpro", 18)}
CHANNELS = ("126", "127N", "127C", "128N", "128C", "129N", "129C", "130N", "130C", "131N", "131C", "132N", "132C", "133N", "133C", "134N", "134C", "135N")
MODELS = ("HCD2019", "CID", "TMT")
OXIDATION, ACETYL = (15.994915, "U:Oxidation"), (42.010565, "U:Acetyl")
NAME = re.compile(r"[A-Za-z0-9][\w.()+ -]{0,119}")


def supported() -> bool:
    return toolbox.platform_key() in ("osx-arm64", "linux-64")                 # MS2PIP has no build for the others


def needs_rosetta() -> bool:
    """A Mac with an Apple chip where the Intel build of ThermoRawFileParser cannot run yet."""
    return platform.system() == "Darwin" and platform.machine() == "arm64" and not os.path.exists("/Library/Apple/usr/libexec/oah/libRosettaRuntime")


# ------------------------------------------------------------------------------------------------ the task
def check(task, max_gb=DEFAULT_MAX_GB):
    """``(files, samples, settings)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise MetagenomeRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    if (task.get("tools") or {}) != TOOLS:
        raise MetagenomeRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
    try:
        builds = [toolbox.check(task.get("toolbox")), toolbox.check(task.get("reader"))]
    except toolbox.ToolboxError as exc:
        raise MetagenomeRefused(str(exc)) from exc
    fasta = task.get("proteome") or {}
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,79}", str(fasta.get("key") or "")) or len(fasta.get("sha256") or "") != 64:
        raise MetagenomeRefused("the task names no proteome (or one without checksum)")
    settings = task.get("settings") or {}
    if settings.get("label") not in LABELS or settings.get("enzyme") not in ENZYMES or settings.get("cysteine") not in CYSTEINE:
        raise MetagenomeRefused("the task's settings are not ones this program runs")
    models = task.get("models") or {}
    if set(models) != set(MODELS) or not all(len(m) == 2 and all(re.fullmatch(r"[\w.]+\.xgboost", f.get("name") or "") and f.get("url") and len(f.get("sha256") or "") == 64 for f in m) for m in models.values()):
        raise MetagenomeRefused("the task does not name the files of the prediction models")
    files, samples = task.get("files") or [], task.get("samples") or []
    if not files or not all(f.get("url") and NAME.fullmatch(f.get("name") or "") and f["name"].lower().endswith(".raw") and int(f.get("bytes") or 0) > 0 for f in files) or len({f["name"] for f in files}) != len(files):
        raise MetagenomeRefused("every raw file needs its own name, an address and a size")
    if any(f.get("sha1") and not re.fullmatch(r"[0-9a-f]{40}", f["sha1"]) for f in files):
        raise MetagenomeRefused("a checksum of the task cannot be read")
    used = [n for s in samples for n in s.get("files") or []]
    if not samples or not all(isinstance(s.get("name"), str) and s["name"] and s.get("files") for s in samples) or sorted(used) != sorted(f["name"] for f in files) or len({s["name"] for s in samples}) != len(samples):
        raise MetagenomeRefused("the task does not say which sample each file is of")
    total = sum(int(f["bytes"]) for f in files)
    ceiling = min(int(max_gb * 10**9), MAX_STUDY_BYTES, int(task.get("max_download_bytes") or MAX_STUDY_BYTES))
    if total > ceiling:
        raise MetagenomeRefused(f"the study is {total / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in [b["url"] for b in builds] + [f["url"] for f in files] + [f["url"] for m in models.values() for f in m]:
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return files, samples, settings


# ------------------------------------------------------------------------------------------------ downloads
def _ask(url, guard, session, start, end):
    """A streaming GET of some bytes of a file, following redirects only to allowed hosts."""
    for _ in range(MAX_REDIRECTS + 1):
        guard.check(url)
        response = session.get(url, headers={"User-Agent": f"spacebio-satellite/{__version__}", "Range": f"bytes={start}-{end - 1}"}, stream=True, timeout=(20, 90), allow_redirects=False)
        if response.is_redirect:
            url = requests.compat.urljoin(url, response.headers.get("Location", ""))
            response.close()
            continue
        return response
    raise MetagenomeFailed("too many redirects")


def fetch_raw(f, path, guard, session, *, sleep=time.sleep, tries=8, streams=STREAMS, part=PART):
    """A raw file to ``path`` in parts, each taken up again where it was cut. Returns what was received; refused unless size (and SHA-1, or SHA-256) match."""
    size, name = int(f["bytes"]), f["name"]
    with open(path, "wb") as fh:
        fh.truncate(size)
    stop = threading.Event()

    def one(start):
        at, end, left = start, min(start + part, size), tries
        while at < end and not stop.is_set():
            before = at
            try:
                with _ask(f["url"], guard, session, at, end) as response:
                    if response.status_code != 206 and not (response.status_code == 200 and at == 0 and end == size):
                        if response.status_code == 200 or 400 <= response.status_code < 500 and response.status_code not in (408, 429):
                            stop.set()
                            raise MetagenomeFailed(f"{name}: the archive answered {response.status_code} for a part of the file")
                        raise requests.ConnectionError(f"HTTP {response.status_code}")
                    with open(path, "r+b") as fh:
                        fh.seek(at)
                        for chunk in response.iter_content(256 * 1024):
                            chunk = chunk[:end - at]
                            fh.write(chunk)
                            at += len(chunk)
                            if at >= end:
                                break
                if at < end:
                    raise requests.ConnectionError("cut short")
            except requests.RequestException as exc:
                left = tries if at > before else left - 1                      # a part that advances may be cut as often as it likes
                if left <= 0:
                    stop.set()
                    raise MetagenomeFailed(f"{name}: the download was cut too many times ({type(exc).__name__})") from exc
                sleep(2)

    with ThreadPoolExecutor(max_workers=streams) as pool:
        for done in [pool.submit(one, start) for start in range(0, size, part)]:
            done.result()
    sha1, md5, sha256 = hashlib.sha1(), hashlib.md5(), hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            sha1.update(chunk)
            md5.update(chunk)
            sha256.update(chunk)
    if f.get("sha256") and sha256.hexdigest() != f["sha256"]:
        raise MetagenomeFailed(f"{name}: what was downloaded is not the archive's file (SHA-256 differs)")
    if f.get("sha1") and sha1.hexdigest() != f["sha1"]:
        raise MetagenomeFailed(f"{name}: what was downloaded is not the archive's file (SHA-1 differs)")
    return {"name": name, "bytes": size, "sha1": sha1.hexdigest(), "md5": md5.hexdigest()}


def _kept(folder, name, sha256, make):
    """A file kept between tasks, made by ``make(path)`` when it is not there or not whole."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    if not (os.path.isfile(path) and toolbox._sha256(path) == sha256):
        make(path + ".part")
        if toolbox._sha256(path + ".part") != sha256:
            os.remove(path + ".part")
            raise MetagenomeSetupFailed(f"{name}: checksum differs from the one the task names; nothing was used")
        os.replace(path + ".part", path)
    return path


def ensure_model(files, cache, guard, session):
    folder = os.path.join(cache, "ms2pip")
    for f in files:
        try:
            _kept(folder, f["name"], f["sha256"], lambda path, f=f: download(f["url"], path, guard, session, f["sha256"], 50 * 10**6))
        except (QuantFailed, QuantRefused) as exc:
            raise MetagenomeSetupFailed(str(exc)) from exc
    return folder


def ensure_proteome(about, cache, api):
    def make(path):
        raw = zlib.decompressobj(31)
        text = raw.decompress(api.proteome(about["key"]), MAX_FASTA_BYTES)
        if raw.unconsumed_tail:
            raise MetagenomeRefused("the proteome is larger than this program accepts")
        with open(path, "wb") as fh:
            fh.write(text)
    return _kept(os.path.join(cache, "proteomes"), f"{about['key']}-{about['sha256'][:16]}.fasta", about["sha256"], make)


# ------------------------------------------------------------------------------------------------ what a run is
FILTER = re.compile(r'value="((?:FTMS|ITMS|ASTMS|TOFMS)[^"]*)" name="filter string"')
WIDTH = re.compile(r'accession="MS:1000828" value="([\d.]+)"')
ACTIVATION = re.compile(r"@([a-z]+)\d")


def look(path):
    """What the mzML says of a run: spectra of each level, the analyser of each, the fragmentation, the half width of what was isolated."""
    levels, analysers, activations, widths = Counter(), Counter(), Counter(), []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if len(line) > 1000:                                                # the spectra themselves
                continue
            found = FILTER.search(line)
            if found:
                text = found.group(1)
                level = int((re.search(r" ms(\d) ", text) or [0, 1])[1])
                levels[level] += 1
                analysers[level, text.split(" ", 1)[0]] += 1
                if level == 2:
                    activations["+".join(sorted(set(ACTIVATION.findall(text)))) or "?"] += 1
            elif len(widths) < 20000 and (found := WIDTH.search(line)):
                widths.append(float(found.group(1)))
    return {"ms1": levels[1], "ms2": levels[2], "ms3": levels[3], "analysers": {f"ms{lv} {a}": n for (lv, a), n in sorted(analysers.items())},
            "activation": dict(activations), "isolation": sorted(widths)[len(widths) // 2] if widths else None}


def method_of(runs, label):
    """How to search the runs: ``{"fragments": "high"|"low", "model", "level"}``. Every run must be of one kind, or ``MetagenomeRefused``."""
    kinds = set()
    for name, r in runs.items():
        if not r["ms1"] or not r["ms2"]:
            raise MetagenomeRefused(f"{name}: no survey or no fragment spectra in the file")
        if (r["isolation"] or 0) > 3:
            raise MetagenomeRefused(f"{name}: windows of {2 * r['isolation']:g} m/z were isolated: data-independent acquisition, which this workflow does not read")
        if r["analysers"].get("ms1 FTMS", 0) < .9 * r["ms1"]:
            raise MetagenomeRefused(f"{name}: the survey spectra are not of high resolution")
        low = r["analysers"].get("ms2 ITMS", 0) / r["ms2"]
        way, n = max(r["activation"].items(), key=lambda x: x[1])
        if .1 < low < .9 or n < .9 * r["ms2"] or way not in ("hcd", "cid"):
            raise MetagenomeRefused(f"{name}: several kinds of fragment spectra in one run ({', '.join(sorted(r['activation']))})")
        kinds.add((low > .5, way, r["ms3"] > .3 * r["ms2"]))
    if len(kinds) != 1:
        raise MetagenomeRefused("the runs of this study were not all acquired the same way")
    low, way, ms3 = kinds.pop()
    if LABELS[label] and low and not ms3:
        raise MetagenomeRefused("the labels were read in an ion trap, which cannot tell them apart")
    return {"fragments": "low" if low else "high", "model": "TMT" if LABELS[label] and way == "hcd" else "HCD2019" if way == "hcd" else "CID", "level": 3 if ms3 else 2}


# ------------------------------------------------------------------------------------------------ the search
def search_config(fasta, runs, out, settings, method):
    label, cysteine = LABELS[settings["label"]], CYSTEINE[settings["cysteine"]]
    static = {**({"C": cysteine[0]} if cysteine else {}), **({"^": label[1], "K": label[1]} if label else {})}
    high = method["fragments"] == "high"
    return {"database": {"bucket_size": 32768 if high else 8192, "enzyme": {"missed_cleavages": 2, "min_len": 7, "max_len": 50, "c_terminal": True, **ENZYMES[settings["enzyme"]]},
                         "peptide_min_mass": 500.0, "peptide_max_mass": 5000.0, "ion_kinds": ["b", "y"], "min_ion_index": 2, "static_mods": static,
                         "variable_mods": {"M": [OXIDATION[0]], **({} if label else {"[": [ACETYL[0]]})}, "max_variable_mods": 2, "decoy_tag": DECOY, "generate_decoys": True, "fasta": fasta},
            "quant": {"tmt": label[0], "tmt_settings": {"level": method["level"], "sn": False}} if label else {"lfq": True, "lfq_settings": {"peak_scoring": "Hybrid", "integration": "Sum", "spectral_angle": 0.7, "ppm_tolerance": 5.0, "combine_charge_states": True}},
            "precursor_tol": {"ppm": [-20, 20]}, "fragment_tol": {"ppm": [-20, 20]} if high else {"da": [-0.5, 0.5]}, "precursor_charge": [2, 5], "isotope_errors": [0, 1] if label else [-1, 2],
            "deisotope": high, "chimera": False, "wide_window": False, "predict_rt": True, "min_peaks": 12, "max_peaks": 150, "min_matched_peaks": 4, "report_psms": 1, "mzml_paths": runs, "output_directory": out}


def modifications(results, settings):
    """``{Sage's way of writing a modification: its name}`` for those in its results (the masses are written as rounded there)."""
    known = [OXIDATION, ACETYL] + [m for m in (CYSTEINE[settings["cysteine"]], (LABELS[settings["label"]] or [None] * 3)[1:3]) if m and m[0]]
    out = {}
    with open(results, newline="") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            for text in re.findall(r"\[([^\]]+)\]", row["peptide"]):
                if text not in out:
                    out[text] = next((name for mass, name in known if abs(mass - float(text)) < .001), None)
    if None in out.values():
        raise MetagenomeFailed("Sage found a modification nobody asked for")
    return out


def rescore_config(named, method, models):
    high = method["fragments"] == "high"
    return {"ms2rescore": {"feature_generators": {"basic": {}, "ms2pip": {"model": method["model"], "model_dir": models}, "deeplc": {}, "ms2": {}}, "rescoring": {"train_fdr": 0.01, "model": "lda"},
                           "max_psm_rank_input": 1, "modification_mapping": named, "write_report": False, "fragmentation_model": "cidhcd", "tolerance_value": 20 if high else 0.5, "tolerance_mode": "ppm" if high else "Da"}}


def by_run(results, folder):
    """Sage's matches, one table per run: ``{run: (path, matches)}``."""
    csv.field_size_limit(2**31 - 1)
    files, count = {}, {}
    try:
        with open(results, newline="") as fh:
            head = fh.readline()
            at = head.rstrip("\r\n").split("\t").index("filename")
            for line in fh:
                run = os.path.basename(line.rstrip("\r\n").split("\t")[at]).removesuffix(".mzML")
                if run not in files:
                    files[run] = open(os.path.join(folder, run + ".tsv"), "w")
                    files[run].write(head)
                    count[run] = 0
                files[run].write(line)
                count[run] += 1
    finally:
        for f in files.values():
            f.close()
    return {run: (files[run].name, count[run]) for run in sorted(files)}


def rescore(env, results, spectra, out, config, threads, subprocess_run, home, say):
    """The features of each run from MS2Rescore, one run at a time (its memory grows with the matches), then one score for the whole study."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows", "proteome_rescore.py")
    tables, runs = [], by_run(results, out)
    for i, (run, (path, matches)) in enumerate(runs.items(), 1):
        say(f"MS2Rescore: run {i} of {len(runs)}, {matches:,} matches…")
        root = os.path.join(out, run)
        try:
            _tool(env, "ms2rescore", ["-c", config, "-p", path, "-t", "sage", "-s", spectra, "-o", root + ".features", "-n", str(threads), "--disable-update-check"], subprocess_run, home)
        except MetagenomeFailed:
            if matches >= FEW_MATCHES:
                raise
            say(f"run {i} has too few matches to compare with predictions: it is left out")
        else:
            tables.append(root + ".features.tsv")
        for used in (path, os.path.join(spectra, run + ".mzML")):                # Sage has already measured the peptides: the spectra are not needed again
            if os.path.exists(used):
                os.remove(used)
    if not tables:
        raise MetagenomeFailed("no run has enough matches")
    settings, answer = os.path.join(out, "score.json"), os.path.join(out, "rescored.psms.tsv")
    with open(settings, "w") as fh:
        json.dump({"features": tables, "threads": min(threads, 4)}, fh)
    _tool(env, "python", ["-I", script, settings, answer], subprocess_run, home)
    return answer


def _tool(env, name, args, subprocess_run, home):
    """Run a program of a toolbox. ``home`` is the task's own folder: what a program keeps for itself goes away with it."""
    done = subprocess_run([os.path.join(env, "bin", name), *args], capture_output=True, text=True, env={**tool_env(env), "HOME": home, "MPLCONFIGDIR": home}, cwd=home)
    if done.returncode:
        raise MetagenomeFailed(f"{name} failed: {(done.stderr or done.stdout or '').strip()[-300:]}")
    return done


def convert(env, raw, folder, subprocess_run, home):
    said = _tool(env, "ThermoRawFileParser", ["-i", raw, "-o", folder, "-f", "1", "-l", "3"], subprocess_run, home)
    path = os.path.join(folder, os.path.splitext(os.path.basename(raw))[0] + ".mzML")
    whole = False
    if os.path.isfile(path):
        with open(path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(path) - 200))
            whole = b"mzML>" in fh.read()
    if not whole:
        raise MetagenomeFailed(f"the raw file could not be read: {((said.stdout or '') + (said.stderr or '')).strip()[-200:]}")
    return path


def summary(body):
    t = body.get("totals") or {}
    return f"{t.get('psms', 0):,} spectra, {t.get('peptides', 0):,} peptides, {t.get('proteins', 0):,} proteins in {len(body.get('files') or [])} runs"


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "database", "files", "method", "runs", "totals", "table", "table_sha256", "versions", "seconds",
    "cpu_seconds"}``; ``table`` is the compressed JSON of ``proteome_table.py``."""
    files, samples, settings = check(task, max_gb)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    started = clock()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    if needs_rosetta():
        raise MetagenomeSetupFailed("Thermo's library needs Rosetta on this Mac (softwareupdate --install-rosetta)")
    sizes = [int(f["bytes"]) for f in files]
    needed = 0.9 * sum(sizes) + max(sizes) + SPARE_BYTES                         # an mzML takes about two thirds of its raw file; one raw file at a time
    free = shutil.disk_usage(workdir or tempfile.gettempdir()).free
    if free < needed:
        raise MetagenomeRefused(f"this study needs {needed / 1e9:.0f} GB of free disk while it works; there are {free / 1e9:.0f} GB")
    try:
        env, reader = (ensure_toolbox(task[k], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say) for k in ("toolbox", "reader"))
    except toolbox.ToolboxError as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    fasta = ensure_proteome(task["proteome"], cache, api)
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-proteome-") as tmp:
        home, spectra, out = (os.path.join(tmp, n) for n in ("home", "spectra", "out"))
        for folder in (home, spectra, out):
            os.makedirs(folder)
        sent, seen, stem_of, paths = [], {}, {}, []
        for i, f in enumerate(files, 1):
            stem = stem_of[f["name"]] = f"r{i:03d}"                              # no name of the archive reaches a program
            raw = os.path.join(tmp, stem + ".raw")
            say(f"{f['name']}: file {i} of {len(files)}, {int(f['bytes']) / 1e9:.2f} GB…")
            sent.append(fetch_raw(f, raw, guard, session, sleep=sleep))
            paths.append(convert(reader, raw, spectra, subprocess_run, home))
            os.remove(raw)
            seen[f["name"]] = look(paths[-1])
            method_of({f["name"]: seen[f["name"]]}, settings["label"])          # better known at the first file than after the last
        method = method_of(seen, settings["label"])
        models = ensure_model(task["models"][method["model"]], cache, guard, session)
        config = os.path.join(tmp, "sage.json")
        with open(config, "w") as fh:
            json.dump(search_config(fasta, paths, out, settings, method), fh)
        say(f"Sage: searching {len(paths)} runs…")
        _tool(env, "sage", [config, "--batch-size", str(min(2, max(1, threads // 4))), "--disable-telemetry-i-dont-want-to-improve-sage"], subprocess_run, home)
        results = os.path.join(out, "results.sage.tsv")
        named = modifications(results, settings)
        config = os.path.join(tmp, "rescore.json")
        with open(config, "w") as fh:
            json.dump(rescore_config(named, method, models), fh)
        say("MS2Rescore: comparing the matches with predicted spectra and retention times…")
        rescored = rescore(env, results, spectra, out, config, threads, subprocess_run, home, say)
        label = LABELS[settings["label"]]
        config, answer = os.path.join(tmp, "table.json"), os.path.join(tmp, "proteins.json")
        with open(config, "w") as fh:
            json.dump({"decoy": DECOY, "contaminant": CONTAMINANT, "matches": results, "rescored": rescored, "areas": os.path.join(out, "tmt.tsv" if label else "lfq.tsv"),
                       "quantity": "tmt" if label else "lfq", "channels": list(CHANNELS[:label[3]]) if label else [], "samples": [{"name": s["name"], "files": [stem_of[n] for n in s["files"]]} for s in samples]}, fh)
        say("joining the peptides into proteins…")
        _tool(env, "python", ["-I", os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows", "proteome_table.py"), config, answer], subprocess_run, home)
        with open(answer) as fh:
            table = json.load(fh)
    named_runs = {n: {**seen[n], **table["runs"].get(stem, {})} for n, stem in stem_of.items()}
    raw = json.dumps({k: table[k] for k in ("columns", "proteins")}, sort_keys=True, separators=(",", ":")).encode()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "database": task["proteome"]["key"], "files": sent, "method": method, "runs": named_runs, "totals": table["totals"], "contaminants": table["contaminant_share"],
            "table": base64.b64encode(zlib.compress(raw, 6)).decode(), "table_sha256": hashlib.sha256(raw).hexdigest(), "versions": [*(f"{k} {v}" for k, v in TOOLS.items()), f"proteome {task['proteome']['key']}"],
            "seconds": round(clock() - started, 1), "cpu_seconds": round((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime), 1)}
