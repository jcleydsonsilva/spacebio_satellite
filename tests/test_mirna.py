"""mirna/1: one sample's reads downloaded and checked, the adapter cut (fastp is faked here), the microRNAs counted by the program's own code."""
import base64
import gzip
import hashlib
import json
import os

import pytest

from spacebio_satellite import metagenome, mirna, mirna_counting

from test_amplicon import Session
from test_metagenome import PLATFORM, fake_tools

pytestmark = pytest.mark.skipif(not mirna.supported(), reason="the toolboxes have builds for macOS and Linux only")

LET7, OTHER = "TGAGGTAGTAGGTTGTATAGTT", "CTATACAATCTACTGTCTTTCC"
HAIRPINS = [["mmu-let-7a-1", "GGCC" + LET7 + "TTAGGGTC" + OTHER + "GGAA", [["mmu-let-7a-5p", 4, 26], ["mmu-let-7a-1-3p", 34, 56]]], ["mmu-let-7a-2", "CC" + LET7 + "ACCG", [["mmu-let-7a-5p", 2, 24]]]]


def packed(hairpins):
    raw = json.dumps(hairpins, separators=(",", ":")).encode()
    return {"key": "tiny-1", "sha256": hashlib.sha256(raw).hexdigest(), "hairpins": base64.b64encode(gzip.compress(raw, mtime=0)).decode()}


def reads(*sequences):
    return gzip.compress("".join(f"@r{i}\n{s}\n+\n{'I' * len(s)}\n" for i, s in enumerate(sequences)).encode(), mtime=0)


DATA = reads(LET7, LET7, LET7[:-1] + "A", OTHER, "ACACACACACACACACACAC", "A" * 40)


def make_task(data=DATA, **over):
    task = {"id": 7, "kind": "mirna/1", "workflow": "mirna/1", "tools": {"fastp": "1.4.0", "counting": "1"}, "accession": "OSD-9", "sample": "F1", "layout": "SINGLE", "database": "tiny-1",
            "files": [{"name": "F1.fq.gz", "url": "https://osdr.nasa.gov/F1.fq.gz", "bytes": len(data), "md5": "", "reads": 0}], "reference": packed(HAIRPINS), "settings": {"adapter": "TGGAATTCTCGGGTGCCAAGG", "length_required": 16},
            "toolbox": {"name": "chipseq-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}},
            "allowed_hosts": ["github.com", "osdr.nasa.gov", "conda.anaconda.org"], "max_download_bytes": 10**9}
    return {**task, **over}


def go(task, tmp_path, data=DATA, calls=None, run=None):
    return mirna.run(task, cache=str(tmp_path / "cache"), threads=4, session=Session({"https://osdr.nasa.gov/F1.fq.gz": data}), workdir=str(tmp_path), ensure_toolbox=lambda box, **k: str(tmp_path / "env"),
                     subprocess_run=run or fake_tools([] if calls is None else calls), sleep=lambda s: None)


def test_the_counts_come_back_and_the_reads_leave_the_disk(tmp_path):
    calls = []
    body = go(make_task(), tmp_path, calls=calls)
    assert body["counts"] == {"mmu-let-7a-1-3p": 1.0, "mmu-let-7a-5p": 3.0}
    assert (body["tally"]["reads"], body["tally"]["mirna"], body["tally"]["exact"], body["tally"]["other"], body["tally"]["too_long"]) == (6, 4, 3, 1, 1)
    assert body["files"] == [{"name": "F1.fq.gz", "md5": hashlib.md5(DATA).hexdigest(), "bytes": len(DATA), "reads": 6}] and body["database"] == "tiny-1"
    assert body["fastp"]["reads_out"] == body["tally"]["reads"] and LET7 not in json.dumps(body)
    assert calls[0][calls[0].index("--adapter_sequence") + 1] == "TGGAATTCTCGGGTGCCAAGG"
    assert os.listdir(tmp_path) == [] and mirna.summary(body) == "2 microRNAs, 4 of 6 reads"


def test_a_failing_fastp_and_a_short_download_are_reported(tmp_path):
    import types
    with pytest.raises(metagenome.MetagenomeFailed, match="fastp failed: broken"):
        go(make_task(), tmp_path, run=lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="broken"))
    with pytest.raises(metagenome.MetagenomeFailed):
        go(make_task(), tmp_path, data=DATA[:-20])
    assert os.listdir(tmp_path) == []


def test_a_task_this_program_would_not_run_is_refused():
    base = make_task()
    f = base["files"][0]
    cases = [dict(workflow="mirna/2"), dict(tools={"fastp": "1.4.0", "counting": "2"}), dict(toolbox=None), dict(layout="PAIRED"), dict(files=[f, f]), dict(files=[{**f, "url": "https://example.org/x"}]), dict(max_download_bytes=10),
             dict(settings={"adapter": "--html=/x", "length_required": 16}), dict(settings={"adapter": "ACGTACGTACGT", "length_required": 5}), dict(reference={}), dict(reference={**packed(HAIRPINS), "sha256": "0" * 64}),
             dict(reference={**packed(HAIRPINS), "hairpins": "!"}), dict(reference=packed([["x", "ACGT", [["m", 2, 9]]]])), dict(reference=packed([])), dict(reference=packed([["x", "AC-T", []]]))]
    for change in cases:
        with pytest.raises(metagenome.MetagenomeRefused):
            mirna.check({**base, **change})
    assert mirna.check(base)[1] == HAIRPINS


def test_the_counting_is_the_core_s():
    core = os.path.expanduser("~/Documents/SpaceBio/spacebio/mirna/counting.py")
    if not os.path.isfile(core):
        pytest.skip("the core is not on this computer")
    with open(core) as a, open(mirna_counting.__file__) as b:
        assert a.read() == b.read()
