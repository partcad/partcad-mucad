# µcad for PartCAD

A [PartCAD](https://github.com/partcad/partcad) plugin package for [µcad](https://mucad.org), the declarative
CAD programming language: a part written in µcad is a `.mu` file, compiled by µcad's own compiler, with the
part's parameters set on the values the file starts with, and in the colours it gives its parts.

| What | Declared as | Reads |
|---|---|---|
| A µcad source file (`.mu`): the 3D parts its start code makes | `type: mucad:mucad` | the file and every file module it loads |

`mucad:` is the name the workspace imports this package under; use whatever name the dependency is given.

It needs PartCAD 0.9.11 or newer, the first whose partTypes report the files a script read besides its own
(`reportsDependencies`), which is how editing a µcad file module rebuilds the parts that load it. `partcad.yaml`
says so, and an older PartCAD refuses the package rather than failing every part.

## Using it

```yaml
dependencies:
  mucad:
    type: git
    url: https://github.com/partcad/partcad-mucad
    track: main

parts:
  plate:
    type: mucad:mucad          # reads plate.mu
    parameters:
      width:                   # sets 'width = 40mm;' in plate.mu
        type: float
        default: 40
  gearbox:
    type: mucad:mucad
    path: models/gearbox.mu    # relative to this package, as for any file-backed part
    resolution: 0.1mm          # how finely µcad meshes curved surfaces
```

Each part is one file, declared exactly like a STEP or an STL part: `path` relative to the package declaring the
part, `<name>.mu` when it is left out, and `fileFrom`/`fileUrl` to fetch it.

What PartCAD gets is what `mucad export` makes of the file: every 3D part its start code makes, each read back
from µcad's mesh as a solid, with the coplanar triangles of each flat face merged into one face. A part a `#[color]`
attribute colours is that colour in PartCAD's viewer and in what it exports. A µcad model is a mesh, so a curved
surface is facets -- as fine as `resolution` asks -- rather than an exact surface.

### Parameters

µcad has no command line parameters, and a name cannot be assigned twice, so a parameter is set by rewriting the
value in a copy of the file. Every parameter the part declares sets the **top-level assignment or constant of the
same name**:

```mu
const SIZE = 10mm;     // a constant: 'SIZE'
width = 40mm;          // an assignment: 'width'
n: Integer = 2;        // with a type: 'n'
```

The value is written in µcad by what it replaces, so that a number keeps its unit and its type:

| The file says | The part sets | µcad is given |
|---|---|---|
| `width = 40mm;` | `width: 60` | `width = 60mm;` |
| `n: Integer = 2;` | `n: 3` | `n: Integer = 3;` |
| `ratio = 0.5;` | `ratio: 1` | `ratio = 1.0;` |
| `label = "A";` | `label: B` | `label = "B";` |
| `round = true;` | `round: false` | `round = false;` |
| `holes = [1mm, 2mm];` | `holes: [3, 4]` | `holes = [3mm, 4mm];` |
| `shape = std::geo3d::Cube(10mm);` | `shape: std::geo3d::Sphere(r = 5mm)` | the string, as µcad |

A number replacing a number takes its unit; a whole number replacing an integer stays one; a string replacing a
string is quoted (with µcad's `{}` format braces escaped), and a string replacing anything else is inserted as
µcad source -- which is how a part sets a value that is an expression. A parameter naming no top-level value
fails the part, saying which values the file has; so does one that cannot be written where it goes (a list over a
number).

PartCAD's own parameters -- `material`, `color`, `finish`, `sourceCmf` and `cmfConvention` -- are PartCAD's, and
are never looked for in the file.

The copy is compiled beside links to the file modules the original declares, so that `mod holes;` finds
`plate/holes.mu` as it would for the original; the original is never written to, and an error µcad reports in the
copy names the original.

### `resolution`

How finely µcad meshes curved surfaces, as the part's own key: a length (`0.1mm`), a number of millimetres
(`0.1`), or a percentage of µcad's default of 0.25 mm (`200%` is twice as fine). Left out, the file's own
`#[resolution]` or µcad's default decides. It is a key of the part's rather than a parameter because it is how
the part is read, not what it is.

### File modules

`mod gears;` in `gearbox.mu` loads `gearbox/gears.mu` (or `gearbox/gears/mod.mu`); in a `lib.mu`, it loads
`gears.mu` beside it. Every file module a part's source loads, and every one those load, is reported to
PartCAD as a file the part depends on, so editing one rebuilds the part. So is every place µcad looks for a module
before the one it finds -- `gearbox/gears.mu` (and `.µcad`, `.mcad`, `.ucad`) ahead of `gearbox/gears/mod.mu` -- and
every place for one it does not find, so that a file appearing at any of them, which µcad compiles from then on,
rebuilds the part too. Modules of a µcad library outside the package (`use` of an installed library) are not
followed.

### What fails, and how

* A file whose start code makes only a 2D model -- a sketch -- fails, saying to extrude it.
* A file µcad cannot compile fails with µcad's own diagnostics, its terminal colours and progress removed.
* A mesh that is not closed is read as a shell, and the part then fails: `requireSolid` is set, because a µcad
  part is a solid by construction, and one that is not was read wrongly.

## Where µcad comes from

µcad is a Rust program, and its project publishes no build of its command line tool -- only of its desktop
application. So this repository builds one, and every part runs that build and nothing else:

* [`.github/workflows/release.yml`](.github/workflows/release.yml) builds µcad's command line tool for Linux
  (x86_64 and aarch64), macOS (Apple silicon and Intel) and Windows (x86_64), and publishes it as a release of this
  repository, `mucad-<version>-<build>`;
* [`mucad_tool.py`](mucad_tool.py) pins one release -- µcad's version, which build of it, and the SHA-256 of each
  platform's archive -- and on the first part downloads this machine's archive into the package's cache directory,
  checks it against its checksum before unpacking it and the program's own `--version` after, and keeps it there.

A `mucad` the machine has installed is never used, whatever its version: not on the `PATH`, not in cargo's `bin`.
The pinned build is what the parts are keyed by, and a program PartCAD did not choose would make the same source
into other geometry under the same cache key. On a platform the release has no build for, a part fails, naming the
platforms that have one.

The download is about 7 MB, once per machine and platform. In PartCAD's `docker` sandbox it happens in the
container, which reaches GitHub for it the first time; the cache directory is PartCAD's, mounted into the
container, so it is kept like any other. The first `mucad export` on a machine also installs µcad's standard
library, which the program carries, into its configuration directory (`~/.config/mucad` on Linux).

### How a release is built

[`ci/build.py`](ci/build.py) does each step, in the workflow and by hand alike:

1. **The source.** µcad's `mucad` crate as crates.io publishes it, checked against the checksum crates.io's index
   records for it; every crate its lock file names, vendored beside it (`cargo vendor --locked`); µcad's licence,
   the licence of every vendored crate (`THIRD-PARTY-LICENSES.txt`) and how to build it (`BUILDING.md`). That is
   `mucad-<version>-<build>-source.tar.gz`, about 45 MB.
2. **Each platform**, on a runner of its own kind: that archive unpacked and built offline, to the lock file, with
   the one Rust toolchain `ci/build.py` pins (`cargo build --release --frozen`); the program tried on the models in
   `tests/` -- its version, a cube's size, three parts' colours, a sketch refused -- and packed with its licences.
   Linux is built on Ubuntu 22.04, so the program needs no newer glibc than 2.35; macOS for 11 and newer; and
   Windows with its C runtime linked in, so that it needs no Visual C++ runtime installed.
3. **The release**, once every platform has passed: the archives, the source archive, and `SHA256SUMS.txt`. A
   platform that fails holds the release back rather than being left out of it; re-run the failed job and the
   release follows.

So every program in a release is built from the source archive published beside it.

### Releasing

A release is two commits to `main`, so that `main` never pins a release that is not out yet:

1. **The build.** Change `VERSION` in `ci/build.py` for another µcad, or raise `BUILD` to build the same µcad
   again (another Rust, a change to how it is built). The release workflow sees a build with no release, builds
   every platform and publishes `mucad-<version>-<build>`; the scripts go on downloading the previous one
   meanwhile. A pull request that changes `ci/` builds and tries every platform without publishing anything.
2. **The scripts.** Once it is out, move `mucad_tool.py` to it from its checksums, raise `CACHE_VERSION` in
   `mucad_part.py` (every part built by the previous release is stale), and run the tests:

   ```shell
   gh release download mucad-<version>-<build> --repo partcad/partcad-mucad -p SHA256SUMS.txt
   python ci/build.py pin SHA256SUMS.txt
   ```

µcad is young, and its language changes between releases: read its changelog for what the `.mu` files in `tests/`
and the GLB files it writes (`mucad_mesh.py`) depend on. Each platform's tryout compiles three of those files, so
a pull request moving `VERSION` shows on every platform whether they still compile into what they did. If µcad's
licence changes, replace [`ci/mucad-LICENSE.txt`](ci/mucad-LICENSE.txt) with the one at its new tag.

## Tests

```shell
pip install pytest numpy               # the scripts, the release, and the pinned build
pip install "partcad>=0.9.11"          # parts built through PartCAD as well
pytest -m "not slow"                   # without building a part
pytest                                 # everything
```

The tests that compile µcad download the pinned build into `.cache/` beside this file, and skip on a platform the
release has no build for; the ones that need OpenCASCADE or PartCAD skip without them, and the ones that build a
part through PartCAD are marked `slow`. `tests/` is a PartCAD package of its own, importing this one through a
`local` dependency, and its `.pcignore` keeps it out of this package's tree.
[`.github/workflows/test.yml`](.github/workflows/test.yml) runs them on every platform the release covers, and
through PartCAD in its `venv` and `docker` sandboxes, nightly too, against PartCAD's development branch.

## Licences

This package is Apache 2.0 ([`LICENSE.txt`](LICENSE.txt)), and its scripts run µcad's program rather than link it.

µcad is free software under the GNU Affero General Public License, version 3 or later
([`ci/mucad-LICENSE.txt`](ci/mucad-LICENSE.txt), from its repository), and the crates it is built from are under
their own licences. The programs this repository's releases publish are µcad's: each archive carries µcad's
licence, the licences of the crates compiled into it, and a README naming the source it was built from -- the
release's source archive, published beside it, which holds µcad's crate and every crate it needs exactly as
crates.io publishes them, and builds the program again with nothing but Rust.
