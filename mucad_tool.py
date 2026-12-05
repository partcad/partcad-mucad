#
# PartCAD, 2026
#
# Licensed under Apache License, Version 2.0.
#
"""Fetch µcad's command line tool, 'mucad', as this repository builds it.

µcad (https://mucad.org; AGPL-3.0-or-later) is a Rust program rather than a
Python package, so pip cannot install it into a sandbox, and its project
publishes no build of the command line tool -- only of the desktop
application. So this repository builds one, for every platform PartCAD runs
on, and publishes it as a release of its own: '.github/workflows/release.yml'
runs 'ci/build.py', which builds each platform's program from one archive of
µcad's source and every crate it needs, published beside the programs.

The 'mucad' run is always that build: the release this module pins,
downloaded once into the package's cache directory, verified against the
checksum below before it is unpacked, and kept there. A 'mucad' the machine
has installed is never used, whatever its version -- the pinned build is what
the parts are keyed by ('mucad_part.py' raises its CACHE_VERSION with it), and
a program PartCAD did not choose would make the same source into other
geometry under the same key.

Runs inside the sandbox, so it uses nothing but the standard library.
"""

import hashlib
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

PROGRAM = "mucad"

# The release of this repository the program comes from: µcad's version, and
# which build of it this repository has published. Moving either is a change
# to what every part is (see README.md, "Releasing").
VERSION = "0.7.0"
BUILD = 1
REPOSITORY = "https://github.com/partcad/partcad-mucad"

# (operating system, machine) -> the Rust target the release builds for it.
# The release workflow builds exactly these; a test holds the two together.
TARGETS = {
    ("linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("linux", "aarch64"): "aarch64-unknown-linux-gnu",
    ("darwin", "x86_64"): "x86_64-apple-darwin",
    ("darwin", "aarch64"): "aarch64-apple-darwin",
    ("windows", "x86_64"): "x86_64-pc-windows-msvc",
}

# The Rust target of each archive of the pinned release -> the archive's
# SHA-256, as the release's 'SHA256SUMS.txt' lists it: written by
# 'python ci/build.py pin SHA256SUMS.txt'. Empty until a release is pinned; a
# release has every target or none, since it is published only once every
# platform has built.
CHECKSUMS = {
    "x86_64-unknown-linux-gnu": "6b9b18c2b530eb41eefe8807bd7f4b6274e8453a5c7090127dac161effe2bff9",
    "aarch64-unknown-linux-gnu": "9c1086df0bb55f52f7732d5d0aa9c9e041a380a67ff96009ed2fefbddf7b69d4",
    "x86_64-apple-darwin": "0fdc75f78c118fe83982618c1f38573f9ca2b6718303c7f77237a4f9ab1178da",
    "aarch64-apple-darwin": "87fc0f2ed15a9ca39e4679c8868830dd323a0784b05988672d25b561d80b65be",
    "x86_64-pc-windows-msvc": "5852037959674ea89291231dcd72a742ed190f6bc31a67ab9599b7bb0a661f6e",
}

MACHINES = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}

# What 'mucad' is run with, on top of the caller's environment: its diagnostics
# without the terminal colours they are otherwise drawn in, even into a pipe.
QUIET_ENVIRONMENT = {"NO_COLOR": "1"}

# How many times a download is tried, waiting twice as long after each failure.
ATTEMPTS = 4
FIRST_WAIT = 2


def release(version=None, build=None):
    """The tag of a release of this repository, the pinned one by default: 'mucad-0.7.0-1'."""
    return "%s-%s-%d" % (PROGRAM, VERSION if version is None else version, BUILD if build is None else build)


def asset(target, version=None, build=None):
    """The name of the archive a release publishes for 'target'."""
    return "%s-%s.%s" % (release(version, build), target, "zip" if "-windows-" in target else "tar.gz")


def release_url(version=None, build=None):
    """Where the archives of a release are downloaded from."""
    return "%s/releases/download/%s/" % (REPOSITORY, release(version, build))


def environment():
    """The environment to run 'mucad' in."""
    return {**os.environ, **QUIET_ENVIRONMENT}


def host():
    """This machine as TARGETS spells it: ('linux', 'x86_64') and so on."""
    return platform.system().lower(), MACHINES.get(platform.machine().lower(), platform.machine().lower())


def _suffix():
    return ".exe" if host()[0] == "windows" else ""


def default_cache_dir():
    """This package's own directory, for a PartCAD that hands scripts no 'cache_dir'."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")


def available():
    """The platforms the pinned release has a build for, as 'linux/x86_64' and so on."""
    return ["%s/%s" % key for key, target in TARGETS.items() if target in CHECKSUMS]


def _transient(error):
    """Whether trying again could give a different answer: a server error or a dropped connection."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code >= 500 or error.code == 429
    return isinstance(error, (urllib.error.URLError, ConnectionError, TimeoutError))


def fetch(url, path):
    """Download 'url' to 'path', trying again while the failure is one that passes."""
    for attempt in range(ATTEMPTS):
        try:
            with urllib.request.urlopen(url, timeout=600) as response, open(path, "wb") as f:
                shutil.copyfileobj(response, f)
            return
        except Exception as e:
            if attempt == ATTEMPTS - 1 or not _transient(e):
                raise
            time.sleep(FIRST_WAIT * 2**attempt)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def version_of(path):
    """The version the 'mucad' at 'path' says it is ('mucad 0.7.0' on '--version'), or None."""
    try:
        result = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=60, check=False, env=environment()
        )
    except (OSError, subprocess.SubprocessError):
        return None
    words = (result.stdout or "").split()
    return words[1] if result.returncode == 0 and len(words) >= 2 and words[0] == PROGRAM else None


def _unpack(archive, directory):
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(directory)
    else:
        with tarfile.open(archive) as t:
            if hasattr(tarfile, "data_filter"):
                t.extractall(directory, filter="data")
            else:
                t.extractall(directory)


def executable(cache_dir=None):
    """The path of the pinned build of 'mucad', downloaded into 'cache_dir' if it is not there yet."""
    system, machine = host()
    target = TARGETS.get((system, machine))
    if target not in CHECKSUMS:
        raise RuntimeError(
            "partcad-mucad publishes no build of µcad %s for %s/%s; it has builds for %s"
            % (VERSION, system, machine, ", ".join(available()) or "no platform yet")
        )
    name = asset(target)
    program = PROGRAM + _suffix()
    directory = os.path.join(cache_dir or default_cache_dir(), PROGRAM, release(), target)
    exe = os.path.join(directory, program)
    if os.path.isfile(exe):
        return exe

    os.makedirs(os.path.dirname(directory), exist_ok=True)
    # Unpacked beside the target and moved into place in one rename, so that
    # two parts built at once never see half a download: the loser of the
    # race finds the winner's copy and uses that.
    staging = tempfile.mkdtemp(prefix=".download-", dir=os.path.dirname(directory))
    try:
        archive = os.path.join(staging, name)
        fetch(release_url() + name, archive)
        if _sha256(archive) != CHECKSUMS[target]:
            raise RuntimeError("%s does not match its published checksum; refusing to run it" % name)

        unpacked = os.path.join(staging, "unpacked")
        _unpack(archive, unpacked)
        payload = os.path.join(staging, "payload")
        os.makedirs(payload)
        for root, _dirs, files in os.walk(unpacked):
            if program in files:
                shutil.move(os.path.join(root, program), os.path.join(payload, program))
                break
        else:
            raise RuntimeError("%s holds no %s" % (name, program))
        os.chmod(os.path.join(payload, program), 0o755)
        said = version_of(os.path.join(payload, program))
        if said != VERSION:
            raise RuntimeError(
                "the %s in %s says it is µcad %s, not %s; refusing to run it" % (program, name, said, VERSION)
            )

        try:
            os.replace(payload, directory)
        except OSError:
            if not os.path.isfile(exe):
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return exe
