"""Meaning-search vectors (task kind ``embed/1``): turn the abstracts of public papers into the numbers SpaceBio's semantic search reads.

The core lends a handful of papers (an id and the public text of each) and names the model. This program only runs the model it knows,
at the revision it knows (``MODELS``): a task that names another one is refused, so the core can never make your computer download
something else. The model (about 420 MB) is downloaded from Hugging Face the first time and kept in its usual cache.

It needs PyTorch and sentence-transformers, which are big, so they are an optional extra:

    pipx install "spacebio-satellite[vectors] @ git+https://github.com/jcleydsonsilva/spacebio_satellite"
    pip install "spacebio-satellite[vectors]"

What leaves your computer: the vectors (768 numbers per paper), how long it took and the processor time used. The texts came from SpaceBio.
"""
from __future__ import annotations

import importlib.util
import math
import time

KIND = "embed/1"
MODELS = {"pritamdeka/S-BioBert-snli-multinli-stsb": "21e0a553d5ef08802bacbd8331dfb93b5299c151"}     # name: the only revision this program loads
MAX_ITEMS = 256
MAX_TEXT = 20_000
INSTALL_HINT = 'install the extra: pip install "spacebio-satellite[vectors]" (PyTorch and sentence-transformers, about 2 GB)'


class VectorsRefused(Exception):
    """The task asked for something this program will not do (another model, too many papers)."""


class VectorsFailed(Exception):
    """The model could not run here (not installed, out of memory...)."""


def installed() -> bool:
    """True when sentence-transformers can be imported (without importing it: that alone takes seconds)."""
    return importlib.util.find_spec("sentence_transformers") is not None


_loaded: dict = {}


def _device(gpu: str | None) -> str:
    return gpu if gpu in ("mps", "cuda") else "cpu"


def load(name: str, revision: str, gpu: str | None = None, threads: int | None = None):
    """The model, loaded once per run."""
    key = (name, revision, _device(gpu))
    if key not in _loaded:
        try:
            import torch
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise VectorsFailed(f"this computer cannot compute vectors: {INSTALL_HINT}") from exc
        if threads:
            torch.set_num_threads(max(1, int(threads)))
        try:
            _loaded[key] = SentenceTransformer(name, revision=revision, device=_device(gpu))
        except Exception as exc:                                       # noqa: BLE001 - a download or a device problem
            if _device(gpu) != "cpu":
                return load(name, revision, None, threads)             # graphics acceleration failed: the processor still works
            raise VectorsFailed(f"the model could not be loaded: {exc}") from exc
    return _loaded[key]


def check(task) -> tuple[str, str, list]:
    """``(name, revision, items)`` of a task, or ``VectorsRefused``."""
    model = task.get("model") or {}
    name, revision = model.get("name"), model.get("revision")
    if MODELS.get(name) != revision:
        raise VectorsRefused(f"this program only runs {', '.join(f'{n}@{r[:8]}' for n, r in MODELS.items())}, not {name}@{str(revision)[:8]}")
    items = task.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
        raise VectorsRefused(f"a vectors task must hold 1 to {MAX_ITEMS} papers")
    clean = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or item.get("id") in (None, ""):
            raise VectorsRefused("every paper needs an id and a text")
        clean.append({"id": item["id"], "text": item["text"][:MAX_TEXT]})
    return name, revision, clean


def run(task, *, gpu=None, threads=None, clock=time.monotonic, cpu_clock=time.process_time, loader=None):
    """The body to send back: ``{"vectors": [{"id", "vector"}], "model", "revision", "seconds", "cpu_seconds"}``."""
    name, revision, items = check(task)
    started, cpu_before = clock(), cpu_clock()
    model = (loader or load)(name, revision, gpu, threads)
    try:
        encoded = model.encode([i["text"] for i in items], normalize_embeddings=True, convert_to_numpy=True, batch_size=16, show_progress_bar=False)
    except Exception as exc:                                           # noqa: BLE001 - out of memory and the like
        raise VectorsFailed(f"the model failed: {exc}") from exc
    vectors = []
    for item, vec in zip(items, encoded):
        values = [float(v) for v in vec]
        if not all(math.isfinite(v) for v in values):
            raise VectorsFailed("the model produced a number that is not finite")
        vectors.append({"id": item["id"], "vector": [round(v, 7) for v in values]})
    return {"vectors": vectors, "model": name, "revision": revision, "seconds": round(clock() - started, 2), "cpu_seconds": round(max(0.0, cpu_clock() - cpu_before), 2)}
