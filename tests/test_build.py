#
# PartCAD, 2026
#
# Licensed under Apache License, Version 2.0.
#
"""How a release is built ('ci/build.py'), short of building one.

Building µcad takes cargo and minutes, and is what the release workflow does
on every platform; these check the rest offline: which crate a release is
built from, what a release's archives hold, how the scripts are moved to one --
and that an archive the release packs is one 'mucad_tool.py' downloads.
"""

import hashlib
import importlib.util
import io
import json
import os
import re
import sys
import tarfile
import zipfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, PLUGIN)

pytest.importorskip("tomllib", reason="ci/build.py reads crates' manifests with tomllib (Python 3.11)")


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def build():
    return _module("ci_build", os.path.join(PLUGIN, "ci", "build.py"))


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_crate_is_the_one_crates_io_s_index_records(build):
    index = "\n".join(
        json.dumps({"name": "mucad", "vers": version, "cksum": _sha(version), "yanked": yanked})
        for version, yanked in (("0.6.0", False), (build.VERSION, False), ("9.9.9", True))
    )
    assert build.index_checksum(index, build.VERSION) == _sha(build.VERSION)
    with pytest.raises(SystemExit, match="yanked"):
        build.index_checksum(index, "9.9.9")
    with pytest.raises(SystemExit, match="crates.io has no µcad 1.2.3"):
        build.index_checksum(index, "1.2.3")


def test_every_crate_s_licence_is_collected(build, tmp_path):
    vendor = tmp_path / "vendor"
    (vendor / "serde-1.0.0").mkdir(parents=True)
    (vendor / "serde-1.0.0" / "Cargo.toml").write_text(
        '[package]\nname = "serde"\nversion = "1.0.0"\nlicense = "MIT OR Apache-2.0"\n', encoding="utf-8"
    )
    (vendor / "serde-1.0.0" / "LICENSE-MIT").write_text("Permission is hereby granted", encoding="utf-8")
    (vendor / "serde-1.0.0" / "src").mkdir()
    (vendor / "mucad-core-0.7.0").mkdir()
    (vendor / "mucad-core-0.7.0" / "Cargo.toml").write_text(
        '[package]\nname = "mucad-core"\nversion = "0.7.0"\nlicense = "AGPL-3.0-or-later"\n', encoding="utf-8"
    )
    text = build.third_party_licences(str(vendor))
    assert "serde 1.0.0: MIT OR Apache-2.0\n\n--- LICENSE-MIT ---\n\nPermission is hereby granted" in text
    assert "mucad-core 0.7.0: AGPL-3.0-or-later\n\n(The crate carries no licence file.)" in text
    assert text.index("mucad-core") < text.index("serde")


def _targets(build):
    return list(build.mucad_tool.TARGETS.values())


def _sums(build, tmp_path, digest=_sha):
    """A release's SHA256SUMS.txt, as 'sha256sum' writes it, with the source archive beside the programs."""
    lines = ["%s  %s-source.tar.gz" % (_sha("source"), build.tag())]
    lines += ["%s  %s" % (digest(t), build.mucad_tool.asset(t, build.VERSION, build.BUILD)) for t in _targets(build)]
    sums = tmp_path / "SHA256SUMS.txt"
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sums


def _without_pins(text):
    text = re.sub(r"^CHECKSUMS = \{(?:\}|\n.*?^\})$", "", text, flags=re.MULTILINE | re.DOTALL)
    return re.sub(r"^(VERSION|BUILD) = .*$", "", text, flags=re.MULTILINE)


def test_the_scripts_are_moved_to_a_release_by_its_checksums(build, tmp_path):
    module = tmp_path / "mucad_tool.py"
    with open(os.path.join(PLUGIN, "mucad_tool.py"), encoding="utf-8") as f:
        original = f.read()
    module.write_text(original.replace("BUILD = %d" % build.BUILD, "BUILD = 0"), encoding="utf-8")

    for digest in (_sha, lambda target: _sha(target + " again")):
        build.pin(str(_sums(build, tmp_path, digest)), module=str(module))
        # Read from its text: rewritten within a second at the same size, the
        # module's cached bytecode would pass for it.
        pinned = {}
        exec(compile(module.read_text(encoding="utf-8"), str(module), "exec"), pinned)
        assert (pinned["VERSION"], pinned["BUILD"]) == (build.VERSION, build.BUILD)
        assert pinned["CHECKSUMS"] == {target: digest(target) for target in _targets(build)}
        assert list(pinned["CHECKSUMS"]) == _targets(build)
    # Nothing else in the module moved.
    assert _without_pins(module.read_text(encoding="utf-8")) == _without_pins(original)


def test_a_release_missing_a_platform_is_not_pinned(build, tmp_path):
    sums = _sums(build, tmp_path)
    lines = sums.read_text(encoding="utf-8").splitlines()
    sums.write_text("\n".join(line for line in lines if "windows" not in line) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="no archive of .* for x86_64-pc-windows-msvc"):
        build.checksums(str(sums))


def test_the_notes_say_what_to_pin(build, tmp_path):
    notes = build.notes(str(_sums(build, tmp_path)))
    assert '\nVERSION = "%s"\nBUILD = %d\n' % (build.VERSION, build.BUILD) in notes
    for target in _targets(build):
        assert '    "%s": "%s",\n' % (target, _sha(target)) in notes


@pytest.mark.parametrize("target", ["x86_64-unknown-linux-gnu", "x86_64-pc-windows-msvc"])
def test_an_archive_the_release_packs_is_one_the_scripts_download(build, target, tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    (root / "LICENSE").write_text("GNU AFFERO GENERAL PUBLIC LICENSE", encoding="utf-8")
    (root / "THIRD-PARTY-LICENSES.txt").write_text("serde 1.0.0: MIT", encoding="utf-8")
    exe = tmp_path / ("mucad.exe" if "windows" in target else "mucad")
    exe.write_text('#!/bin/sh\necho "mucad %s"\n' % build.VERSION, encoding="utf-8")
    archive = build.package(str(exe), str(root), target, str(tmp_path / "dist"))

    top = "%s-%s/" % (build.tag(), target)
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            members = {info.filename: (info.external_attr >> 16) & 0o777 for info in z.infolist()}
    else:
        with tarfile.open(archive) as t:
            members = {info.name: info.mode for info in t.getmembers()}
    assert members == {
        top + exe.name: 0o755,
        top + "LICENSE": 0o644,
        top + "THIRD-PARTY-LICENSES.txt": 0o644,
        top + "README.txt": 0o644,
    }

    # The scripts, pinned to this archive, download it and find the program.
    tool = build.mucad_tool
    with open(archive, "rb") as f:
        data = f.read()
    system = {"x86_64-unknown-linux-gnu": ("linux", "x86_64"), "x86_64-pc-windows-msvc": ("windows", "x86_64")}
    monkeypatch.setattr(tool, "host", lambda: system[target])
    monkeypatch.setattr(tool, "VERSION", build.VERSION)
    monkeypatch.setattr(tool, "BUILD", build.BUILD)
    monkeypatch.setattr(tool, "CHECKSUMS", {target: hashlib.sha256(data).hexdigest()})
    monkeypatch.setattr(tool, "version_of", lambda path: build.VERSION if os.path.isfile(path) else None)
    monkeypatch.setattr(tool.urllib.request, "urlopen", lambda url, timeout=None: io.BytesIO(data))
    found = tool.executable(str(tmp_path / "cache"))
    with open(found, encoding="utf-8") as f:
        assert f.read() == exe.read_text(encoding="utf-8")
