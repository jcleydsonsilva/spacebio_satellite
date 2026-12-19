"""kraken/1: one shotgun sample downloaded and checked, Kraken2's database set up once, fastp and Kraken2 run (faked here), the report sent."""
import gzip
import hashlib
import io
import os
import tarfile
import types

import pytest

from spacebio_satellite import kraken, metagenome

from test_amplicon import Session, fastq, make_runner
from test_metagenome import PLATFORM, fake_tools as fastp_only

pytestmark = pytest.mark.skipif(not kraken.supported(), reason="the toolboxes have builds for macOS and Linux only")

KEY = "k2_pluspfp_08_GB_20250714"
MEMBERS = {"hash.k2d": b"hash table", "opts.k2d": b"options", "taxo.k2d": b"taxonomy", "inspect.txt": b"not needed", "library_report.tsv": b"x"}


def database(members=MEMBERS):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


DB = database()


def make_task(files, **over):
    task = {"id": 9, "kind": "kraken/1", "workflow": "kraken/1", "tools": {"kraken2": "2.1.6", "fastp": "1.4.0"},
            "accession": "OSD-9", "sample": "S1", "layout": "PAIRED" if len(files) == 2 else "SINGLE",
            "files": [{"name": n, "url": f"https://genelab-repo-prod.s3.amazonaws.com/{n}", "bytes": len(d), "md5": hashlib.md5(d).hexdigest(),
                       "reads": gzip.decompress(d).count(b"\n") // 4} for n, d in files.items()],
            "toolbox": {"name": "kraken-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}},
            "database": {"key": KEY, "url": "https://genome-idx.s3.amazonaws.com/kraken/k2.tar.gz", "md5": hashlib.md5(DB).hexdigest(), "bytes": len(DB),
                         "files": {n: hashlib.md5(MEMBERS[n]).hexdigest() for n in kraken.FILES}},
            "settings": {"qualified_quality_phred": 20, "length_required": 50, "paired": False, "confidence": 0.0},
            "allowed_hosts": ["github.com", "genelab-repo-prod.s3.amazonaws.com", "genome-idx.s3.amazonaws.com", "conda.anaconda.org"], "max_download_bytes": 10**9}
    task.update(over)
    return task


def fake_tools(calls):
    """fastp as in test_metagenome; Kraken2 classifies every second read as Bacillus subtilis."""
    fastp = fastp_only(calls)

    def run(cmd, **kw):
        if os.path.basename(cmd[0]) != "kraken2":
            return fastp(cmd, **kw)
        calls.append(cmd)
        reads = sum(gzip.open(p).read().count(b"\n") // 4 for p in cmd[cmd.index("--report") + 2:])
        hit = reads // 2
        open(cmd[cmd.index("--report") + 1], "w").write(
            f"{50:6.2f}\t{reads - hit}\t{reads - hit}\tU\t0\tunclassified\n{50:6.2f}\t{hit}\t0\tR\t1\troot\n"
            f"{50:6.2f}\t{hit}\t0\tD\t2\t  Bacteria\n{50:6.2f}\t{hit}\t{hit}\tS\t1423\t    Bacillus subtilis\n")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


@pytest.fixture
def world(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    def go(task, session, **kw):
        return kraken.run(task, cache=str(tmp_path / "cache"), threads=4, session=session, workdir=str(tmp_path), ensure_toolbox=lambda box, **k: str(tmp_path / "env"),
                          subprocess_run=fake_tools(calls), sleep=lambda s: None, **kw)
    return types.SimpleNamespace(calls=calls, go=go, tmp=tmp_path)


def served(files, task, db=DB):
    return {**{f["url"]: files[f["name"]] for f in task["files"]}, task["database"]["url"]: db}


def test_a_sample_is_downloaded_checked_classified_and_its_report_sent(world):
    files = {"GLDS-9_metagenomics_S1_R1_HRremoved_raw.fastq.gz": fastq(20), "GLDS-9_metagenomics_S1_R2_HRremoved_raw.fastq.gz": fastq(20)}
    task = make_task(files)
    session = Session(served(files, task))
    body = world.go(task, session)
    assert (body["workflow"], body["database"], body["tools"]["kraken2"]) == ("kraken/1", KEY, "2.1.6")
    assert body["fastp"]["reads_out"] == 36 and "\tS\t1423\t" in body["report"]
    assert kraken.summary(body) == "1 species, 50% classified, 36 reads kept"
    k2 = [c for c in world.calls if os.path.basename(c[0]) == "kraken2"][0]
    assert "--paired" not in k2 and "--gzip-compressed" in k2 and len(k2[k2.index("--report") + 2:]) == 2      # both filtered mates, each on its own
    folder = k2[k2.index("--db") + 1]
    assert " " not in folder and sorted(os.listdir(folder)) == ["hash.k2d", "opts.k2d", "spacebio-ready.json", "taxo.k2d"]   # only what Kraken2 reads
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-kraken-")]
    before = len(session.asked)
    world.go(task, session)
    assert len(session.asked) == before + 2                            # the database is kept: only the reads again


def test_a_database_that_is_not_the_pinned_one_is_never_used(world):
    files = {"S1_R1_HRremoved_raw.fastq.gz": fastq(20)}
    task = make_task(files)
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="checksum"):
        world.go(task, Session(served(files, task, db=database({**MEMBERS, "hash.k2d": b"other"}))))
    bad = make_task(files)
    bad["database"]["files"]["taxo.k2d"] = "0" * 32
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="taxo.k2d differs"):
        world.go(bad, Session(served(files, bad)))
    assert not [n for _d, _s, names in os.walk(world.tmp / "cache") for n in names if n.endswith(".k2d")]


def test_tasks_it_will_not_run_are_refused():
    files = {"S1_R1_HRremoved_raw.fastq.gz": fastq(20)}
    for over, why in (({"tools": {"kraken2": "2.1.3", "fastp": "1.4.0"}}, "runs kraken2"), ({"workflow": "kraken/9"}, "own workflow"),
                      ({"allowed_hosts": ["github.com", "genelab-repo-prod.s3.amazonaws.com"]}, "allowed hosts"), ({"max_download_bytes": 10}, "over your"),
                      ({"database": {"key": KEY, "url": "https://genome-idx.s3.amazonaws.com/x", "md5": "a" * 32}}, "three files"),
                      ({"settings": {"paired": True}}, "each mate on its own")):
        with pytest.raises(metagenome.MetagenomeRefused, match=why):
            kraken.check(make_task(files, **over))


def test_the_runner_sends_the_report_or_gives_the_sample_back(tmp_path, monkeypatch, capsys):
    task = make_task({"S1_R1_HRremoved_raw.fastq.gz": fastq(20)})
    body = {"report": " 50.00\t9\t9\tU\t0\tunclassified\n 50.00\t9\t9\tS\t1423\tBacillus subtilis\n", "fastp": {"reads_out": 18}, "seconds": 5.0}
    monkeypatch.setattr(kraken, "run", lambda t, **kw: body)
    api = types.SimpleNamespace(sent=[], released=[])
    api.metagenome_result = lambda lid, b: api.sent.append((lid, b)) or {"status": "done"}
    api.metagenome_release = lambda lid: api.released.append(lid)
    runner, options = make_runner(tmp_path, api)
    options.kraken = True
    runner._process(task, options)
    assert api.sent == [(9, body)] and "kraken 9: 1 species, 50% classified, 18 reads kept" in capsys.readouterr().out

    def broken(t, **kw):
        raise metagenome.MetagenomeSetupFailed("Kraken2's database could not be downloaded")
    monkeypatch.setattr(kraken, "run", broken)
    runner._process(task, options)
    assert api.released == [9] and options.kraken is False and options.metagenome is False
