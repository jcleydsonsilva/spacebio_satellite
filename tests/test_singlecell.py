"""singlecell/1: what a task must say, the matrices fetched, the engine called (faked here), and the script and the engine on small made-up cells where scanpy is installed."""
import base64
import filecmp
import gzip
import hashlib
import json
import os
import subprocess
import sys
import types
import zlib

import pytest

from spacebio_satellite import metagenome, singlecell

from test_metagenome import PLATFORM
from test_proteome import Server

HERE = os.path.join(os.path.dirname(singlecell.__file__), "workflows")
FILES = {f"GSM{i}_{part}": os.urandom(900 + i) for i in (1, 2) for part in ("matrix.mtx.gz", "features.tsv.gz", "barcodes.tsv.gz")}
FOUND = {"cells": 9, "types": [{"name": "T cells", "n": 9}]}


def lent(name, sample, role):
    return {"name": name, "url": f"https://ftp.ncbi.nlm.nih.gov/x/{name}", "bytes": len(FILES.get(name, b"x" * 10)), "sample": sample, "role": role}


def make_task(**over):
    box = {"name": "singlecell-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}}
    task = {"id": 7, "kind": "singlecell/1", "workflow": "singlecell/1", "tools": dict(singlecell.TOOLS), "accession": "GSE9", "sample": "GSE9-Marrow", "toolbox": box,
            "files": [lent(n, n.split("_")[0], n.split("_")[1].split(".")[0]) for n in FILES], "settings": {"markers": {"T cells": ["Cd3e", "HLA-DRA"]}},
            "allowed_hosts": ["github.com", "ftp.ncbi.nlm.nih.gov"], "max_download_bytes": 10**9}
    return {**task, **over}


def test_a_task_this_program_would_not_run_is_refused():
    base = make_task()
    f = base["files"]
    cases = [dict(workflow="singlecell/2"), dict(tools={**singlecell.TOOLS, "engine": "0"}), dict(toolbox=None), dict(files=[]), dict(files=f[:2]), dict(files=[*f, f[0]]), dict(files=[{**f[0], "bytes": 0}, *f[1:]]),
             dict(files=[{**f[0], "sample": ""}, *f[1:]]), dict(files=[{**f[0], "url": "https://example.org/x"}, *f[1:]]), dict(files=[{**f[0], "role": "bam"}, *f[1:]]), dict(settings={}),
             dict(settings={"markers": {"T cells": ["a b"]}}), dict(max_download_bytes=10)]
    for change in cases:
        with pytest.raises(metagenome.MetagenomeRefused):
            singlecell.check({**base, **change})
    assert set(singlecell.check(base)[0]) == {"GSM1", "GSM2"}
    assert singlecell.check({**base, "files": [lent("a.h5", "A", "h5"), lent("b.zip", "B", "zip")]})[1] == {"T cells": ["Cd3e", "HLA-DRA"]}
    with pytest.raises(metagenome.MetagenomeRefused, match="over your"):
        singlecell.check(base, max_gb=1e-6)


def fake(seen, tools=None, code=0):
    def run(cmd, env=None, cwd=None, **kw):
        if code:
            return types.SimpleNamespace(returncode=code, stdout="", stderr="GSM1: several samples are pooled")
        with open(cmd[3]) as fh:
            task = json.load(fh)
        seen.append((cmd, task))
        for s in task["samples"]:
            for role, path in s["files"].items():
                assert open(path, "rb").read() == next(v for k, v in FILES.items() if k.startswith(f"{s['name']}_{role}"))
        with open(cmd[4], "w") as fh:
            json.dump({"found": FOUND, "notes": {s["name"]: {"droplets": 5, "genes": 3} for s in task["samples"]}, "tools": tools or singlecell.TOOLS}, fh)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


def go(tmp_path, run, **over):
    return singlecell.run(make_task(**over), cache=str(tmp_path / "cache"), threads=32, session=Server(FILES), workdir=str(tmp_path / "work"), ensure_toolbox=lambda box, **k: str(tmp_path / box["name"]),
                          subprocess_run=run, sleep=lambda s: None)


def test_the_result_comes_back_and_the_matrices_leave_the_disk(tmp_path):
    (tmp_path / "work").mkdir()
    seen = []
    body = go(tmp_path, fake(seen))
    text = zlib.decompress(base64.b64decode(body["found"]))
    assert json.loads(text) == FOUND and hashlib.sha256(text).hexdigest() == body["found_sha256"]
    assert [(f["name"], f["sha256"]) for f in body["files"]] == [(n, hashlib.sha256(b).hexdigest()) for n, b in FILES.items()]
    (cmd, task), = seen
    assert cmd[1] == "-I" and "matrix.mtx" not in str(task["samples"]) and task["threads"] == singlecell.MAX_THREADS and task["sets"] == {"T cells": ["Cd3e", "HLA-DRA"]}
    assert os.listdir(tmp_path / "work") == [] and singlecell.summary(body) == "9 cells in 1 types, from 2 samples"


def test_failures_are_reported_and_nothing_stays(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    with pytest.raises(metagenome.MetagenomeFailed, match="pooled"):
        go(tmp_path, fake([], code=1))
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="versions"):
        go(tmp_path, fake([], tools={**singlecell.TOOLS, "scanpy": "1"}))
    monkeypatch.setattr(singlecell.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=10**9))
    with pytest.raises(metagenome.MetagenomeRefused, match="free disk"):
        go(tmp_path, fake([]))
    assert os.listdir(tmp_path / "work") == []


def test_the_engine_is_the_one_the_core_uses():
    core = os.path.expanduser("~/Documents/SpaceBio/spacebio/singlecell")
    if not os.path.isfile(os.path.join(core, "engine.py")):
        pytest.skip("the core's repository is not on this computer")
    for name in ("engine.py", "ambient.py", "doublets.py"):
        assert filecmp.cmp(os.path.join(core, name), os.path.join(HERE, "singlecell", name), shallow=False), name
    with open(os.path.join(HERE, "singlecell", "engine.py")) as fh:
        assert f'VERSION = "{singlecell.TOOLS["engine"]}"' in fh.read()


def test_the_script_names_the_cells_of_two_types(tmp_path):
    pytest.importorskip("scanpy")
    np, sparse = pytest.importorskip("numpy"), pytest.importorskip("scipy.sparse")
    from scipy.io import mmwrite

    t, b = ["Cd3e", "Cd3d", "Cd3g", "Cd2", "Trac"], ["Cd79a", "Cd79b", "Ms4a1", "Cd19", "Ebf1"]
    symbols, samples = [*t, *b, *(f"Gene{i}" for i in range(400))], []
    for k in (1, 2):
        rng = np.random.default_rng(k)
        x = rng.poisson(1.2, size=(120, len(symbols)))
        x[:60, :5] += rng.poisson(12, size=(60, 5))
        x[60:, 5:10] += rng.poisson(12, size=(60, 5))
        at = {r: str(tmp_path / f"{k}-{r}") for r in ("matrix", "features", "barcodes")}
        with gzip.open(at["matrix"], "wb") as fh:
            mmwrite(fh, sparse.coo_matrix(x.T))
        with open(at["features"], "w") as fh:
            fh.writelines(f"ENS{i}\t{s}\tGene Expression\n" for i, s in enumerate(symbols))
        with open(at["barcodes"], "w") as fh:
            fh.writelines(f"S{k}C{i}\n" for i in range(120))
        samples.append({"name": f"GSM{k}", "files": at})
    config, answer = tmp_path / "task.json", tmp_path / "answer.json"
    config.write_text(json.dumps({"samples": samples, "sets": {"T cells": t, "B cells": b}, "threads": 2}))
    done = subprocess.run([sys.executable, "-I", os.path.join(HERE, "singlecell_cells.py"), str(config), str(answer)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-500:]
    made = json.loads(answer.read_text())
    found = {x["name"]: x["n"] for x in made["found"]["types"]}                       # so few cells leave some groups without a clear name
    assert {"T cells", "B cells"} <= set(found) <= {"T cells", "B cells", "Unassigned"} and max(found["T cells"], found["B cells"]) <= 120
    assert made["found"]["cells"] == 240 and made["notes"]["GSM1"]["droplets"] == 120
    assert os.listdir(tmp_path) and not os.path.exists(samples[0]["files"]["matrix"])


def test_the_option_offers_the_kind_and_the_result_is_sent(logged_in, monkeypatch):
    from spacebio_satellite import cli
    from spacebio_satellite.api import ApiClient

    ran, sent, asked, claim = [], [], [], ApiClient.claim
    monkeypatch.setattr(singlecell, "supported", lambda: True)
    monkeypatch.setattr(singlecell, "run", lambda task, **k: ran.append((task["sample"], k["max_gb"])) or {"cells": 9, "types": 1, "notes": {}, "seconds": 1.0, "cpu_seconds": 1.0})
    monkeypatch.setattr(ApiClient, "metagenome_result", lambda self, lid, body: sent.append((lid, body["cells"])) or {"status": "waiting_for_confirmation"})
    monkeypatch.setattr(ApiClient, "claim", lambda self, **k: asked.append((k["capabilities"], k["singlecell_max_gb"])) or claim(self, **k))
    logged_in.tasks = [make_task()]
    assert cli.main(["run", "--once"]) == 0
    assert ran == [] and all("singlecell/1" not in caps and most is None for caps, most in asked)       # off unless asked for
    asked.clear()
    assert cli.main(["run", "--once", "--single-cell", "--single-cell-max-gb", "3"]) == 0
    assert ran == [("GSE9-Marrow", 3.0)] and sent == [(7, 9)] and "singlecell/1" in asked[0][0] and asked[0][1] == 3.0
    monkeypatch.setattr(singlecell, "supported", lambda: False)
    assert cli.main(["run", "--once", "--single-cell"]) == 2
