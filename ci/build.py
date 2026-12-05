#
# PartCAD, 2026
#
# Licensed under Apache License, Version 2.0.
#
"""Build µcad's command line tool for a release of this repository.

What '.github/workflows/release.yml' runs, and what a person can run by hand to
see what it does:

  python ci/build.py plan
      the release this builds, as GitHub Actions outputs ('tag=...');

  python ci/build.py source dist
      µcad's crate as crates.io publishes it -- checked against the checksum
      crates.io's index records for it -- with every crate its lock file names
      vendored beside it ('cargo vendor --locked'), packed into
      'dist/mucad-<version>-<build>-source.tar.gz';

  python ci/build.py build dist/mucad-<version>-<build>-source.tar.gz <target> dist
      that archive unpacked and built for one Rust target, offline and to its
      lock file ('cargo build --release --frozen'), the program tried on the
      models in 'tests/', and packed into
      'dist/mucad-<version>-<build>-<target>.<tar.gz|zip>' with µcad's licence
      and the licence of every crate it is built from;

  python ci/build.py notes dist/SHA256SUMS.txt
      the release's notes;

  python ci/build.py pin SHA256SUMS.txt
      'mucad_tool.py' moved to the release: its VERSION and BUILD, and the
      checksum of every platform's archive, from the release's checksums.

Every platform's program is built from that one source archive, which the
release publishes beside the programs. µcad's licence, the GNU AGPL, asks
whoever conveys its object code to offer its Corresponding Source, and this is
that source, complete: it builds the program again with nothing but Rust.

Needs Python 3.11 or newer (tomllib), cargo, and numpy for trying a program.
"""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import mucad_tool  # noqa: E402 - the package's own module, beside this directory

# The release this builds: µcad's version, and which build of it this is. The
# scripts go on downloading the release 'mucad_tool.py' pins until this one is
# out, and are then moved to it in a commit of their own (README.md,
# "Releasing").
VERSION = "0.7.0"
BUILD = 1

# The Rust toolchain every platform is built with: one, so that a release is
# one compiler's reading of the source. µcad 0.7.0 asks for 1.91 or newer.
RUST = "1.100.1"

# The oldest macOS the programs run on.
MACOS = "11.0"

CRATE = "mucad"
INDEX = "https://index.crates.io/mu/ca/mucad"
CRATE_URL = "https://static.crates.io/crates/%s/%s-%s.crate"
UPSTREAM = "https://codeberg.org/mucad/mucad"

# What a crate's licence is in, at the top of its directory.
LICENCE_FILE = re.compile(r"^(licen[cs]e|copying|copyright|notice|unlicense)", re.IGNORECASE)


def tag():
    return mucad_tool.release(VERSION, BUILD)


def source_name():
    return "%s-source" % tag()


def say(message):
    print(message, flush=True)


def run(command, **kwargs):
    say("$ " + " ".join(command))
    return subprocess.run(command, check=True, **kwargs)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def index_checksum(index, version):
    """The SHA-256 crates.io's index records for 'version', from the index's lines (one JSON object each)."""
    for line in index.splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        if entry.get("vers") == version:
            if entry.get("yanked"):
                raise SystemExit("µcad %s is yanked on crates.io; build another release" % version)
            return entry["cksum"]
    raise SystemExit("crates.io has no µcad %s" % version)


def third_party_licences(vendor):
    """The licence of every crate in 'vendor', in one text: each one's name, version, licence and licence files."""
    rule = "=" * 78 + "\n"
    parts = [
        "The crates µcad's command line tool is built from, with their licences.\n"
        "\n"
        "µcad's own crates (mucad, mucad-*) are under the GNU AGPL 3.0 or later: see LICENSE.\n"
        "Every crate here is in the source archive this program was built from, as crates.io publishes it.\n"
        "\n"
    ]
    for crate in sorted(os.listdir(vendor)):
        directory = os.path.join(vendor, crate)
        manifest = os.path.join(directory, "Cargo.toml")
        if not os.path.isfile(manifest):
            continue
        with open(manifest, "rb") as f:
            package = tomllib.load(f).get("package", {})
        stated = package.get("license") or (
            "see %s" % package["license-file"] if package.get("license-file") else "not stated"
        )
        parts.append(rule + "%s %s: %s\n" % (package.get("name", crate), package.get("version", ""), stated))
        files = sorted(
            name
            for name in os.listdir(directory)
            if LICENCE_FILE.match(name) and os.path.isfile(os.path.join(directory, name))
        )
        for name in files:
            with open(os.path.join(directory, name), encoding="utf-8", errors="replace") as f:
                parts.append("\n--- %s ---\n\n%s\n" % (name, f.read().strip()))
        if not files:
            parts.append("\n(The crate carries no licence file.)\n")
        parts.append("\n")
    return "".join(parts)


def _owned_by_nobody(info):
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def _unpack(archive, directory):
    with tarfile.open(archive) as t:
        if hasattr(tarfile, "data_filter"):
            t.extractall(directory, filter="data")
        else:
            t.extractall(directory)


def _building(checksum):
    return """\
# µcad {version}, as partcad-mucad builds it

The source of the `mucad` programs in release `{tag}` of https://github.com/partcad/partcad-mucad:

* µcad's `{crate}` crate, version {version}, exactly as crates.io publishes it (SHA-256 `{checksum}`, as
  crates.io's index records it), with its lock file, `Cargo.lock`;
* `vendor/`: every crate that lock file names, as crates.io publishes them (`cargo vendor --locked
  --versioned-dirs`), and `.cargo/config.toml`, which builds from them instead of from crates.io;
* `LICENSE`: µcad's licence, the GNU Affero General Public License 3.0, from its repository
  ({upstream}) at `v{version}`; and `THIRD-PARTY-LICENSES.txt`, the licence of every vendored crate.

To build the program with Rust {rust} (µcad {version} needs 1.91 or newer), offline and to the lock file:

    cargo build --release --frozen

The program is `target/release/mucad`. The release builds each platform with `--target <triple>`; macOS with
`MACOSX_DEPLOYMENT_TARGET={macos}`, and Windows with `RUSTFLAGS="-C target-feature=+crt-static"`, so that the
program needs no Visual C++ runtime installed.
""".format(
        version=VERSION,
        tag=tag(),
        crate=CRATE,
        checksum=checksum,
        upstream=UPSTREAM,
        rust=RUST,
        macos=MACOS,
    )


def source(dist):
    """Pack the source every program of the release is built from into 'dist'; return the archive's path."""
    os.makedirs(dist, exist_ok=True)
    work = tempfile.mkdtemp(prefix="mucad-source-")
    try:
        index = os.path.join(work, "index")
        mucad_tool.fetch(INDEX, index)
        with open(index, encoding="utf-8") as f:
            checksum = index_checksum(f.read(), VERSION)
        crate = os.path.join(work, "%s-%s.crate" % (CRATE, VERSION))
        mucad_tool.fetch(CRATE_URL % (CRATE, CRATE, VERSION), crate)
        if sha256(crate) != checksum:
            raise SystemExit("%s is not the crate crates.io's index records (%s)" % (os.path.basename(crate), checksum))
        say("%s: %s, as crates.io's index records it" % (os.path.basename(crate), checksum))

        unpacked = os.path.join(work, "crate")
        _unpack(crate, unpacked)
        root = os.path.join(work, source_name())
        os.replace(os.path.join(unpacked, "%s-%s" % (CRATE, VERSION)), root)

        config = run(
            ["cargo", "vendor", "--locked", "--versioned-dirs", "vendor"],
            cwd=root,
            stdout=subprocess.PIPE,
            text=True,
        ).stdout
        os.makedirs(os.path.join(root, ".cargo"))
        with open(os.path.join(root, ".cargo", "config.toml"), "w", encoding="utf-8", newline="\n") as f:
            f.write(config)
        shutil.copyfile(os.path.join(HERE, "mucad-LICENSE.txt"), os.path.join(root, "LICENSE"))
        with open(os.path.join(root, "THIRD-PARTY-LICENSES.txt"), "w", encoding="utf-8", newline="\n") as f:
            f.write(third_party_licences(os.path.join(root, "vendor")))
        with open(os.path.join(root, "BUILDING.md"), "w", encoding="utf-8", newline="\n") as f:
            f.write(_building(checksum))

        archive = os.path.join(dist, source_name() + ".tar.gz")
        with tarfile.open(archive, "w:gz") as t:
            t.add(root, arcname=source_name(), filter=_owned_by_nobody)
        say("%s: %d bytes" % (archive, os.path.getsize(archive)))
        return archive
    finally:
        shutil.rmtree(work, ignore_errors=True)


def try_program(exe):
    """Refuse a program that is not µcad VERSION, or that does not make the tests' models into what they are."""
    import numpy as np

    import mucad_mesh

    said = mucad_tool.version_of(exe)
    if said != VERSION:
        raise SystemExit("%s says it is µcad %s, not %s" % (exe, said, VERSION))
    say("%s: mucad %s" % (exe, said))

    models = os.path.join(ROOT, "tests")
    with tempfile.TemporaryDirectory(prefix="mucad-try-") as scratch:

        def export(model):
            glb = os.path.join(scratch, model.replace(".mu", ".glb"))
            result = subprocess.run(
                [exe, "export", os.path.join(models, model), glb],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=mucad_tool.environment(),
                check=False,
            )
            said = (result.stdout or "") + (result.stderr or "")
            if result.returncode != 0:
                return None, said
            with open(glb, "rb") as f:
                return mucad_mesh.read_glb(f.read()), said

        meshes, said = export("cube.mu")
        if meshes is None or len(meshes) != 1:
            raise SystemExit("cube.mu is not one cube:\n%s" % said)
        low, high = meshes[0].points.min(axis=0), meshes[0].points.max(axis=0)
        if not (np.allclose(low, -5, atol=1e-3) and np.allclose(high, 5, atol=1e-3)):
            raise SystemExit("cube.mu is not 10 mm across, centred: %s to %s" % (low, high))

        meshes, said = export("colors.mu")
        if meshes is None or [m.rgba is not None for m in meshes] != [True, True, False]:
            raise SystemExit("colors.mu is not two coloured parts and one plain one:\n%s" % said)
        if not np.allclose(meshes[0].rgba, (1.0, 0.5, 0.0, 1.0), atol=0.01):
            raise SystemExit("colors.mu's cube is not orange: %s" % (meshes[0].rgba,))

        meshes, said = export("flat.mu")
        if meshes is not None or "Cannot export a 2D model" not in said:
            raise SystemExit("flat.mu, a sketch, was not refused as a 2D model:\n%s" % said)
    say("%s: a cube, three parts in their colours, and a sketch refused" % exe)


def _readme(target):
    commit = os.environ.get("GITHUB_SHA")
    built = "%s/%s" % (os.environ.get("GITHUB_SERVER_URL", "https://github.com"), _repository())
    if commit:
        built += "/commit/" + commit
    return """\
µcad {version}'s command line tool, mucad, for {target}.

Built for PartCAD by {built}, with Rust {rust}, from {source}.tar.gz, which
release {tag} publishes beside this archive: µcad's crate as crates.io
publishes it, with every crate it needs. BUILDING.md in it says how to build
it again.

µcad (https://mucad.org, {upstream}) is free software, under the GNU Affero
General Public License, version 3 or later: see LICENSE. The crates it is built
with are under their own licences: see THIRD-PARTY-LICENSES.txt.
""".format(
        version=VERSION,
        target=target,
        built=built,
        rust=RUST,
        source=source_name(),
        tag=tag(),
        upstream=UPSTREAM,
    )


def _repository():
    return os.environ.get("GITHUB_REPOSITORY", "partcad/partcad-mucad")


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def package(exe, root, target, dist):
    """Pack the program, µcad's licence and its crates' into the release's archive for 'target'; return its path."""
    name = mucad_tool.asset(target, VERSION, BUILD)
    top = mucad_tool.release(VERSION, BUILD) + "-" + target
    files = [
        (os.path.basename(exe), _read(exe), 0o755),
        ("LICENSE", _read(os.path.join(root, "LICENSE")), 0o644),
        ("THIRD-PARTY-LICENSES.txt", _read(os.path.join(root, "THIRD-PARTY-LICENSES.txt")), 0o644),
        ("README.txt", _readme(target).encode("utf-8"), 0o644),
    ]
    os.makedirs(dist, exist_ok=True)
    archive = os.path.join(dist, name)
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for member, data, mode in files:
                info = zipfile.ZipInfo("%s/%s" % (top, member), date_time=(2026, 1, 1, 0, 0, 0))
                info.external_attr = (0o100000 | mode) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, data)
    else:
        with tarfile.open(archive, "w:gz") as t:
            for member, data, mode in files:
                info = _owned_by_nobody(tarfile.TarInfo("%s/%s" % (top, member)))
                info.size, info.mode = len(data), mode
                t.addfile(info, io.BytesIO(data))
    say("%s: %d bytes, %s" % (archive, os.path.getsize(archive), sha256(archive)))
    return archive


def build(source_archive, target, dist):
    """Build 'target' from 'source_archive', try the program, and pack it into 'dist'; return the archive's path."""
    work = tempfile.mkdtemp(prefix="mucad-build-")
    try:
        _unpack(source_archive, work)
        root = os.path.join(work, source_name())
        environment = dict(os.environ, CARGO_TARGET_DIR=os.path.join(work, "target"))
        if target.endswith("-apple-darwin"):
            environment.setdefault("MACOSX_DEPLOYMENT_TARGET", MACOS)
        if target.endswith("-windows-msvc"):
            environment["RUSTFLAGS"] = (environment.get("RUSTFLAGS", "") + " -C target-feature=+crt-static").strip()
        run(["rustc", "--version"], cwd=root, env=environment)
        run(["cargo", "build", "--release", "--frozen", "--target", target], cwd=root, env=environment)
        suffix = ".exe" if "-windows-" in target else ""
        exe = os.path.join(work, "target", target, "release", mucad_tool.PROGRAM + suffix)
        try_program(exe)
        return package(exe, root, target, dist)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def checksums(sums):
    """The checksum of every platform's archive of this release, by target, from a 'SHA256SUMS.txt'."""
    archives = {mucad_tool.asset(target, VERSION, BUILD): target for target in mucad_tool.TARGETS.values()}
    found = {}
    with open(sums, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                digest, name = line.split(None, 1)
                name = name.strip().lstrip("*")
                if name in archives:
                    found[archives[name]] = digest.lower()
    missing = sorted(set(archives.values()) - set(found))
    if missing:
        raise SystemExit("%s has no archive of %s for %s" % (sums, tag(), ", ".join(missing)))
    return {target: found[target] for target in mucad_tool.TARGETS.values()}


def notes(sums):
    """The notes of the release whose checksums are 'sums'."""
    found = checksums(sums)
    return """\
µcad {version}'s command line tool, `mucad`, as this repository builds it for PartCAD -- build {build}, with Rust \
{rust} -- for Linux (x86_64, aarch64), macOS (Apple silicon, Intel) and Windows (x86_64).

Every archive is built, offline, from `{source}.tar.gz`: µcad's crate as crates.io publishes it, with every crate \
its lock file names (see `BUILDING.md` in it). µcad is under the GNU Affero General Public License 3.0 or later; each \
archive carries its licence and those of the crates it is built from.

PartCAD downloads these once `mucad_tool.py` pins them, which `python ci/build.py pin SHA256SUMS.txt` writes:

```python
VERSION = "{version}"
BUILD = {build}
CHECKSUMS = {{
{checksums}}}
```
""".format(
        version=VERSION,
        build=BUILD,
        rust=RUST,
        source=source_name(),
        checksums="".join('    "%s": "%s",\n' % item for item in found.items()),
    )


def pin(sums, module=None):
    """Move 'mucad_tool.py' to this release: its VERSION, BUILD and every platform's checksum from 'sums'."""
    module = module or os.path.join(ROOT, "mucad_tool.py")
    found = checksums(sums)
    with open(module, encoding="utf-8") as f:
        text = f.read()
    block = "CHECKSUMS = {\n%s}" % "".join('    "%s": "%s",\n' % item for item in found.items())
    for pattern, replacement in (
        (r'^VERSION = "[^"]*"$', 'VERSION = "%s"' % VERSION),
        (r"^BUILD = \d+$", "BUILD = %d" % BUILD),
        (r"^CHECKSUMS = \{(?:\}|\n.*?^\})$", block),
    ):
        text, count = re.subn(pattern, lambda _match: replacement, text, count=1, flags=re.MULTILINE | re.DOTALL)
        if count != 1:
            raise SystemExit("%s has no line matching %s" % (module, pattern))
    with open(module, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    say("%s now downloads %s" % (os.path.basename(module), tag()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan", help="the release this builds, as GitHub Actions outputs")
    making = commands.add_parser("source", help="pack the source the programs are built from")
    making.add_argument("dist")
    building = commands.add_parser("build", help="build, try and pack the program for one target")
    building.add_argument("source_archive")
    building.add_argument("target", choices=sorted(mucad_tool.TARGETS.values()))
    building.add_argument("dist")
    writing = commands.add_parser("notes", help="the release's notes, from its checksums")
    writing.add_argument("sums")
    pinning = commands.add_parser("pin", help="move mucad_tool.py to this release, from its checksums")
    pinning.add_argument("sums")
    arguments = parser.parse_args(argv)

    if arguments.command == "plan":
        print("tag=%s\nversion=%s\nbuild=%d\nrust=%s" % (tag(), VERSION, BUILD, RUST))
    elif arguments.command == "source":
        source(arguments.dist)
    elif arguments.command == "build":
        build(arguments.source_archive, arguments.target, arguments.dist)
    elif arguments.command == "notes":
        sys.stdout.write(notes(arguments.sums))
    else:
        pin(arguments.sums)


if __name__ == "__main__":
    main()
