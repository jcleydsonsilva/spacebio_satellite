"""metabolome/1: what a task must say, the study's files fetched and checked, OpenMS called (faked here), and the numbers of the workflow that need only numpy."""
import base64
import hashlib
import importlib.util
import json
import os
import types
import zlib

import pytest

from spacebio_satellite import metabolome, metagenome

from test_metagenome import PLATFORM
from test_proteome import Server

SHA = lambda b: hashlib.sha256(b).hexdigest()                                     # noqa: E731
FILES = {"C1.mzML": os.urandom(5000), "E1.mzML": os.urandom(4100), "C1.raw": os.urandom(3000), "E1.raw": os.urandom(3100)}
LIBRARY = b"NAME: Caffeine\n"


def lent(name, sample, *modes):
    return {"name": name, "url": f"https://ftp.ebi.ac.uk/x/{name.rsplit('/', 1)[-1]}", "bytes": len(FILES[name.rsplit("/", 1)[-1]]), "sha256": SHA(FILES[name.rsplit("/", 1)[-1]]), "sample": sample, "modes": list(modes)}


def make_task(**over):
    box = {"name": "metabolome-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}}
    task = {"id": 7, "kind": "metabolome/1", "workflow": "metabolome/1", "tools": dict(metabolome.TOOLS), "accession": "MTBLS9", "sample": "MTBLS9", "toolbox": box, "reader": {**box, "name": "thermoraw-1"},
            "library": {"name": "MassBank_NISTformat.msp", "url": "https://github.com/MassBank_NISTformat.msp", "sha256": SHA(LIBRARY)}, "settings": {"ppm": 5, "min_runs": 1}, "samples": ["C1", "E1"],
            "files": [lent("POS/C1.mzML", "C1", "positive"), lent("POS/E1.mzML", "E1", "positive"), lent("C1.raw", "C1", "negative"), lent("E1.raw", "E1", "negative")],
            "allowed_hosts": ["github.com", "ftp.ebi.ac.uk"], "max_download_bytes": 10**9}
    return {**task, **over}


def test_a_task_this_program_would_not_run_is_refused():
    base = make_task()
    f = base["files"]
    cases = [dict(workflow="metabolome/2"), dict(tools={**metabolome.TOOLS, "openms": "1"}), dict(reader=None), dict(toolbox=None), dict(files=[]), dict(files=[{**f[0], "name": "../a.mzML"}, *f[1:]]), dict(files=[{**f[0], "name": "a.zip"}, *f[1:]]),
             dict(files=[f[0], *f]), dict(files=[{**f[0], "sha256": "x"}, *f[1:]]), dict(files=[{**f[0], "url": "https://example.org/x"}, *f[1:]]), dict(files=f[:3]), dict(files=[{**f[0], "modes": ["both"]}, *f[1:]]),
             dict(files=[{**f[0], "sample": "E1"}, *f[1:]]), dict(samples=["C1", "C1"]), dict(samples=[]), dict(settings={"ppm": 5000, "min_runs": 1}), dict(settings={"ppm": 5, "min_runs": 3}), dict(library={}),
             dict(library={**base["library"], "name": "../x.msp"}), dict(max_download_bytes=10)]
    for change in cases:
        with pytest.raises(metagenome.MetagenomeRefused):
            metabolome.check({**base, **change})
    assert metabolome.check(base)[1] == ["C1", "E1"]
    assert metabolome.check({**base, "files": f[:2], "reader": None})[2]["ppm"] == 5                # without .raw files Thermo's reader is not needed
    with pytest.raises(metagenome.MetagenomeRefused, match="over your"):
        metabolome.check(base, max_gb=1e-6)


def fake(calls, broken=None):
    def run(cmd, env=None, cwd=None, **kw):
        tool = os.path.basename(cmd[0])
        calls.append((tool, cmd, env))
        if tool == broken:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="broken")
        if tool == "ThermoRawFileParser":
            get = lambda flag: cmd[cmd.index(flag) + 1]                               # noqa: E731
            with open(os.path.join(get("-o"), os.path.basename(get("-i")).replace(".raw", ".mzML")), "w") as fh:
                fh.write("<mzML></mzML>")
        elif tool == "python":
            with open(cmd[3]) as fh:
                c = json.load(fh)
            assert list(c["modes"]) == ["positive", "negative"] and [s for s, _ in c["modes"]["negative"]] == ["C1", "E1"] and all(os.path.isfile(p) for m in c["modes"].values() for _, p in m)
            assert open(c["massbank"], "rb").read() == LIBRARY and c["threads"] <= metabolome.WORKERS and (c["ppm"], c["min_runs"]) == (5, 1)
            feature = {"mz": 195.0877, "rt": 60.0, "group": 0, "ion": "[M+H]+", "charge": 1, "spectrum": None, "values": [1.0, None]}
            with open(cmd[4], "w") as fh:
                json.dump({"modes": {m: {"columns": ["C1", "E1"], "features": [feature]} for m in c["modes"]}, "runs": {m: {} for m in c["modes"]}, "totals": {m: {"features": 1, "identified": 0} for m in c["modes"]}}, fh)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


def go(tmp_path, run, **over):
    return metabolome.run(make_task(**over), cache=str(tmp_path / "cache"), threads=16, session=Server({**FILES, "MassBank_NISTformat.msp": LIBRARY}), workdir=str(tmp_path / "work"),
                          ensure_toolbox=lambda box, **k: str(tmp_path / box["name"]), subprocess_run=run, sleep=lambda s: None)


@pytest.fixture
def here(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    monkeypatch.setattr(metabolome, "needs_rosetta", lambda: False)
    return tmp_path


def test_the_table_comes_back_and_the_spectra_leave_the_disk(here):
    calls = []
    body = go(here, fake(calls))
    table = zlib.decompress(base64.b64decode(body["table"]))
    assert json.loads(table)["modes"]["positive"]["columns"] == ["C1", "E1"] and SHA(table) == body["table_sha256"]
    assert [c[0] for c in calls] == ["ThermoRawFileParser", "ThermoRawFileParser", "python"] and "C1" not in str([c[1] for c in calls]) and calls[2][2]["HOME"].startswith(str(here / "work"))
    assert [f["name"] for f in body["files"]] == ["POS/C1.mzML", "POS/E1.mzML", "C1.raw", "E1.raw"]
    assert os.listdir(here / "work") == [] and os.listdir(here / "cache") == ["massbank"]
    assert metabolome.summary(body) == "2 features, 0 with a MassBank spectrum, in 4 files"


def test_failures_are_reported_and_nothing_stays(here, monkeypatch):
    with pytest.raises(metagenome.MetagenomeFailed, match="python failed: broken"):
        go(here, fake([], broken="python"))
    with pytest.raises(metagenome.MetagenomeFailed, match="SHA-256"):
        go(here, fake([]), files=[{**make_task()["files"][0], "sha256": "0" * 64}, *make_task()["files"][1:]])
    with pytest.raises(metagenome.MetagenomeSetupFailed):
        go(here, fake([]), library={**make_task()["library"], "name": "other.msp", "url": "https://github.com/MassBank_NISTformat.msp", "sha256": "0" * 64})
    monkeypatch.setattr(metabolome.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=10**9))
    calls = []
    with pytest.raises(metagenome.MetagenomeRefused, match="free disk"):
        go(here, fake(calls))
    assert calls == [] and os.listdir(here / "work") == []


def test_openms_needs_macos_14_or_linux_on_x86(monkeypatch):
    for key, mac, able in (("osx-arm64", "14.0", True), ("osx-64", "15.2", True), ("osx-arm64", "13.6", False), ("linux-64", "", True), ("linux-aarch64", "", False)):
        monkeypatch.setattr(metabolome.toolbox, "platform_key", lambda key=key: key)
        monkeypatch.setattr(metabolome.platform, "mac_ver", lambda mac=mac: (mac, ("", "", ""), ""))
        assert metabolome.supported() is able, key


# ------------------------------------------------------------------------------------------------ the workflow
def workflow():
    pytest.importorskip("numpy")
    spec = importlib.util.spec_from_file_location("metabolome_table", os.path.join(os.path.dirname(metabolome.__file__), "workflows", "metabolome_table.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_ions_of_one_compound_are_joined_and_others_are_not():
    m = workflow()
    import numpy as np
    ions = m.IONS["positive"]
    glucose, other, rng = 180.06339, 165.07898, np.random.default_rng(1)
    level, noise = rng.uniform(1, 9, 8), rng.uniform(1, 9, 8)
    mz = np.array([m.ion_mz(glucose, ions[ion]) for ion in ("[M+H]+", "[M+Na]+", "[M+NH4]+")] + [m.ion_mz(other, ions["[M+H]+"]), m.ion_mz(glucose, ions["[M+K]+"])])
    values = np.array([level * 1e6, level * 2e5, level * 3e5, noise * 1e6, level * 1e5])
    group, ion = m.compounds(mz, np.array([60.0, 60.2, 60.1, 60.0, 300.0]), values, "positive", 5)[:2]
    assert group[0] == group[1] == group[2] and len(set(group)) == 3 and list(ion[:3]) == ["[M+H]+", "[M+Na]+", "[M+NH4]+"] and list(ion[3:]) == ["", ""]


def test_profile_spectra_are_told_from_lists_of_peaks():
    m = workflow()
    import numpy as np
    x = np.arange(200, 200.2, .001)
    bell = np.exp(-(((x - 200.05) / .004) ** 2)) + np.exp(-(((x - 200.12) / .004) ** 2))
    peaks = np.linspace(100, 900, 300)
    assert m.is_profile(x, bell) and not m.is_profile(peaks, np.random.default_rng(1).uniform(1, 9, 300))
    padded = np.zeros(900)
    padded[1::3] = 5
    assert not m.is_profile(np.linspace(100, 900, 900), padded)                      # single peaks with zeros around them


# ------------------------------------------------------------------------------------------------ the command line
def test_the_option_offers_the_kind_and_the_result_is_sent(logged_in, monkeypatch, capsys):
    from spacebio_satellite import cli
    from spacebio_satellite.api import ApiClient

    ran, sent, asked, claim = [], [], [], ApiClient.claim
    monkeypatch.setattr(metabolome, "supported", lambda: True)
    monkeypatch.setattr(metabolome, "run", lambda task, **k: ran.append((task["accession"], k["max_gb"])) or {"totals": {"positive": {"features": 9, "identified": 2}}, "files": [1], "seconds": 1.0, "cpu_seconds": 1.0})
    monkeypatch.setattr(ApiClient, "metagenome_result", lambda self, lid, body: sent.append((lid, body["totals"])) or {"status": "waiting_for_confirmation"})
    monkeypatch.setattr(ApiClient, "claim", lambda self, **k: asked.append((k["capabilities"], k["metabolome_max_gb"])) or claim(self, **k))
    logged_in.tasks = [make_task()]
    assert cli.main(["run", "--once"]) == 0
    assert ran == [] and all("metabolome/1" not in caps and most is None for caps, most in asked)       # off unless asked for
    asked.clear()
    assert cli.main(["run", "--once", "--metabolomics", "--metabolomics-max-gb", "3"]) == 0
    assert ran == [("MTBLS9", 3.0)] and sent == [(7, {"positive": {"features": 9, "identified": 2}})] and "metabolome/1" in asked[0][0] and asked[0][1] == 3.0
    assert "RawFileReader" in capsys.readouterr().out
    monkeypatch.setattr(metabolome, "supported", lambda: False)
    assert cli.main(["run", "--once", "--metabolomics"]) == 2
