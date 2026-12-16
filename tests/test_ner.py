"""ner/1: entities of papers on this computer (ner.py, ner_engine.py) and in the work loop."""
import os

import pytest

from spacebio_satellite import ner, ner_engine
from spacebio_satellite.runner import RunOptions
from tests.test_runner import Rig

PAPER = {"id": "77", "title": "Sclerostin and bone loss in mice during spaceflight",
         "abstract": "Mus musculus flown on the ISS lost bone. SOST expression rose, and alendronate prevented osteoporosis."}


def fake_pipe(words):
    """A token classifier that tags the given words (B on the first piece) and nothing else."""
    def pipe(text):
        out = []
        for word, score in words.items():
            at = text.find(word)
            if at >= 0:
                out.append({"entity": "B", "start": at, "end": at + len(word), "score": score})
        return out
    return pipe


def loader(name, revision, gpu, threads):
    return fake_pipe({"SOST": 0.97, "Sclerostin": 0.93} if "Gene" in name else {"Mus musculus": 0.99, "mice": 0.55})


def test_finds_mentions_with_each_models_score():
    task = {"models": {"GENE_PROTEIN": [{"name": "pruas/BENT-PubMedBERT-NER-Gene", "revision": ner.MODELS["pruas/BENT-PubMedBERT-NER-Gene"]}],
                       "SPECIES": [{"name": "pruas/BENT-PubMedBERT-NER-Organism", "revision": ner.MODELS["pruas/BENT-PubMedBERT-NER-Organism"]}]},
            "engine": {"min_score": 0.5, "chunk_chars": 1200}, "items": [PAPER]}
    body = ner.run(task, loader=loader)
    found = {(e["type"], e["mention"]): e["scores"] for e in body["results"][0]["entities"]}
    assert found[("GENE_PROTEIN", "SOST")] == {"pruas/BENT-PubMedBERT-NER-Gene": 0.97}
    assert ("SPECIES", "Mus musculus") in found and ("SPECIES", "mice") in found
    assert body["models"] == {"pruas/BENT-PubMedBERT-NER-Gene": ner.MODELS["pruas/BENT-PubMedBERT-NER-Gene"], "pruas/BENT-PubMedBERT-NER-Organism": ner.MODELS["pruas/BENT-PubMedBERT-NER-Organism"]}


def test_refuses_another_model_or_revision():
    task = {"models": {"GENE_PROTEIN": [{"name": "evil/model", "revision": "x"}]}, "engine": {}, "items": [PAPER]}
    with pytest.raises(ner.NerRefused):
        ner.run(task, loader=loader)
    task = {"models": {"GENE_PROTEIN": [{"name": "pruas/BENT-PubMedBERT-NER-Gene", "revision": "main"}]}, "engine": {}, "items": [PAPER]}
    with pytest.raises(ner.NerRefused):
        ner.run(task, loader=loader)


def test_compare_ignores_mentions_near_the_threshold_but_not_clear_ones():
    ours = [{"type": "SPECIES", "mention": "Mus musculus", "scores": {"m": 0.99}}, {"type": "SPECIES", "mention": "mice", "scores": {"m": 0.55}}]
    assert ner_engine.compare(ours, [ours[0]]) == ""                                 # "mice" is too close to 0.5 to count
    assert "clear mentions" in ner_engine.compare(ours, [ours[1]])                  # the clear one is missing
    assert "differs" in ner_engine.compare(ours, [{"type": "SPECIES", "mention": "Mus musculus", "scores": {"m": 0.80}}])


def test_a_mention_never_starts_with_a_hyphen():
    text = "four non-cancer outcomes"
    at = text.index("ancer")
    assert ner_engine.decode([{"entity": "B", "start": at, "end": at + 5, "score": 0.9}], text) == [("cancer", 0.9)]


def test_the_engine_is_the_servers_copy():
    core = os.path.expanduser("~/Documents/SpaceBio/spacebio/bionlp/ner_engine.py")
    if not os.path.exists(core):
        pytest.skip("the core's source is not on this computer")
    assert open(core, "rb").read() == open(ner_engine.__file__, "rb").read()


# ---------------------------------------------------------------------------------------------------- in the work loop
@pytest.fixture
def rig(core, token, tmp_path, fake_time, monkeypatch):
    monkeypatch.setattr(ner, "load", loader)
    return Rig(core, token, tmp_path, fake_time)


def test_the_loop_offers_ner_and_sends_the_mentions(rig, core):
    core.add_ner([PAPER], lease_id=61)
    core.add_task("europepmc")
    stats = rig.runner.run(RunOptions(max_tasks=1, entities=True))
    assert "ner/1" in rig.posts("/tasks/claim")[0]["body"]["capabilities"]
    sent = core.ner_results[61]
    assert sent["results"][0]["id"] == "77" and any(e["mention"] == "SOST" for e in sent["results"][0]["entities"])
    assert "cpu_seconds" in sent and stats.entity_papers == 1 and stats.tasks == 0


def test_without_entities_the_kind_is_not_offered(rig, core):
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1))
    assert "ner/1" not in rig.posts("/tasks/claim")[0]["body"]["capabilities"]


def test_a_task_for_another_model_is_given_back(rig, core):
    core.add_ner([PAPER], lease_id=62, models={"GENE_PROTEIN": [{"name": "evil/model", "revision": "x"}]})
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1, entities=True))
    assert core.ner_released == [62] and 62 not in core.ner_results


@pytest.mark.skipif(not ner.installed() or not os.path.isdir(os.path.expanduser("~/.cache/huggingface/hub/models--pruas--BENT-PubMedBERT-NER-Organism")),
                    reason="the [entities] extra or the model is not here")
def test_the_real_organism_model_finds_the_mouse():
    task = {"models": {"SPECIES": [{"name": "pruas/BENT-PubMedBERT-NER-Organism", "revision": ner.MODELS["pruas/BENT-PubMedBERT-NER-Organism"]}]},
            "engine": {"min_score": 0.5, "chunk_chars": 1200}, "items": [PAPER]}
    found = [e["mention"] for e in ner.run(task)["results"][0]["entities"]]
    assert any("Mus musculus" in m or "mice" in m for m in found)
