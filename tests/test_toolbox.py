"""Toolboxes: micromamba and every conda package are checked by SHA-256 before an environment is made (a fake micromamba here)."""
import hashlib
import json
import os
import sys

import pytest

from spacebio_satellite import toolbox

pytestmark = pytest.mark.skipif(not toolbox.supported(), reason="the toolboxes have builds for macOS and Linux only")
PLATFORM = toolbox.platform_key()

FAKE_MICROMAMBA = f"""#!{sys.executable}
import json, os, sys, urllib.parse
args = sys.argv[1:]
assert args[0] == "create" and "--offline" in args
prefix = args[args.index("--prefix") + 1]
lines = open(args[args.index("--file") + 1]).read().split()
assert lines[0] == "@EXPLICIT" and all(l.startswith("file:///") and " " not in l and os.path.isfile(urllib.parse.unquote(l[7:])) for l in lines[1:])
os.makedirs(os.path.join(prefix, "conda-meta"))
os.makedirs(os.path.join(prefix, "bin"))
json.dump({{"name": "salmon", "paths_data": {{"paths": []}}}}, open(os.path.join(prefix, "conda-meta", "salmon.json"), "w"))
open(os.environ["CALLS"], "a").write("create\\n")
"""

PACKAGES = {"https://conda.anaconda.org/bioconda/" + PLATFORM + "/salmon-2.13.0-0.conda": b"salmon package",
            "https://conda.anaconda.org/conda-forge/noarch/snakemake-minimal-9.27.2.conda": b"snakemake package"}


class Response:
    def __init__(self, data, status=200):
        self.data, self.status_code, self.is_redirect, self.headers = data, status, False, {}

    def iter_content(self, size):
        yield self.data

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Session:
    def __init__(self, files):
        self.files, self.asked = files, []

    def get(self, url, **kw):
        self.asked.append(url)
        return Response(self.files[url]) if url in self.files else Response(b"", 404)


class Api:
    def __init__(self, raw):
        self.raw = raw

    def toolbox_list(self, name, platform):
        assert (name, platform) == ("rnaseq-1", PLATFORM)
        return self.raw


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLS", str(tmp_path / "calls"))
    mm = FAKE_MICROMAMBA.encode()
    packages = [{"name": url.rsplit("/", 1)[-1].split("-")[0], "url": url, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)} for url, data in PACKAGES.items()]
    raw = json.dumps({"toolbox": "rnaseq-1", "platform": PLATFORM, "packages": packages}).encode()
    box = {"name": "rnaseq-1", "lists": {PLATFORM: hashlib.sha256(raw).hexdigest()},
           "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": hashlib.sha256(mm).hexdigest()}}}
    session = Session({"https://github.com/micromamba": mm, **PACKAGES})
    return {"box": box, "raw": raw, "session": session, "cache": str(tmp_path / "cache"), "calls": tmp_path / "calls"}


def install(world, raw=None, box=None):
    return toolbox.ensure(box or world["box"], api=Api(raw or world["raw"]), cache=world["cache"], session=world["session"],
                          allowed_hosts=["github.com", "conda.anaconda.org"], run=__import__("subprocess").run)


def test_the_environment_is_made_offline_once_from_checked_packages(world):
    env = install(world)
    assert os.path.isfile(os.path.join(env, "conda-meta", "spacebio-ready.json"))
    assert world["calls"].read_text() == "create\n"
    asked = len(world["session"].asked)
    assert install(world) == env                                       # kept: nothing downloaded or made again
    assert len(world["session"].asked) == asked and world["calls"].read_text() == "create\n"


def test_a_list_that_is_not_the_one_in_the_task_is_refused(world):
    with pytest.raises(toolbox.ToolboxError, match="does not match"):
        install(world, raw=world["raw"] + b" ")


def test_a_package_with_another_checksum_is_never_installed(world):
    world["session"].files[next(iter(PACKAGES))] = b"something else"
    with pytest.raises(toolbox.ToolboxError, match="checksum differs"):
        install(world)
    assert not world["calls"].exists()


def test_micromamba_with_another_checksum_is_not_run(world):
    world["session"].files["https://github.com/micromamba"] = b"#!/bin/sh\necho hi\n"
    with pytest.raises(toolbox.ToolboxError, match="checksum differs"):
        install(world)


def test_packages_from_other_hosts_are_refused(world):
    data = json.loads(world["raw"])
    data["packages"][0]["url"] = "https://example.org/salmon.conda"
    raw = json.dumps(data).encode()
    box = dict(world["box"], lists={PLATFORM: hashlib.sha256(raw).hexdigest()})
    with pytest.raises(toolbox.ToolboxError, match="outside conda-forge/bioconda"):
        install(world, raw=raw, box=box)


def test_only_changed_mach_o_files_are_signed_again(tmp_path):
    env = tmp_path / "env"
    (env / "conda-meta").mkdir(parents=True)
    (env / "bin").mkdir()
    (env / "bin" / "python").write_bytes(b"\xcf\xfa\xed\xfe" + b"\0" * 20)
    (env / "bin" / "script").write_bytes(b"#!/bin/sh\n")
    (env / "bin" / "same").write_bytes(b"\xcf\xfa\xed\xfe")
    paths = [{"_path": "bin/python", "sha256": "1", "sha256_in_prefix": "2"}, {"_path": "bin/script", "sha256": "1", "sha256_in_prefix": "2"},
             {"_path": "bin/same", "sha256": "1", "sha256_in_prefix": "1"}]
    (env / "conda-meta" / "python.json").write_text(json.dumps({"paths_data": {"paths": paths}}))
    assert toolbox.changed_binaries(str(env)) == [str(env / "bin" / "python")]


def test_a_data_folder_with_a_space_keeps_the_environment_in_the_cache_folder(world, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "home" / ".cache"))
    world["cache"] = str(tmp_path / "Application Support" / "amplicon" / "toolbox")   # the macOS data folder
    env = install(world)
    assert " " not in env and env.startswith(str(tmp_path / "home")) and os.path.isfile(os.path.join(env, "conda-meta", "spacebio-ready.json"))
    assert install(world) == env                                       # found again next time
