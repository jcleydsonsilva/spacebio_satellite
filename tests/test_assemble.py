"""assemble/1: one isolate's reads downloaded and checked, fastp and SPAdes run (faked here), the contigs measured and their SHA-256 sent."""
import gzip
import hashlib
import os
import types

import pytest

from spacebio_satellite import assemble, metagenome

from test_amplicon import Session, fastq
from test_metagenome import PLATFORM, fake_tools as fastp_only

pytestmark = pytest.mark.skipif(not assemble.supported(), reason="the toolboxes have builds for macOS and Linux only")

CONTIGS = b">NODE_1_length_20_cov_30.0\nGGGGCCCCAAAATTTTAAAA\n>NODE_2_length_10_cov_28.0\nACGTACGTNN\n"


def make_task(files, **over):
    task = {"id": 11, "kind": "assemble/1", "workflow": "assemble/1", "tools": {"spades": "4.3.0", "fastp": "1.4.0"}, "accession": "OSD-9", "sample": "SRR1", "layout": "PAIRED",
            "files": [{"name": n, "url": f"https://genelab-repo-prod.s3.amazonaws.com/{n}", "bytes": len(d), "md5": hashlib.md5(d).hexdigest(),
                       "reads": gzip.decompress(d).count(b"\n") // 4} for n, d in files.items()],
            "toolbox": {"name": "assemble-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}},
            "database": None, "settings": {"qualified_quality_phred": 20, "length_required": 50, "paired": True, "spades_mode": "isolate"},
            "allowed_hosts": ["github.com", "genelab-repo-prod.s3.amazonaws.com", "conda.anaconda.org"], "max_download_bytes": 10**9}
    task.update(over)
    return task


def fake_tools(calls, contigs=CONTIGS, code=0):
    fastp = fastp_only(calls)

    def run(cmd, **kw):
        if os.path.basename(cmd[0]) != "spades.py":
            return fastp(cmd, **kw)
        calls.append(cmd)
        if code:
            return types.SimpleNamespace(returncode=code, stdout="", stderr="not enough memory")
        out = cmd[cmd.index("-o") + 1]
        os.makedirs(out)
        open(os.path.join(out, "contigs.fasta"), "wb").write(contigs)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


@pytest.fixture
def world(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    def go(task, session, tools=None, **kw):
        return assemble.run(task, cache=str(tmp_path / "cache"), threads=4, session=session, workdir=str(tmp_path), ensure_toolbox=lambda box, **k: str(tmp_path / "env"),
                            subprocess_run=tools or fake_tools(calls), sleep=lambda s: None, **kw)
    return types.SimpleNamespace(calls=calls, go=go, tmp=tmp_path)


def pair():
    return {"GLDS-9_wgs_SRR1_1.fastq.gz": fastq(20), "GLDS-9_wgs_SRR1_2.fastq.gz": fastq(20)}


def served(files, task):
    return {f["url"]: files[f["name"]] for f in task["files"]}


def test_a_pair_is_downloaded_trimmed_assembled_and_measured(world):
    files = pair()
    task = make_task(files)
    body = world.go(task, Session(served(files, task)))
    assert (body["workflow"], body["database"], body["tools"]) == ("assemble/1", "", {"spades": "4.3.0", "fastp": "1.4.0"})
    assert body["contigs_sha256"] == hashlib.sha256(CONTIGS).hexdigest()
    assert body["assembly"] == {"contigs": 2, "bases": 30, "largest": 20, "n50": 20, "l50": 1, "n_bases": 2, "gc": round(100.0 * 12 / 28, 2)}
    assert body["fastp"]["reads_out"] == 36 and [f["reads"] for f in body["files"]] == [20, 20]
    assert assemble.summary(body) == "2 contigs, 0.0 Mb, N50 0 kb, GC 42.86%, 36 reads kept"
    spades = [c for c in world.calls if os.path.basename(c[0]) == "spades.py"][0]
    assert "--isolate" in spades and spades[spades.index("-t") + 1] == "4" and spades[spades.index("-m") + 1] == "12"
    assert os.path.basename(spades[spades.index("-1") + 1]).startswith("pass2_R1") and os.path.basename(spades[spades.index("-2") + 1]).startswith("pass2_R2")
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-assemble-")]           # the reads and the contigs are gone


def test_a_failing_spades_is_reported_and_leaves_nothing_behind(world):
    files = pair()
    task = make_task(files)
    with pytest.raises(metagenome.MetagenomeFailed, match="SPAdes failed: not enough memory"):
        world.go(task, Session(served(files, task)), tools=fake_tools([], code=1))
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-assemble-")]


def test_a_task_this_program_would_not_run_is_refused():
    base = make_task(pair())
    cases = {"workflow": dict(workflow="assemble/2"), "tools": dict(tools={"spades": "3.15.5", "fastp": "1.4.0"}), "host": dict(allowed_hosts=["github.com"]),
             "mode": dict(settings={"paired": True, "spades_mode": "meta"}), "single": dict(files=base["files"][:1]), "size": dict(max_download_bytes=10), "toolbox": dict(toolbox=None)}
    for field, change in cases.items():
        with pytest.raises(metagenome.MetagenomeRefused):
            assemble.check({**base, **change})
    assert assemble.check(base)[0] == base["files"]


def test_reads_that_are_not_the_archives_are_not_assembled(world):
    files = pair()
    task = make_task(files)
    task["files"][0]["md5"] = "f" * 32
    with pytest.raises(metagenome.MetagenomeFailed, match="md5 differs"):
        world.go(task, Session(served(files, task)))
    assert not [c for c in world.calls if os.path.basename(c[0]) == "spades.py"]
