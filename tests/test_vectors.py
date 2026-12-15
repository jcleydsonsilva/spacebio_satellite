"""embed/1: meaning-search vectors on this computer (vectors.py) and in the work loop."""
import math

import pytest

from spacebio_satellite import vectors
from spacebio_satellite.runner import RunOptions
from tests.test_runner import Rig

NAME, REV = next(iter(vectors.MODELS.items()))


def task(items=None, name=NAME, revision=REV):
    return {"id": 7, "kind": "embed/1", "model": {"name": name, "revision": revision, "dim": 768, "normalize": True},
            "items": items if items is not None else [{"id": "10.1/a", "text": "Bone loss in microgravity."}, {"id": "10.1/b", "text": "Plants on the ISS."}]}


class FakeModel:
    def __init__(self):
        self.calls = []

    def encode(self, texts, **kw):
        self.calls.append((list(texts), kw))
        out = []
        for n, _ in enumerate(texts):
            raw = [math.cos(n + i) for i in range(768)]
            norm = math.sqrt(sum(v * v for v in raw))
            out.append([v / norm for v in raw])
        return out


def loader_of(model, seen=None):
    def load(name, revision, gpu, threads):
        if seen is not None:
            seen.append((name, revision, gpu, threads))
        return model
    return load


def test_computes_normalised_vectors_for_every_paper():
    model, seen = FakeModel(), []
    body = vectors.run(task(), gpu="mps", threads=3, loader=loader_of(model, seen))
    assert [v["id"] for v in body["vectors"]] == ["10.1/a", "10.1/b"]
    assert len(body["vectors"][0]["vector"]) == 768
    assert abs(math.sqrt(sum(x * x for x in body["vectors"][0]["vector"])) - 1) < 1e-4
    assert (body["model"], body["revision"]) == (NAME, REV)
    assert seen == [(NAME, REV, "mps", 3)]
    assert model.calls[0][1]["normalize_embeddings"] is True


def test_refuses_another_model_or_revision_so_the_core_cannot_make_it_download_anything_else():
    with pytest.raises(vectors.VectorsRefused):
        vectors.run(task(name="evil/model", revision=REV), loader=loader_of(FakeModel()))
    with pytest.raises(vectors.VectorsRefused):
        vectors.run(task(revision="main"), loader=loader_of(FakeModel()))


def test_refuses_odd_tasks():
    for items in ([], [{"id": "x"}], [{"text": "no id"}], [{"id": str(i), "text": "t"} for i in range(vectors.MAX_ITEMS + 1)]):
        with pytest.raises(vectors.VectorsRefused):
            vectors.run(task(items), loader=loader_of(FakeModel()))


def test_long_texts_are_cut():
    model = FakeModel()
    vectors.run(task([{"id": "x", "text": "a" * (vectors.MAX_TEXT + 500)}]), loader=loader_of(model))
    assert len(model.calls[0][0][0]) == vectors.MAX_TEXT


def test_without_the_extra_it_says_how_to_install(monkeypatch):
    monkeypatch.setattr(vectors.importlib.util, "find_spec", lambda name: None)
    assert vectors.installed() is False
    import builtins
    real = builtins.__import__

    def no_torch(name, *a, **kw):
        if name in ("torch", "sentence_transformers"):
            raise ImportError(name)
        return real(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", no_torch)
    vectors._loaded.clear()
    with pytest.raises(vectors.VectorsFailed, match=r"spacebio-satellite\[vectors\]"):
        vectors.load(NAME, REV)


# ---------------------------------------------------------------------------------------------------- in the work loop
@pytest.fixture
def rig(core, token, tmp_path, fake_time, monkeypatch):
    monkeypatch.setattr(vectors, "load", loader_of(FakeModel()))
    return Rig(core, token, tmp_path, fake_time)


def test_the_loop_offers_embed_and_sends_the_vectors(rig, core):
    core.add_vectors([{"id": "10.1/a", "text": "Bone loss."}, {"id": "10.1/b", "text": "Plants."}], lease_id=41)
    core.add_task("europepmc")
    stats = rig.runner.run(RunOptions(max_tasks=1, vectors=True))
    claim = rig.posts("/tasks/claim")[0]["body"]
    assert "embed/1" in claim["capabilities"] and "harvest/1" in claim["capabilities"]
    sent = core.vector_results[41]
    assert [v["id"] for v in sent["vectors"]] == ["10.1/a", "10.1/b"] and sent["revision"] == REV
    assert "cpu_seconds" in sent and "seconds" in sent
    assert (stats.vectors, stats.tasks, stats.batches) == (2, 0, 0)          # one lease = one piece of work for --max-tasks, not a paper search


def test_without_vectors_the_kind_is_not_offered(rig, core):
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1))
    assert "embed/1" not in rig.posts("/tasks/claim")[0]["body"]["capabilities"]


def test_a_task_for_another_model_is_given_back(rig, core):
    core.add_vectors([{"id": "x", "text": "t"}], lease_id=42, model={"name": "evil/model", "revision": "x"})
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1, vectors=True))
    assert core.vector_released == [42] and 42 not in core.vector_results
