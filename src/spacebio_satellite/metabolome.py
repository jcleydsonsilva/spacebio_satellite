"""Metabolomics by liquid chromatography and mass spectrometry (task kind ``metabolome/1``): from the files of one study to a table of its features.

MetaboLights keeps the instrument's files of studies whose tables of metabolites cannot be compared. A task is one whole study: the features are linked, and
measured, over all its runs. This program:

1. installs a toolbox once with micromamba (kept): OpenMS and matchms (``metabolome-1``) and, only for Thermo raw files, ThermoRawFileParser (``thermoraw-1``,
   the one of ``proteome/1``);
2. downloads MassBank's library of fragment spectra from its release at GitHub (143 MB, checked by SHA-256; kept);
3. takes the files one at a time: downloads each in parts, checks its size and the SHA-256 MetaboLights gives, and turns a raw file into mzML;
4. finds the features of every run, links them over the runs, measures each in every run, joins the ions of one compound and compares the fragment
   spectra with MassBank's (``workflows/metabolome_table.py``).

It sends the table of features (m/z, retention time, area in every run, ion, the MassBank spectrum it agrees with) and the numbers of every run. No spectrum is
sent; everything downloaded for the task is deleted. Normalisation and the comparisons between groups are the core's work. Off unless you turn it on
(``run --metabolomics``). macOS 14 or later and Linux on x86 (and WSL).

ThermoRawFileParser reads the files with Thermo Fisher's RawFileReader library: "RawFileReader reading tool. Copyright (c) 2016 by Thermo Fisher
Scientific, Inc. All rights reserved." It comes with the package from bioconda, under Thermo's own licence; SpaceBio does not distribute it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import zlib

import requests

from . import __version__, toolbox
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .metagenome import MetagenomeRefused, MetagenomeSetupFailed
from .proteome import _kept, _tool, convert, fetch_raw, needs_rosetta
from .quant import QuantFailed, QuantRefused, download
from .unix import resource

KIND = "metabolome/1"
WORKFLOW = "metabolome/1"
TOOLS = {"openms": "3.6.0", "matchms": "1.0.0", "massbank": "2026.11", "thermorawfileparser": "2.0.0.dev", "table": "1"}
MODES = ("positive", "negative")
SPARE_BYTES = 3 * 10**9          # beside the spectra: the peaks of every run and room for the computer
DEFAULT_MAX_GB = 20.0
MAX_STUDY_BYTES = 100 * 10**9
MAX_LIBRARY_BYTES = 500 * 10**6
NAME = re.compile(r"[A-Za-z0-9][\w.()+ /-]{0,199}")
WORKERS = 4                      # runs read at the same time (about 0.5 GB each)


def supported() -> bool:
    """OpenMS has builds for Linux on x86 and for macOS 14 or later."""
    key = toolbox.platform_key()
    if key == "linux-64":
        return True
    return key in ("osx-arm64", "osx-64") and int((platform.mac_ver()[0] or "0").split(".")[0]) >= 14


# ------------------------------------------------------------------------------------------------ the task
def check(task, max_gb=DEFAULT_MAX_GB):
    """``(files, samples, settings)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise MetagenomeRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    if (task.get("tools") or {}) != TOOLS:
        raise MetagenomeRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
    files, samples, settings = task.get("files") or [], task.get("samples") or [], task.get("settings") or {}
    if not files or not all(f.get("url") and NAME.fullmatch(f.get("name") or "") and f["name"].lower().endswith((".mzml", ".raw")) and int(f.get("bytes") or 0) > 0
                            and re.fullmatch(r"[0-9a-f]{64}", f.get("sha256") or "") for f in files) or len({f["name"] for f in files}) != len(files):
        raise MetagenomeRefused("every file needs its own name, an address, a size and a checksum")
    if len(samples) < 2 or not all(isinstance(s, str) and s for s in samples) or len(set(samples)) != len(samples):
        raise MetagenomeRefused("the task does not name its samples")
    runs = [(f.get("sample"), m) for f in files for m in f.get("modes") or [None]]
    if not all(s in samples and m in MODES for s, m in runs) or len(set(runs)) != len(runs) or any({s for s, m in runs if m == mode} not in (set(), set(samples)) for mode in MODES):
        raise MetagenomeRefused("the task does not say which sample and ion mode each file is of, once for every sample")
    if not isinstance(settings.get("ppm"), (int, float)) or not 1 <= settings["ppm"] <= 30 or not isinstance(settings.get("min_runs"), int) or not 1 <= settings["min_runs"] <= len(samples):
        raise MetagenomeRefused("the task's settings are not ones this program runs")
    known = task.get("library") or {}
    if not re.fullmatch(r"[\w.-]+\.msp", known.get("name") or "") or not known.get("url") or not re.fullmatch(r"[0-9a-f]{64}", known.get("sha256") or ""):
        raise MetagenomeRefused("the task names no library of spectra (or one without checksum)")
    try:
        builds = [toolbox.check(task.get("toolbox"))] + ([toolbox.check(task.get("reader"))] if raw_files(files) else [])
    except toolbox.ToolboxError as exc:
        raise MetagenomeRefused(str(exc)) from exc
    total = sum(int(f["bytes"]) for f in files)
    ceiling = min(int(max_gb * 10**9), MAX_STUDY_BYTES, int(task.get("max_download_bytes") or MAX_STUDY_BYTES))
    if total > ceiling:
        raise MetagenomeRefused(f"the study is {total / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in [b["url"] for b in builds] + [f["url"] for f in files] + [known["url"]]:
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return files, samples, settings


def raw_files(files):
    return [f for f in files if f["name"].lower().endswith(".raw")]


def summary(body):
    t = body.get("totals") or {}
    return f"{sum(x.get('features', 0) for x in t.values()):,} features, {sum(x.get('identified', 0) for x in t.values()):,} with a MassBank spectrum, in {len(body.get('files') or [])} files"


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "files", "runs", "totals", "table", "table_sha256", "versions", "seconds", "cpu_seconds"}``;
    ``table`` is the compressed JSON of ``metabolome_table.py``."""
    files, samples, settings = check(task, max_gb)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    threads = max(1, int(threads or 1))
    started = clock()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    raw = raw_files(files)
    if raw and needs_rosetta():
        raise MetagenomeSetupFailed("Thermo's library needs Rosetta on this Mac (softwareupdate --install-rosetta)")
    needed = 1.5 * sum(int(f["bytes"]) for f in files) + max([int(f["bytes"]) for f in raw], default=0) + SPARE_BYTES
    free = shutil.disk_usage(workdir or tempfile.gettempdir()).free
    if free < needed:
        raise MetagenomeRefused(f"this study needs {needed / 1e9:.0f} GB of free disk while it works; there are {free / 1e9:.0f} GB")
    try:
        env, reader = (ensure_toolbox(task[k], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say) if k == "toolbox" or raw else None
                       for k in ("toolbox", "reader"))
    except toolbox.ToolboxError as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    known = task["library"]
    try:
        massbank = _kept(os.path.join(cache, "massbank"), known["name"], known["sha256"], lambda path: download(known["url"], path, guard, session, known["sha256"], MAX_LIBRARY_BYTES))
    except (QuantFailed, QuantRefused) as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-metabolome-") as tmp:
        home, spectra, work = (os.path.join(tmp, n) for n in ("home", "spectra", "work"))
        for folder in (home, spectra, work):
            os.makedirs(folder)
        sent, at = [], {}
        for i, f in enumerate(files, 1):
            stem = f"r{i:03d}"                                                  # no name of the archive reaches a program
            is_raw = f["name"].lower().endswith(".raw")
            path = os.path.join(tmp if is_raw else spectra, stem + (".raw" if is_raw else ".mzML"))
            say(f"{f['name']}: file {i} of {len(files)}, {int(f['bytes']) / 1e6:.0f} MB…")
            fetch_raw(f, path, guard, session, sleep=sleep, streams=2)
            sent.append({"name": f["name"], "bytes": int(f["bytes"]), "sha256": f["sha256"]})
            if is_raw:
                source, path = path, convert(reader, path, spectra, subprocess_run, home)
                os.remove(source)
            for mode in f["modes"]:
                at[f["sample"], mode] = path
        config, answer = os.path.join(tmp, "table.json"), os.path.join(tmp, "features.json")
        with open(config, "w") as fh:
            json.dump({"folder": work, "ppm": settings["ppm"], "min_runs": settings["min_runs"], "threads": min(threads, WORKERS), "massbank": massbank,
                       "modes": {m: [[s, at[s, m]] for s in samples] for m in MODES if (samples[0], m) in at}}, fh)
        say(f"OpenMS: finding and measuring the features of {len(at)} runs…")
        _tool(env, "python", ["-I", os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows", "metabolome_table.py"), config, answer], subprocess_run, home)
        with open(answer) as fh:
            table = json.load(fh)
    text = json.dumps({"modes": table["modes"]}, sort_keys=True, separators=(",", ":")).encode()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "files": sent, "runs": table["runs"], "totals": table["totals"], "table": base64.b64encode(zlib.compress(text, 6)).decode(),
            "table_sha256": hashlib.sha256(text).hexdigest(), "versions": [f"spacebio-satellite {__version__}", *(f"{k} {v}" for k, v in TOOLS.items() if raw or k != "thermorawfileparser")],
            "seconds": round(clock() - started, 1), "cpu_seconds": round((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime), 1)}
