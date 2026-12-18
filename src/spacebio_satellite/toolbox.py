"""Toolboxes: the analysis programs (Salmon, sra-tools, Snakemake...) installed with micromamba from a list SpaceBio pinned.

A task names a toolbox, the SHA-256 of its package list for each platform and the official micromamba builds. This program:

1. installs that micromamba once, after checking its SHA-256 (a single file, no admin rights, no conda needed);
2. downloads the package list for this computer from SpaceBio and checks it against the SHA-256 in the task;
3. downloads every package itself (conda-forge and bioconda only), checking each one's SHA-256;
4. creates the environment **offline** from exactly those files, once; later tasks reuse it.

Everything is kept in this program's data folder (``toolbox/``); deleting it frees the space and it is made again when needed.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import platform
import shutil
import subprocess
import tempfile
import time

from .fetcher import HostGuard

MAX_PACKAGE_BYTES = 400 * 10**6
MAX_MICROMAMBA_BYTES = 60 * 10**6
PACKAGE_HOST = "conda.anaconda.org"


class ToolboxError(Exception):
    """The toolbox could not be installed (download failed, a checksum differs, micromamba failed...)."""


def platform_key() -> str:
    """conda's name for this computer: osx-arm64, osx-64, linux-64 or linux-aarch64 (Windows: use WSL)."""
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    system = platform.system()
    if system == "Darwin":
        return "osx-arm64" if arm else "osx-64"
    if system == "Linux":
        return "linux-aarch64" if arm else "linux-64"
    return f"{system.lower()}-{machine}"


def supported(box=None) -> bool:
    key = platform_key()
    if box is None:
        return key in ("osx-arm64", "osx-64", "linux-64", "linux-aarch64")
    return key in (box.get("lists") or {}) and key in (box.get("micromamba") or {})


def check(box):
    """Refuse a toolbox description that is not complete (a list or a build without checksum)."""
    if not box or not box.get("name") or not isinstance(box.get("lists"), dict):
        raise ToolboxError("the task names no toolbox")
    if not supported(box):
        raise ToolboxError(f"the toolbox {box.get('name')} has no build for {platform_key()} (on Windows, run the program in WSL)")
    build = box["micromamba"][platform_key()]
    if len(box["lists"][platform_key()] or "") != 64 or len(build.get("sha256") or "") != 64 or not build.get("url"):
        raise ToolboxError("the toolbox description has no checksum")
    return build


def _download(get, url, path, sha256, limit):
    digest, size = hashlib.sha256(), 0
    with get(url) as response, open(path, "wb") as fh:
        for chunk in response.iter_content(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise ToolboxError(f"{url.rsplit('/', 1)[-1]} is larger than {limit // 10**6} MB")
            digest.update(chunk)
            fh.write(chunk)
    if digest.hexdigest() != sha256:
        os.remove(path)
        raise ToolboxError(f"{url.rsplit('/', 1)[-1]}: checksum differs from the pinned one; nothing was installed")


def ensure_micromamba(build, cache, get):
    home = os.path.join(cache, "micromamba", build["sha256"][:16])
    exe = os.path.join(home, "micromamba")
    if os.path.isfile(exe) and os.access(exe, os.X_OK):
        return exe
    os.makedirs(home, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        part = os.path.join(tmp, "micromamba")
        _download(get, build["url"], part, build["sha256"], MAX_MICROMAMBA_BYTES)
        os.chmod(part, 0o700)
        os.replace(part, exe)
    return exe


def read_list(box, api):
    """The package list for this computer, refused unless its SHA-256 is the task's."""
    key = platform_key()
    raw = api.toolbox_list(box["name"], key)
    if hashlib.sha256(raw).hexdigest() != box["lists"][key]:
        raise ToolboxError("the toolbox list SpaceBio sent does not match the checksum in the task")
    data = json.loads(raw)
    packages = data.get("packages") or []
    for p in packages:
        if not str(p.get("url", "")).startswith(f"https://{PACKAGE_HOST}/") or len(p.get("sha256") or "") != 64 or "/" in p.get("url", "").rsplit("/", 1)[-1]:
            raise ToolboxError("the toolbox list names a package outside conda-forge/bioconda or without checksum")
    return packages


def spaceless(cache):
    """Where the environment can live. A conda environment cannot sit in a folder with a space in its path (its scripts start with
    ``#!<path>/bin/python``, which stops at the space), and the macOS data folder is in "Application Support": that one moves to the
    user's cache folder (``~/Library/Caches/spacebio-satellite`` or ``~/.cache/spacebio-satellite``), one subfolder per data folder."""
    if not any(c.isspace() for c in cache):
        return cache
    base = "~/Library/Caches" if platform.system() == "Darwin" else (os.environ.get("XDG_CACHE_HOME") or "~/.cache")
    tag = hashlib.sha256(os.path.abspath(cache).encode()).hexdigest()[:12]
    moved = os.path.join(os.path.expanduser(base), "spacebio-satellite", f"{os.path.basename(os.path.dirname(cache.rstrip(os.sep))) or 'toolbox'}-{tag}")
    if any(c.isspace() for c in moved):
        raise ToolboxError(f"the toolbox needs a folder without spaces in its path; {moved} has one")
    os.makedirs(moved, exist_ok=True)
    return moved


def ensure(box, *, api, cache, session, allowed_hosts, say=lambda text: None, run=subprocess.run):
    """The environment's folder (``bin/`` holds salmon, fasterq-dump, snakemake...), made once per toolbox list."""
    from .quant import _get                                            # guarded GET that follows redirects only to allowed hosts

    build = check(box)
    key = platform_key()
    given, cache = cache, spaceless(cache)
    env = os.path.join(cache, "envs", f"{box['name']}-{box['lists'][key][:16]}")
    ready = os.path.join(env, "conda-meta", "spacebio-ready.json")
    if os.path.isfile(ready):
        return env
    guard = HostGuard(list(allowed_hosts))

    def get(url):
        return _get(url, guard, session)

    exe = ensure_micromamba(build, cache, get)
    packages = read_list(box, api)
    pkgs = os.path.join(cache, "pkgs")
    os.makedirs(pkgs, exist_ok=True)
    say(f"installing the {box['name']} toolbox once ({len(packages)} packages, {sum(int(p.get('size') or 0) for p in packages) / 1e6:.0f} MB; kept for the next tasks)")
    lines = ["@EXPLICIT"]
    for p in packages:
        name = p["url"].rsplit("/", 1)[-1]
        local = os.path.join(pkgs, name)
        before = os.path.join(given, "pkgs", name)                    # a package already downloaded where the data folder is
        if given != cache and not os.path.isfile(local) and os.path.isfile(before) and _sha256(before) == p["sha256"]:
            shutil.copyfile(before, local)
        if not (os.path.isfile(local) and _sha256(local) == p["sha256"]):
            _download(get, p["url"], local + ".part", p["sha256"], MAX_PACKAGE_BYTES)
            os.replace(local + ".part", local)
        lines.append(pathlib.Path(local).as_uri())
    shutil.rmtree(env, ignore_errors=True)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", dir=cache, delete=False) as fh:
        fh.write("\n".join(lines) + "\n")
        explicit = fh.name
    try:
        root = os.path.join(cache, "root")
        done = run([exe, "create", "--yes", "--offline", "--no-rc", "--prefix", env, "--file", explicit],
                   capture_output=True, text=True, env={**os.environ, "MAMBA_ROOT_PREFIX": root, "CONDA_PKGS_DIRS": pkgs})
    finally:
        os.remove(explicit)
    if done.returncode != 0:
        shutil.rmtree(env, ignore_errors=True)
        raise ToolboxError(f"micromamba could not create the environment: {(done.stderr or done.stdout or '').strip()[-300:]}")
    if platform.system() == "Darwin":
        resign(env, run=run)
    os.makedirs(os.path.dirname(ready), exist_ok=True)
    with open(ready, "w") as fh:
        json.dump({"toolbox": box["name"], "list": box["lists"][key], "made": time.time()}, fh)
    return env


MACHO = (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf")


def changed_binaries(env):
    """Mach-O files whose bytes changed on install (the environment's path was written into them): their signature no longer holds."""
    out = []
    meta = os.path.join(env, "conda-meta")
    for name in sorted(os.listdir(meta)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(meta, name)) as fh:
            record = json.load(fh)
        for entry in (record.get("paths_data") or {}).get("paths", []):
            if entry.get("sha256") and entry.get("sha256_in_prefix") and entry["sha256"] != entry["sha256_in_prefix"]:
                path = os.path.join(env, entry["_path"])
                if os.path.isfile(path) and not os.path.islink(path):
                    with open(path, "rb") as fh:
                        if fh.read(4) in MACHO:
                            out.append(path)
    return out


def resign(env, run=subprocess.run):
    """macOS kills a program whose signature no longer matches its bytes: sign the changed ones again (ad hoc, as conda does)."""
    for path in changed_binaries(env):
        done = run(["/usr/bin/codesign", "--force", "--sign", "-", path], capture_output=True, text=True)
        if done.returncode != 0:
            raise ToolboxError(f"could not sign {os.path.relpath(path, env)} again: {(done.stderr or '').strip()[-200:]}")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
