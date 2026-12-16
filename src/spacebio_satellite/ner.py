"""Entities of papers (task kind ``ner/1``): the genes, species, drugs and diseases written in public paper abstracts.

The core lends a handful of papers (id, title, abstract) and names the biomedical models to read them with: four PubMedBERT "BENT" models and
three BioBERT models, one or more per entity type. This program only runs the models it knows, at the revisions it knows (``MODELS``): a task
that names another one is refused, so the core can never make your computer download something else. The models (about 400 to 800 MB each)
are downloaded from Hugging Face the first time and kept in its usual cache. ``ner_engine.py`` is the same file the core uses, so both read a
paper the same way; the core reads a sample again before saving anything.

It needs PyTorch and transformers, which are big, so they are an optional extra:

    pip install "spacebio-satellite[entities]"

What leaves your computer: the mentions found in each paper (its text and the models' scores), how long it took and the processor time used.
The texts came from SpaceBio.
"""
from __future__ import annotations

import importlib.util
import time

from . import ner_engine

KIND = "ner/1"
MODELS = {                       # name: the only revision this program loads (the core pins the same ones)
    "pruas/BENT-PubMedBERT-NER-Gene": "cec1a0711f23fa1c8198bb34bd1af2eff1d0fdfe",
    "pruas/BENT-PubMedBERT-NER-Disease": "e70d6a5b1bd797b38092b0f2e4707ec36db9de59",
    "pruas/BENT-PubMedBERT-NER-Chemical": "65b5c4c4a0670573cf6788fcb051104576361703",
    "pruas/BENT-PubMedBERT-NER-Organism": "50b35542f88965d30f2c05334429d693c242915a",
    "alvaroalon2/biobert_genetic_ner": "cff33626c1a024906f2b3bed593d0c8840c36384",
    "alvaroalon2/biobert_diseases_ner": "0a4ed7dd4fd3e6db7229e5b801b70eefcb253759",
    "alvaroalon2/biobert_chemical_ner": "b57181cea10a3943c35cf31bb375ff9217886730",
}
MAX_ITEMS = 128
MAX_TEXT = 20_000
INSTALL_HINT = 'install the extra: pip install "spacebio-satellite[entities]" (PyTorch and transformers, about 2 GB, then about 3 to 6 GB of models)'


class NerRefused(Exception):
    """The task asked for something this program will not do (another model or revision, too many papers)."""


class NerFailed(Exception):
    """The models could not run here (not installed, out of memory...)."""


def installed() -> bool:
    return importlib.util.find_spec("transformers") is not None and importlib.util.find_spec("torch") is not None


_loaded: dict = {}


def _device(gpu):
    return gpu if gpu in ("mps", "cuda") else "cpu"


def load(name: str, revision: str, gpu=None, threads=None):
    """One token-classification pipeline, loaded once per run."""
    key = (name, revision, _device(gpu))
    if key not in _loaded:
        try:
            import torch
            from transformers import pipeline
        except ImportError as exc:
            raise NerFailed(f"this computer cannot read entities: {INSTALL_HINT}") from exc
        if threads:
            torch.set_num_threads(max(1, int(threads)))
        device = {"cuda": 0, "mps": "mps"}.get(_device(gpu), "cpu")
        try:
            _loaded[key] = pipeline("token-classification", model=name, revision=revision, aggregation_strategy="none", device=device)
        except Exception as exc:                                       # noqa: BLE001 - a download or a device problem
            if _device(gpu) != "cpu":
                return load(name, revision, None, threads)             # graphics acceleration failed: the processor still works
            raise NerFailed(f"the model {name} could not be loaded: {exc}") from exc
    return _loaded[key]


def check(task):
    """``(models by kind, min_score, chunk_chars, items)`` of a task, or ``NerRefused``."""
    by_kind = task.get("models")
    if not isinstance(by_kind, dict) or not by_kind:
        raise NerRefused("the task names no models")
    clean = {}
    for kind, entries in by_kind.items():
        if kind not in ner_engine.KINDS or not isinstance(entries, list):
            raise NerRefused(f"unknown entity type {kind!r}")
        for entry in entries:
            name, revision = (entry.get("name"), entry.get("revision")) if isinstance(entry, dict) else (None, None)
            if MODELS.get(name) != revision:
                raise NerRefused(f"this program only runs its pinned models; {name}@{str(revision)[:8]} is not one of them")
        clean[kind] = [(e["name"], e["revision"]) for e in entries]
    engine = task.get("engine") or {}
    min_score, chunk_chars = engine.get("min_score", 0.5), engine.get("chunk_chars", 1200)
    if not isinstance(min_score, (int, float)) or not 0 < min_score < 1 or not isinstance(chunk_chars, int) or not 200 <= chunk_chars <= 5000:
        raise NerRefused("odd engine settings")
    items = task.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
        raise NerRefused(f"an entities task must hold 1 to {MAX_ITEMS} papers")
    papers = []
    for item in items:
        if not isinstance(item, dict) or item.get("id") in (None, "") or not isinstance(item.get("abstract"), str):
            raise NerRefused("every paper needs an id and an abstract")
        papers.append({"id": str(item["id"]), "title": str(item.get("title") or "")[:MAX_TEXT], "abstract": item["abstract"][:MAX_TEXT]})
    return clean, float(min_score), chunk_chars, papers


def run(task, *, gpu=None, threads=None, clock=time.monotonic, cpu_clock=time.process_time, loader=None):
    """The body to send back: ``{"results": [{"id", "entities"}], "models": {name: revision}, "seconds", "cpu_seconds"}``."""
    by_kind, min_score, chunk_chars, papers = check(task)
    started, cpu_before = clock(), cpu_clock()
    loader = loader or load
    pipes = {kind: [(name, loader(name, revision, gpu, threads)) for name, revision in entries] for kind, entries in by_kind.items()}
    results = []
    try:
        for paper in papers:
            results.append({"id": paper["id"], "entities": ner_engine.find(paper["title"], paper["abstract"], pipes, min_score, chunk_chars)})
    except Exception as exc:                                           # noqa: BLE001 - out of memory and the like
        raise NerFailed(f"the models failed: {exc}") from exc
    return {"results": results, "models": {name: rev for entries in by_kind.values() for name, rev in entries},
            "seconds": round(clock() - started, 2), "cpu_seconds": round(max(0.0, cpu_clock() - cpu_before), 2)}
