"""proteome/1: raw files fetched in parts and checked, how a run was acquired read from its mzML, Sage and MS2Rescore called (faked here), and the table of proteins."""
import gzip
import hashlib
import importlib.util
import json
import os
import re
import types
import zlib

import pytest
import requests

from spacebio_satellite import metagenome, proteome
from spacebio_satellite.fetcher import HostGuard

from test_metagenome import PLATFORM

RAW = {"F 1.raw": os.urandom(5000), "G1.raw": os.urandom(4100)}
MODEL = b"trees"
FASTA = b">sp|P1|A_X One OS=X OX=1 GN=a PE=1 SV=1\nMKPEPTIDEK\n>sp|Cont_K1|K_X Keratin OS=X OX=1 PE=1 SV=1\nMSKERATINK\n"
SHA = lambda b: hashlib.sha256(b).hexdigest()                                     # noqa: E731
SCAN = '<cvParam cvRef="MS" accession="MS:1000512" value="{}" name="filter string" />\n'
HCD = "FTMS + c NSI d Full ms2 500.1@hcd27.00 [100.0-1000.0]"


class Answer:
    is_redirect, headers = False, {}

    def __init__(self, data, status=206, cut=None):
        self.data, self.status_code, self.cut = data, status, cut

    def iter_content(self, n):
        yield self.data[:self.cut]
        if self.cut is not None:
            raise requests.ConnectionError("closed")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Server:
    """Files with ranges; ``cuts`` answers stop after 100 bytes first."""
    def __init__(self, files, cuts=0, status=None):
        self.files, self.cuts, self.status, self.asked = files, cuts, status, []

    def get(self, url, headers=None, **kw):
        self.asked.append((url, headers.get("Range")))
        data, part = self.files[url.rsplit("/", 1)[-1]], re.match(r"bytes=(\d+)-(\d+)", headers.get("Range") or "")
        if self.status:
            return Answer(b"", self.status)
        if not part:
            return Answer(data, 200)
        data = data[int(part[1]):int(part[2]) + 1]
        if self.cuts:
            self.cuts -= 1
            return Answer(data, cut=100)
        return Answer(data)


def fetch(server, name="G1.raw", part=1000, **over):
    f = {"name": name, "url": f"https://ftp.pride.ebi.ac.uk/{name}", "bytes": len(RAW[name]), "sha1": hashlib.sha1(RAW[name]).hexdigest(), **over}
    return lambda path: proteome.fetch_raw(f, str(path), HostGuard(["ftp.pride.ebi.ac.uk"]), server, sleep=lambda s: None, part=part)


def test_a_file_comes_in_parts_that_are_taken_up_where_they_were_cut(tmp_path):
    server = Server(RAW, cuts=12)
    got = fetch(server)(tmp_path / "x")
    assert (tmp_path / "x").read_bytes() == RAW["G1.raw"] and got["bytes"] == 4100 and got["sha1"] == hashlib.sha1(RAW["G1.raw"]).hexdigest()
    assert len(server.asked) in (16, 17) and any(r == "bytes=100-999" for _u, r in server.asked)


def test_a_wrong_file_a_missing_one_and_one_always_cut_are_failures(tmp_path):
    with pytest.raises(metagenome.MetagenomeFailed, match="SHA-1"):
        fetch(Server(RAW), sha1="0" * 40)(tmp_path / "x")
    with pytest.raises(metagenome.MetagenomeFailed, match="404"):
        fetch(Server(RAW, status=404))(tmp_path / "x")
    with pytest.raises(metagenome.MetagenomeFailed, match="too many times"):
        fetch(Server(RAW, status=503))(tmp_path / "x")
    with pytest.raises(metagenome.MetagenomeFailed, match="answered 200"):                       # a server that ignores the range would write the file over itself
        fetch(Server(RAW, status=200))(tmp_path / "x")


def mzml(ms2=HCD, n=10, ms1="FTMS + p NSI Full ms [400.0-2000.0]", width="0.8", extra=""):
    return (SCAN.format(ms1) + (SCAN.format(ms2) + f'<cvParam cvRef="MS" accession="MS:1000828" value="{width}" name="isolation window lower offset" />\n<binary>{"A" * 2000}</binary>\n') * n + extra + "</mzML>\n")


def method(tmp_path, label="lfq", *texts):
    runs = {}
    for i, text in enumerate(texts):
        (tmp_path / f"{i}.mzML").write_text(text)
        runs[f"{i}.raw"] = proteome.look(tmp_path / f"{i}.mzML")
    return proteome.method_of(runs, label)


def test_how_the_runs_were_acquired_decides_the_search(tmp_path):
    trap = "ITMS + c NSI d Full ms2 500.1@cid35.00 [100.0-1000.0]"
    ms3 = SCAN.format("FTMS + p NSI sps d Full ms3 500.1@cid35.00 300.2@hcd65.00 [100.0-500.0]") * 10
    assert method(tmp_path, "lfq", mzml(), mzml()) == {"fragments": "high", "model": "HCD2019", "level": 2}
    assert method(tmp_path, "lfq", mzml(trap)) == {"fragments": "low", "model": "CID", "level": 2}
    assert method(tmp_path, "tmt10", mzml()) == {"fragments": "high", "model": "TMT", "level": 2}
    assert method(tmp_path, "tmt10", mzml(trap, extra=ms3)) == {"fragments": "low", "model": "CID", "level": 3}
    for label, texts, why in [("lfq", [mzml(width="12.5")], "data-independent"), ("lfq", [mzml(), mzml(trap)], "same way"), ("tmt10", [mzml(trap)], "ion trap"), ("lfq", [mzml(n=0)], "no fragment"),
                              ("lfq", [mzml(ms1="ITMS + p NSI Full ms [400.0-2000.0]")], "high resolution"), ("lfq", [mzml(HCD.replace("hcd27.00", "etd50.00"))], "several kinds")]:
        with pytest.raises(metagenome.MetagenomeRefused, match=why):
            method(tmp_path, label, *texts)


def make_task(**over):
    box = {"name": "proteome-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}}
    task = {"id": 7, "kind": "proteome/1", "workflow": "proteome/1", "tools": dict(proteome.TOOLS), "accession": "PXD9", "sample": "PXD9", "database": "x-1", "toolbox": box, "reader": {**box, "name": "thermoraw-1"},
            "proteome": {"key": "x-1", "sha256": SHA(FASTA)}, "settings": {"label": "lfq", "enzyme": "trypsin", "cysteine": "carbamidomethyl"},
            "models": {m: [{"name": f"{m}_{i}.xgboost", "url": f"https://genesis.ugent.be/{m}_{i}.xgboost", "sha256": SHA(MODEL)} for i in "BY"] for m in proteome.MODELS},
            "files": [{"name": n, "url": f"https://ftp.pride.ebi.ac.uk/{n}", "bytes": len(b), "sha1": hashlib.sha1(b).hexdigest()} for n, b in RAW.items()],
            "samples": [{"name": "F1", "files": ["F 1.raw"]}, {"name": "G1", "files": ["G1.raw"]}], "allowed_hosts": ["github.com", "ftp.pride.ebi.ac.uk", "genesis.ugent.be"], "max_download_bytes": 10**9}
    return {**task, **over}


def test_a_task_this_program_would_not_run_is_refused():
    base = make_task()
    f, s = base["files"], base["samples"]
    cases = [dict(workflow="proteome/2"), dict(tools={**proteome.TOOLS, "sage": "1"}), dict(reader=None), dict(proteome={"key": "../x", "sha256": "0" * 64}), dict(proteome={"key": "x"}), dict(settings={**base["settings"], "enzyme": "--x"}),
             dict(settings={**base["settings"], "label": "silac"}), dict(models={}), dict(files=[]), dict(files=[{**f[0], "name": "../a.raw"}, f[1]]), dict(files=[{**f[0], "name": "a.zip"}, f[1]]), dict(files=[f[0], f[0]]),
             dict(files=[{**f[0], "url": "https://example.org/x"}, f[1]]), dict(files=[{**f[0], "sha1": "x"}, f[1]]), dict(samples=s[:1]), dict(samples=[s[0], {"name": "F1", "files": ["G1.raw"]}]), dict(max_download_bytes=10)]
    for change in cases:
        with pytest.raises(metagenome.MetagenomeRefused):
            proteome.check({**base, **change})
    assert proteome.check(base)[2]["label"] == "lfq"


def fake(calls, broken=None, modification="+57.021465", poor=None):
    def run(cmd, env=None, cwd=None, **kw):
        tool, get = os.path.basename(cmd[0]), lambda flag: cmd[cmd.index(flag) + 1]
        calls.append((tool, cmd, env))
        if tool == broken:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="broken")
        if tool == "ThermoRawFileParser":
            assert os.path.getsize(get("-i")) in {len(b) for b in RAW.values()}
            with open(os.path.join(get("-o"), os.path.basename(get("-i")).replace(".raw", ".mzML")), "w") as fh:
                fh.write(mzml())
        elif tool == "sage":
            with open(cmd[1]) as fh:
                c = json.load(fh)
            assert len(c["mzml_paths"]) == 2 and open(c["database"]["fasta"], "rb").read() == FASTA
            with open(os.path.join(c["output_directory"], "results.sage.tsv"), "w") as fh:
                fh.write("peptide\tlabel\tfilename\n" + f"AC[{modification}]K\t1\tr001.mzML\n" * 600 + f"AC[{modification}]K\t1\tr002.mzML\n")
        elif tool == "ms2rescore":
            assert len(open(get("-p")).readlines()) in (601, 2)                      # one run at a time
            if get("-p").endswith("/" + str(poor) + ".tsv"):
                return types.SimpleNamespace(returncode=1, stdout="", stderr="nothing to train on")
            with open(get("-c")) as fh:
                c = json.load(fh)["ms2rescore"]
            assert c["modification_mapping"] == {"+57.021465": "U:Carbamidomethyl"} and sorted(os.listdir(c["feature_generators"]["ms2pip"]["model_dir"])) == ["HCD2019_B.xgboost", "HCD2019_Y.xgboost"]
        elif tool == "python":
            with open(cmd[3]) as fh:
                c = json.load(fh)
            if cmd[2].endswith("proteome_rescore.py"):
                calls.append(("features", [os.path.basename(p) for p in c["features"]]))
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            assert c["samples"] == [{"name": "F1", "files": ["r001"]}, {"name": "G1", "files": ["r002"]}]
            with open(cmd[4], "w") as fh:
                json.dump({"columns": ["F1", "G1"], "proteins": [{"accessions": ["P1"], "values": [1.0, None]}], "runs": {"r001": {"psms": 5}}, "totals": {"psms": 5, "peptides": 4, "proteins": 1}, "contaminant_share": [0.1, 0.0]}, fh)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


def go(tmp_path, run, **over):
    files = {**RAW, **{f"HCD2019_{i}.xgboost": MODEL for i in "BY"}}
    return proteome.run(make_task(**over), cache=str(tmp_path / "cache"), api=types.SimpleNamespace(proteome=lambda key: gzip.compress(FASTA)), threads=4, session=Server(files), workdir=str(tmp_path / "work"),
                        ensure_toolbox=lambda box, **k: str(tmp_path / box["name"]), subprocess_run=run, sleep=lambda s: None)


@pytest.fixture
def here(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    monkeypatch.setattr(proteome, "needs_rosetta", lambda: False)
    return tmp_path


def test_the_table_comes_back_and_the_spectra_leave_the_disk(here):
    calls = []
    body = go(here, fake(calls))
    table = zlib.decompress(__import__("base64").b64decode(body["table"]))
    assert json.loads(table)["proteins"][0]["accessions"] == ["P1"] and SHA(table) == body["table_sha256"]
    assert [c[0] for c in calls] == ["ThermoRawFileParser", "ThermoRawFileParser", "sage", "ms2rescore", "ms2rescore", "python", "features", "python"]
    assert body["runs"]["F 1.raw"] == {"ms1": 1, "ms2": 10, "ms3": 0, "analysers": {"ms1 FTMS": 1, "ms2 FTMS": 10}, "activation": {"hcd": 10}, "isolation": 0.8, "psms": 5}
    assert [f["name"] for f in body["files"]] == list(RAW) and body["method"]["model"] == "HCD2019" and "F 1" not in str([c[1] for c in calls]) and calls[6][1] == ["r001.features.tsv", "r002.features.tsv"]
    assert "--disable-telemetry-i-dont-want-to-improve-sage" in calls[2][1] and calls[3][2]["HOME"].startswith(str(here / "work"))
    assert os.listdir(here / "work") == [] and sorted(os.listdir(here / "cache")) == ["ms2pip", "proteomes"]
    assert proteome.summary(body) == "5 spectra, 4 peptides, 1 proteins in 2 runs"


def test_a_run_with_almost_nothing_is_left_out_and_a_real_failure_is_not_hidden(here):
    calls = []
    go(here, fake(calls, poor="r002"))
    assert ("features", ["r001.features.tsv"]) in calls
    with pytest.raises(metagenome.MetagenomeFailed, match="nothing to train on"):
        go(here, fake([], poor="r001"))


def test_a_study_that_does_not_fit_the_disk_is_refused_before_anything_is_downloaded(here, monkeypatch):
    monkeypatch.setattr(proteome.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=10**9))
    calls = []
    with pytest.raises(metagenome.MetagenomeRefused, match="free disk"):
        go(here, fake(calls))
    assert calls == []


def test_failures_are_reported_and_nothing_stays(here):
    with pytest.raises(metagenome.MetagenomeFailed, match="sage failed: broken"):
        go(here, fake([], broken="sage"))
    with pytest.raises(metagenome.MetagenomeFailed, match="nobody asked for"):
        go(here, fake([], modification="+79.966"))
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="checksum"):
        go(here, fake([]), proteome={"key": "x-1", "sha256": "0" * 64})
    assert os.listdir(here / "work") == []


# ------------------------------------------------------------------------------------------------ the table of proteins (needs numpy, as the toolbox has)
def table_module(name="proteome_table"):
    pytest.importorskip("numpy")
    spec = importlib.util.spec_from_file_location(name, os.path.join(os.path.dirname(proteome.__file__), "workflows", name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_false_discoveries_groups_and_ratios():
    m = table_module()
    import numpy as np
    q = m.qvalues(np.array([9., 8, 7, 6, 5, 5]), np.array([False, False, False, True, False, True]))
    assert q.round(3).tolist() == [.333, .333, .333, .667, .75, .75]
    assert m.groups_of({"a": ["P1"], "b": ["P1", "P2"], "c": ["P2", "P3"], "d": ["P4", "P5"]}) == [(["P1"], {"a"}, {"a", "b"}), (["P2"], {"c"}, {"b", "c"}), (["P4", "P5"], {"d"}, {"d"})]
    nan = np.nan
    x = m.maxlfq(np.array([[20., 21, nan], [24, 25, 27], [nan, 23, 25]]))
    assert np.diff(x).round(6).tolist() == [1, 2]
    alone = m.maxlfq(np.array([[20., nan], [nan, 22]]))                             # no peptide in common: each its own signal
    assert alone.round(6).tolist() == [20, 22]
    assert np.diff(m.reporters(np.array([[100., 200, 400], [10, 20, 40], [0, 0, 5]]))).round(6).tolist() == [1, 1]
    assert m.plain("[+42.010567]-AC[+57.021465]K/2") == "[+42.01]AC[+57.02]K"


@pytest.mark.parametrize("label", ["lfq", "tmt"])
def test_the_whole_table_from_the_programs_files(tmp_path, label):
    m = table_module()
    matches, rescored, areas = [], [], []
    for i in range(400):                                                            # 100 proteins of 4 peptides, the second run at twice the quantity; 40 poor matches to decoys, 40 to targets
        for run, times in (("r001", 1), ("r002", 2)):
            matches.append((f"PEP{i}K", f"sp|P{i // 4}|X", run, i, 1))
            rescored.append((run, i, 10 + i % 7))
        areas.append((f"PEP{i}K", 1000 * (i % 5 + 1), 2000 * (i % 5 + 1)))
    for i in range(400, 480):
        matches.append((f"BAD{i}K", f"{'rev_' if i % 2 else ''}sp|Q{i}|X", "r001", i, -1 if i % 2 else 1))
        rescored.append(("r001", i, i / 1000))
    head = "peptide proteins filename scannr label precursor_ppm fragment_ppm missed_cleavages charge ms2_intensity spectrum_q".split()
    (tmp_path / "m").write_text("\n".join(["\t".join(head)] + ["\t".join(map(str, (p, q, r + ".mzML", s, lb, .5, 2, 0, 2, 9, .001))) for p, q, r, s, lb in matches]))
    (tmp_path / "r").write_text("\n".join(["run\tspectrum_id\tscore"] + ["\t".join(map(str, r)) for r in rescored]))
    if label == "lfq":
        (tmp_path / "a").write_text("\n".join(["peptide\tcharge\tproteins\tq_value\tr001.mzML\tr002.mzML"] + [f"{p}\t-1\tx\t0.001\t{a}\t{b}" for p, a, b in areas]))
    else:
        (tmp_path / "a").write_text("\n".join(["filename\tscannr\ttmt_1\ttmt_2"] + [f"{r}.mzML\t{s}\t100\t400" for _p, _q, r, s, _l in matches]))
    (tmp_path / "c").write_text(json.dumps({"decoy": "rev_", "contaminant": "Cont_", "matches": str(tmp_path / "m"), "rescored": str(tmp_path / "r"), "areas": str(tmp_path / "a"), "quantity": label,
                                            "channels": ["126", "127N"] if label == "tmt" else [], "samples": [{"name": "A", "files": ["r001"]}, {"name": "B", "files": ["r002"]}]}))
    m.main(str(tmp_path / "c"), str(tmp_path / "o"))
    out = json.loads((tmp_path / "o").read_text())
    assert (out["totals"]["proteins"], out["totals"]["quantified"], out["totals"]["peptides"]) == (100, 100, 400) and 800 <= out["totals"]["psms"] <= 808      # a few poor matches fit in the 1%
    first = next(p for p in out["proteins"] if p["accessions"] == ["P7"])
    assert first["own"] == first["used"] == 4 and round(first["values"][1] - first["values"][0], 2) == (1 if label == "lfq" else 2)
    assert out["columns"] == (["A", "B"] if label == "lfq" else ["A|126", "A|127N", "B|126", "B|127N"]) and out["runs"]["r002"]["proteins"] == 100


def test_the_background_is_not_a_quantity():
    m = table_module()
    areas = [{"peptide": f"P{i}K", "r001.mzML": str(1e6 + i), "r002.mzML": str(1e6 + i)} for i in range(200)] + [{"peptide": "FAINTK", "r001.mzML": "5000", "r002.mzML": "2e7"}]
    stem = lambda n: n.removesuffix(".mzML")                                         # noqa: E731
    floor = m.floors(areas, {("r001", f"P{i}K") for i in range(200)} | {("r002", f"P{i}K") for i in range(50)}, stem)
    assert set(floor) == {"r001"} and 1e6 < floor["r001"] < 1e6 + 11                 # too few peptides in r002 to say


def test_the_runs_features_are_joined_and_a_peptide_stays_in_one_fold(tmp_path):
    m = table_module("proteome_rescore")
    import numpy as np
    for run in ("r001", "r002"):
        (tmp_path / run).write_text("peptidoform\tspectrum_id\trun\tis_decoy\trescoring:b\trescoring:a\n" + f"AC[UNIMOD:4]K/2\t1\t{run}\tFalse\t2\t1\n[UNIMOD:1]-ACK/3\t2\t{run}\tTrue\tnan\t\n")
    keys, decoys, folds, x = m.read([tmp_path / "r001", tmp_path / "r002"])
    assert keys[2] == ("r002", "1") and decoys.tolist() == [False, True] * 2 and len(set(folds)) == 1 and x.tolist() == [[1, 2], [0, 0]] * 2
    s = m.comparable(np.r_[np.arange(300.) + 100, np.arange(100.), (np.arange(300.) + 100) * 5, np.arange(100.) * 5], np.r_[np.zeros(300, bool), np.ones(100, bool), np.zeros(300, bool), np.ones(100, bool)], np.repeat([0, 1], 400))
    assert np.allclose(s[:400], s[400:]) and round(float(np.median(s[300:400])), 6) == -1
