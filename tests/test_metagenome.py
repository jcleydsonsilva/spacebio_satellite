"""metagenome/1: one shotgun sample downloaded and checked, MetaPhlAn's database set up once, fastp and MetaPhlAn run (faked here), the profile sent."""
import bz2
import gzip
import hashlib
import io
import json
import os
import tarfile
import types

import pytest

from spacebio_satellite import metagenome, toolbox

from test_amplicon import Session, fastq, make_runner

pytestmark = pytest.mark.skipif(not metagenome.supported(), reason="the toolboxes have builds for macOS and Linux only")

PLATFORM = toolbox.platform_key()
KEY = "mpa_vJun23_CHOCOPhlAnSGB_202403"


def database(names=None):
    out = io.BytesIO()
    members = {f"{KEY}.pkl": b"pickle", f"{KEY}_SGB.fna.bz2": bz2.compress(b">m1\nACGT\n"), f"{KEY}_VSG.fna.bz2": bz2.compress(b">v1\nTTTT\n"),
               f"{KEY}_VINFO.csv": b"v1,virus\n"}
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in members.items():
            if names is None or name in names:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


DB = database()
BT2 = [f"{KEY}.{n}.bt2l" for n in ("1", "2", "3", "4", "rev.1", "rev.2")]


def index_tar(names=BT2):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name in names:
            data = f"index part {name}".encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


INDEX = index_tar()


def make_task(files, **over):
    task = {"id": 8, "kind": "metagenome/1", "workflow": "metagenome/1", "tools": {"metaphlan": "4.1.0", "bowtie2": "2.5.5", "fastp": "1.4.0"},
            "accession": "OSD-9", "sample": "S1", "layout": "PAIRED" if len(files) == 2 else "SINGLE",
            "files": [{"name": n, "url": f"https://genelab-repo-prod.s3.amazonaws.com/{n}", "bytes": len(d), "md5": hashlib.md5(d).hexdigest(),
                       "reads": gzip.decompress(d).count(b"\n") // 4} for n, d in files.items()],
            "toolbox": {"name": "metagenome-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}},
            "database": {"key": KEY, "url": "https://cmprod1.cibio.unitn.it/x.tar", "sha256": hashlib.sha256(DB).hexdigest(), "bytes": len(DB),
                         "index": {"url": "https://cmprod1.cibio.unitn.it/x_bt2.tar", "md5": hashlib.md5(INDEX).hexdigest(), "sha256": "", "bytes": len(INDEX)}},
            "settings": {"qualified_quality_phred": 20, "length_required": 50, "unclassified_estimation": True, "add_viruses": True},
            "allowed_hosts": ["github.com", "genelab-repo-prod.s3.amazonaws.com", "cmprod1.cibio.unitn.it", "conda.anaconda.org"], "max_download_bytes": 10**9}
    task.update(over)
    return task


def fake_tools(calls):
    """fastp copies (and drops 2 reads per mate on its first pass), MetaPhlAn writes a profile."""
    def run(cmd, **kw):
        calls.append(cmd)
        tool = os.path.basename(cmd[0])
        if tool == "fastp":
            ins = [cmd[cmd.index("--in1") + 1]] + ([cmd[cmd.index("--in2") + 1]] if "--in2" in cmd else [])
            outs = [cmd[cmd.index("--out1") + 1]] + ([cmd[cmd.index("--out2") + 1]] if "--out2" in cmd else [])
            first = "--disable_trim_poly_g" in cmd
            n_in = sum(gzip.open(p).read().count(b"\n") // 4 for p in ins)
            for src, dst in zip(ins, outs):
                lines = gzip.open(src).read().split(b"\n")
                open(dst, "wb").write(gzip.compress(b"\n".join(lines[8:] if first else lines)))       # the first pass drops two reads
            n_out = n_in - (2 * len(ins) if first else 0)
            json.dump({"summary": {"before_filtering": {"total_reads": n_in, "q30_rate": 0.9}, "after_filtering": {"total_reads": n_out, "q30_rate": 0.95, "gc_content": 0.5}},
                       "duplication": {"rate": 0.1}}, open(cmd[cmd.index("--json") + 1], "w"))
        elif tool == "metaphlan":
            reads = gzip.open(cmd[1]).read().count(b"\n") // 4
            open(cmd[cmd.index("-o") + 1], "w").write(f"#{KEY}\n#{cmd[0]} {cmd[1]} --nproc {cmd[cmd.index('--nproc') + 1]}\n#{reads} reads processed\n"
                                                      f"#SampleID\t{cmd[cmd.index('--sample_id') + 1]}\n#clade_name\tNCBI_tax_id\trelative_abundance\tadditional_species\n"
                                                      "UNCLASSIFIED\t-1\t10.0\t\nk__Bacteria\t2\t90.0\t\nk__Bacteria|p__Firmicutes|s__Bacillus_subtilis\t2|1239|1423\t90.0\t\n")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


@pytest.fixture
def world(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "home" / ".cache"))

    def ensure_toolbox(box, **kw):
        return str(tmp_path / "env")

    def go(task, session, **kw):
        return metagenome.run(task, cache=str(tmp_path / "cache"), threads=4, session=session, workdir=str(tmp_path), ensure_toolbox=ensure_toolbox,
                              subprocess_run=fake_tools(calls), sleep=lambda s: None, **kw)
    return types.SimpleNamespace(calls=calls, go=go, tmp=tmp_path)


def served(files, task):
    return {**{f["url"]: files[f["name"]] for f in task["files"]}, task["database"]["url"]: DB, task["database"]["index"]["url"]: INDEX}


def tools_run(calls, name):
    return [c for c in calls if os.path.basename(c[0]) == name]


def test_a_sample_is_downloaded_checked_profiled_and_its_profile_sent(world):
    files = {"GLDS-9_metagenomics_S1_R1_HRremoved_raw.fastq.gz": fastq(20), "GLDS-9_metagenomics_S1_R2_HRremoved_raw.fastq.gz": fastq(20)}
    task = make_task(files)
    session = Session(served(files, task))
    body = world.go(task, session)
    assert (body["workflow"], body["database"], body["tools"]["metaphlan"]) == ("metagenome/1", KEY, "4.1.0")
    assert [f["reads"] for f in body["files"]] == [20, 20] and body["fastp"]["reads_in"] == 40 and body["fastp"]["reads_out"] == 36
    assert "#36 reads processed" in body["profile"] and "--nproc" not in body["profile"]             # the command line (this computer's folders) is left out
    assert metagenome.summary(body) == "1 species, 36 reads kept"
    fastp = tools_run(world.calls, "fastp")
    assert len(fastp) == 2 and "--disable_trim_poly_g" in fastp[0] and "--trim_poly_g" in fastp[1] and "--detect_adapter_for_pe" in fastp[0]
    phlan = tools_run(world.calls, "metaphlan")[0]
    assert {"--unclassified_estimation", "--add_viruses", "--offline"} <= set(phlan) and phlan[phlan.index("--index") + 1] == KEY
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-metagenome-")]          # the reads are deleted
    folder = phlan[phlan.index("--bowtie2db") + 1]
    assert " " not in folder and sorted(os.listdir(folder)) == sorted(BT2 + [f"{KEY}.pkl", f"{KEY}_VINFO.csv", f"{KEY}_VSG.fna", "spacebio-ready.json"])
    assert open(os.path.join(folder, f"{KEY}_VSG.fna")).read() == ">v1\nTTTT\n" and not tools_run(world.calls, "bowtie2-build")   # the index is never built here
    before = len(session.asked)
    world.go(task, session)
    assert len(session.asked) == before + 2                            # the database and its index are kept: only the reads again


def test_a_database_that_is_not_the_pinned_one_is_never_used(world):
    files = {"S1_R1_HRremoved_raw.fastq.gz": fastq(20)}
    task = make_task(files)
    task["database"]["sha256"] = "0" * 64
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="checksum"):
        world.go(task, Session(served(files, task)))
    task = make_task(files)
    task["database"]["index"]["md5"] = "0" * 32                       # the 23 GB index is checked too
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="checksum"):
        world.go(task, Session(served(files, task)))
    folder = [os.path.join(r, d) for r, ds, _ in os.walk(world.tmp) for d in ds if d.startswith(KEY)][0]
    assert not [n for n in os.listdir(folder) if n.endswith((".bt2l", ".part"))]                    # nothing of a refused tar is kept
    odd = database(names={f"{KEY}.pkl"})
    task = make_task(files)
    task["database"].update({"url": "https://cmprod1.cibio.unitn.it/y.tar", "sha256": hashlib.sha256(odd).hexdigest()})
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="expected files"):
        world.go(task, Session({**served(files, task), task["database"]["url"]: odd}))


def test_tasks_it_will_not_run_are_refused():
    files = {"S1_R1_HRremoved_raw.fastq.gz": fastq(20)}
    for over, why in (({"tools": {"metaphlan": "4.0.6", "bowtie2": "2.5.5", "fastp": "1.4.0"}}, "runs metaphlan"), ({"workflow": "metagenome/9"}, "own workflow"),
                      ({"allowed_hosts": ["github.com", "genelab-repo-prod.s3.amazonaws.com"]}, "allowed hosts"), ({"max_download_bytes": 10}, "over your"),
                      ({"database": {"key": "../etc", "url": "https://cmprod1.cibio.unitn.it/x", "sha256": "a" * 64}}, "no MetaPhlAn database"),
                      ({"database": {"key": KEY, "url": "https://cmprod1.cibio.unitn.it/x", "sha256": "a" * 64}}, "no prebuilt bowtie2 index")):
        with pytest.raises(metagenome.MetagenomeRefused, match=why):
            metagenome.check(make_task(files, **over))


def test_the_runner_sends_the_profile_or_gives_the_sample_back(tmp_path, monkeypatch, capsys):
    task = make_task({"S1_R1_HRremoved_raw.fastq.gz": fastq(20)})
    body = {"profile": "#x\nk__Bacteria|s__Bacillus_subtilis\t1\t100\t\n", "fastp": {"reads_out": 18}, "seconds": 5.0}
    monkeypatch.setattr(metagenome, "run", lambda t, **kw: body)
    api = types.SimpleNamespace(sent=[], released=[])
    api.metagenome_result = lambda lid, b: api.sent.append((lid, b)) or {"status": "done"}
    api.metagenome_release = lambda lid: api.released.append(lid)
    runner, options = make_runner(tmp_path, api)
    options.metagenome = True
    runner._process(task, options)
    assert api.sent == [(8, body)] and runner.stats.metagenome_profiles == 1 and "1 species, 18 reads kept" in capsys.readouterr().out

    def broken(t, **kw):
        raise metagenome.MetagenomeSetupFailed("bowtie2-build failed: out of memory")
    monkeypatch.setattr(metagenome, "run", broken)
    runner._process(task, options)
    assert api.released == [8] and options.metagenome is False                                         # setup failed: no more of these in this run
