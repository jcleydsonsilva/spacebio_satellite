"""Single-cell RNA-seq (task kind ``singlecell/1``): from the count matrices of one study to its cell types.

Authors of single-cell studies publish the table of molecules per gene and cell, on NCBI's GEO or NASA's OSDR, and seldom which cell is what. A task is one study, or one tissue
of a study that has many: the cells of all its samples are read together. This program:

1. installs a toolbox once with micromamba (kept): scanpy (``singlecell-1``);
2. downloads the matrix of every sample (their sizes are checked; the archives publish no checksum, so what was read is told to SpaceBio, which compares two computers);
3. leaves out empty droplets, damaged cells, doublets and the free RNA, groups the cells, names each group from the marker genes that came with the task, draws the maps and adds up the
   molecules of each cell type in each sample (``workflows/singlecell/engine.py``, the file SpaceBio's core uses too).

It sends the groups, their types, the points of the maps and those sums. No matrix is sent; everything downloaded for the task is deleted. The comparisons between the groups of the
study are the core's work: the program is not told what the samples are. Off unless you turn it on (``run --single-cell``). macOS and Linux (and WSL).
"""
from __future__ import annotations

import base64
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

from . import __version__, toolbox
from .errors import HostNotAllowed
from .fetcher import HostGuard
from .metagenome import MetagenomeRefused, MetagenomeSetupFailed
from .proteome import _tool, fetch_raw
from .unix import resource

KIND = "singlecell/1"
WORKFLOW = "singlecell/1"
TOOLS = {"scanpy": "1.10.4", "anndata": "0.10.9", "engine": "2"}
LAYOUTS = ({"h5"}, {"matrix", "features", "barcodes"}, {"zip"})       # what a sample's files may be
DEFAULT_MAX_GB = 5.0
MAX_STUDY_BYTES = 60 * 10**9
SPARE_BYTES = 2 * 10**9
MAX_SAMPLES = 200
MAX_THREADS = 8                  # more does not make it faster


def supported() -> bool:
    return toolbox.supported()


def check(task, max_gb=DEFAULT_MAX_GB):
    """``({sample: {role: file}}, marker genes)`` of a task this program accepts, or raise ``MetagenomeRefused``."""
    if task.get("workflow") != WORKFLOW:
        raise MetagenomeRefused(f"this program runs only its own workflow ({WORKFLOW}), not {task.get('workflow')!r}")
    if (task.get("tools") or {}) != TOOLS:
        raise MetagenomeRefused("this program runs " + ", ".join(f"{k} {v}" for k, v in TOOLS.items()) + ", not what the task names")
    try:
        build = toolbox.check(task.get("toolbox"))
    except toolbox.ToolboxError as exc:
        raise MetagenomeRefused(str(exc)) from exc
    files, samples = task.get("files") or [], {}
    for f in files:
        if not f.get("url") or not f.get("name") or int(f.get("bytes") or 0) <= 0 or not isinstance(f.get("sample"), str) or not f["sample"] or f.get("role") in samples.setdefault(f["sample"], {}):
            raise MetagenomeRefused("every file needs a name, an address, a size, its sample and its part")
        samples[f["sample"]][f["role"]] = f
    if not 0 < len(samples) <= MAX_SAMPLES or not all(set(roles) in LAYOUTS for roles in samples.values()):
        raise MetagenomeRefused("a sample needs one whole count matrix")
    sets = (task.get("settings") or {}).get("markers")
    if not isinstance(sets, dict) or not all(isinstance(t, str) and isinstance(genes, list) and all(isinstance(g, str) and re.fullmatch(r"[\w.-]{1,40}", g) for g in genes) for t, genes in sets.items()):
        raise MetagenomeRefused("the task's marker genes cannot be read")
    total = sum(int(f["bytes"]) for f in files)
    ceiling = min(int(max_gb * 10**9), MAX_STUDY_BYTES, int(task.get("max_download_bytes") or MAX_STUDY_BYTES))
    if total > ceiling:
        raise MetagenomeRefused(f"the study is {total / 1e9:.1f} GB, over your {ceiling / 1e9:.1f} GB limit")
    guard = HostGuard(task.get("allowed_hosts") or [])
    try:
        for url in [build["url"]] + [f["url"] for f in files]:
            guard.check(url)
    except HostNotAllowed as exc:
        raise MetagenomeRefused(str(exc)) from exc
    return samples, sets


def summary(body):
    return f"{body.get('cells', 0):,} cells in {body.get('types', 0)} types, from {len(body.get('notes') or {})} samples"


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(task, *, cache, api=None, threads=None, max_gb=DEFAULT_MAX_GB, clock=time.monotonic, session=None, workdir=None,
        subprocess_run=subprocess.run, ensure_toolbox=toolbox.ensure, say=lambda text: None, sleep=time.sleep):
    """The body to send back: ``{"workflow", "tools", "files", "notes", "cells", "types", "found", "found_sha256", "versions", "seconds", "cpu_seconds"}``;
    ``found`` is the compressed JSON of ``engine.run``."""
    samples, sets = check(task, max_gb)
    guard = HostGuard(task.get("allowed_hosts") or [])
    session = session or requests.Session()
    started, before = clock(), resource.getrusage(resource.RUSAGE_CHILDREN)
    needed = sum(int(f["bytes"]) for f in task["files"]) + SPARE_BYTES
    free = shutil.disk_usage(workdir or tempfile.gettempdir()).free
    if free < needed:
        raise MetagenomeRefused(f"this study needs {needed / 1e9:.0f} GB of free disk while it works; there are {free / 1e9:.0f} GB")
    try:
        env = ensure_toolbox(task["toolbox"], api=api, cache=os.path.join(cache, "toolbox"), session=session, allowed_hosts=task.get("allowed_hosts") or [], say=say)
    except toolbox.ToolboxError as exc:
        raise MetagenomeSetupFailed(str(exc)) from exc
    with tempfile.TemporaryDirectory(dir=workdir, prefix="spacebio-singlecell-") as tmp:
        home, matrices = os.path.join(tmp, "home"), os.path.join(tmp, "matrices")
        for folder in (home, matrices):
            os.makedirs(folder)
        sent, at = [], {name: {} for name in samples}
        say(f"downloading the matrices of {len(samples)} samples…")
        for i, f in enumerate(task["files"]):
            path = os.path.join(matrices, f"m{i:04d}")                         # no name of the archive reaches a program
            fetch_raw(f, path, guard, session, sleep=sleep, streams=2)
            sent.append({"name": f["name"], "bytes": int(f["bytes"]), "sha256": _sha256(path)})
            at[f["sample"]][f["role"]] = path
        config, answer = os.path.join(tmp, "task.json"), os.path.join(tmp, "answer.json")
        with open(config, "w") as fh:
            json.dump({"samples": [{"name": n, "files": paths} for n, paths in at.items()], "sets": sets, "threads": max(1, min(int(threads or 1), MAX_THREADS))}, fh)
        say("scanpy: grouping the cells and naming their types…")
        _tool(env, "python", ["-I", os.path.join(os.path.dirname(os.path.abspath(__file__)), "workflows", "singlecell_cells.py"), config, answer], subprocess_run, home)
        with open(answer) as fh:
            made = json.load(fh)
    if made["tools"] != TOOLS:
        raise MetagenomeSetupFailed("the toolbox does not have the versions the task names")
    found = made["found"]
    text = json.dumps(found, sort_keys=True, separators=(",", ":")).encode()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"workflow": WORKFLOW, "tools": dict(TOOLS), "files": sent, "notes": made["notes"], "cells": found["cells"], "types": len(found["types"]),
            "found": base64.b64encode(zlib.compress(text, 6)).decode(), "found_sha256": hashlib.sha256(text).hexdigest(),
            "versions": [f"spacebio-satellite {__version__}", *(f"{k} {v}" for k, v in TOOLS.items())],
            "seconds": round(clock() - started, 1), "cpu_seconds": round((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime), 1)}
