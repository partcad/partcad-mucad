#
# PartCAD, 2026
#
# Licensed under Apache License, Version 2.0.
#
"""The µcad plugin, as a workspace uses it.

Three kinds of test, and the split is what a contributor can run where:

* The scripts' own logic -- what a source's top-level values are and how a
  parameter is spelled over one, which files a source loads, what a GLB file
  µcad writes holds and which bodies its triangles bound, how the pinned build
  of 'mucad' is downloaded and checked -- needs the standard library, numpy and
  pytest. It is checked offline.
* Compiling a model needs 'mucad' itself: the build 'mucad_tool.py' pins,
  downloaded into this package's '.cache/' on first use, and OCP for the parts
  it makes. Those tests skip where the pinned release has no build for the
  machine, or OCP is not installed.
* Everything else needs PartCAD: the package beside this file imports the
  plugin and declares parts written in µcad. Those tests are skipped where
  PartCAD is not installed, and the ones that build a part are marked 'slow':
  the first of them builds PartCAD's sandbox.

Run them with `pytest`; `pytest -m "not slow"` for the quick ones only.
"""

import asyncio
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import stat
import struct
import sys
import tarfile
import urllib.error
import uuid
import zipfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)

# The siblings import each other by bare name, as they do in the sandbox.
sys.path.insert(0, PLUGIN)


def _module(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(PLUGIN, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def source():
    return _module("mucad_source")


@pytest.fixture
def mesh():
    pytest.importorskip("numpy")
    return _module("mucad_mesh")


@pytest.fixture
def tool():
    return _module("mucad_tool")


@pytest.fixture
def part():
    return _module("mucad_part")


# --------------------------------------------------------------------------- #
# A source's values                                                           #
# --------------------------------------------------------------------------- #

SOURCE = """\
//! A test of what is read at the top level.
use std::geo3d::*;

/// A constant, with its documentation.
pub const SIZE = 10mm;
const COUNT = 3;
gap: Length = 5mm; // typed
label = "a {SIZE:.1} \\"quoted\\" text; = not a statement";
angles = [0°, 90°, 180°];
ratio = 1.5;
flag = true;
height = SIZE * 2 + gap;

/* a block comment: fake = 1mm; */
part Inner(w: Length) {
    inner = w * 2; // not at the top level
    Cube(inner);
}

#[color = "red"]
cube = Cube(SIZE);
{ cube; }.translate(x = 1mm);
after = 2"; // two inches, not a string
mod parts { pub const P = 1mm; }
last = 1..4;
"""


def test_every_character_is_in_a_token(source):
    assert "".join(token.text for token in source.tokenize(SOURCE)) == SOURCE


def test_the_top_level_values_are_read_and_nothing_else(source):
    values = source.top_level_values(SOURCE)
    assert list(values) == [
        "SIZE",
        "COUNT",
        "gap",
        "label",
        "angles",
        "ratio",
        "flag",
        "height",
        "cube",
        "after",
        "last",
    ]
    assert values["SIZE"].const and not values["gap"].const
    texts = {name: SOURCE[value.start : value.end] for name, value in values.items()}
    assert texts["gap"] == "5mm"
    assert texts["label"].startswith('"a {SIZE:.1}') and texts["label"].endswith('statement"')
    assert texts["height"] == "SIZE * 2 + gap"
    assert texts["cube"] == "Cube(SIZE)"
    assert texts["after"] == '2"'
    assert texts["last"] == "1..4"


@pytest.mark.parametrize(
    "text, kind, unit, integer",
    [
        ("50mm", "number", "mm", False),
        ("-1.5mm", "number", "mm", False),
        ("90°", "number", "°", False),
        ("42", "number", "", True),
        ("1.5", "number", "", False),
        ("1e3", "number", "", False),
        ('"text"', "string", "", False),
        ("true", "bool", "", False),
        ("SIZE * 2", "other", "", False),
        ("Cube(1mm)", "other", "", False),
    ],
)
def test_a_literal_is_told_from_an_expression(source, text, kind, unit, integer):
    literal = source.literal_of(source.significant(source.tokenize(text)))
    assert (literal.kind, literal.unit, literal.integer) == (kind, unit, integer)


def test_a_list_of_one_kind_of_literal_says_what_its_items_are(source):
    literal = source.literal_of(source.significant(source.tokenize("[0°, 90°, 180°]")))
    assert literal.kind == "list" and literal.item.unit == "°"
    mixed = source.literal_of(source.significant(source.tokenize("[1mm, 2]")))
    assert mixed.kind == "list" and mixed.item is None


@pytest.mark.parametrize(
    "name, value, spelled",
    [
        ("SIZE", 60, "60mm"),
        ("SIZE", 12.5, "12.5mm"),
        ("SIZE", 60.0, "60mm"),
        ("SIZE", "6cm", "6cm"),
        ("COUNT", 4, "4"),
        ("COUNT", 4.0, "4"),
        ("ratio", 2, "2.0"),
        ("ratio", 0.00001, "0.00001"),
        ("flag", False, "false"),
        ("label", 'a "b" {c}\\', '"a \\"b\\" {{c}}\\\\"'),
        ("angles", [45, 135.5], "[45°, 135.5°]"),
        ("height", 7, "7"),
        ("height", "SIZE * 3", "SIZE * 3"),
    ],
)
def test_a_parameter_is_spelled_as_what_it_replaces(source, name, value, spelled):
    text = source.with_values(SOURCE, {name: value})
    value_read = source.top_level_values(text)[name]
    assert text[value_read.start : value_read.end] == spelled
    # And nothing else moved.
    original = source.top_level_values(SOURCE)[name]
    assert text[: value_read.start] == SOURCE[: original.start]
    assert text[value_read.end :] == SOURCE[original.end :]


def test_several_values_are_set_at_once_and_none_leaves_one_alone(source):
    text = source.with_values(SOURCE, {"SIZE": 20, "gap": 1, "COUNT": None})
    values = source.top_level_values(text)
    assert text[values["SIZE"].start : values["SIZE"].end] == "20mm"
    assert text[values["gap"].start : values["gap"].end] == "1mm"
    assert text[values["COUNT"].start : values["COUNT"].end] == "3"


def test_a_parameter_the_source_has_no_value_for_is_an_error(source):
    with pytest.raises(ValueError, match=r"sets no top-level value 'inner'.*it sets 'SIZE', 'COUNT', 'gap'"):
        source.with_values(SOURCE, {"inner": 1})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {"a": 1}, "  "])
def test_a_value_with_no_spelling_is_an_error(source, value):
    with pytest.raises(ValueError, match="The parameter 'SIZE'"):
        source.with_values(SOURCE, {"SIZE": value})


def test_partcad_s_own_parameters_are_not_looked_for_in_the_source(part):
    request = {"parameters": {"size": 20.0, "material": ":pla", "color": ":red", "finish": None, "gone": None}}
    assert part.overrides(request) == {"size": 20.0}


# --------------------------------------------------------------------------- #
# The files a source loads                                                    #
# --------------------------------------------------------------------------- #


def test_the_file_modules_of_the_top_level_are_read(source):
    text = "mod gears;\nmod inline { mod nested; }\nmod shafts;\nx = 1; // mod comment;\n"
    assert source.file_modules(text) == ["gears", "shafts"]


def test_modules_are_looked_for_where_mucad_looks(source, tmp_path):
    main = str(tmp_path / "box.mu")
    assert source.module_candidates(main, "lid")[0] == str(tmp_path / "box" / "lid.mu")
    assert source.module_candidates(main, "lid")[4] == str(tmp_path / "box" / "lid" / "mod.mu")
    # A library's 'lib.mu' finds its modules beside itself.
    assert source.module_candidates(str(tmp_path / "lib.mu"), "lid")[0] == str(tmp_path / "lid.mu")


def test_the_dependencies_are_every_module_and_every_one_missing(source, tmp_path):
    (tmp_path / "box").mkdir()
    (tmp_path / "box" / "lid").mkdir()
    (tmp_path / "box.mu").write_text("mod lid;\nmod hinge;\nmod missing;\n", encoding="utf-8")
    (tmp_path / "box" / "lid" / "mod.mu").write_text("// the lid\n", encoding="utf-8")
    (tmp_path / "box" / "hinge.mu").write_text("mod pin;\n", encoding="utf-8")
    (tmp_path / "box" / "hinge").mkdir()
    (tmp_path / "box" / "hinge" / "pin.mu").write_text("// the pin\n", encoding="utf-8")
    found = source.dependencies(str(tmp_path / "box.mu"))

    def looked(module, up_to):
        return source.module_candidates(str(tmp_path / "box.mu"), module)[: up_to + 1]

    # Each module as every place µcad looks for it, up to the file it finds:
    # one appearing where µcad looks first is the module from then on.
    assert looked("lid", 4)[-1] == str(tmp_path / "box" / "lid" / "mod.mu")
    assert looked("missing", 7)[-1] == str(tmp_path / "box" / "missing" / "mod.ucad")
    assert found == looked("lid", 4) + looked("hinge", 0) + looked("missing", 7) + [
        str(tmp_path / "box" / "hinge" / "pin.mu"),
    ]


def test_a_parameterized_copy_finds_the_original_s_modules(part, tmp_path):
    original = tmp_path / "work"
    (original / "box").mkdir(parents=True)
    (original / "box.mu").write_text("mod lid;\nwidth = 10mm;\nlid::Lid(width);\n", encoding="utf-8")
    (original / "box" / "lid.mu").write_text("pub part Lid(w: Length) {}\n", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    staged = part.staged(str(original / "box.mu"), {"width": 20}, str(scratch))
    assert staged == str(scratch / "box.mu")
    assert (scratch / "box.mu").read_text(encoding="utf-8") == "mod lid;\nwidth = 20mm;\nlid::Lid(width);\n"
    assert (scratch / "box" / "lid.mu").read_text(encoding="utf-8") == "pub part Lid(w: Length) {}\n"
    # The original is never written to.
    assert (original / "box.mu").read_text(encoding="utf-8").startswith("mod lid;\nwidth = 10mm;")
    # With nothing to set, the original is compiled where it is.
    assert part.staged(str(original / "box.mu"), {}, str(scratch)) == str(original / "box.mu")


@pytest.mark.parametrize(
    "value, asked",
    [(None, None), ("0.1mm", "0.1mm"), ("200%", "200%"), (0.05, "0.05mm"), (2, "2mm"), ("", None)],
)
def test_resolution_is_a_length_or_a_percentage(part, value, asked):
    assert part.resolution({"resolution": value}) == asked


def test_a_resolution_of_nothing_is_an_error(part):
    with pytest.raises(ValueError, match="more than nothing"):
        part.resolution({"resolution": 0})


def test_what_mucad_says_is_read_without_its_colours_and_chatter(part):
    text = (
        'Installing µcad standard library 0.7.0 into "/home/x/.config/mucad/lib/std-0.7.0"...\n'
        "Successfully installed µcad standard library.\n"
        "\x1b[31mparse::error\x1b[0m in /tmp/s/box.mu\n"
        "Exported '/tmp/s/part.glb'.\n"
    )
    assert part.said(text, [("/tmp/s/box.mu", "/work/box.mu")]) == "parse::error in /work/box.mu"


# --------------------------------------------------------------------------- #
# The GLB file and its bodies                                                 #
# --------------------------------------------------------------------------- #

CUBE_POINTS = [(x, y, z) for z in (0, 1) for y in (0, 1) for x in (0, 1)]
# Facing outwards, in a right-handed frame.
CUBE_TRIANGLES = [
    (0, 2, 1),
    (1, 2, 3),
    (4, 5, 6),
    (5, 7, 6),
    (0, 1, 4),
    (1, 5, 4),
    (2, 6, 3),
    (3, 6, 7),
    (0, 4, 2),
    (2, 4, 6),
    (1, 3, 5),
    (3, 7, 5),
]


def _cube(np, size=1.0, at=(0.0, 0.0, 0.0), inwards=False):
    points = np.array(CUBE_POINTS, dtype=float) * size + np.array(at)
    triangles = np.array(CUBE_TRIANGLES)
    return points, (triangles[:, ::-1] if inwards else triangles)


def _glb(parts, transform=False):
    """A GLB file written the way µcad 0.7 writes one: a node, a mesh and maybe a material per part."""
    import numpy as np

    binary = b""
    document = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "meshes": []}
    document.update({"accessors": [], "bufferViews": [], "materials": []})
    for index, (points, triangles, rgba) in enumerate(parts):
        # µcad's (x, y, z) in mm is glTF's (x, z, -y) in metres.
        gltf = np.column_stack((points[:, 0], points[:, 2], -points[:, 1])).astype("<f4") / np.float32(1000)
        for data, target, kind, component in (
            (gltf.astype("<f4").tobytes(), 34962, "VEC3", 5126),
            (np.asarray(triangles, dtype="<u4").tobytes(), 34963, "SCALAR", 5125),
        ):
            binary += b"\0" * (-len(binary) % 4)
            document["bufferViews"].append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(data)})
            count = len(points) if kind == "VEC3" else len(triangles) * 3
            document["accessors"].append(
                {
                    "bufferView": len(document["bufferViews"]) - 1,
                    "componentType": component,
                    "count": count,
                    "type": kind,
                }
            )
            binary += data
        primitive = {
            "attributes": {"POSITION": len(document["accessors"]) - 2},
            "indices": len(document["accessors"]) - 1,
        }
        if rgba is not None:
            document["materials"].append({"pbrMetallicRoughness": {"baseColorFactor": list(rgba)}})
            primitive["material"] = len(document["materials"]) - 1
        document["meshes"].append({"name": "Part %d" % (index + 1), "primitives": [primitive]})
        node = {"name": "Part %d" % (index + 1), "mesh": index}
        if transform:
            node["translation"] = [1, 0, 0]
        document["nodes"].append(node)
        document["scenes"][0]["nodes"].append(index)
    text = json.dumps(document).encode("utf-8")
    text += b" " * (-len(text) % 4)
    binary += b"\0" * (-len(binary) % 4)
    chunks = struct.pack("<II", len(text), 0x4E4F534A) + text + struct.pack("<II", len(binary), 0x004E4942) + binary
    return b"glTF" + struct.pack("<II", 2, 12 + len(chunks)) + chunks


def test_a_glb_file_is_read_back_into_millimetres_with_z_up(mesh):
    import numpy as np

    points, triangles = _cube(np, size=25.0, at=(0, 0, 100.0))
    read = mesh.read_glb(_glb([(points, triangles, (1.0, 0.5, 0.0, 1.0)), (points, triangles, None)]))
    assert [m.name for m in read] == ["Part 1", "Part 2"]
    # Rounded: 25 mm went through a float32 in metres and comes back as 25.
    assert read[0].points.tolist() == points.tolist()
    assert read[0].triangles.tolist() == triangles.tolist()
    assert read[0].rgba == (1.0, 0.5, 0.0, 1.0) and read[1].rgba is None


def test_a_glb_file_that_is_not_what_mucad_writes_is_refused(mesh):
    import numpy as np

    points, triangles = _cube(np)
    with pytest.raises(ValueError, match="transform"):
        mesh.read_glb(_glb([(points, triangles, None)], transform=True))
    with pytest.raises(ValueError, match="no GLB"):
        mesh.read_glb(b"solid ascii stl")


def test_a_closed_mesh_facing_out_is_a_solid(mesh):
    import numpy as np

    points, triangles = _cube(np, size=2.0)
    welded, found = mesh.bodies(points, triangles)
    assert [(body.kind, len(body.triangles)) for body in found] == [("solid", 12)]
    assert found[0].volume == pytest.approx(8.0)


def test_points_at_one_place_are_one_and_triangles_bounding_nothing_go(mesh):
    import numpy as np

    points, triangles = _cube(np)
    # Every triangle with points of its own, as a mesh made for drawing has,
    # and a sliver on one line.
    split = points[triangles.reshape(-1)]
    triangles = np.arange(len(split)).reshape(-1, 3)
    split = np.vstack([split, [[0, 0, 0], [0.5, 0, 0], [1, 0, 0]]])
    triangles = np.vstack([triangles, [[36, 37, 38]]])
    welded, found = mesh.bodies(split, triangles)
    assert [body.kind for body in found] == ["solid"]
    assert len(found[0].triangles) == 12 and len(np.unique(found[0].triangles)) == 8


def test_separate_pieces_are_separate_bodies(mesh):
    import numpy as np

    a, ta = _cube(np)
    b, tb = _cube(np, at=(5, 0, 0))
    welded, found = mesh.bodies(np.vstack([a, b]), np.vstack([ta, tb + 8]))
    assert [body.kind for body in found] == ["solid", "solid"]


def test_a_hollow_is_the_inner_wall_of_the_body_around_it(mesh):
    import numpy as np

    outer, to = _cube(np, size=10.0)
    inner, ti = _cube(np, size=2.0, at=(4, 4, 4), inwards=True)
    other, tt = _cube(np, size=1.0, at=(20, 0, 0))
    welded, found = mesh.bodies(np.vstack([outer, inner, other]), np.vstack([to, ti + 8, tt + 16]))
    assert [body.kind for body in found] == ["solid", "solid", "cavity"]
    assert found[0].volume == pytest.approx(1000.0) and found[2].parent == 0


def test_a_body_meshed_inside_out_alone_is_a_solid(mesh):
    import numpy as np

    points, triangles = _cube(np, inwards=True)
    welded, found = mesh.bodies(points, triangles)
    assert [body.kind for body in found] == ["solid"]
    assert mesh.signed_volume(welded, found[0].triangles) == pytest.approx(1.0)


def test_a_mesh_that_disagrees_with_itself_is_turned_outwards(mesh):
    import numpy as np

    points, triangles = _cube(np)
    triangles = triangles.copy()
    triangles[[0, 3, 7]] = triangles[[0, 3, 7], ::-1]
    assert not mesh.consistent(triangles)
    welded, found = mesh.bodies(points, triangles)
    assert [body.kind for body in found] == ["solid"]
    assert mesh.consistent(found[0].triangles)
    assert mesh.signed_volume(welded, found[0].triangles) == pytest.approx(1.0)


def test_a_mesh_that_does_not_close_is_a_shell(mesh):
    import numpy as np

    points, triangles = _cube(np)
    welded, found = mesh.bodies(points, triangles[:-2])
    assert [body.kind for body in found] == ["shell"]


def test_a_part_is_its_bodies_in_their_colours(mesh):
    pytest.importorskip("OCP")
    import numpy as np
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    outer, to = _cube(np, size=10.0)
    inner, ti = _cube(np, size=2.0, at=(4, 4, 4), inwards=True)
    plain, tp = _cube(np, size=1.0)
    meshes = [
        mesh.Mesh("Part 1", np.vstack([outer, inner]), np.vstack([to, ti + 8]), (1.0, 0.5, 0.0, 1.0)),
        mesh.Mesh("Part 2", plain + 20, tp, None),
    ]
    shape, cmf = mesh.part_of(meshes)
    assert BRepCheck_Analyzer(shape).IsValid()
    solids, faces = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, solids)
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    # Two solids, the first with a hollow; every side one face, not two triangles.
    assert solids.Extent() == 2 and faces.Extent() == 6 + 6 + 6
    assert cmf == {"solids": [{"rgba": [255, 128, 0, 1.0]}, None]}


# --------------------------------------------------------------------------- #
# Which 'mucad' is run                                                        #
# --------------------------------------------------------------------------- #

LINUX = "x86_64-unknown-linux-gnu"
WINDOWS = "x86_64-pc-windows-msvc"


def _archive(tool, target, says="mucad 0.7.0", program=None):
    """A release archive laid out as 'ci/build.py' packs one: a directory with the program and its licences."""
    windows = "-windows-" in target
    program = program or ("mucad.exe" if windows else "mucad")
    top = "%s-%s/" % (tool.release(), target)
    files = [(program, '#!/bin/sh\necho "%s"\n' % says, 0o755), ("LICENSE", "GNU AFFERO GENERAL PUBLIC LICENSE", 0o644)]
    out = io.BytesIO()
    if windows:
        with zipfile.ZipFile(out, "w") as z:
            for name, text, _mode in files:
                z.writestr(top + name, text)
    else:
        with tarfile.open(fileobj=out, mode="w:gz") as archive:
            for name, text, mode in files:
                data = text.encode("utf-8")
                info = tarfile.TarInfo(top + name)
                info.size, info.mode = len(data), mode
                archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


@pytest.fixture
def serve(tool, monkeypatch):
    """Make the pinned release hold 'archive' for 'target', and this machine that target; record what is fetched.

    What a program in an archive says it is, is read from its text rather than
    by running it, so that these run on every machine alike.
    """
    fetched = []
    monkeypatch.setattr(tool, "CHECKSUMS", {})
    monkeypatch.setattr(tool, "FIRST_WAIT", 0)
    monkeypatch.setattr(tool, "version_of", lambda path: re.search(r"mucad (\S+?)\"", open(path).read()).group(1))

    def served(archive, target=LINUX, checksum=None):
        system = {LINUX: ("linux", "x86_64"), WINDOWS: ("windows", "x86_64")}[target]
        monkeypatch.setattr(tool, "host", lambda: system)
        tool.CHECKSUMS[target] = checksum or hashlib.sha256(archive).hexdigest()

        def urlopen(url, timeout=None):
            fetched.append(url)
            return io.BytesIO(archive)

        monkeypatch.setattr(tool.urllib.request, "urlopen", urlopen)
        return fetched

    return served


def test_the_pinned_build_is_downloaded_once_into_the_cache(tool, serve, tmp_path):
    archive = _archive(tool, LINUX)
    fetched = serve(archive)
    exe = tool.executable(str(tmp_path))
    assert exe == str(tmp_path / "mucad" / tool.release() / LINUX / "mucad")
    assert "mucad 0.7.0" in open(exe).read() and os.access(exe, os.X_OK)
    assert tool.executable(str(tmp_path)) == exe
    assert fetched == [tool.release_url() + tool.asset(LINUX)]
    assert fetched[0] == "https://github.com/partcad/partcad-mucad/releases/download/%s/%s-%s.tar.gz" % (
        tool.release(),
        tool.release(),
        LINUX,
    )


def test_a_windows_build_is_a_zip(tool, serve, tmp_path):
    serve(_archive(tool, WINDOWS), target=WINDOWS)
    exe = tool.executable(str(tmp_path))
    assert exe == str(tmp_path / "mucad" / tool.release() / WINDOWS / "mucad.exe")
    assert tool.asset(WINDOWS).endswith(".zip")


def test_a_mucad_the_machine_has_is_never_used(tool, serve, tmp_path, monkeypatch):
    installed = tmp_path / "bin"
    (installed / ".cargo" / "bin").mkdir(parents=True)
    for directory in (installed, installed / ".cargo" / "bin"):
        (directory / "mucad").write_text('#!/bin/sh\necho "mucad %s"\n' % tool.VERSION, encoding="utf-8")
        (directory / "mucad").chmod(0o755)
    monkeypatch.setenv("PATH", str(installed) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("HOME", str(installed))
    monkeypatch.setenv("CARGO_HOME", str(installed / ".cargo"))
    fetched = serve(_archive(tool, LINUX))
    cache = tmp_path / "cache"
    assert tool.executable(str(cache)) == str(cache / "mucad" / tool.release() / LINUX / "mucad")
    assert len(fetched) == 1


def _left_behind(tool, cache):
    """What a failed download left in 'cache': nothing, if it cleaned up after itself."""
    release = cache / "mucad" / tool.release()
    return sorted(os.listdir(release)) if release.exists() else []


def test_an_archive_that_is_not_the_published_one_is_refused(tool, serve, tmp_path):
    serve(_archive(tool, LINUX), checksum="0" * 64)
    with pytest.raises(RuntimeError, match="does not match its published checksum"):
        tool.executable(str(tmp_path))
    assert _left_behind(tool, tmp_path) == []


def test_a_build_of_another_version_is_refused(tool, serve, tmp_path):
    serve(_archive(tool, LINUX, says="mucad 0.6.3"))
    with pytest.raises(RuntimeError, match="says it is µcad 0.6.3, not %s" % re.escape(tool.VERSION)):
        tool.executable(str(tmp_path))
    assert _left_behind(tool, tmp_path) == []


def test_an_archive_without_the_program_is_refused(tool, serve, tmp_path):
    serve(_archive(tool, LINUX, program="microcad"))
    with pytest.raises(RuntimeError, match="holds no mucad"):
        tool.executable(str(tmp_path))
    assert _left_behind(tool, tmp_path) == []


def test_a_download_is_tried_again_while_the_failure_passes(tool, serve, tmp_path, monkeypatch):
    archive = _archive(tool, LINUX)
    serve(archive)
    answers = [urllib.error.HTTPError("u", 503, "Service Unavailable", {}, None), ConnectionResetError(), archive]

    def urlopen(url, timeout=None):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(tool.urllib.request, "urlopen", urlopen)
    assert os.path.isfile(tool.executable(str(tmp_path)))
    assert answers == []


def test_a_download_that_is_not_there_is_not_tried_again(tool, serve, tmp_path, monkeypatch):
    serve(_archive(tool, LINUX))
    tried = []

    def urlopen(url, timeout=None):
        tried.append(url)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(tool.urllib.request, "urlopen", urlopen)
    with pytest.raises(urllib.error.HTTPError):
        tool.executable(str(tmp_path))
    assert len(tried) == 1


def test_a_machine_without_a_build_says_which_have_one(tool, serve, monkeypatch):
    serve(_archive(tool, LINUX))
    monkeypatch.setattr(tool, "host", lambda: ("freebsd", "x86_64"))
    with pytest.raises(RuntimeError, match="no build of µcad .* for freebsd/x86_64; it has builds for linux/x86_64$"):
        tool.executable()


def test_a_release_is_pinned_for_every_target_or_none(tool):
    assert not tool.CHECKSUMS or sorted(tool.CHECKSUMS) == sorted(tool.TARGETS.values())
    for target, sha256 in tool.CHECKSUMS.items():
        assert re.fullmatch(r"[0-9a-f]{64}", sha256), target


def test_the_release_workflow_builds_every_target(tool):
    with open(os.path.join(PLUGIN, ".github", "workflows", "release.yml"), encoding="utf-8") as f:
        built = re.findall(r"target: ([\w-]+)", f.read())
    assert sorted(built) == sorted(tool.TARGETS.values())


@pytest.mark.skipif(os.name == "nt", reason="runs a shell script as the program")
def test_what_the_program_says_it_is_is_its_version(tool, tmp_path):
    program = tmp_path / "mucad"
    program.write_text('#!/bin/sh\necho "mucad 0.7.0"\n', encoding="utf-8")
    program.chmod(program.stat().st_mode | stat.S_IEXEC)
    assert tool.version_of(str(program)) == "0.7.0"
    program.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    assert tool.version_of(str(program)) is None
    assert tool.version_of(str(tmp_path / "missing")) is None


# --------------------------------------------------------------------------- #
# Compiling a model                                                           #
# --------------------------------------------------------------------------- #


def _mucad(tool):
    """The pinned build, downloaded into this package's own cache, where the release has one for this machine."""
    if tool.TARGETS.get(tool.host()) not in tool.CHECKSUMS:
        pytest.skip("the pinned release has no build of µcad %s for %s/%s" % ((tool.VERSION,) + tool.host()))
    return tool.executable()


def test_a_model_is_compiled_into_its_parts(part, tool):
    pytest.importorskip("OCP")
    _mucad(tool)
    shape, cmf, dependencies, warnings = part.build({"path": os.path.join(HERE, "colors.mu"), "parameters": {}})
    assert cmf["solids"] == [{"rgba": [255, 128, 0, 1.0]}, {"rgba": [51, 102, 153, 1.0]}, None]
    assert dependencies == [] and warnings == ""


def test_a_compile_error_is_µcad_s_own_words(part, tool, tmp_path):
    _mucad(tool)
    broken = tmp_path / "broken.mu"
    broken.write_text("size = 10mm;\nstd::geo3d::Cube(size) + ;\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"(?s)could not compile broken.mu.*broken.mu:2"):
        part.build({"path": str(broken), "parameters": {"size": 5}})


def test_a_sketch_is_no_part(part, tool):
    _mucad(tool)
    with pytest.raises(RuntimeError, match="2D model"):
        part.build({"path": os.path.join(HERE, "flat.mu"), "parameters": {}})


# --------------------------------------------------------------------------- #
# The package, through PartCAD                                                #
# --------------------------------------------------------------------------- #


def _partcad():
    """PartCAD, if it is installed and new enough to hand a part type its file and cache directory."""
    pc = pytest.importorskip("partcad")
    if not hasattr(pc.output, "package_cache_dir"):
        pytest.skip("this PartCAD's partTypes have no cache directory; it is older than this plugin")
    return pc


@pytest.fixture(scope="module")
def ctx():
    pc = _partcad()
    return pc.Context(os.path.join(HERE, "partcad.yaml"))


def test_the_tests_are_not_part_of_the_plugin():
    pc = _partcad()
    pytest.importorskip("partcad_utils.pcignore")
    plugin = pc.Context(PLUGIN)
    names = [p["name"] if isinstance(p, dict) else p for p in plugin.get_all_packages(has_stuff=False)]
    assert not any("tests" in name for name in names)
    assert pc.Context(HERE).root_path == HERE


def test_the_plugin_declares_its_part_type(ctx):
    plugin = ctx.get_project("//mucad")
    assert plugin is not None
    declared = plugin.get_part_type_config("mucad")
    assert (declared["path"], declared["extension"]) == ("mucad_part.py", "mu")


@pytest.mark.parametrize("name, file", [("cube", "cube.mu"), ("pla_cube", "cube.mu"), ("bracket", "bracket.mu")])
def test_the_file_is_the_workspace_s(ctx, name, file):
    part = ctx.get_part(":" + name)
    assert os.path.abspath(part.path) == os.path.join(HERE, file)


def _built(ctx, name):
    from partcad import shape_envelope

    part = ctx.get_part(name)
    envelope = asyncio.run(part.get_wrapped(ctx))
    return part, (envelope[shape_envelope.KEY_METADATA][shape_envelope.METADATA_MEASUREMENTS] if envelope else None)


def _measured(ctx, name):
    part, measured = _built(ctx, name)
    assert measured is not None, part.errors
    return measured


@pytest.mark.slow
def test_a_cube_is_the_size_its_parameter_says(ctx):
    assert _measured(ctx, ":cube")["bbox"] == pytest.approx([-5, -5, -5, 5, 5, 5], abs=1e-9)
    assert _measured(ctx, ":cube;size=20.0")["bbox"] == pytest.approx([-10, -10, -10, 10, 10, 10], abs=1e-9)
    assert _measured(ctx, ":cube;size=20.0")["volume"] == pytest.approx(8000, rel=1e-9)


@pytest.mark.slow
def test_a_part_in_a_material_is_built(ctx):
    # The material is PartCAD's to read: the cube is the cube all the same.
    assert _measured(ctx, ":pla_cube")["bbox"] == pytest.approx(_measured(ctx, ":cube")["bbox"])


@pytest.mark.slow
def test_a_whole_number_sets_an_integer(ctx):
    assert _measured(ctx, ":row;n=3")["bbox"] == pytest.approx([-15, -5, -5, 15, 5, 5], abs=1e-9)


@pytest.mark.slow
def test_a_hollow_ball_is_one_solid_around_its_hollow(ctx):
    coarse = _measured(ctx, ":hollow")
    fine = _measured(ctx, ":fine_hollow")
    exact = 4 / 3 * math.pi * (10**3 - 8**3)
    assert coarse["volume"] == pytest.approx(exact, rel=0.05)
    # A finer mesh is a ball closer to round.
    assert abs(fine["volume"] - exact) < abs(coarse["volume"] - exact)


@pytest.mark.slow
def test_the_holes_come_from_the_module(ctx):
    plate = _measured(ctx, ":bracket")
    wider = _measured(ctx, ":bracket;width=60.0")
    assert plate["bbox"] == pytest.approx([-20, -10, -2.5, 20, 10, 2.5], abs=1e-9)
    assert wider["bbox"][3] == pytest.approx(30)
    # Two holes of 3 mm, faceted, through 5 mm: the same in both plates.
    holes = 40 * 20 * 5 - plate["volume"]
    assert holes == pytest.approx(2 * math.pi * 9 * 5, rel=0.05)
    assert 60 * 20 * 5 - wider["volume"] == pytest.approx(holes, rel=1e-6)


@pytest.mark.slow
def test_a_module_appearing_where_mucad_looks_first_builds_the_part_again(tmp_path):
    """'box/lid/mod.mu' is the module until a 'box/lid.mu' appears, which µcad compiles instead from then on."""
    pc = _partcad()
    workspace = tmp_path / "workspace"
    (workspace / "box" / "lid").mkdir(parents=True)
    (workspace / "partcad.yaml").write_text(
        "dependencies:\n  mucad:\n    type: local\n    path: %s\n"
        "parts:\n  box:\n    type: mucad:mucad\n" % json.dumps(PLUGIN),
        encoding="utf-8",
    )
    # PartCAD's cache is keyed on content: a model of its own, so that what
    # another run left there cannot answer for it.
    (workspace / "box.mu").write_text(
        "// %s\nmod lid;\n\nstd::geo3d::Cube(lid::SIZE);\n" % uuid.uuid4(), encoding="utf-8"
    )
    (workspace / "box" / "lid" / "mod.mu").write_text("pub const SIZE = 10mm;\n", encoding="utf-8")
    assert _measured(pc.Context(str(workspace)), ":box")["bbox"] == pytest.approx([-5] * 3 + [5] * 3, abs=1e-9)

    # A fresh context, as the next run is: the part is looked up in the cache
    # under the files the first build reported.
    (workspace / "box" / "lid.mu").write_text("pub const SIZE = 20mm;\n", encoding="utf-8")
    assert _measured(pc.Context(str(workspace)), ":box")["bbox"] == pytest.approx([-10] * 3 + [10] * 3, abs=1e-9)


@pytest.mark.slow
@pytest.mark.parametrize(
    "name, said",
    [
        (":flat", "2D model"),
        (":misspelt", "sets no top-level value 'sise'"),
    ],
)
def test_a_part_that_cannot_be_built_says_why(ctx, name, said):
    part, measured = _built(ctx, name)
    assert measured is None
    assert said in " ".join(str(error) for error in part.errors)
