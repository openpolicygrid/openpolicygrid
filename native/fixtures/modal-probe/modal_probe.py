"""T21 Modal qualification probe for CARLA 0.9.16 (testing only).

Stage 0 (CPU): fetch + hash + extract the official CARLA 0.9.16 Linux
tarball into a Modal Volume; inventory the PythonAPI client wheels.
Stage 1 (T4 GPU): environment report (nvidia-smi, Vulkan), start the
CarlaUE4 server headless, connect the pinned Python client, load the
smallest map, spawn ego + collision sensor + RGB camera, tick 100
synchronous steps, answer Q7 (Sensor.is_listening form), survey one
+x/+y-aligned unsignalized crossing, author crosswalk.json, and run the
OPG offline/live preflight plus carla-plan/carla-prepare checks.

Every step records into a JSON result; failures are recorded verbatim,
never hidden. Run with:
  MODAL_PROFILE=realkhagendra modal run modal_probe.py::stage0_main
  MODAL_PROFILE=realkhagendra modal run modal_probe.py::survey5_main

Registered entry points (Modal registers every @app.function as
directly invocable -- `modal run modal_probe.py::<name>` -- whether
or not a local wrapper exists; T21 fix round 3, Sol r3):
- Live local entrypoints: stage0_main (fetch; tarball SHA-256
  verified before extraction, extraction failure fatal; no install,
  no launch) and survey5_main (final survey runner).
- Directly callable GPU runners fix_round, survey2, survey3,
  survey4, survey5: superseded intermediates except survey5, but
  still executable if invoked directly. Each verifies the pinned
  tarball SHA-256 before extraction, requires successful extraction,
  verifies the pinned wheel SHA-256 before install, and requires
  successful install and non-root setup before launching CARLA --
  all fail-closed.
- Directly callable but retired (fatal return before any use;
  bodies retained unreachable for the record): stage1
  (unverified-artifact launch path, fix round 2), prep_permissions
  (mutated the cached tree without pin checks, fix round 3), vol_ls
  and off_container_probe (no-artifact utilities retired in fix
  round 3 so every registered function is pin-gated fail-closed or
  fatal-returning).
"""

import json
import sys
import time

# The Modal SDK is required for live stages only. Guard the import
# (T21 fix round 5, Sol r5) so `--offline-check` runs in a bare
# sandbox without the SDK installed; when the SDK is absent, the
# app/volume/image/coord objects below become inert stubs and the
# decorators degrade to identity, so the module still imports and
# the offline mock checks can exercise the pure helpers. Live
# entry points remain unusable without the SDK (stage0 fails
# closed on that state). Fix round 7 (D-8): the guard catches any
# ImportError (a present-but-broken SDK may raise a plain
# ImportError, not ModuleNotFoundError) and SDK object
# construction is deferred behind a try, so a broken SDK (e.g.
# modal.App raising) can never crash the offline check with a
# traceback; it degrades to the same inert stubs.
# Fix round 9 (Sol r9 defect 7): --offline-check never needs
# the Modal SDK, so do not import it at all on that path; a
# present-but-broken SDK (including App.function raising at
# registration time) then cannot abort module execution
# before the offline dispatch at the bottom of this file.
if "--offline-check" in sys.argv:
    modal = None
else:
    try:
        import modal
    except ImportError:
        modal = None

CARLA_URL = "https://carla-releases.s3.us-east-005.backblazeb2.com/Linux/CARLA_0.9.16.tar.gz"
VOL = "/vol"
TARBALL = f"{VOL}/CARLA_0.9.16.tar.gz"
CARLA_DIR = f"{VOL}/carla-0.9.16"
# Pinned artifact fingerprints (T21 fix round, Sol r1 fix 3): replay must
# verify these before use and fail on mismatch; no size-trust, no fallback.
EXPECTED_TARBALL_SHA256 = "09e3ebb28df17962f0c997e66f4b914ad5ea6f1d6a6dbbf13c9f87eb38346d57"
EXPECTED_TARBALL_SIZE = 8346095504
EXPECTED_WHEEL_SHA256 = "ace4724791470bf8f8d8a504043acea33c00ba80f209b4cd552a7cdd1f22322c"
WHEEL_NAME = "carla-0.9.16-cp311-cp311-manylinux_2_31_x86_64.whl"

if modal is not None:
    try:
        app = modal.App("opg-t21-carla-probe")
        volume = modal.Volume.from_name("opg-carla-0916", create_if_missing=True)

        image = (
            modal.Image.from_registry("ubuntu:22.04", add_python="3.11")
            .apt_install(
                "curl", "ca-certificates", "tar", "gzip", "aria2",
                "libvulkan1", "vulkan-tools", "mesa-vulkan-drivers",
                "libgl1", "libegl1", "libx11-6", "libxext6", "libxi6",
                "libxrandr2", "libxcursor1", "libxinerama1",
                "libpng16-16", "libjpeg-turbo8", "libtiff5",
                "libsdl2-2.0-0", "libomp5", "iproute2", "procps",
            )
            .add_local_dir("../../../opg", "/root/opg")
        )
    except Exception:
        # Present-but-broken SDK (fix round 7, D-8): never let SDK
        # construction crash module import or the offline check.
        modal = None

if modal is None:
    # Offline stub (fix round 5): identity decorators so the module
    # imports without the Modal SDK for `--offline-check`. Nothing
    # here can reach Modal; live stages require the real SDK.
    class _OfflineApp:
        def function(self, *args, **kwargs):
            return lambda f: f

        def local_entrypoint(self, *args, **kwargs):
            return lambda f: f

    app = _OfflineApp()
    volume = None
    image = None


# Fix round 9 (Sol r9 defect 7): registration itself is
# guarded, not just SDK construction. If App.function() (or
# the decorator it returns, or local_entrypoint) raises, the
# module still imports and --offline-check still runs; the
# affected function degrades to the plain callable, so a live
# `modal run` fails loudly on the missing registration
# instead of the import dying with a traceback.
def _modal_function(*args, **kwargs):
    try:
        decorator = app.function(*args, **kwargs)
    except Exception:
        return lambda f: f

    def _wrap(f):
        try:
            return decorator(f)
        except Exception:
            return f

    return _wrap


def _modal_local_entrypoint(*args, **kwargs):
    try:
        decorator = app.local_entrypoint(*args, **kwargs)
    except Exception:
        return lambda f: f

    def _wrap(f):
        try:
            return decorator(f)
        except Exception:
            return f

    return _wrap


def _run(cmd, timeout=600, cwd=None):
    import subprocess

    t0 = time.time()
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=timeout, cwd=cwd)
        return {
            "cmd": cmd, "exit": p.returncode,
            "seconds": round(time.time() - t0, 2),
            "stdout": p.stdout[-6000:], "stderr": p.stderr[-3000:],
        }
    except subprocess.TimeoutExpired as e:
        return {
            "cmd": cmd, "exit": "timeout",
            "seconds": round(time.time() - t0, 2),
            "stdout": (e.stdout or b"")[-2000:] if isinstance(e.stdout, bytes) else (e.stdout or "")[-2000:],
            "stderr": f"TimeoutExpired after {timeout}s",
        }



# --- Fail-closed launch gates (T21 fix round 4, Sol r4) ---
#
# Defect 1 (r4): the non-root setup shell joined mkdir/chown/chmod
# with semicolons, so the shell returned the status of the final
# `id carla` and a failed permission change still passed the Python
# exit gate before Popen. The setup is now a single && chain: any
# failing step (useradd, mkdir, chown, chmod, final id) makes the
# whole command exit nonzero and the runner's gate refuses launch.
def _nonroot_setup_cmd(local_dir):
    return (
        "(id carla 2>/dev/null || useradd -m -s /bin/bash carla) && "
        f"mkdir -p {local_dir}/CarlaUE4/Saved "
        f"{local_dir}/Engine/DerivedDataCache /tmp/xdg && "
        f"chown -R carla:carla {local_dir} /tmp/xdg /home/carla && "
        "chmod 700 /tmp/xdg && id carla"
    )


# Defect 2 (r4): stage0 extracts onto the mounted Volume, and Modal
# commits Volume writes in the background and at container shutdown,
# so skipping the explicit commit does not stop a partial extraction
# from persisting. CarlaUE4.sh alone is therefore not proof of a
# complete tree. Completeness is proven only by this marker, written
# (via tmp+rename) after extraction AND inventory succeed, carrying
# the pinned tarball SHA-256. A tree without a matching marker is
# incomplete: stage0 deletes it and re-extracts from the verified
# tarball instead of trusting it.
#
# Defect (r5): the r4 flow could retain or renew that marker for an
# incomplete cached tree. With a current-hash marker and CarlaUE4.sh
# present, stage0 skipped extraction; if inventory then failed it
# returned fatal but left the marker in place, and the inventory
# itself never checked the server binary and let an empty Maps
# directory pass `ls`, so the marker could be rewritten for a tree
# missing the binary or every map. Fix round 5 therefore:
#   (1) invalidates (deletes) any pre-existing marker BEFORE
#       inventory on every path, so a failed inventory leaves NO
#       marker behind;
#   (2) strengthens the inventory to check the launcher, the
#       server binary (present and non-empty), the pinned wheel
#       SHA-256, and a non-empty Maps directory containing the
#       expected Town01/Town02 .umap files;
#   (3) treats the marker+launcher predicate below only as a
#       skip-extraction hint: stage0 re-runs the full inventory on
#       every invocation and writes the marker only after that
#       inventory passes, so a marker left by an earlier run never
#       certifies a later one by itself.
# Scope of the completeness claim: the marker certifies that the
# inventory passed within the stage0 invocation that wrote it.
# stage0 has no writer isolation across invocations, and Modal
# Volumes resolve concurrent writes per-file last-write-wins, so a
# competing concurrent stage0 could invalidate a certified tree;
# stage0 must be run by a single writer at a time.
#
# Defects (r6): (1) the r5 inventory still renewed the marker for
# an incomplete cached tree under a single writer: it followed
# symlinks (CarlaUE4-Linux-Shipping -> /bin/true outside the tree
# passed as a non-empty binary) and accepted zero-byte
# CarlaUE4.sh/Town01.umap/Town02.umap files. The inventory now
# requires every checked artifact to be a regular file by lstat
# (symlinks rejected at the final component), contained in the
# tree by realpath (symlinked parent directories rejected), at
# or above a minimum plausible size, with ELF magic on the
# server binary. (2) The re-extraction path started `rm -rf`
# while the old marker was still present and invalidated it only
# after _run returned, so an interruption during extraction left
# the marker certifying a partially deleted tree. stage0 now
# invalidates the marker (and tmp marker) BEFORE the destructive
# step and aborts if invalidation fails.
#
# Defects (r7): the r6 size floors still accepted truncated or
# garbage artifacts at plausible sizes (ELF magic + padding,
# zero-filled maps, non-shebang non-executable launcher), never
# checked Engine/, VERSION, or execute bits, and could not see
# hardlinks. The inventory now validates structure (complete
# x86-64 ELF parse with segment bounds, launcher shebang +
# execute bits, .umap package magic, Engine/ + VERSION present,
# st_nlink == 1) with floors raised toward documented real
# sizes; see the MIN_* comment below for why structural
# validation replaces per-file hash pins. A non-UTF8 marker no
# longer wedges stage0 (bytes read), inventory filesystem
# errors fail closed instead of raising, and tarball hash gates
# require exit 0 plus an exact first-field match.
EXTRACTION_MARKER = f"{CARLA_DIR}/.opg-extraction-complete"
SERVER_BINARY_REL = "CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping"
MAPS_REL = "CarlaUE4/Content/Carla/Maps"
EXPECTED_MAP_FILES = ("Town01.umap", "Town02.umap")
# Minimum plausible sizes (fix round 6, Sol r6): the r5 inventory
# accepted zero-byte launcher/map files and followed symlinks, so a
# tree with CarlaUE4-Linux-Shipping symlinked to /bin/true outside
# the tree plus empty CarlaUE4.sh/Town01.umap/Town02.umap still
# renewed its marker. Real CARLA 0.9.16 artifacts are orders of
# magnitude above these floors (launcher script, >100 MB server
# binary, multi-MB cooked .umap packages), so the floors reject
# truncated/placeholder files without false-failing a real tree.
#
# Fix round 7 (D-1): floors alone accepted garbage at plausible
# sizes (ELF magic + zero padding, zero-filled maps, a non-shebang
# launcher) and truncated real binaries, renewing the marker for
# an incomplete tree. No per-file SHA-256 or exact size for the
# server binary, maps, or launcher is recorded in this repo (only
# the tarball and wheel pins above), and inventing pins would be
# fabrication, so the inventory now validates structure instead:
# the binary must parse as a complete 64-bit x86-64 ELF (program
# headers and every segment's file extent within EOF, section
# header table within EOF when present), the launcher must carry
# a shebang, launcher and binary must be executable, each .umap
# must carry the UE4 package magic, and the Engine/ directory
# and VERSION file must be present. A truncated extraction cannot
# satisfy the ELF segment bounds, which is the partial-extraction
# failure this inventory exists to detect; the tarball SHA-256
# pin remains the content guarantee for a complete extraction.
# Floors are raised toward the documented real sizes (>100 MB
# binary, multi-MB maps) as a secondary guard. What remains
# unpinned: exact per-file hashes/sizes for binary, maps, and
# launcher (record them from a verified tree to pin later).
MIN_LAUNCHER_BYTES = 64
MIN_BINARY_BYTES = 8 * 1024 * 1024
MIN_MAP_BYTES = 1024 * 1024
ELF_MAGIC = b"\x7fELF"
EM_X86_64 = 62
UMAP_MAGIC = b"\xc1\x83\x2a\x9e"  # UE4 package tag 0x9E2A83C1, little-endian


def _extraction_complete(marker_path=EXTRACTION_MARKER,
                         launcher_path=f"{CARLA_DIR}/CarlaUE4.sh",
                         expected_sha256=EXPECTED_TARBALL_SHA256):
    """Skip-extraction hint only (fix round 5): True only if the
    completion marker exists, records the pinned tarball hash, and
    the launcher is present. Any other state (markerless partial
    tree, stale/mismatched marker, missing launcher) is treated as
    incomplete and re-extracted. A True result does NOT by itself
    certify the tree: stage0 invalidates the marker and re-runs
    _inventory_tree before writing a fresh marker. The launcher
    must be a regular file by lstat (fix round 6): a symlinked
    launcher does not even earn the skip-extraction hint."""
    import os
    import stat

    try:
        if not stat.S_ISREG(os.lstat(launcher_path).st_mode):
            return False
    except OSError:
        return False
    try:
        # Fix round 8 (Sol r8 defect 5): lstat the marker first.
        # A FIFO marker blocked open() forever and wedged every
        # stage0 rerun; a non-regular marker is simply incomplete
        # (invalidation removes it). Regular markers are read
        # size-bounded (the pin is 64 hex chars + newline).
        marker_stat = os.lstat(marker_path)
        if not stat.S_ISREG(marker_stat.st_mode):
            return False
        if marker_stat.st_size > 4096:
            return False
        # Read bytes (fix round 7, D-3): a non-UTF8 marker must
        # read as incomplete, not raise UnicodeDecodeError.
        with open(marker_path, "rb") as f:
            return f.read(4097).strip() == expected_sha256.encode()
    except OSError:
        return False


def _invalidate_marker(marker_path=EXTRACTION_MARKER):
    """Delete the completion marker and any torn tmp marker.
    Returns True only if neither file remains afterwards. Called
    before inventory on every stage0 path (fix round 5) so that a
    failed inventory can never leave a marker certifying an
    incomplete tree."""
    import os
    import shutil
    import stat

    ok = True
    for path in (marker_path, marker_path + ".tmp"):
        try:
            # Fix round 8 (Sol r8 defect 5): malformed marker
            # state must be removable. os.remove unlinks FIFOs,
            # symlinks, and regular files without blocking; a
            # directory at the marker path (which wedged every
            # retry) is removed as a tree. The marker path is a
            # fixed in-tree name, never operator-supplied.
            if stat.S_ISDIR(os.lstat(path).st_mode):
                shutil.rmtree(path)
            else:
                os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            ok = False
    return (ok and not os.path.lexists(marker_path)
            and not os.path.lexists(marker_path + ".tmp"))


def _contained(path, tree_root):
    """True only if `path` resolves inside `tree_root` (realpath
    containment, fix round 6): symlinked parent directories that
    escape the tree fail, including sibling-prefix escapes."""
    import os

    root_real = os.path.realpath(tree_root)
    path_real = os.path.realpath(path)
    try:
        return os.path.commonpath([path_real, root_real]) == root_real
    except ValueError:
        return False


def _regular_file_ok(path, tree_root, min_bytes, require_exec=False,
                     require_single_link=False):
    """True only if `path` is a regular file inside `tree_root`
    of at least `min_bytes` (fix round 6, Sol r6). lstat rejects
    symlinks at the final component (S_ISREG is False for a link,
    however plausible its target), and the realpath containment
    check rejects paths that escape the tree through a symlinked
    parent directory. A zero-byte or placeholder file fails the
    size floor. Any filesystem error fails closed.

    Fix round 7: `require_exec` additionally demands an execute
    bit (launcher and server binary), and `require_single_link`
    rejects st_nlink > 1 (D-2): lstat/realpath cannot see a
    hardlink's origin, so a hardlink to an external file would
    otherwise pass as an in-tree artifact. A genuine `tar -xzf`
    extraction yields st_nlink == 1 for these artifacts: tar
    only creates nlink > 1 for entries archived as hardlinks,
    and the launcher, shipping binary, and Town01/Town02 maps
    are unique payloads with no duplicate-inode partner in the
    CARLA distribution. If a future tarball archived one as a
    hardlink entry this fails closed (loudly) rather than
    passing silently."""
    import os
    import stat

    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    if st.st_size < min_bytes:
        return False
    if require_exec and not (st.st_mode & 0o111):
        return False
    if require_single_link and st.st_nlink > 1:
        return False
    return _contained(path, tree_root)


def _directory_ok(path, tree_root):
    """True only if `path` is a real directory inside `tree_root`
    (fix round 7, D-1): lstat rejects a symlinked directory at
    the final component, containment rejects escapes."""
    import os
    import stat

    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode):
        return False
    return _contained(path, tree_root)


def _elf_x86_64_ok(path):
    """True only if `path` is a structurally complete 64-bit
    little-endian x86-64 ELF executable (fix round 7, D-1).

    Parses the ELF header, program header table, and section
    header table (including extended phnum/shnum numbering) and
    requires every table and every program segment's file extent
    to lie within EOF, with at least one PT_LOAD segment. A
    truncated binary fails the segment bounds; ELF magic plus
    padding fails the machine/header checks; a wrong-architecture
    ELF fails e_machine. Any read or parse error fails closed.
    This detects partial extraction; it does not authenticate
    content (the tarball SHA-256 pin does that)."""
    import os
    import struct

    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            header = f.read(64)
            if len(header) < 64:
                return False
            if header[:4] != ELF_MAGIC:
                return False
            # EI_CLASS=2 (64-bit), EI_DATA=1 (little-endian),
            # EI_VERSION=1.
            if header[4] != 2 or header[5] != 1 or header[6] != 1:
                return False
            (etype, machine, _version, entry, phoff, shoff,
             _flags, ehsize, phentsize, phnum, shentsize, shnum,
             _shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", header, 16)
            # Fix round 8 (Sol r8 defects 1-2): the binary must be
            # an executable image (ET_EXEC or ET_DYN), not a
            # relocatable object, with a nonzero entry point.
            if machine != EM_X86_64 or ehsize != 64:
                return False
            if etype not in (2, 3) or entry == 0:
                return False

            def read_at(offset, count):
                if offset < 0 or count < 0 or offset + count > size:
                    return None
                f.seek(offset)
                data = f.read(count)
                return data if len(data) == count else None

            # Extended numbering: real counts live in section
            # header 0 (sh_size for shnum, sh_info for phnum).
            first_shdr = None
            if shoff != 0 and (shnum == 0 or phnum == 0xFFFF):
                raw = read_at(shoff, 64)
                if raw is None:
                    return False
                first_shdr = struct.unpack_from("<IIQQQQIIQQ", raw, 0)
                if shnum == 0:
                    shnum = first_shdr[5]
                if phnum == 0xFFFF:
                    phnum = first_shdr[6]
            if phnum < 1 or phentsize != 56:
                return False
            ph_table = read_at(phoff, phnum * phentsize)
            if ph_table is None:
                return False
            loads = 0
            entry_ok = False
            for i in range(phnum):
                (ptype, pflags, poffset, vaddr, _paddr, pfilesz,
                 memsz, align) = struct.unpack_from(
                     "<IIQQQQQQ", ph_table, i * phentsize)
                if pfilesz > 0:
                    if poffset > size or pfilesz > size - poffset:
                        return False
                if ptype == 1:  # PT_LOAD
                    loads += 1
                    # Load metadata must be coherent (defect 1):
                    # memory extent covers the file extent, the
                    # virtual extent cannot wrap past 2^64, and
                    # vaddr/offset are congruent modulo p_align
                    # (a zero-based PIE load satisfies this).
                    if memsz < pfilesz:
                        return False
                    # Fix round 9 (Sol r9 defect 3): the segment
                    # end itself must be representable. The old
                    # strict-> form admitted vaddr + memsz ==
                    # 2^64, an end address no 64-bit pointer
                    # can name.
                    if vaddr + memsz >= (1 << 64):
                        return False
                    if align > 1:
                        if align & (align - 1):
                            return False
                        if (vaddr - poffset) % align != 0:
                            return False
                    # The entry point must lie in the file-backed
                    # extent of an executable load: an entry in
                    # BSS (past p_filesz) or in a non-executable
                    # segment cannot run.
                    if (pflags & 1 and vaddr <= entry
                            and entry - vaddr < pfilesz):
                        entry_ok = True
                elif ptype == 3:  # PT_INTERP
                    # Interpreter record (defect 2): a nonempty
                    # pathname terminated by a NUL at the end of
                    # the segment, with no interior NUL.
                    if pfilesz < 2:
                        return False
                    interp = read_at(poffset, pfilesz)
                    if interp is None or not interp.endswith(b"\x00"):
                        return False
                    if b"\x00" in interp[:-1] or not interp[:-1]:
                        return False
            if loads < 1 or not entry_ok:
                return False
            if shoff != 0:
                if shentsize != 64 or shnum < 1:
                    return False
                if read_at(shoff, shnum * shentsize) is None:
                    return False
            return True
    except (OSError, struct.error):
        return False


EXPECTED_CARLA_VERSION = "0.9.16"
SERVER_BINARY_NAME = "CarlaUE4-Linux-Shipping"


def _launcher_ok(path, tree_root):
    """True only if the launcher is a usable shell script for
    the supported launch path (fix round 8, Sol r8 defect 3):
    a regular single-link in-tree file the launch user can read
    and execute (owner read+execute; the tree is chowned to the
    launch user before launch), a shebang naming an existing
    executable interpreter (directly, or via /usr/bin/env) with
    no carriage return (a CRLF shebang makes the kernel look
    for a nonexistent interpreter), and a non-comment command
    line that actually invokes the server binary — a filename
    mention in an echo/chmod/comment, or an `exit 0` stub,
    does not certify.

    Fix round 9 (Sol r9 defect 4): the invoked path must
    resolve to the inventoried binary
    (tree_root/SERVER_BINARY_REL), not merely end with its
    basename — `./missing/CarlaUE4-Linux-Shipping` and a bare
    PATH-lookup name do not certify. Literal relative paths
    resolve against the launcher's directory; absolute paths
    must name the inventoried binary exactly; a leading shell
    variable must be $0-derived in the script (the UE4
    UE4_TRUE_SCRIPT_NAME/UE4_PROJECT_ROOT pattern). A
    carriage return on any non-comment command line fails the
    launcher: the shell would treat it as part of a command
    name or argument (the CRLF-command case the shebang check
    alone missed).

    Fix round 10 (Sol r10 defects 1-2): resolution walks path
    components against the actual tree instead of collapsing
    them lexically, and variable assignments are resolved in
    full, suffix included. `ROOT="$(dirname "$0")/missing"`
    followed by `$ROOT/CarlaUE4/...` fails because the walked
    path names a directory that does not exist, and
    `./missing/../CarlaUE4/...` fails at the missing
    component the shell lookup would fail at. The carriage-
    return scan covers every command line before any
    invocation is accepted, so a CRLF command after a valid
    invocation still fails the launcher.

    Fix round 11 (Sol r11 defects 1-3): the walker resolves
    each component through symlinks as the kernel does, so
    `..` after a symlink pops the target's last component
    (`./link/../CarlaUE4/...` with link -> nested/deeper
    resolves under nested/ and fails); assignment tracking
    honors the full dirname operand (`dirname
    "$0/missing/child"`), trailing comments, `;`/`&&`
    segment boundaries, and the cd/pwd form, and a literal
    assignment value never resolves (only $0-derived values
    do); the carriage-return scan reads the whole launcher
    (oversize fails closed) and only a line whose first
    space/tab-skipped character is `#` counts as a comment,
    so a line beginning with a carriage return fails.

    Fix round 12 (Sol r12 defects 1-5): the walk counts
    symlink expansions against the kernel's single budget
    of 40 per lookup (the 41st traversal fails, as Linux
    rejects it); assignments persist only when the shell
    would keep them — pipeline elements and background
    jobs assign in a subshell, conditional assignments
    leave the variable unresolved; single-quoted or
    escaped text never expands, in assignment values,
    substitution operands, and invocation tokens alike;
    readlink resolves only as a structurally exact command
    on $0 (directly or the UE4 echo|xargs form); and
    variable values are logical spellings, so dirname and
    logical cd/pwd see the spelling the shell would, with
    existence proven by the kernel walk.

    Fix round 13 (Sol r13 defects 1-5 + residual b): a
    trailing separator (in the candidate or in a spliced
    symlink target) requires the resolved final component
    to be a directory, as Linux rejects a file there with
    ENOTDIR; operator context carries across line
    continuations, so an assignment after `||` or `|` on
    the next line keeps its conditional/pipeline scope,
    and `export` lists expand against prior values while
    plain assignment lists expand left to right; variable
    expansions are tracked as ${NAME} pieces, so
    `"$RO"OT/...` expands RO and appends literal OT
    instead of naming ROOT; the xargs readlink form parses
    xargs options structurally (an option that consumes
    its argument, like -n, cannot swallow the command
    name); `pwd -P` physicalizes the logical directory
    the cd reached; and backtick substitutions are
    expansions under the same allowlist as $(), never
    literal path components.

    Fix round 15 (Sol r15 defects 1-2): quote state carries
    across physical lines. A line ending inside a single or
    double quote (or an unclosed $()/${}/backtick) continues
    the logical line, so interior lines are quoted value
    text the shell never runs as commands — a multiline
    NOTE='...' assignment whose interior line looks like an
    exec invocation does not certify. An unterminated quote
    or expansion at EOF fails the whole launcher closed.

    Fix round 16 (Sol r16 defects 1-3): comment detection
    tracks word-start state, so an escaped space keeps the
    following `#` inside the word (`NOTE=prefix\\ #'` opens
    a quote, not a comment); a newline inside $() is a
    command separator, not a space (`$(dirname` newline
    `"$0")` runs dirname with no operand and does not
    resolve, while a backslash-continued or operator-
    continued substitution still does); and an unquoted
    heredoc operator (`<<`, `<<-`, `<<<`) fails the whole
    launcher closed — heredoc bodies are not modeled, and
    body lines must never be scanned as commands.

    Fix round 17 (Sol r17 defects 1-3): heredoc and
    comment detection follow the innermost context, so a
    heredoc inside a $() nested in ${...} fails closed
    while `<<` as ${...} word text stays text; a dangling
    pipe/conditional or a `;` with no command before it
    makes a substitution a syntax error, not a resolvable
    dirname/readlink; and a backslash-newline inside
    backticks is the inner shell's continuation.

    Fix round 18 (Sol r18 defect 1): `$((` opens an
    arithmetic frame, not a command substitution, so
    `<<` inside it is the shift operator and `#` is
    arithmetic text — `NOTE=${X:-$((1 << 2))}` certifies
    with a valid invocation, as dash and bash assign 4.
    Arithmetic is frame-balanced, never evaluated: the
    frame closes only on `))` at inner-paren depth zero
    (a lone `)` stays unterminated and fails closed),
    expansions nested inside arithmetic push their own
    frames (a heredoc inside a $() there still fails
    closed), and an arithmetic expansion used as a path
    source (ROOT=$((...))) fails closed as a
    non-allowlisted form.

    Fix round 19 (Sol r19 defect 1): a ${...} span
    opened inside an arithmetic frame is scanned as its
    own balanced span in _scan_line and _split_ops,
    mirroring _scan_arith — quotes inside its word are
    live and its parens never move the arithmetic depth
    or close the frame, so `$(( ${X:-"("} + 1 ))`
    certifies (dash and bash assign 2) while an exec
    inside a quoted default word stays value text. A
    heredoc inside a $() nested in the span still fails
    closed, and an unterminated span fails closed."""
    import os
    import re
    import shutil
    import stat

    if not _regular_file_ok(path, tree_root, MIN_LAUNCHER_BYTES,
                            require_single_link=True):
        return False
    try:
        info = os.lstat(path)
        if info.st_mode & 0o500 != 0o500:
            return False
        # Fix round 11 (Sol r11 defect 3): scan the whole
        # launcher, not a 256 KiB prefix a CRLF command could
        # hide beyond; an oversize launcher fails closed
        # instead of certifying from a truncated read. The
        # real CarlaUE4.sh is a few KiB.
        if info.st_size > 1048576:
            return False
        with open(path, "rb") as f:
            raw = f.read(info.st_size + 1)
        if len(raw) != info.st_size:
            return False
    except OSError:
        return False
    lines = raw.split(b"\n")
    if not lines or not lines[0].startswith(b"#!"):
        return False
    shebang = lines[0][2:]
    if b"\r" in shebang:
        return False
    try:
        tokens = shebang.decode("ascii").split()
    except UnicodeDecodeError:
        return False
    if not tokens:
        return False
    interpreter = tokens[0]
    if interpreter == "/usr/bin/env":
        if len(tokens) < 2 or tokens[1] not in ("sh", "bash", "dash"):
            return False
        if shutil.which(tokens[1]) is None:
            return False
    else:
        if not interpreter.startswith("/"):
            return False
        if os.path.basename(interpreter) not in ("sh", "bash", "dash"):
            return False
        if not (os.path.isfile(interpreter)
                and os.access(interpreter, os.X_OK)):
            return False
    launcher_path = os.path.abspath(path)
    launcher_dir = os.path.dirname(launcher_path)
    expected = os.path.normpath(os.path.join(
        os.path.abspath(tree_root), SERVER_BINARY_REL))

    def _walk(candidate, final_is_file):
        # Kernel path resolution (fix round 10, Sol r10
        # defect 1; symlink semantics fix round 11, Sol r11
        # defect 1; symlink budget fix round 12, Sol r12
        # defect 1): components are resolved one lookup at a
        # time and symlink targets are spliced into the
        # remaining component stream, every expansion
        # counting against the kernel's single budget of 40
        # traversals per lookup — the 41st fails with ELOOP,
        # where per-component realpath calls reset the
        # budget and certified paths Linux rejects.
        # `current` is always the real directory reached, so
        # `..` pops the resolved target's last component.
        # Every intermediate component must resolve to an
        # existing directory. Returns the fully resolved
        # absolute path, or None when lookup would fail.
        if not candidate.startswith("/"):
            return None
        comps = candidate.split("/")
        if not any(part not in ("", ".") for part in comps):
            return None
        # A trailing separator (or trailing `/.`) forces the
        # final component to be a directory: Linux rejects a
        # regular file there with ENOTDIR (fix round 13, Sol
        # r13 defect 1). The requirement also arises when a
        # spliced symlink target ends in a separator and its
        # last component is the final one.
        need_dir_final = candidate.endswith("/") \
            or candidate.endswith("/.")
        current = "/"
        budget = 40
        index = 0
        while index < len(comps):
            part = comps[index]
            index += 1
            if part in ("", "."):
                continue
            if part == "..":
                current = os.path.dirname(current)
                continue
            final = not any(rest not in ("", ".")
                            for rest in comps[index:])
            nxt = os.path.join(current, part)
            try:
                info = os.lstat(nxt)
            except OSError:
                return None
            if stat.S_ISLNK(info.st_mode):
                budget -= 1
                if budget < 0:
                    return None
                try:
                    target = os.readlink(nxt)
                except OSError:
                    return None
                if target.startswith("/"):
                    current = "/"
                if (target.endswith("/") or target.endswith("/.")) \
                        and not any(rest not in ("", ".")
                                    for rest in comps[index:]):
                    need_dir_final = True
                comps[index:index] = target.split("/")
                continue
            if not final and not stat.S_ISDIR(info.st_mode):
                return None
            current = nxt
        if need_dir_final and not os.path.isdir(current):
            return None
        if final_is_file and not os.path.isfile(current):
            return None
        if not final_is_file and not os.path.lexists(current):
            return None
        return current

    _VAR_SUFFIX = re.compile(
        r"^\$(?:\{([A-Za-z_][A-Za-z0-9_]*|0)\}"
        r"|([A-Za-z_][A-Za-z0-9_]*|0))(/.*)?$")

    def _var_operand(text, resolved):
        # The absolute path a `$VAR`/`$0` operand with an
        # optional literal `/suffix` names, or None. The
        # suffix is part of the operand: dirname of
        # `$0/missing/child` is the launcher directory's
        # `missing` child, not the launcher directory (fix
        # round 11, Sol r11 defect 2).
        match = _VAR_SUFFIX.match(text)
        if match is None:
            return None
        name = match.group(1) or match.group(2)
        suffix = match.group(3) or ""
        if "$" in suffix or "`" in suffix:
            return None
        base = launcher_path if name == "0" else resolved.get(name)
        if base is None:
            return None
        return base + suffix

    def _dirname_lexical(path):
        # Shell dirname: strip trailing slashes, drop the
        # last component; no slash means ".", an empty
        # remainder means "/".
        trimmed = path.rstrip("/")
        if "/" not in trimmed:
            return "."
        return trimmed[:trimmed.rfind("/")].rstrip("/") or "/"

    def _logical_normalize(path):
        # Shell logical canonicalization (cd -L / pwd): `.`
        # and `..` are processed lexically on the spelling,
        # symlink components preserved (fix round 12, Sol
        # r12 defect 5).
        parts = []
        for part in path.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                if parts:
                    parts.pop()
            else:
                parts.append(part)
        return "/" + "/".join(parts)

    def _backtick_span(text, start):
        # A backtick substitution at text[start] == '`':
        # (inner text, index just past the closing backtick),
        # or (None, None). Backslash escapes only $, `, and
        # backslash inside backticks; other backslashes stay
        # literal (fix round 13, Sol r13 residual b). A
        # backslash-newline inside backticks is the inner
        # shell's line continuation and is removed (fix
        # round 17, Sol r17 defect 3): `dirname \` newline
        # `"$0"` resolves in dash and bash, so keeping the
        # pair literal would reject a valid launcher.
        inner = []
        index = start + 1
        while index < len(text):
            char = text[index]
            if char == "\\" and index + 1 < len(text) \
                    and text[index + 1] == "\n":
                index += 2
                continue
            if char == "\\" and index + 1 < len(text) \
                    and text[index + 1] in "$`\\":
                inner.append(text[index + 1])
                index += 2
                continue
            if char == "`":
                return "".join(inner), index + 1
            inner.append(char)
            index += 1
        return None, None

    def _scan_subscript(text, start, depth):
        # Index just past the `]` closing the array
        # subscript at text[start] == "[", or None (fix
        # round 22, Sol r22 defect 1). The subscript is
        # an arithmetic context scanned with fresh
        # quoting: quotes are live, nested expansions
        # scan as their own frames, and bare brackets
        # balance (bash arithmetic array references).
        # A bare `}` there ends the whole braced span
        # in dash (fix round 23, Sol r23 defect 2):
        # `${Y[0}` is a bad substitution whose span
        # boundary dash finds at that `}`, so a nested
        # `${X:-${Y[0}}` reaches the following command
        # in dash although bash reports no closing
        # `}`. Returning None there hid the launch
        # command after a valid assignment. The bare
        # `}` returns as -(index + 1) so _brace_head
        # can close the span at it; a `}` inside
        # quotes or a nested expansion is subscript
        # text and never reaches that return.
        index = start + 1
        level = 1
        quote = None
        while index < len(text):
            char = text[index]
            if quote == "'":
                if char == "'":
                    quote = None
                index += 1
                continue
            if char == "\\" and quote != "'":
                index += 2
                continue
            if quote == '"':
                if char == '"':
                    quote = None
                    index += 1
                    continue
                if char == "`":
                    _inner, end = _backtick_span(text, index)
                    if end is None:
                        return None
                    index = end
                    continue
                if char == "$" and index + 1 < len(text) \
                        and text[index + 1] in "({":
                    end = _scan_balanced(
                        text, index + 1, text[index + 1],
                        ")" if text[index + 1] == "(" else "}",
                        depth + 1, True)
                    if end is None:
                        return None
                    index = end
                    continue
                index += 1
                continue
            if char == "'":
                quote = "'"
            elif char == '"':
                quote = '"'
            elif char == "`":
                _inner, end = _backtick_span(text, index)
                if end is None:
                    return None
                index = end
                continue
            elif char == "$" and index + 1 < len(text) \
                    and text[index + 1] in "({":
                end = _scan_balanced(
                    text, index + 1, text[index + 1],
                    ")" if text[index + 1] == "(" else "}",
                    depth + 1, False)
                if end is None:
                    return None
                index = end
                continue
            elif char == "[":
                level += 1
            elif char == "]":
                level -= 1
                if level == 0:
                    return index + 1
            elif char == "}":
                return -(index + 1)
            index += 1
        return None

    def _brace_head(text, start, dq_context, depth=0):
        # Parse the head of the ${...} span whose word
        # starts at text[start] (just past `${`): the
        # optional `!` indirection and `#` length
        # markers, the parameter name, an optional
        # subscript, and the operator (fix round 22,
        # Sol r22 defect 1). Returns (word_index,
        # word_dq, subst_poison): word_index is where
        # the operator's word or pattern begins,
        # word_dq whether that word keeps double-quote
        # context, and subst_poison whether a double
        # quote inside single quotes in the word
        # breaks the span boundary. None when a
        # subscript expansion is unterminated.
        #
        # Word quoting inside ${...} is operator-aware
        # in dash and bash POSIX: the default, assign,
        # error, and alternate words (`:-`, `-`, `:=`,
        # `=`, `:?`, `?`, `:+`, `+`) keep the enclosing
        # double-quote context, so an apostrophe there
        # is literal (`"${X:-don't}"` assigns
        # `don't`); trim patterns (`%`, `%%`, `#`,
        # `##`), substitution patterns and
        # replacements (`/`, `//`, `/#`, `/%`),
        # case-modification patterns (`^`, `^^`, `,`,
        # `,,`), substring offsets (`:` not followed
        # by a word operator), and `@` transforms
        # parse with fresh quoting even inside double
        # quotes, so single quotes there quote a
        # literal `"` or `}` (`"${X%'"'}"` and
        # `"${X%'}'}"` scan complete) and an unmatched
        # apostrophe is a syntax error
        # (`"${X%'}"; exec ...` never reaches the
        # exec). Applying the default-word rule to
        # trim patterns (fix round 21) hid the launch
        # command after a valid trim assignment and
        # treated the unmatched-apostrophe form as
        # balanced. The `#` length marker (`${#X}`)
        # is a head marker, not a trim. A span entered
        # unquoted scans fresh for every operator.
        #
        # One lexical quirk is preserved, balance-
        # aware (fix round 23, Sol r23 defect 1): a
        # double quote inside single quotes in a
        # substitution pattern or replacement of a
        # span entered from double quotes toggles a
        # phantom double-quote state in dash and
        # bash. An odd count (`"${X/'"'/y}"`) leaves
        # it open, so the closing `}` is quoted text
        # and both shells lose the span boundary
        # (dash: unterminated quoted string; bash:
        # no closing `}`); an even count
        # (`"${X/'""'/y}"`) restores the balance and
        # the span closes normally, although the
        # same quoting in a trim pattern scans
        # complete either way. subst_poison marks
        # the substitution case so the scanners
        # track that parity instead of certifying
        # from a boundary the shells do not find —
        # or rejecting one they do. Making the
        # first such double quote permanently
        # unclosable (fix round 22) rejected
        # `"${X:-${Y/'""'/y}}"`, which both shells
        # skip past to the launch command. Only an
        # unescaped double quote toggles (fix round
        # 24, Sol r24 defect 1): `\"` inside the
        # single quotes is an escaped quote in the
        # double-quote layer the phantom comes
        # from, so `"${X/'\"'/y}"` closes normally
        # and `"${X/'"'/'\"'}"` keeps the phantom
        # open at its `}`; see _phantom_toggles.
        #
        # An unknown or invalid operator, and a
        # span with no valid parameter name, scan
        # their word with the enclosing context
        # (fix round 23, Sol r23 defect 2): both
        # shells close `"${X:-${Y~'}}"` at the
        # nested `}` and skip its evaluation, the
        # apostrophe literal under the enclosing
        # double quotes, while the unquoted
        # `${Y~'}` leaves the apostrophe
        # unterminated. Scanning those words with
        # fresh quoting opened a single quote at
        # the apostrophe and hid the launch
        # command. Bad-substitution evaluation
        # stays out of scope; only the frame
        # boundary is modeled.
        index = start
        indirect = False
        if index + 1 < len(text) and text[index] == "!" \
                and (text[index + 1].isalpha()
                     or text[index + 1] == "_"
                     or text[index + 1].isdigit()
                     or text[index + 1] in "@*"):
            indirect = True
            index += 1
        if index + 1 < len(text) and text[index] == "#" \
                and (text[index + 1].isalpha()
                     or text[index + 1] == "_"
                     or text[index + 1].isdigit()
                     or text[index + 1] in "@*"):
            index += 1
        if index < len(text) and (text[index].isalpha()
                                  or text[index] == "_"):
            index += 1
            while index < len(text) and (
                    text[index].isalnum()
                    or text[index] == "_"):
                index += 1
        elif index < len(text) and text[index].isdigit():
            while index < len(text) and text[index].isdigit():
                index += 1
        elif index < len(text) and text[index] in "@*#?$!-":
            index += 1
        else:
            # No valid parameter name: scan the rest
            # with the enclosing context so a `}`
            # still closes the span at its shell
            # boundary (fix round 23, Sol r23
            # defect 2).
            return start, dq_context, False
        if indirect and index < len(text) \
                and text[index] == "*":
            return index + 1, dq_context, False
        if index < len(text) and text[index] == "[":
            end = _scan_subscript(text, index, depth)
            if end is None:
                return None
            if end < 0:
                # A bare `}` in the subscript closes
                # the span there in dash (fix round
                # 23, Sol r23 defect 2).
                return -end - 1, dq_context, False
            index = end
        if index >= len(text):
            return index, dq_context, False
        char = text[index]
        if char == "}":
            return index, False, False
        if char == ":" and index + 1 < len(text) \
                and text[index + 1] in "-+=?":
            return index + 2, dq_context, False
        if char in "-+=?":
            return index + 1, dq_context, False
        if char == ":":
            return index + 1, False, False
        if char in "%#":
            if index + 1 < len(text) \
                    and text[index + 1] == char:
                index += 1
            return index + 1, False, False
        if char == "/":
            return index + 1, False, dq_context
        if char in "^,":
            if index + 1 < len(text) \
                    and text[index + 1] == char:
                index += 1
            return index + 1, False, False
        if char == "@":
            return index + 1, False, False
        # Unknown operator: the word scans with the
        # enclosing context (fix round 23, Sol r23
        # defect 2), so an apostrophe there is
        # literal inside double quotes and a live
        # quote opener outside them.
        return index, dq_context, False

    def _scan_arith(text, start, depth=0, dq_context=False):
        # Index just past the `))` closing the arithmetic
        # expansion at text[start:start + 3] == "$((", or
        # None (fix round 18, Sol r18 defect 1). Arithmetic
        # is frame-balanced, not evaluated: nested parens
        # balance, nested $()/${}/$(( expansions are
        # scanned as their own frames, and the frame
        # closes only on `))` at inner-paren depth zero —
        # a lone `)` there is the dash `Missing '))'`
        # syntax error, not a close, so `$((1) )` is
        # unterminated here and fails closed. Quotes do
        # not open inside arithmetic (the arithmetic
        # parser owns those characters); a backslash
        # escapes the next character. A braced span
        # inside arithmetic inherits the arithmetic
        # expansion's enclosing quote context (fix round
        # 21, Sol r21 defect 1): inside `"$(( ${X:-2} ))"`
        # the span's word is double-quote context, so
        # its apostrophes are literal, matching dash.
        if depth > 32:
            return None
        index = start + 3
        inner = 0
        while index < len(text):
            char = text[index]
            if char == "\\":
                index += 2
                continue
            if char == "`":
                _inner, end = _backtick_span(text, index)
                if end is None:
                    return None
                index = end
                continue
            if char == "$" and index + 1 < len(text) \
                    and text[index + 1] == "(":
                if index + 2 < len(text) \
                        and text[index + 2] == "(":
                    end = _scan_arith(
                        text, index, depth + 1, dq_context)
                else:
                    end = _scan_balanced(
                        text, index + 1, "(", ")", depth + 1)
                if end is None:
                    return None
                index = end
                continue
            if char == "$" and index + 1 < len(text) \
                    and text[index + 1] == "{":
                end = _scan_balanced(
                    text, index + 1, "{", "}", depth + 1,
                    dq_context)
                if end is None:
                    return None
                index = end
                continue
            if char == "(":
                inner += 1
            elif char == ")":
                if inner:
                    inner -= 1
                elif index + 1 < len(text) \
                        and text[index + 1] == ")":
                    return index + 2
                else:
                    return None
            index += 1
        return None

    def _phantom_toggles(text, index):
        # Whether the double quote at text[index],
        # inside single quotes in a substitution
        # pattern or replacement, toggles the
        # phantom double-quote parity (fix round
        # 24, Sol r24 defect 1). Only an unescaped
        # quote toggles: the parity flips when the
        # run of backslashes immediately before
        # the quote is even (zero, two, four, ...),
        # matching the double-quote layer the
        # phantom comes from, where `\"` is an
        # escaped quote, `\\"` is an escaped
        # backslash plus a live quote, and `\\\"`
        # is escaped again, in dash and bash
        # alike. An odd run leaves the parity
        # unchanged, so `"${X/'\"'/y}"` closes
        # normally while `"${X/'"'/'\"'}"` keeps
        # the phantom open at its `}`. Counting
        # every double quote (fix round 23)
        # accepted the second form and rejected
        # the first. The run is raw and local: a
        # single-quote boundary or any other
        # character resets it, so the quote in
        # `'\''"'` still toggles and the one in
        # `'\''\"'` does not. A double quote
        # outside single quotes needs no such
        # test: the scanners already skip an
        # escaped quote there, so an even-run
        # quote still closes an open phantom and
        # an odd-run quote never reaches it.
        run = 0
        cursor = index - 1
        while cursor >= 0 and text[cursor] == "\\":
            run += 1
            cursor -= 1
        return run % 2 == 0

    def _scan_balanced(text, start, open_char, close_char,
                       depth=0, dq_context=False):
        # Index just past the close_char matching the
        # open_char at text[start], honoring single/double
        # quotes and nested $()/${} expansions, or None.
        # A `(` that is the first paren of a `$((`
        # arithmetic expansion scans as arithmetic (fix
        # round 18, Sol r18 defect 1), so a nested
        # `$((1 << 2))` inside a ${...} or $() ends at
        # its `))`, not at a paren count that happens to
        # balance.
        #
        # A braced span entered from double quotes keeps
        # the double-quote context for its word (fix
        # round 21, Sol r21 defect 1): `dq_context` marks
        # that entry, and while no nested quote is open
        # inside the span a single quote is literal text
        # and a double quote opens a nested double-quoted
        # string, exactly as dash and bash parse
        # `"${X:-don't}"` (assigns `don't`) and
        # `"${X:-"}"}"` (assigns `}`). Scanning the span
        # with fresh quoting instead made the apostrophe
        # open a single quote and hid the launch command
        # after the assignment. A $() interior always
        # re-quotes fresh, so dq_context applies only to
        # braced spans (and to arithmetic entered from
        # double quotes, whose braced spans inherit it).
        #
        # The word quoting is operator-aware (fix round
        # 22, Sol r22 defect 1): _brace_head parses the
        # parameter and operator, and only the default,
        # assign, error, and alternate words keep the
        # double-quote context; trim, substitution, and
        # case-modification patterns and substring
        # offsets scan with fresh quoting, so
        # `"${X%'"'}"` ends at its closing `}` and
        # `"${X%'}"; exec ...` stays unterminated.
        if depth > 32:
            return None
        if open_char == "(" and start > 0 \
                and text[start - 1] == "$" \
                and start + 1 < len(text) \
                and text[start + 1] == "(":
            return _scan_arith(text, start - 1, depth,
                               dq_context)
        dq_word = False
        subst_poison = False
        subst_dq_odd = False
        index = start + 1
        if open_char == "{":
            head = _brace_head(text, start + 1,
                               dq_context, depth)
            if head is None:
                return None
            index, dq_word, subst_poison = head
        level = 1
        quote = None
        while index < len(text):
            char = text[index]
            if quote == "'":
                if char == '"' and subst_poison \
                        and _phantom_toggles(text, index):
                    # An unescaped double quote inside
                    # single quotes in a substitution
                    # pattern toggles a phantom
                    # double-quote state (fix rounds
                    # 23-24, Sol r23-r24 defect 1):
                    # while it is open the closing
                    # `}` is quoted text, so
                    # `"${X/'"'/y}"` has no shell
                    # boundary, but a second such
                    # double quote restores the
                    # balance and `"${X/'""'/y}"`
                    # closes normally. An escaped
                    # quote (`'\"'`, odd backslash
                    # run) leaves the parity unchanged.
                    subst_dq_odd = not subst_dq_odd
                if char == "'":
                    quote = None
                index += 1
                continue
            if char == "\\" and quote != "'":
                index += 2
                continue
            if quote == '"':
                if char == '"':
                    quote = None
                    index += 1
                    continue
                if char == "`":
                    _inner, end = _backtick_span(text, index)
                    if end is None:
                        return None
                    index = end
                    continue
                if char == "$" and index + 1 < len(text) \
                        and text[index + 1] in "({":
                    # An expansion inside double quotes
                    # is entered from double-quote
                    # context (fix round 21, Sol r21
                    # defect 1).
                    end = _scan_balanced(
                        text, index + 1, text[index + 1],
                        ")" if text[index + 1] == "(" else "}",
                        depth + 1, True)
                    if end is None:
                        return None
                    index = end
                    continue
                index += 1
                continue
            if char == "'" and not dq_word:
                quote = "'"
            elif char == '"' and subst_poison \
                    and subst_dq_odd:
                # The phantom double quote opened
                # inside single quotes closes here
                # (fix round 23, Sol r23 defect 1);
                # it does not open a real
                # double-quoted string.
                subst_dq_odd = False
            elif char == '"':
                quote = '"'
            elif char == "`":
                _inner, end = _backtick_span(text, index)
                if end is None:
                    return None
                index = end
                continue
            elif char == "$" and index + 1 < len(text) \
                    and text[index + 1] in "({":
                # A nested expansion inherits this
                # span's word context: double-quote
                # context inside a dq-entered braced
                # span, fresh quoting elsewhere (fix
                # round 21, Sol r21 defect 1). An open
                # phantom double quote is
                # double-quote context too (fix round
                # 23, Sol r23 defect 1).
                end = _scan_balanced(
                    text, index + 1, text[index + 1],
                    ")" if text[index + 1] == "(" else "}",
                    depth + 1,
                    dq_word or subst_dq_odd)
                if end is None:
                    return None
                index = end
                continue
            elif char == open_char and open_char == "(":
                # Bare parens balance inside $(); a bare
                # `{` inside a braced span is word text
                # and does not nest (fix round 21, Sol
                # r21 defect 1): dash and bash close
                # `"${X:-{}"` at its only `}`, and the
                # frame scanners in _scan_line and
                # _split_ops already treat it as text,
                # so counting it here made the scanners
                # disagree on the span boundary.
                level += 1
            elif char == close_char \
                    and not subst_dq_odd:
                # A `}` while the phantom double
                # quote is open is quoted text, not
                # the span boundary (fix round 23,
                # Sol r23 defect 1).
                level -= 1
                if level == 0:
                    return index + 1
            index += 1
        return None

    def _expansion(text, start, dq_context=False):
        # The expansion starting at text[start] == '$':
        # (verbatim text, next index, is_expansion). A '$'
        # that starts no valid expansion is literal text.
        # dq_context records that the '$' sits inside
        # double quotes, so a braced span's word keeps
        # double-quote context (fix round 21, Sol r21
        # defect 1).
        if start + 1 >= len(text):
            return "$", start + 1, False
        char = text[start + 1]
        if char in "({":
            if char == "(" and start + 2 < len(text) \
                    and text[start + 2] == "(":
                end = _scan_arith(text, start, 0, dq_context)
            else:
                end = _scan_balanced(
                    text, start + 1, char,
                    ")" if char == "(" else "}", 0,
                    dq_context)
            if end is None:
                return None, None, False
            return text[start:end], end, True
        if char.isalpha() or char == "_":
            index = start + 1
            while index < len(text) and (
                    text[index].isalnum() or text[index] == "_"):
                index += 1
            # Normalize to ${NAME} so a following literal piece
            # can never merge into the variable name: the shell
            # expands "$RO"OT as RO plus literal OT, not as
            # ROOT (fix round 13, Sol r13 defect 3).
            return "${" + text[start + 1:index] + "}", index, True
        if char in "0123456789@*#?$!-":
            return text[start:start + 2], start + 2, True
        return "$", start + 1, False

    def _words(segment):
        # Shell words of a segment as (dequoted text,
        # dollar_active, raw text) triples (fix round 12,
        # Sol r12 defect 3): dollar_active records whether
        # the word's first '$' is an expansion the shell
        # would perform — a '$' inside single quotes or
        # escaped is literal text and never expands, so
        # ROOT='$(dirname "$0")' stores the substitution
        # text and exec '$ROOT/...' names a literal path.
        # Command substitutions are kept verbatim for the
        # substitution parsers; the raw text preserves
        # quoting for assignment values. None on malformed
        # quoting.
        words = []
        index = 0
        size = len(segment)
        while index < size:
            while index < size and segment[index] in " \t":
                index += 1
            if index >= size:
                break
            word_start = index
            chars = []
            dollar_active = None
            while index < size and segment[index] not in " \t":
                char = segment[index]
                if char == "'":
                    end = segment.find("'", index + 1)
                    if end < 0:
                        return None
                    literal = segment[index + 1:end]
                    if dollar_active is None and "$" in literal:
                        dollar_active = False
                    chars.append(literal)
                    index = end + 1
                elif char == '"':
                    index += 1
                    closed = False
                    while index < size:
                        char = segment[index]
                        if char == '"':
                            closed = True
                            index += 1
                            break
                        if char == "\\" and index + 1 < size \
                                and segment[index + 1] in '$`"\\':
                            if segment[index + 1] == "$" \
                                    and dollar_active is None:
                                dollar_active = False
                            chars.append(segment[index + 1])
                            index += 2
                            continue
                        if char == "$":
                            piece, index, active = _expansion(
                                segment, index, True)
                            if piece is None:
                                return None
                            if dollar_active is None:
                                dollar_active = active
                            chars.append(piece)
                            continue
                        if char == "`":
                            inner, index = _backtick_span(
                                segment, index)
                            if inner is None:
                                return None
                            if dollar_active is None:
                                dollar_active = True
                            chars.append("$(" + inner + ")")
                            continue
                        chars.append(char)
                        index += 1
                    if not closed:
                        return None
                elif char == "\\":
                    if index + 1 < size:
                        if segment[index + 1] == "$" \
                                and dollar_active is None:
                            dollar_active = False
                        chars.append(segment[index + 1])
                        index += 2
                    else:
                        chars.append(char)
                        index += 1
                elif char == "$":
                    piece, index, active = _expansion(
                        segment, index)
                    if piece is None:
                        return None
                    if dollar_active is None:
                        dollar_active = active
                    chars.append(piece)
                elif char == "`":
                    # A backtick substitution is an expansion
                    # under the same allowlist as $(), never a
                    # literal path component (fix round 13,
                    # Sol r13 residual b).
                    inner, index = _backtick_span(segment, index)
                    if inner is None:
                        return None
                    if dollar_active is None:
                        dollar_active = True
                    chars.append("$(" + inner + ")")
                else:
                    chars.append(char)
                    index += 1
            words.append(("".join(chars), bool(dollar_active),
                          segment[word_start:index]))
        return words

    def _split_ops(code):
        # Split a line into (segment, operator_before,
        # operator_after) at `;`, `&&`, `||`, `|`, and `&`
        # outside quotes and expansions (fix round 12, Sol
        # r12 defect 2): the operators decide whether an
        # assignment persists to the shell that runs later
        # segments. Quote state is restored when a command
        # substitution closes. An arithmetic expansion is
        # its own frame kind (fix round 18, Sol r18 defect
        # 1): `|`/`&` inside `$((...))` are arithmetic
        # operators, never segment separators, and the
        # frame closes only on `))` at inner-paren depth
        # zero. A `${...}` span is its own frame kind
        # (fix round 20, Sol r20 defect 1), mirroring
        # _scan_line and _scan_balanced's recursion:
        # entering `${` saves the active quote and the
        # span's word starts with fresh quoting, so a
        # `}` inside quotes within the span is span
        # text and only an unquoted `}` in the span's
        # own quoting context closes it. Counting a
        # double-quoted `}` against a bare brace level
        # closed `$(( ${X:-"}"'('} + 1 ))` early and
        # then counted the single-quoted `(` as
        # arithmetic depth, although dash and bash
        # assign 2. While a brace frame is innermost,
        # parens and operators are span text: they
        # never move a $()/arithmetic paren depth and
        # never split a segment.
        #
        # The brace frame also records the enclosing
        # quote context (fix round 21, Sol r21 defect
        # 1): a span entered from double quotes keeps
        # double-quote context for its word — a single
        # quote is literal, a double quote opens a
        # nested double-quoted string — so
        # `"${X:-don't}"; exec ...` splits at the
        # semicolon as dash and bash run it. Starting
        # the word with fresh quoting instead opened a
        # single quote at the apostrophe and left the
        # exec inside the assignment segment. An
        # arithmetic frame records the same context
        # for braced spans nested inside it.
        #
        # The brace frame records the parsed head
        # (fix round 22, Sol r22 defect 1): _brace_head
        # decides from the operator whether the word
        # keeps double-quote context (default, assign,
        # error, alternate words) or scans with fresh
        # quoting (trim, substitution, and
        # case-modification patterns, substring
        # offsets), so `"${X%'"'}"; exec ...` splits
        # at the semicolon and `"${X%'}"; exec ...`
        # never leaves the assignment segment. Until
        # the head ends, the span scans with fresh
        # quoting and a `}` is head text. An
        # unescaped double quote inside single
        # quotes in a substitution pattern of a
        # double-quote-entered span toggles a
        # phantom double-quote state (fix rounds
        # 23-24, Sol r23-r24 defect 1): while it is
        # open a `}` is quoted text and the frame
        # does not close, but a second such double
        # quote restores the balance, so
        # `"${X/'""'/y}"; exec ...` splits at the
        # semicolon while `"${X/'"'/y}"; exec ...`
        # never leaves the assignment segment. An
        # escaped quote (`'\"'`) does not toggle.
        # The head's fourth field tracks that
        # parity.
        segments = []
        operators = []
        start = 0
        index = 0
        quote = None
        # [paren level, quote to restore, kind,
        #  double-quote context, brace head]
        stack = []
        while index < len(code):
            char = code[index]
            if quote == "'":
                if char == '"' and stack \
                        and stack[-1][2] == "brace" \
                        and stack[-1][4][2] \
                        and index >= stack[-1][4][0] \
                        and _phantom_toggles(code, index):
                    stack[-1][4][3] = \
                        not stack[-1][4][3]
                if char == "'":
                    quote = None
                index += 1
                continue
            if char == "\\" and quote != "'":
                index += 2
                continue
            if quote == '"':
                if char == '"':
                    quote = None
                    index += 1
                    continue
                if char == "`":
                    _inner, end = _backtick_span(code, index)
                    if end is None:
                        index = len(code)
                    else:
                        index = end
                    continue
                if char == "$" and index + 1 < len(code) \
                        and code[index + 1] == "(":
                    if index + 2 < len(code) \
                            and code[index + 2] == "(":
                        stack.append([0, '"', "arith",
                                      True, None])
                        index += 3
                    else:
                        stack.append([1, '"', "cmd",
                                      False, None])
                        index += 2
                    quote = None
                    continue
                if char == "$" and index + 1 < len(code) \
                        and code[index + 1] == "{":
                    # The span's word keeps this
                    # double-quote context only for
                    # the word operators (fix rounds
                    # 21-22, Sol r21-r22 defect 1):
                    # _brace_head parses the operator,
                    # so a `}` inside a nested
                    # double-quoted string in a default
                    # word is text and a single quote
                    # is literal there, while a trim
                    # pattern scans with fresh quoting,
                    # as _scan_balanced does when it
                    # recurses into the span.
                    head = _brace_head(code, index + 2,
                                       True)
                    if head is None:
                        head = [len(code) + 1, False,
                                False, False]
                    else:
                        head = [*head, False]
                    stack.append([0, '"', "brace",
                                  True, head])
                    quote = None
                    index += 2
                    continue
                index += 1
                continue
            # Quotes do not open inside arithmetic
            # itself; inside a ${...} span opened
            # within it the brace frame is innermost
            # and quotes are live again (fix round 19,
            # Sol r19 defect 1). In a braced span
            # entered from double quotes a single quote
            # is literal text, not a quote opener, only
            # in a word-operator word (fix rounds
            # 21-22, Sol r21-r22 defect 1): the brace
            # frame's parsed head decides, and until
            # the head ends the span scans fresh.
            in_arith = bool(stack) \
                and stack[-1][2] == "arith"
            dq_context = False
            if stack and stack[-1][2] == "arith":
                dq_context = stack[-1][3]
            elif stack and stack[-1][2] == "brace" \
                    and index >= stack[-1][4][0]:
                dq_context = stack[-1][4][1]
            # An open phantom double quote is
            # double-quote context for expansions
            # nested in the span, but a single quote
            # still opens there (fix round 23, Sol
            # r23 defect 1): dash and bash close
            # `"${X/'a"'b'"c'/y}"` at its `}`, where
            # the second single-quoted segment
            # restores the parity.
            nested_dq = dq_context or bool(
                stack and stack[-1][2] == "brace"
                and stack[-1][4][2] and stack[-1][4][3])
            if char == "'" and not in_arith \
                    and not dq_context:
                quote = "'"
                index += 1
                continue
            if char == '"' and stack \
                    and stack[-1][2] == "brace" \
                    and stack[-1][4][2] \
                    and stack[-1][4][3]:
                # The phantom double quote closes
                # here instead of opening a real
                # double-quoted string (fix round
                # 23, Sol r23 defect 1).
                stack[-1][4][3] = False
                index += 1
                continue
            if char == '"' and not in_arith:
                quote = '"'
                index += 1
                continue
            if char == "`":
                _inner, end = _backtick_span(code, index)
                if end is None:
                    index = len(code)
                else:
                    index = end
                continue
            if char == "$" and index + 1 < len(code) \
                    and code[index + 1] == "(":
                if index + 2 < len(code) \
                        and code[index + 2] == "(":
                    stack.append(
                        [0, None, "arith", nested_dq,
                         None])
                    index += 3
                else:
                    stack.append([1, None, "cmd", False,
                                  None])
                    index += 2
                continue
            if char == "$" and index + 1 < len(code) \
                    and code[index + 1] == "{":
                head = _brace_head(code, index + 2,
                                   nested_dq)
                if head is None:
                    head = [len(code) + 1, False, False,
                            False]
                else:
                    head = [*head, False]
                stack.append(
                    [0, None, "brace", nested_dq, head])
                index += 2
                continue
            if char == "}" and stack \
                    and stack[-1][2] == "brace" \
                    and index >= stack[-1][4][0] \
                    and not (stack[-1][4][2]
                             and stack[-1][4][3]):
                # Only an unquoted `}` in the span's
                # own quoting context reaches here:
                # quoted `}` characters were consumed
                # by the quote branches above (fix
                # round 20, Sol r20 defect 1).
                quote = stack.pop()[1]
                index += 1
                continue
            if stack:
                if stack[-1][2] == "brace":
                    # Span text: parens and operators
                    # inside ${...} never move an
                    # outer paren depth and never
                    # split a segment (fix rounds
                    # 19-20, Sol r19-r20 defect 1).
                    index += 1
                    continue
                if stack[-1][2] == "arith":
                    if char == "(":
                        stack[-1][0] += 1
                    elif char == ")":
                        if stack[-1][0]:
                            stack[-1][0] -= 1
                        elif index + 1 < len(code) \
                                and code[index + 1] == ")":
                            quote = stack.pop()[1]
                            index += 2
                            continue
                    index += 1
                    continue
                if char == "(":
                    stack[-1][0] += 1
                elif char == ")":
                    stack[-1][0] -= 1
                    if stack[-1][0] == 0:
                        quote = stack.pop()[1]
                index += 1
                continue
            if char == "\n":
                # A newline separates commands (fix round 16,
                # Sol r16 defect 2): inside $() the shell
                # runs `dirname` and `"$0"` as two commands,
                # so the substitution interior must split
                # here instead of joining into one command.
                # A newline right after a pipe or conditional
                # operator is a continuation the shell
                # ignores, not a separator. The operator is
                # recorded as "\n", not ";", because the two
                # differ in separator grammar (fix round 17,
                # Sol r17 defect 2): blank lines are legal
                # anywhere, but a `;` with no command before
                # it (`;;`, a leading `;`, `;` after a
                # newline) is a syntax error.
                if operators and operators[-1] in (
                        "|", "&&", "||") \
                        and not code[start:index].strip():
                    index += 1
                    start = index
                    continue
                segments.append(code[start:index])
                operators.append("\n")
                index += 1
                start = index
                continue
            if char == ";":
                segments.append(code[start:index])
                operators.append(";")
                index += 1
                start = index
                continue
            if char == "&":
                segments.append(code[start:index])
                if index + 1 < len(code) \
                        and code[index + 1] == "&":
                    operators.append("&&")
                    index += 2
                else:
                    operators.append("&")
                    index += 1
                start = index
                continue
            if char == "|":
                segments.append(code[start:index])
                if index + 1 < len(code) \
                        and code[index + 1] == "|":
                    operators.append("||")
                    index += 2
                elif index + 1 < len(code) \
                        and code[index + 1] == "&":
                    operators.append("|")
                    index += 2
                else:
                    operators.append("|")
                    index += 1
                start = index
                continue
            index += 1
        segments.append(code[start:])
        return [(segment,
                 operators[position - 1] if position else None,
                 operators[position]
                 if position < len(operators) else None)
                for position, segment in enumerate(segments)]

    def _command_stages(inner):
        # _split_ops stages of a substitution interior with
        # the shell's separator grammar enforced, or None
        # (fix round 17, Sol r17 defect 2). An operator
        # with no command on its left (`;;`, a leading
        # `;`, `;` after a newline or a pipe) and a pipe
        # or conditional with no command on its right
        # (`dirname "$0" |` before the closing paren) are
        # syntax errors: the shell runs nothing, so the
        # substitution must not resolve. Filtering empty
        # segments away, as the dirname check once did,
        # discards exactly the evidence of the dangling
        # operator. Trailing terminator stages (`;`, `&`,
        # blank lines) after the last command are dropped:
        # `dirname "$0";` is one valid command.
        stages = _split_ops(inner)
        for position, (segment, before, after) in \
                enumerate(stages):
            if after in ("|", "&&", "||", "&", ";") \
                    and not segment.strip():
                return None
            if position == len(stages) - 1 \
                    and before in ("|", "&&", "||") \
                    and not segment.strip():
                return None
        while stages and not stages[-1][0].strip():
            stages.pop()
        return stages

    def _dir_substitution(inner, resolved):
        # The directory spelling a `$(...)` substitution
        # evaluates to, or None (fix round 11, Sol r11
        # defect 2; logical spellings fix round 12, Sol r12
        # defect 5). Only two forms resolve: `dirname
        # <operand>` with the operand honored in full, and
        # `cd <operand> && pwd`. dirname and logical cd/pwd
        # operate on spellings: cd "$(dirname
        # "$0")/nested/link/.." && pwd yields the tree's
        # nested directory (the `..` pops the link spelling
        # lexically), where physical resolution derives the
        # tree root. The spelling is returned; existence is
        # proven by walking it. `pwd -P` returns the
        # physical directory.
        # The operand sits on cd's own line and a newline
        # separates commands like `;` does (fix round 16,
        # Sol r16 defect 2): `cd` newline `"$X" && pwd` runs
        # cd with no operand, so it must not match, while
        # `cd "$X"` newline `pwd` and `cd "$X" &&` newline
        # `pwd` are the shell's cd-then-pwd.
        cd_match = re.match(
            r"^\s*cd[ \t]+(?:--[ \t]+)?([^\n]+?)[ \t]*"
            r"(?:&&|;|\n)[ \t\n]*pwd"
            r"(?:[ \t]+(-P|-L))?[ \t\n]*$", inner)
        if cd_match is not None:
            operand = _resolve_value(cd_match.group(1), resolved)
            if operand is None:
                return None
            # The cd must succeed both ways the shell can
            # reach it: the operand spelling walks to a
            # directory, and so does the logical spelling
            # the shell records as $PWD (fix round 13, Sol
            # r13 defect 5). `pwd -P` then physicalizes the
            # logical directory — cd "$ROOT/link/.." && pwd
            # -P reports $ROOT, not the physical walk of the
            # operand through the symlink.
            walked = _walk(operand, final_is_file=False)
            if walked is None or not os.path.isdir(walked):
                return None
            logical = _logical_normalize(operand)
            logical_walked = _walk(logical, final_is_file=False)
            if logical_walked is None \
                    or not os.path.isdir(logical_walked):
                return None
            if cd_match.group(2) == "-P":
                return logical_walked
            return logical
        # The dirname form is a single command (fix round
        # 16, Sol r16 defect 2): a newline inside the
        # substitution separates commands, so
        # `dirname` newline `"$0"` is two commands and
        # dirname runs with no operand. The separator
        # grammar is enforced too (fix round 17, Sol r17
        # defect 2): a dangling pipe or conditional, or a
        # `;` with no command before it, is a syntax
        # error, and any pipe or conditional operator
        # means the interior is not the plain dirname
        # command the allowlist models.
        stages = _command_stages(inner)
        if stages is None:
            return None
        if any(after in ("|", "&&", "||")
               for _segment, _before, after in stages):
            return None
        commands = [segment for segment, _before, _after
                    in stages if segment.strip()]
        if len(commands) != 1:
            return None
        words = _words(commands[0])
        if not words or words[0][0] != "dirname":
            return None
        operands = words[1:]
        if operands and operands[0][0] == "--":
            operands = operands[1:]
        if len(operands) != 1:
            return None
        text, active = operands[0][0], operands[0][1]
        if not active:
            return None
        if text.startswith("$("):
            operand = _resolve_value(text, resolved)
        else:
            operand = _var_operand(text, resolved)
        if operand is None:
            return None
        result = _dirname_lexical(operand)
        walked = _walk(result, final_is_file=False)
        if walked is None or not os.path.isdir(walked):
            return None
        return result

    _READLINK_FLAG = re.compile(
        r"^-[fme]+$|^--canonicalize(-existing|-missing)?$")

    def _is_readlink_of_zero(inner):
        # readlink applied to exactly $0, structurally (fix
        # round 12, Sol r12 defect 4): either the whole
        # substitution is `readlink [flags] [--] $0`, or it
        # is the UE4 pipeline `echo "$0" | xargs readlink
        # [flags]` with no readlink operand. A readlink
        # mentioned as another command's argument (printf),
        # or operating on a different operand while $0 is
        # piped past it, does not resolve. The separator
        # grammar is enforced (fix round 17, Sol r17
        # defect 2): a dangling operator is a syntax
        # error, while a trailing `;` or blank line after
        # the pipeline is one valid command list.
        stages = _command_stages(inner)
        if stages is None:
            return False
        stages = [stage for stage in stages if stage[0].strip()]
        texts = [stage[0].strip() for stage in stages]
        if len(stages) == 1:
            words = _words(texts[0])
            if not words or words[0][0] != "readlink":
                return False
            rest = words[1:]
            index = 0
            canonical = False
            while index < len(rest) and _READLINK_FLAG.match(
                    rest[index][0]):
                canonical = True
                index += 1
            if index < len(rest) and rest[index][0] == "--":
                index += 1
            rest = rest[index:]
            # Without a canonicalize flag, readlink prints a
            # symlink target or fails; it does not yield the
            # launcher path.
            return canonical and len(rest) == 1 and rest[0][1] \
                and rest[0][0] in ("$0", "${0}")
        if len(stages) == 2 and stages[0][2] == "|":
            echo_words = _words(texts[0])
            xargs_words = _words(texts[1])
            if not echo_words or not xargs_words:
                return False
            if echo_words[0][0] != "echo" \
                    or xargs_words[0][0] != "xargs":
                return False
            operands = echo_words[1:]
            while operands and re.match(
                    r"^-[neE]+$", operands[0][0]):
                operands = operands[1:]
            if len(operands) != 1 or not operands[0][1] \
                    or operands[0][0] not in ("$0", "${0}"):
                return False
            rest = xargs_words[1:]
            # Parse xargs options structurally (fix round 13,
            # Sol r13 defect 4): only argument-free flags may
            # precede the command. An option that consumes an
            # argument (-n, -P, -L, -I, -d, -E, -s, -a, ...)
            # would swallow the command name itself —
            # `xargs -n readlink -f` fails in the shell — so
            # anything outside the argument-free set leaves
            # the substitution unresolved. The NUL-delimiter
            # flags (-0/--null) are excluded too (fix round
            # 14, Sol r14 defect 2): plain `echo` terminates
            # its output with a newline, which -0 passes as
            # part of the filename, so readlink sees a name
            # with a trailing newline and yields no path.
            index = 0
            while index < len(rest):
                option = rest[index][0]
                if option == "--":
                    index += 1
                    break
                if re.match(r"^-[rtx]+$", option) or option in (
                        "--no-run-if-empty", "--verbose",
                        "--exit"):
                    index += 1
                    continue
                break
            if index >= len(rest) or rest[index][0] != "readlink":
                return False
            index += 1
            canonical = False
            while index < len(rest) and _READLINK_FLAG.match(
                    rest[index][0]):
                canonical = True
                index += 1
            return canonical and index == len(rest)
        return False

    def _resolve_value(rhs, resolved):
        # Resolve an assignment RHS to the absolute path
        # spelling the shell would store, or None (fix round
        # 10, defect 1; operand/literal rules fix round 11;
        # single-quote and spelling rules fix round 12, Sol
        # r12 defects 3 and 5). The spelling is tracked, not
        # the physical path: dirname and logical cd later
        # operate on the spelling, so canonicalizing here
        # would change their results. Existence is proven
        # by walking the spelling. Only $0-derived forms
        # resolve; a literal value never does, and a
        # single-quoted value is literal text even when it
        # looks like a substitution.
        rhs = rhs.strip()
        if not rhs or rhs.startswith("'"):
            return None
        if len(rhs) >= 2 and rhs[0] == '"' and rhs[-1] == '"':
            rhs = rhs[1:-1]
        if not rhs:
            return None
        if rhs.startswith("$(("):
            # An arithmetic expansion is frame-balanced,
            # never evaluated, and never a $0-derived path
            # source (fix round 18, Sol r18 defect 1):
            # ROOT=$((...)) fails closed as a
            # non-allowlisted form.
            return None
        if rhs.startswith("$(") or rhs.startswith("`"):
            # $() and backtick substitutions share the
            # allowlist (fix round 13, Sol r13 residual b).
            if rhs.startswith("$("):
                end = _scan_balanced(rhs, 1, "(", ")")
                if end is None:
                    return None
                inner = rhs[2:end - 1]
            else:
                inner, end = _backtick_span(rhs, 0)
                if inner is None:
                    return None
            suffix = rhs[end:]
            if "$" in suffix or "`" in suffix or (suffix
                                 and not suffix.startswith("/")):
                return None
            base = _dir_substitution(inner, resolved)
            if base is None:
                if not _is_readlink_of_zero(inner):
                    return None
                base = os.path.realpath(launcher_path)
            if not suffix:
                return base
            if _walk(base + suffix, final_is_file=False) is None:
                return None
            return base + suffix
        operand = _var_operand(rhs, resolved)
        if operand is None:
            return None
        match = _VAR_SUFFIX.match(rhs)
        if match is not None and not match.group(3):
            return operand
        if _walk(operand, final_is_file=False) is None:
            return None
        return operand

    def _resolves(token, dollar_active, resolved):
        # True only if the command token names the
        # inventoried binary (fix round 9, defect 4) under
        # kernel resolution (fix rounds 10-12). A token
        # whose leading '$' is single-quoted or escaped is
        # literal text the shell never expands.
        if not token.endswith("/" + SERVER_BINARY_NAME):
            return False
        if token.startswith("$") and not dollar_active:
            return False
        if token.startswith("$(("):
            # Arithmetic is not a path source (fix round
            # 18, Sol r18 defect 1).
            return False
        if token.startswith("$("):
            end = _scan_balanced(token, 1, "(", ")")
            if end is None:
                return False
            inner = token[2:end - 1]
            rest = token[end:]
            if "$" in rest or not rest.startswith("/"):
                return False
            base = _dir_substitution(inner, resolved)
            if base is None:
                return False
            candidate = base + rest
        elif token.startswith("$"):
            match = re.match(
                r"^\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}"
                r"|([A-Za-z_][A-Za-z0-9_]*|0))(/.*)$", token)
            if match is None:
                return False
            name = match.group(1) or match.group(2)
            rest = match.group(3)
            if "$" in rest:
                return False
            base = launcher_path if name == "0" else resolved.get(name)
            if base is None:
                return False
            candidate = base + rest
        else:
            if any(char in token for char in "$~*?[\\"):
                return False
            candidate = token if os.path.isabs(token) else (
                launcher_dir + "/" + token)
        walked = _walk(candidate, final_is_file=True)
        # Kernel resolution is the criterion (fix round 11,
        # Sol r11 defect 1): the walked path is already fully
        # resolved, so it must name the inventoried binary
        # itself, not merely a lexical spelling of it.
        return walked is not None and (
            os.path.realpath(walked) == os.path.realpath(expected))

    # Carriage-return scan over every line before any
    # invocation is accepted (fix round 10, Sol r10 defect
    # 2; comment rule fix round 11, Sol r11 defect 3): a
    # CRLF command after a valid invocation still fails the
    # launcher. Only a comment line may carry a carriage
    # return harmlessly, and a line is a comment only when
    # its first character after spaces/tabs is `#` — a line
    # beginning with a carriage return is a command line
    # whose first token starts with that carriage return.
    for line in lines[1:]:
        if b"\r" in line and not line.lstrip(b" \t").startswith(b"#"):
            return False

    def _scan_line(text):
        # (code, incomplete, quote, backtick_open, heredoc):
        # strip a trailing comment and report whether the
        # text ends inside an open quote, $()/${} expansion,
        # or backtick substitution (fix round 15, Sol r15
        # defects 1-2), and whether an unquoted heredoc
        # operator appears (fix round 16, Sol r16 defect 3 —
        # heredoc bodies are not modeled, so the launcher
        # fails closed instead of scanning body lines as
        # commands). The scan mirrors _split_ops: quote
        # state is restored when a command substitution
        # closes, a backslash escapes the next character
        # outside single quotes, and a `#` at the start of
        # a word outside quotes begins a comment (fix round
        # 11, Sol r11 defect 2 — `ROOT=/missing # alternate
        # root` reassigns ROOT; the comment is not part of
        # the value). A `#` inside an open quote is literal
        # text, and a quote character inside a comment
        # opens nothing.
        #
        # Word-start state is tracked, not inferred from
        # the previous character (fix round 16, Sol r16
        # defect 1): in `NOTE=prefix\ #'` the backslash
        # makes the space part of the assignment word, so
        # the `#` opens a quote; a previous-character check
        # sees the space, strips the quote as a comment,
        # and exposes the quoted body as a command.
        #
        # Heredoc and comment detection follow the
        # innermost open context (fix round 17, Sol r17
        # defect 1): `<<` / `#` are operators only at
        # top level or when the innermost frame is a
        # command substitution — a `${...}` enclosing a
        # `$(...)` does not suppress them, while a
        # `${...}` opened inside the substitution (where
        # `<<` is word text) does. Suppressing on any
        # open brace let `${X:-$(cat <<'EOF' ...`
        # certify its heredoc body as commands.
        #
        # An arithmetic expansion is its own frame kind
        # (fix round 18, Sol r18 defect 1): `$((` pushes
        # an arithmetic frame, not a command frame, so
        # `<<` inside it is the shift operator and `#`
        # is arithmetic text (base#digits), never a
        # heredoc or comment — `NOTE=${X:-$((1 << 2))}`
        # assigns 4 in dash and bash. The frame closes
        # only on `))` at inner-paren depth zero; a lone
        # `)` leaves it open, so `$((1) )` stays
        # incomplete and fails closed at EOF. Expansions
        # nested inside arithmetic push their own frames:
        # a `$(...)` there is a command context again,
        # so a heredoc inside it still fails closed,
        # while a `${...}` there keeps `<<` as word
        # text. Quotes do not open inside arithmetic
        # itself.
        #
        # A `${...}` span is its own frame kind (fix
        # rounds 19-20, Sol r19-r20 defect 1), mirroring
        # _scan_balanced's recursion: entering `${`
        # saves the active quote, so quotes inside
        # the word are live, a `}` inside them is span
        # text, and only an unquoted `}` in the span's
        # own quoting context closes it. While a brace
        # frame is innermost, parens are span text and
        # never move an outer $()/arithmetic depth.
        # Counting span parens rejected
        # `$(( ${X:-"("} + 1 ))` (dash and bash assign
        # 2) and let `)) }` inside a quoted default word
        # close both contexts and expose the next line
        # as a command; counting a double-quoted `}`
        # against a bare brace level closed
        # `$(( ${X:-"}"'('} + 1 ))` early and then
        # counted the single-quoted `(` as arithmetic
        # depth, although dash and bash assign 2.
        # Nested expansions inside the span still push
        # their own frames, so a heredoc inside a $()
        # there still fails closed, and an unterminated
        # span leaves its frame open and fails closed
        # at EOF.
        #
        # The brace frame also records the enclosing
        # quote context (fix round 21, Sol r21 defect
        # 1): a span entered from double quotes keeps
        # double-quote context for its word — a single
        # quote is literal, a double quote opens a
        # nested double-quoted string — so
        # `NOTE="${X:-don't}"; exec ...` scans complete
        # as dash and bash run it. Starting the word
        # with fresh quoting instead opened a single
        # quote at the apostrophe and reported the line
        # incomplete at EOF. An arithmetic frame
        # records the same context for braced spans
        # nested inside it.
        #
        # The brace frame records the parsed head
        # (fix round 22, Sol r22 defect 1): _brace_head
        # decides from the operator whether the word
        # keeps double-quote context (default, assign,
        # error, alternate words) or scans with fresh
        # quoting (trim, substitution, and
        # case-modification patterns, substring
        # offsets), so `NOTE="${X%'"'}"; exec ...`
        # scans complete and `NOTE="${X%'}"; exec ...`
        # stays incomplete at EOF. Until the head
        # ends, the span scans with fresh quoting and
        # a `}` is head text. An unescaped double
        # quote inside single quotes in a
        # substitution pattern of a
        # double-quote-entered span toggles a
        # phantom double-quote state (fix rounds
        # 23-24, Sol r23-r24 defect 1): while it is
        # open a `}` is quoted text and the frame
        # does not close, but a second such double
        # quote restores the balance, so
        # `NOTE="${X/'""'/y}"` scans complete while
        # `NOTE="${X/'"'/y}"` stays incomplete. An
        # escaped quote (`'\"'`) does not toggle.
        # The head's fourth field tracks that
        # parity.
        quote = None
        # [paren level, quote to restore, kind,
        #  double-quote context, brace head]
        stack = []
        word_start = True
        index = 0
        while index < len(text):
            char = text[index]
            if quote == "'":
                if char == '"' and stack \
                        and stack[-1][2] == "brace" \
                        and stack[-1][4][2] \
                        and index >= stack[-1][4][0] \
                        and _phantom_toggles(text, index):
                    stack[-1][4][3] = \
                        not stack[-1][4][3]
                if char == "'":
                    quote = None
                    word_start = False
                index += 1
                continue
            if char == "\\":
                word_start = False
                index += 2
                continue
            if quote == '"':
                if char == '"':
                    quote = None
                    word_start = False
                    index += 1
                    continue
                if char == "`":
                    _inner, end = _backtick_span(text, index)
                    if end is None:
                        return text, True, quote, True, False
                    word_start = False
                    index = end
                    continue
                if char == "$" and index + 1 < len(text) \
                        and text[index + 1] == "(":
                    if index + 2 < len(text) \
                            and text[index + 2] == "(":
                        stack.append([0, '"', "arith",
                                      True, None])
                        word_start = False
                        index += 3
                    else:
                        stack.append([1, '"', "cmd",
                                      False, None])
                        word_start = True
                        index += 2
                    quote = None
                    continue
                if char == "$" and index + 1 < len(text) \
                        and text[index + 1] == "{":
                    # The span's word keeps this
                    # double-quote context only for
                    # the word operators (fix rounds
                    # 21-22, Sol r21-r22 defect 1):
                    # _brace_head parses the operator,
                    # so a `}` inside a nested
                    # double-quoted string in a default
                    # word is text and a single quote
                    # is literal there, while a trim
                    # pattern scans with fresh quoting,
                    # as _scan_balanced does when it
                    # recurses into the span.
                    head = _brace_head(text, index + 2,
                                       True)
                    if head is None:
                        head = [len(text) + 1, False,
                                False, False]
                    else:
                        head = [*head, False]
                    stack.append([0, '"', "brace",
                                  True, head])
                    quote = None
                    word_start = False
                    index += 2
                    continue
                index += 1
                continue
            # Quotes do not open inside arithmetic
            # itself; inside a ${...} span opened
            # within it the brace frame is innermost
            # and quotes are live again (fix round 19,
            # Sol r19 defect 1). In a braced span
            # entered from double quotes a single quote
            # is literal text, not a quote opener, only
            # in a word-operator word (fix rounds
            # 21-22, Sol r21-r22 defect 1): the brace
            # frame's parsed head decides, and until
            # the head ends the span scans fresh.
            in_arith = bool(stack) \
                and stack[-1][2] == "arith"
            dq_context = False
            if stack and stack[-1][2] == "arith":
                dq_context = stack[-1][3]
            elif stack and stack[-1][2] == "brace" \
                    and index >= stack[-1][4][0]:
                dq_context = stack[-1][4][1]
            # An open phantom double quote is
            # double-quote context for expansions
            # nested in the span, but a single quote
            # still opens there (fix round 23, Sol
            # r23 defect 1): dash and bash close
            # `"${X/'a"'b'"c'/y}"` at its `}`, where
            # the second single-quoted segment
            # restores the parity.
            nested_dq = dq_context or bool(
                stack and stack[-1][2] == "brace"
                and stack[-1][4][2] and stack[-1][4][3])
            if char == "'" and not in_arith \
                    and not dq_context:
                quote = "'"
                word_start = False
                index += 1
                continue
            if char == '"' and stack \
                    and stack[-1][2] == "brace" \
                    and stack[-1][4][2] \
                    and stack[-1][4][3]:
                # The phantom double quote closes
                # here instead of opening a real
                # double-quoted string (fix round
                # 23, Sol r23 defect 1).
                stack[-1][4][3] = False
                word_start = False
                index += 1
                continue
            if char == '"' and not in_arith:
                quote = '"'
                word_start = False
                index += 1
                continue
            if char == "`":
                _inner, end = _backtick_span(text, index)
                if end is None:
                    return text, True, quote, True, False
                word_start = False
                index = end
                continue
            if char == "$" and index + 1 < len(text) \
                    and text[index + 1] == "(":
                if index + 2 < len(text) \
                        and text[index + 2] == "(":
                    stack.append(
                        [0, None, "arith", nested_dq,
                         None])
                    word_start = False
                    index += 3
                else:
                    stack.append([1, None, "cmd", False,
                                  None])
                    word_start = True
                    index += 2
                continue
            if char == "$" and index + 1 < len(text) \
                    and text[index + 1] == "{":
                head = _brace_head(text, index + 2,
                                   nested_dq)
                if head is None:
                    head = [len(text) + 1, False, False,
                            False]
                else:
                    head = [*head, False]
                stack.append(
                    [0, None, "brace", nested_dq, head])
                word_start = False
                index += 2
                continue
            if char == "}" and stack \
                    and stack[-1][2] == "brace" \
                    and index >= stack[-1][4][0] \
                    and not (stack[-1][4][2]
                             and stack[-1][4][3]):
                # Only an unquoted `}` in the span's
                # own quoting context reaches here:
                # quoted `}` characters were consumed
                # by the quote branches above (fix
                # round 20, Sol r20 defect 1).
                quote = stack.pop()[1]
                word_start = False
                index += 1
                continue
            operators_live = not stack \
                or stack[-1][2] == "cmd"
            if char == "<" and index + 1 < len(text) \
                    and text[index + 1] == "<" \
                    and operators_live:
                return text, True, quote, False, True
            if char == "#" and word_start and operators_live:
                return (text[:index],
                        bool(stack),
                        None, False, False)
            if stack:
                if stack[-1][2] == "brace":
                    # Span text: parens inside ${...}
                    # never move an outer $()/arithmetic
                    # depth (fix rounds 19-20, Sol
                    # r19-r20 defect 1).
                    word_start = False
                    index += 1
                    continue
                if stack[-1][2] == "arith":
                    if char == "(":
                        stack[-1][0] += 1
                    elif char == ")":
                        if stack[-1][0]:
                            stack[-1][0] -= 1
                        elif index + 1 < len(text) \
                                and text[index + 1] == ")":
                            quote = stack.pop()[1]
                            word_start = False
                            index += 2
                            continue
                    word_start = False
                    index += 1
                    continue
                if char == "(":
                    stack[-1][0] += 1
                    word_start = True
                elif char == ")":
                    stack[-1][0] -= 1
                    if stack[-1][0] == 0:
                        quote = stack.pop()[1]
                        word_start = False
                    else:
                        word_start = True
                elif char in " \t\n;&|<>":
                    word_start = True
                else:
                    word_start = False
                index += 1
                continue
            if char in " \t\n;&|()<>":
                word_start = True
            else:
                word_start = False
            index += 1
        return (text,
                quote is not None or bool(stack),
                quote, False, False)

    resolved = {}

    def _logical_lines():
        # Physical lines joined where the shell continues a
        # command: a trailing backslash, a line ending in
        # `||`, `&&`, or `|` (fix round 13, Sol r13 defect
        # 2), or a line ending inside an open quote or
        # expansion (fix round 15, Sol r15 defects 1-2).
        # Without the joins, an assignment on the next line
        # loses its conditional/pipeline scope, and text
        # inside a multiline quoted value is scanned as a
        # standalone command the shell never runs.
        #
        # Continuations join BEFORE comment stripping (fix
        # round 14, Sol r14 defect 1): a `#` at the start of
        # a backslash-continued line is literal text joined
        # to the previous token (`...Shipping\` + `#suffix`
        # seeks `...Shipping#suffix`), not a comment. And a
        # backslash continues only as the final character
        # before the newline: `\` followed by spaces escapes
        # the first space and the command ends at the
        # newline, so trailing whitespace after the
        # backslash defeats the continuation. A backslash
        # inside single quotes is literal and never
        # continues; inside double quotes backslash-newline
        # is removed, so it does.
        #
        # Quote state carries across physical lines: a line
        # ending inside a single or double quote (or an
        # unclosed $()/${}/backtick) continues the logical
        # line, and interior lines are value text, never
        # commands. An unterminated quote or expansion at
        # EOF fails the whole launcher closed. A logical
        # line containing non-ASCII bytes is tainted and
        # never certifies (the pre-r15 decode failure
        # skipped such lines); latin-1 decoding keeps the
        # quote tracking exact for the ASCII metacharacters
        # while the taint preserves the fail-closed skip.
        logical = []
        pending = None
        pending_operator = False
        joiner = " "
        tainted = False
        for line in lines[1:]:
            text = line.decode("latin-1")
            line_tainted = any(byte > 127 for byte in line)
            if pending is not None:
                text = pending + joiner + text
                tainted = tainted or line_tainted
                pending = None
                pending_operator = False
            else:
                tainted = line_tainted
            code, incomplete, quote, backtick_open, \
                heredoc = _scan_line(text)
            if heredoc:
                return logical, True
            trailing = len(code) - len(code.rstrip("\\"))
            if trailing % 2 == 1 and quote != "'" \
                    and not backtick_open:
                pending = code[:-1]
                joiner = ""
                continue
            if incomplete:
                # The newline stays in the joined text (fix
                # round 16, Sol r16 defect 2): inside $() it
                # separates commands, and _split_ops splits
                # there; joining with a space would merge
                # `dirname` and `"$0"` into one command the
                # shell never runs. A backslash before the
                # newline inside backticks is kept in the
                # joined text so _backtick_span can remove
                # it as the inner shell's line continuation
                # (fix round 17, Sol r17 defect 3).
                pending = code
                joiner = "\n"
                continue
            segments = _split_ops(code)
            if len(segments) > 1 \
                    and not segments[-1][0].strip() \
                    and segments[-2][2] in ("||", "&&", "|"):
                pending = code
                pending_operator = True
                joiner = " "
                continue
            logical.append((code, tainted))
            tainted = False
        if pending is not None:
            # A pipe or conditional still dangling at EOF
            # is a syntax error the shell reports without
            # running anything (fix round 17, Sol r17
            # defect 2); appending the partial line would
            # scan its left-hand command as if it ran.
            if pending_operator:
                return logical, True
            _code, incomplete, _quote, _backtick, \
                heredoc = _scan_line(pending)
            if incomplete or heredoc:
                return logical, True
            logical.append((pending, tainted))
        return logical, False

    _logical, _unterminated = _logical_lines()
    if _unterminated:
        return False
    for code, tainted in _logical:
        if tainted:
            continue
        for segment, op_before, op_after in _split_ops(code):
            segment = segment.strip()
            if not segment:
                continue
            tokens = _words(segment)
            if tokens is None:
                continue
            # An assignment-only segment (optionally behind
            # `export`) persists its assignments left to
            # right; assignments in front of a command are an
            # env-prefix and never persist.
            assign_start = 1 if tokens[0][0] == "export" else 0
            assign_tokens = tokens[assign_start:]
            if assign_tokens and all(
                    re.match(r"^[A-Za-z_][A-Za-z0-9_]*=",
                             token[0])
                    for token in assign_tokens):
                # Persistence follows shell scope (fix round
                # 12, Sol r12 defect 2): a pipeline element
                # or background job assigns in a subshell
                # and leaves the tracked state untouched; a
                # conditional (&&/||) assignment may or may
                # not run, so the variable becomes
                # unresolved; only an unconditional
                # sequential assignment records its value,
                # and a later reassignment replaces it.
                if op_before == "|" or op_after in ("|", "&"):
                    pass
                elif op_before in ("&&", "||"):
                    for token in assign_tokens:
                        resolved[token[0].split("=", 1)[0]] = None
                elif assign_start == 1:
                    # `export` expands every RHS against the
                    # values from before the statement (fix
                    # round 13, Sol r13 defect 2): export
                    # A=$(dirname "$0") ROOT=$A leaves ROOT
                    # at A's prior value. Plain assignment
                    # lists expand left to right.
                    snapshot = dict(resolved)
                    updates = {}
                    for token in assign_tokens:
                        name, _, raw_rhs = token[2].partition("=")
                        updates[name] = _resolve_value(
                            raw_rhs, snapshot)
                    resolved.update(updates)
                else:
                    for token in assign_tokens:
                        name, _, raw_rhs = token[2].partition("=")
                        resolved[name] = _resolve_value(
                            raw_rhs, resolved)
                continue
            index = 0
            if index < len(tokens) and tokens[index][0] == "exec":
                index += 1
            while index < len(tokens) and re.match(
                    r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[index][0]):
                index += 1
            if index < len(tokens) and _resolves(
                    tokens[index][0], tokens[index][1], resolved):
                return True
    return False


def _umap_ok(path):
    """True only if `path` carries a sane UE4 package header
    (fix round 8, Sol r8 defect 4): the 4-byte magic alone let
    a zero-padded file certify. Parses the package summary
    prefix: legacy file version in [-9, -1], UE3/UE4 versions
    in plausible ranges, a bounded custom-version table, a
    total header size within the file, a bounded folder-name
    string, and a positive name count with its offset inside
    the file. Any short read or out-of-range field fails.

    Fix round 9 (Sol r9 defect 6): the prefix must be
    internally consistent, not just individually in range. A
    one-byte total header size with a name-table offset of
    zero passed the independent file-size checks although the
    summary cannot fit in its own header and the name table
    would start at the package magic. Now: the total header
    size must cover the whole parsed summary prefix and stay
    within the file; the name table must start after the
    summary prefix and inside the header, with room for at
    least a minimal entry per declared name."""
    import os
    import struct

    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    if len(head) < 28 or head[:4] != UMAP_MAGIC:
        return False
    try:
        legacy, ue3_version, ue4_version, licensee = struct.unpack_from(
            "<iiii", head, 4)
        if not -9 <= legacy <= -1:
            return False
        if ue3_version < 0 or not 400 <= ue4_version <= 600 or licensee < 0:
            return False
        offset = 20
        (custom_count,) = struct.unpack_from("<i", head, offset)
        offset += 4
        if not 0 <= custom_count <= 1024:
            return False
        offset += custom_count * 20  # GUID (16) + version (4) each
        if offset + 8 > len(head):
            return False
        (total_header_size,) = struct.unpack_from("<i", head, offset)
        offset += 4
        if not 0 < total_header_size <= size:
            return False
        (folder_len,) = struct.unpack_from("<i", head, offset)
        offset += 4
        if not 0 <= folder_len <= 1024 or offset + folder_len > len(head):
            return False
        if folder_len > 0:
            folder = head[offset:offset + folder_len]
            if not folder.endswith(b"\x00") or b"\x00" in folder[:-1]:
                return False
        offset += folder_len
        if offset + 12 > len(head):
            return False
        _flags, name_count, name_offset = struct.unpack_from(
            "<Iii", head, offset)
        summary_end = offset + 12
        # Internal consistency (fix round 9, defect 6): the
        # declared header must contain the summary prefix just
        # parsed, and the name table must lie after that prefix
        # and inside the header, with room for a minimal entry
        # (4-byte length + terminator) per declared name.
        if total_header_size < summary_end:
            return False
        if name_count <= 0 or name_offset < summary_end:
            return False
        if name_offset + 5 > total_header_size:
            return False
        if name_count > (total_header_size - name_offset) // 5:
            return False
        return True
    except struct.error:
        return False


def _engine_payload_ok(carla_dir):
    """True only if Engine/ carries runtime payload (fix round
    8, Sol r8 defect 4): an empty Engine/ directory certified
    before. Requires a Binaries or Content subdirectory with
    at least one regular file beneath it (bounded walk).

    Fix round 9 (Sol r9 defect 5): payload presence requires
    a regular file by lstat. The walk previously counted
    filenames, so a FIFO (or symlink, socket, device) under
    Engine/Binaries certified as runtime payload."""
    import os
    import stat

    engine = os.path.join(carla_dir, "Engine")
    if not _directory_ok(engine, carla_dir):
        return False
    for sub in ("Binaries", "Content"):
        base = os.path.join(engine, sub)
        if not _directory_ok(base, carla_dir):
            continue
        examined = 0
        for root, _dirs, files in os.walk(base):
            for name in files:
                examined += 1
                if examined > 10000:
                    break
                candidate = os.path.join(root, name)
                try:
                    mode = os.lstat(candidate).st_mode
                except OSError:
                    continue
                if stat.S_ISREG(mode) and _contained(candidate,
                                                      carla_dir):
                    return True
            if examined > 10000:
                break
    return False


def _version_ok(path, tree_root):
    """True only if VERSION is a regular in-tree file whose
    content is exactly the pinned CARLA version (fix round 8,
    Sol r8 defect 4): presence alone let `9.9.9` certify."""
    if not _regular_file_ok(path, tree_root, 1):
        return False
    try:
        with open(path, "rb") as f:
            raw = f.read(1025)
    except OSError:
        return False
    if len(raw) > 1024:
        return False
    try:
        return raw.decode("ascii").strip() == EXPECTED_CARLA_VERSION
    except UnicodeDecodeError:
        return False


def _tarball_hash_ok(step, expected_sha256=EXPECTED_TARBALL_SHA256):
    """True only if a sha256sum step exited 0 and its first
    output field equals the pinned tarball hash (fix round 7,
    D-9). Substring matching accepted a failed sha256sum whose
    stdout merely contained the pin."""
    if step.get("exit") != 0:
        return False
    fields = step.get("stdout", "").split()
    return bool(fields) and fields[0] == expected_sha256


def _inventory_tree(carla_dir=CARLA_DIR,
                    expected_wheel_sha256=EXPECTED_WHEEL_SHA256,
                    expected_map_files=EXPECTED_MAP_FILES):
    """Inventory an extracted CARLA tree (fix rounds 5-7). Checks,
    in one pass: the CarlaUE4.sh launcher; the server binary; the
    pinned PythonAPI wheel; the Maps directory containing every
    expected .umap file; the Engine/ directory; and the VERSION
    file. Every checked artifact must be a regular file inside
    the tree by lstat + realpath containment (symlinks rejected,
    fix round 6) with a single link (hardlinks rejected, D-2),
    the launcher/binary/maps must meet minimum plausible sizes,
    the launcher must carry a shebang and an execute bit, the
    binary must be executable and parse as a complete x86-64
    ELF, each .umap must carry the UE4 package magic (D-1), and
    the wheel must match its pinned SHA-256. Filesystem errors
    fail the affected check instead of propagating (D-4).
    Returns a details dict with per-check results; "ok" is True
    only if every check passes. Pure filesystem reads, so the
    offline checks exercise this directly against fake trees."""
    import hashlib
    import os
    import stat

    checks = {}
    sizes = {}

    def _size(path):
        try:
            return os.lstat(path).st_size
        except OSError:
            return None

    def _prefix(path, count):
        try:
            with open(path, "rb") as f:
                return f.read(count)
        except OSError:
            return None

    launcher = os.path.join(carla_dir, "CarlaUE4.sh")
    sizes["launcher"] = _size(launcher)
    checks["launcher"] = _launcher_ok(launcher, carla_dir)

    binary = os.path.join(carla_dir, SERVER_BINARY_REL)
    sizes["server_binary"] = _size(binary)
    binary_ok = _regular_file_ok(
        binary, carla_dir, MIN_BINARY_BYTES,
        require_exec=True, require_single_link=True)
    if binary_ok:
        binary_ok = _elf_x86_64_ok(binary)
    checks["server_binary"] = binary_ok

    wheel = os.path.join(carla_dir, "PythonAPI", "carla", "dist",
                         WHEEL_NAME)
    wheel_sha256 = None
    if _regular_file_ok(wheel, carla_dir, 1):
        try:
            h = hashlib.sha256()
            with open(wheel, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            wheel_sha256 = h.hexdigest()
        except OSError:
            wheel_sha256 = None
    checks["wheel_sha256"] = wheel_sha256 == expected_wheel_sha256

    maps_dir = os.path.join(carla_dir, MAPS_REL)
    map_files = []
    try:
        maps_is_dir = stat.S_ISDIR(os.lstat(maps_dir).st_mode)
    except OSError:
        maps_is_dir = False
    if maps_is_dir:
        try:
            entries = sorted(os.listdir(maps_dir))
        except OSError:
            entries = []
        for name in entries:
            if not name.endswith(".umap"):
                continue
            path = os.path.join(maps_dir, name)
            sizes[name] = _size(path)
            if (_regular_file_ok(path, carla_dir, MIN_MAP_BYTES,
                                 require_single_link=True)
                    and _umap_ok(path)):
                map_files.append(name)
    checks["maps_nonempty"] = len(map_files) > 0
    checks["expected_maps"] = all(m in map_files
                                  for m in expected_map_files)

    checks["engine_dir"] = _engine_payload_ok(carla_dir)
    version = os.path.join(carla_dir, "VERSION")
    sizes["version"] = _size(version)
    checks["version_file"] = _version_ok(version, carla_dir)

    return {
        "ok": all(checks.values()),
        "checks": checks,
        "sizes": sizes,
        "wheel_sha256": wheel_sha256,
        "map_files": map_files,
        "expected_map_files": list(expected_map_files),
    }


def _validate_and_mark_tree(carla_dir=CARLA_DIR,
                            marker_path=EXTRACTION_MARKER,
                            expected_tarball_sha256=EXPECTED_TARBALL_SHA256,
                            expected_wheel_sha256=EXPECTED_WHEEL_SHA256):
    """Certify an extracted tree (fix round 5): invalidate any
    pre-existing marker FIRST, run the full inventory, and write a
    fresh marker (tmp + rename, carrying the pinned tarball hash)
    only if the inventory passes. Returns (ok, details). On any
    failure no marker remains: a failed inventory leaves the tree
    markerless, so the next stage0 run deletes and re-extracts it
    instead of trusting it."""
    import os

    details = {"marker_invalidated": _invalidate_marker(marker_path)}
    if not details["marker_invalidated"]:
        details["fatal"] = "could not invalidate pre-existing marker"
        return False, details

    try:
        details["inventory"] = _inventory_tree(
            carla_dir, expected_wheel_sha256=expected_wheel_sha256)
    except OSError as e:
        # Fail closed with a fatal record, never a traceback
        # (fix round 7, D-4). The marker is already invalidated.
        details["fatal"] = f"extraction inventory error: {e}"
        return False, details
    if not details["inventory"]["ok"]:
        details["fatal"] = ("extraction inventory failed; marker "
                            "invalidated, no completion marker remains")
        return False, details

    tmp_path = marker_path + ".tmp"
    try:
        with open(tmp_path, "w") as f:
            f.write(expected_tarball_sha256 + "\n")
        os.replace(tmp_path, marker_path)
    except OSError as e:
        _invalidate_marker(marker_path)
        details["fatal"] = f"completion marker write failed: {e}"
        return False, details

    launcher = os.path.join(carla_dir, "CarlaUE4.sh")
    if not _extraction_complete(marker_path, launcher,
                                expected_tarball_sha256):
        _invalidate_marker(marker_path)
        details["fatal"] = "completion marker verify failed after write"
        return False, details

    details["marker"] = "written after inventory passed"
    return True, details

@_modal_function(image=image, volumes={VOL: volume}, timeout=300, cpu=1.0, memory=2048)
def vol_ls():
    # RETIRED (T21 fix round 3, Sol r3): read-only volume inventory
    # with no artifact use; retired so every registered function is
    # either pin-gated fail-closed or fatal-returning. stage0
    # reports volume state. Body below is unreachable record.
    R = {"fatal": "vol_ls retired (T21 fix round 3): use stage0_main"}
    print(json.dumps(R, indent=2))
    return R

    R = _run(f"ls -la {VOL} 2>&1; du -sh {VOL}/* 2>/dev/null; df -h {VOL} | tail -1")
    print(json.dumps(R, indent=2))
    return R


@_modal_function(image=image, volumes={VOL: volume}, timeout=1200, cpu=2.0, memory=4096)
def stage0():
    import os

    if modal is None or volume is None:
        R = {"stage": 0, "steps": {},
             "fatal": "Modal SDK unavailable; stage0 requires the live SDK"}
        print(json.dumps(R, indent=2))
        return R

    R = {"stage": 0, "steps": {}}
    R["steps"]["env"] = _run("uname -srm; python3 --version; df -h /vol | tail -1")
    # Fix round 8 (Sol r8 defect 6): a persisted partial tarball
    # must reach recovery. The r7 cached-file branch rejected a
    # partial and left it in place forever, because the resume
    # command only ran when the pathname was absent. Now: a
    # hash-verified cache is used as-is; a mismatched cache is
    # resumed (curl -C - appends to the partial); if the result
    # still mismatches at full size, the bytes are corrupt, so
    # the file is deleted and downloaded fresh once. The final
    # sha256 gate below still refuses extraction on mismatch.
    def _download(resume):
        cmd = (f"curl -L --retry 5 --retry-delay 5 "
               f"{'-C - ' if resume else ''}-o {TARBALL} {CARLA_URL} "
               f"&& ls -l {TARBALL}")
        step = _run(cmd, timeout=1150)
        volume.commit()
        step["volume_committed"] = True
        return step

    if os.path.exists(TARBALL) and _tarball_hash_ok(
            _run(f"sha256sum {TARBALL}", timeout=600)):
        R["steps"]["download"] = {"skipped": "tarball already on volume",
                                  "bytes": os.path.getsize(TARBALL),
                                  "sha256_verified": True}
    else:
        R["steps"]["download"] = _download(resume=True)
        if not _tarball_hash_ok(_run(f"sha256sum {TARBALL}", timeout=600)):
            if os.path.exists(TARBALL) and os.path.getsize(TARBALL) >= EXPECTED_TARBALL_SIZE:
                _run(f"rm -f {TARBALL}")
                R["steps"]["download_redownload"] = _download(resume=False)
    R["steps"]["sha256"] = _run(f"sha256sum {TARBALL}", timeout=600)
    if not _tarball_hash_ok(R["steps"]["sha256"]):
        R["fatal"] = "tarball sha256 mismatch after download; refusing to extract"
        volume.commit()
        print(json.dumps(R, indent=2))
        return R
    volume.commit()
    if _extraction_complete():
        # Marker + launcher only skip the extraction (fix round 5);
        # the tree is still re-inventoried below after the marker
        # is invalidated, and the marker is renewed only if that
        # inventory passes.
        R["steps"]["extract"] = {
            "skipped": "extraction marker present with pinned tarball "
                       "sha256; inventory re-run before marker renewal"}
    else:
        # Incomplete or unproven tree (fix round 4, Sol r4): a
        # markerless tree may be a partial extraction persisted by
        # Modal's background Volume commits, so delete it outright
        # and re-extract from the hash-verified tarball. Invalidate
        # the marker BEFORE the destructive step (fix round 6,
        # Sol r6): the r5 flow invalidated only after _run
        # returned, so an interruption during rm/tar left the old
        # marker certifying a partially deleted tree. If the
        # marker cannot be invalidated, refuse to delete anything.
        R["steps"]["marker_invalidated_before_extract"] = \
            _invalidate_marker()
        if not R["steps"]["marker_invalidated_before_extract"]:
            R["fatal"] = ("could not invalidate pre-existing marker "
                          "before re-extraction; refusing to delete "
                          "the tree")
            print(json.dumps(R, indent=2))
            return R
        R["steps"]["extract"] = _run(
            f"rm -rf {CARLA_DIR} && mkdir -p {CARLA_DIR} && "
            f"tar -xzf {TARBALL} -C {CARLA_DIR} && ls {CARLA_DIR}",
            timeout=1100)
    if R["steps"]["extract"].get("exit", 0) != 0:
        # Extraction failure is fatal (fix round 3, Sol r3): no
        # inventory, no marker. A partial tree may still reach the
        # Volume via background commits, but without the marker the
        # next run treats it as incomplete and re-extracts (r4).
        # The marker was already invalidated before the destructive
        # step (fix round 6), so even an interruption inside _run
        # cannot leave it behind; invalidate again here as
        # belt-and-braces for any torn tmp marker.
        R["steps"]["marker_invalidated"] = _invalidate_marker()
        R["fatal"] = "tarball extraction failed; refusing to use a partial tree"
        print(json.dumps(R, indent=2))
        return R
    # Completeness proof (fix rounds 4-7): invalidate any
    # pre-existing marker BEFORE inventory on every path (cached
    # tree included), run the strengthened inventory (launcher,
    # server binary, pinned wheel SHA-256, Maps with the expected
    # .umap files, Engine/, VERSION — each a regular single-link
    # in-tree file by lstat with a minimum plausible size; the
    # binary must parse as a complete x86-64 ELF, the launcher
    # must carry a shebang, launcher/binary must be executable,
    # and each map must carry the UE4 package magic), and write
    # the marker only after that inventory passes. A failed
    # inventory is fatal and leaves NO marker, so the next run
    # deletes and re-extracts the tree instead of trusting it.
    _ok, _details = _validate_and_mark_tree()
    R["steps"]["inventory"] = _details.get("inventory")
    R["steps"]["marker"] = _details
    if not _ok:
        R["fatal"] = _details.get(
            "fatal", "extraction inventory failed; no marker remains")
        print(json.dumps(R, indent=2))
        return R
    volume.commit()
    print(json.dumps(R, indent=2))
    return R


@_modal_function(image=image, volumes={VOL: volume}, timeout=1200, gpu="T4",
              cpu=4.0, memory=16384)
def stage1():
    # RETIRED (T21 fix round 2, Sol r2): this runner recorded a failed
    # wheel verification in client_install without gating execution and
    # extracted the server tarball without verifying its hash, so it
    # could launch CARLA from unverified artifacts. The body below is
    # retained for the record only and is unreachable; use survey5,
    # which fails closed on both pins before any use.
    R = {"stage": 1, "steps": {}, "timings": {},
         "fatal": "stage1 retired (T21 fix round 2): unverified-artifact "
                  "launch path; use survey5_main"}
    print(json.dumps(R, indent=2))
    return R

    import os
    import socket
    import subprocess
    import sys

    R = {"stage": 1, "steps": {}, "timings": {}}
    t_all = time.time()

    R["steps"]["env"] = _run(
        "uname -srm; python3 --version; echo ---; nvidia-smi; echo ---; "
        "ls /usr/share/vulkan/icd.d/ 2>/dev/null; echo ---; "
        "vulkaninfo --summary 2>&1 | head -40")
    # Locate the NVIDIA Vulkan ICD / GLX driver mounted by the platform.
    R["steps"]["nvidia_vulkan_discovery"] = _run(
        "ls /dev/nvidia* 2>&1; echo ---; "
        "find /usr /opt -name '*nvidia*icd*.json' -o -name 'libGLX_nvidia.so*' "
        "-o -name 'libnvidia-glcore.so*' 2>/dev/null | head; echo ---; "
        "ldconfig -p 2>/dev/null | grep -i nvidia | head; echo ---; "
        "ls /usr/local/nvidia 2>&1 | head")
    icd = None
    disc = R["steps"]["nvidia_vulkan_discovery"]["stdout"]
    for line in disc.splitlines():
        line = line.strip()
        if line.endswith(".json") and "nvidia" in line.lower():
            icd = line
            break
    if icd is None and "libGLX_nvidia" in disc:
        # Register the standard NVIDIA ICD descriptor ourselves.
        _run("mkdir -p /tmp/vkicd && printf '%s' "
             "'{\"file_format_version\":\"1.0.0\",\"ICD\":"
             "{\"library_path\":\"libGLX_nvidia.so.0\",\"api_version\":\"1.3.0\"}}' "
             "> /tmp/vkicd/nvidia_icd.json && cat /tmp/vkicd/nvidia_icd.json")
        icd = "/tmp/vkicd/nvidia_icd.json"
    R["nvidia_icd"] = icd
    if icd:
        R["steps"]["vulkan_with_nvidia_icd"] = _run(
            f"VK_ICD_FILENAMES={icd} vulkaninfo --summary 2>&1 | "
            "grep -E 'deviceName|driverName|apiVersion|deviceType|GPU[0-9]' | head -20")
    R["steps"]["carla_tree"] = _run(
        f"ls {CARLA_DIR} | head; test -x {CARLA_DIR}/CarlaUE4.sh && echo server_script_ok")

    # Install pinned client from the tarball wheel only; verify the exact
    # expected hash first and fail on mismatch or missing wheel (no fallback).
    inst = _run(
        f"WHL={CARLA_DIR}/PythonAPI/carla/dist/{WHEEL_NAME}; "
        f"test -f \"$WHL\" || {{ echo missing_wheel; exit 3; }}; "
        f"echo \"wheel=$WHL\"; sha256sum \"$WHL\"; "
        f"echo \"{EXPECTED_WHEEL_SHA256}  $WHL\" | sha256sum -c - || {{ echo wheel_hash_mismatch; exit 4; }}; "
        f"python3 -m pip install -q \"$WHL\"; "
        f"python3 -c \"import carla; print('carla import ok')\"",
        timeout=600)
    R["steps"]["client_install"] = inst

    # Start server headless as a non-root user (UE4 refuses root). The
    # Modal Volume FS denies non-root access entirely (attempts 1-2:
    # exec/chmod Permission denied even for uid-1000-owned files), so the
    # tree is copied to container-local disk first, as on a real host.
    local_dir = "/tmp/carla-local"
    # Extract straight from the tarball (one sequential Volume read);
    # per-file cp -a from the Volume timed out at 900 s (attempt 4).
    R["steps"]["local_copy"] = _run(
        "df -h /tmp | tail -1; "
        f"mkdir -p {local_dir} && tar -xzf {TARBALL} -C {local_dir} "
        "CarlaUE4 Engine CarlaUE4.sh VERSION && "
        f"ls {local_dir} && du -sh {local_dir}",
        timeout=1000)
    R["steps"]["nonroot_setup"] = _run(
        _nonroot_setup_cmd(local_dir) + " && "
        f"runuser -u carla -- test -x {local_dir}/CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping "
        "&& echo carla_can_exec_binary",
        timeout=900)
    log_path = "/tmp/carla_server.log"
    log_f = open(log_path, "w")
    os.chmod(log_path, 0o666)
    env = dict(os.environ, HOME="/home/carla", XDG_RUNTIME_DIR="/tmp/xdg")
    if R.get("nvidia_icd"):
        env["VK_ICD_FILENAMES"] = R["nvidia_icd"]
    t0 = time.time()
    proc = subprocess.Popen(
        ["runuser", "-u", "carla", "--", "./CarlaUE4.sh", "-RenderOffScreen",
         "-nosound", "-carla-rpc-port=2000", "-quality-level=Low"],
        cwd=local_dir, stdout=log_f, stderr=subprocess.STDOUT, env=env)
    R["server_pid"] = proc.pid
    port_open = False
    while time.time() - t0 < 300:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", 2000), timeout=2):
                port_open = True
                break
        except OSError:
            time.sleep(5)
    R["timings"]["server_port_wait_s"] = round(time.time() - t0, 1)
    R["server_port_open"] = port_open
    R["server_alive"] = proc.poll() is None
    # Port evidence via /proc/net/tcp (netlink/ss unavailable under gVisor):
    # 2000 = 0x07D0, 2001 = 0x07D1; state 0A = LISTEN.
    R["steps"]["ports"] = _run(
        "grep -E ':(07D0|07D1) ' /proc/net/tcp /proc/net/tcp6 2>/dev/null; "
        "python3 -c \"import socket; "
        "[print(p, end=': ') or print(socket.create_connection(('127.0.0.1',p),timeout=2) and 'open') "
        "if True else None for p in (2000,2001)]\" 2>&1 | head -5")

    if port_open:
        try:
            R["probe"] = _probe_client(R)
        except Exception as e:  # record, never hide
            import traceback

            R["probe_error"] = f"{type(e).__name__}: {e}"
            R["probe_traceback"] = traceback.format_exc()[-4000:]

    # Shutdown: graceful SIGINT first (Q10 evidence), then terminate.
    import signal as _signal

    try:
        proc.send_signal(_signal.SIGINT)
        _rc = proc.wait(timeout=30)
        R["shutdown_returncode"] = _rc
        R["shutdown"] = "sigint_clean" if _rc == 0 else f"sigint_exit_{_rc}"
    except Exception:
        try:
            proc.terminate()
            R["shutdown_returncode"] = proc.wait(timeout=30)
            R["shutdown"] = "terminate_after_sigint_timeout"
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            R["shutdown"] = "kill_after_terminate_timeout"
    log_f.close()
    R["steps"]["server_log_tail"] = _run(f"tail -60 {log_path}")
    R["timings"]["total_s"] = round(time.time() - t_all, 1)
    print(json.dumps(R, indent=2, default=str))
    return R


def _probe_client(R):
    import hashlib
    import inspect
    import math
    import os
    import queue
    import subprocess
    import time

    import carla

    P = {"steps": {}}
    R["probe"] = P
    client = carla.Client("127.0.0.1", 2000)
    client.set_timeout(60.0)
    P["client_version"] = client.get_client_version()
    P["server_version"] = client.get_server_version()
    P["version_match"] = P["client_version"] == P["server_version"]

    t0 = time.time()
    world = client.load_world("Town01")
    P["timings"] = {"load_world_s": round(time.time() - t0, 2)}
    cmap = world.get_map()
    P["map_name_raw"] = cmap.name
    P["map_short"] = cmap.name.split("/")[-1]
    try:
        xodr = cmap.to_opendrive()
        P["opendrive_sha256"] = hashlib.sha256(xodr.encode()).hexdigest()
        P["opendrive_bytes"] = len(xodr.encode())
    except Exception as e:
        P["opendrive_error"] = f"{type(e).__name__}: {e}"
    P["spawn_point_count"] = len(cmap.get_spawn_points())
    bps = world.get_blueprint_library()
    veh_bps = [b.id for b in bps.filter("vehicle.*")]
    walk_bps = [b.id for b in bps.filter("walker.pedestrian.*")]
    P["vehicle_blueprints"] = veh_bps[:12]
    P["walker_blueprints"] = walk_bps[:8]
    P["collision_bp"] = bps.find("sensor.other.collision").id
    P["camera_bp"] = bps.find("sensor.camera.rgb").id

    # Synchronous session: ego + collision sensor + small RGB camera.
    settings = world.get_settings()
    P["settings_before"] = {
        "synchronous_mode": settings.synchronous_mode,
        "fixed_delta_seconds": settings.fixed_delta_seconds,
    }
    settings.synchronous_mode = True
    settings.fixed_delta_seconds = 0.05
    world.apply_settings(settings)

    spawn_pts = cmap.get_spawn_points()
    ego_bp = bps.find("vehicle.tesla.model3") if "vehicle.tesla.model3" in veh_bps else bps.filter("vehicle.*")[0]
    ego_bp.set_attribute("role_name", "hero")
    ego = None
    for sp in spawn_pts:
        ego = world.try_spawn_actor(ego_bp, sp)
        if ego is not None:
            P["ego_spawn"] = {"x": sp.location.x, "y": sp.location.y, "z": sp.location.z,
                              "yaw": sp.rotation.yaw}
            break
    P["ego_blueprint"] = ego_bp.id
    P["ego_spawned"] = ego is not None

    col_events, cam_frames = queue.Queue(), queue.Queue()
    col_sensor = cam_sensor = None
    if ego is not None:
        col_sensor = world.spawn_actor(
            bps.find("sensor.other.collision"), carla.Transform(), attach_to=ego)
        col_sensor.listen(lambda ev: col_events.put(ev.frame))
        cam_bp = bps.find("sensor.camera.rgb")
        cam_bp.set_attribute("image_size_x", "320")
        cam_bp.set_attribute("image_size_y", "240")
        cam_bp.set_attribute("sensor_tick", "0.05")
        cam_sensor = world.spawn_actor(
            cam_bp, carla.Transform(carla.Location(x=1.5, z=2.4)), attach_to=ego)
        cam_sensor.listen(lambda img: cam_frames.put((img.frame, img.width, img.height)))

    # Q7: Sensor.is_listening form on the real 0.9.16 client.
    if col_sensor is not None:
        static = inspect.getattr_static(col_sensor, "is_listening", None)
        live = col_sensor.is_listening
        P["q7_is_listening"] = {
            "descriptor_type": type(static).__name__ if static is not None else None,
            "live_type": type(live).__name__,
            "live_callable": callable(live),
            "live_value": live() if callable(live) else live,
            "property_style_read_truthy": bool(live),
        }

    # 100 synchronous ticks at the OPG cadence.
    n_ticks = 100
    t0 = time.time()
    frames = []
    for _ in range(n_ticks):
        if ego is not None:
            ego.apply_control(carla.VehicleControl(throttle=0.3))
        frames.append(world.tick())
    wall = time.time() - t0
    P["ticks"] = {
        "n": n_ticks, "wall_s": round(wall, 2),
        "hz": round(n_ticks / wall, 2),
        "frames_sequential": frames == list(range(frames[0], frames[0] + n_ticks)),
        "first_frame": frames[0], "last_frame": frames[-1],
    }
    time.sleep(1.0)
    P["camera_frames_received"] = cam_frames.qsize()
    if not cam_frames.empty():
        P["camera_frame_sample"] = cam_frames.get()
    P["collision_events_received"] = col_events.qsize()
    if ego is not None:
        tf = ego.get_transform()
        P["ego_after_ticks"] = {"x": tf.location.x, "y": tf.location.y, "z": tf.location.z,
                                "yaw": tf.rotation.yaw}

    # Destroy tick-test actors before any map reload: load_world destroys
    # actors server-side, and destroying stale handles afterwards timed
    # out and crashed the server in attempt 6 (Signal 11).
    for s in (cam_sensor, col_sensor):
        if s is not None:
            try:
                s.stop()
            except Exception:
                pass
            try:
                s.destroy()
            except Exception as e:
                P.setdefault("cleanup_errors", []).append(f"sensor destroy: {e}")
    if ego is not None:
        try:
            ego.destroy()
        except Exception as e:
            P.setdefault("cleanup_errors", []).append(f"ego destroy: {e}")
    cam_sensor = col_sensor = ego = None
    world.tick()

    # --- Survey: find a +x-road / +y-walker unsignalized crossing. ---
    # get_crosswalks() returns 0 polygons on Town01_Opt, Town01 and Town02
    # in 0.9.16 (attempts 5-7), and repeated load_world wedges the server,
    # so this survey derives the crossing from junction road geometry on
    # the single loaded map and records the method plainly.
    P["survey"] = _survey_junction(world, cmap, bps, P["map_short"])
    # OPG preflight / plan / prepare against the surveyed config.
    if P["survey"].get("crosswalk_config"):
        cfg = P["survey"]["crosswalk_config"]
        with open("/tmp/crosswalk.json", "w") as f:
            json.dump(cfg, f, indent=2)
        P["crosswalk_sha256"] = hashlib.sha256(
            json.dumps(cfg, sort_keys=True).encode()).hexdigest()
        env = dict(os.environ, PYTHONPATH="/root")
        for name, cmd in [
            ("preflight_offline", "python3 -m opg.carla_preflight /tmp/crosswalk.json"),
            ("preflight_live", "python3 -m opg.carla_preflight /tmp/crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3"),
        ]:
            p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                               timeout=120, env=env)
            P["steps"][name] = {"exit": p.returncode, "stdout": p.stdout[-4000:],
                                "stderr": p.stderr[-1500:]}
        road = cfg["road"]
        car_goal = road["crossing_x"] + road["crossing_half_width"] + 10
        walk_goal = road["center_y"] + road["half_width"] + 5
        p = subprocess.run(
            f"python3 -m opg carla-plan /tmp/crosswalk.json --car-goal-x {car_goal} "
            f"--walker-goal-y {walk_goal} --ticks 120 --timeout 30",
            shell=True, capture_output=True, text=True, timeout=120, env=env)
        P["steps"]["carla_plan"] = {"exit": p.returncode, "stdout": p.stdout[-4000:],
                                    "stderr": p.stderr[-1500:]}
        if p.returncode == 0:
            with open("/tmp/episode-plan.json", "w") as f:
                f.write(p.stdout)
            try:
                plan = json.loads(p.stdout)
                canon = json.dumps(plan, sort_keys=True, separators=(",", ":"))
                P["plan_digest"] = hashlib.sha256(canon.encode()).hexdigest()
            except Exception as e:
                P["plan_digest_error"] = str(e)
            p2 = subprocess.run(
                "python3 -m opg carla-prepare /tmp/episode-plan.json --inspect-local --port 2000 --timeout 3",
                shell=True, capture_output=True, text=True, timeout=120, env=env)
            P["steps"]["carla_prepare_inspect"] = {
                "exit": p2.returncode, "stdout": p2.stdout[-4000:],
                "stderr": p2.stderr[-1500:]}

    # Cleanup: settings restore + verify (actors destroyed earlier).
    settings.synchronous_mode = False
    settings.fixed_delta_seconds = None
    try:
        world.apply_settings(settings)
    except Exception as e:
        P.setdefault("cleanup_errors", []).append(f"settings restore: {e}")
    after = world.get_settings()
    P["settings_restored"] = {
        "synchronous_mode": after.synchronous_mode,
        "fixed_delta_seconds": after.fixed_delta_seconds,
    }
    world.tick()
    return P


def _survey(world, cmap, bps, map_short):
    import math

    import carla

    S = {"candidates_examined": 0}
    try:
        polys = cmap.get_crosswalks()
    except Exception as e:
        S["crosswalks_error"] = f"{type(e).__name__}: {e}"
        return S
    S["crosswalk_polygon_count"] = len(polys)

    def yaw_close(yaw, target, tol=20.0):
        d = abs((yaw - target + 180.0) % 360.0 - 180.0)
        return d <= tol

    chosen = None
    for poly in polys:
        if not poly:
            continue
        xs = [p.x for p in poly]
        ys = [p.y for p in poly]
        zs = [p.z for p in poly]
        cx, cy, cz = sum(xs) / len(xs), sum(ys) / len(ys), sum(zs) / len(zs)
        S["candidates_examined"] += 1
        wp = cmap.get_waypoint(carla.Location(x=cx, y=cy, z=cz),
                               project_to_road=True,
                               lane_type=carla.LaneType.Driving)
        if wp is None:
            continue
        yaw = wp.transform.rotation.yaw
        # OPG projection: car approaches along +x (lane yaw ~ 0).
        if not yaw_close(yaw, 0.0):
            continue
        # Car spawn: 12 m back along the lane from the crossing centre.
        prev = wp.previous(12.0)
        if not prev:
            continue
        car_wp = prev[0]
        if not yaw_close(car_wp.transform.rotation.yaw, 0.0):
            continue
        half_x = max((max(xs) - min(xs)) / 2.0, 0.5)
        half_y = max((max(ys) - min(ys)) / 2.0, 0.5)
        # Walker spawn: south of the road edge, inside stripe x-bounds.
        walker_y = min(ys) - 2.0
        walker_loc = carla.Location(x=cx, y=walker_y, z=cz + 0.5)
        on_road = cmap.get_waypoint(walker_loc, project_to_road=False,
                                    lane_type=carla.LaneType.Driving)
        if on_road is not None:
            continue
        chosen = {
            "centroid": {"x": cx, "y": cy, "z": cz},
            "polygon_x_range": [min(xs), max(xs)],
            "polygon_y_range": [min(ys), max(ys)],
            "polygon_z_range": [min(zs), max(zs)],
            "lane_yaw_deg": yaw,
            "car_waypoint": {
                "x": car_wp.transform.location.x, "y": car_wp.transform.location.y,
                "z": car_wp.transform.location.z,
                "yaw": car_wp.transform.rotation.yaw,
                "road_id": car_wp.road_id, "lane_id": car_wp.lane_id,
            },
            "walker_candidate": {"x": cx, "y": walker_y, "z": cz + 0.5},
            "crossing_half_width": half_x, "half_width": half_y,
        }
        break

    if chosen is None:
        S["chosen"] = None
        S["note"] = "no +x-aligned crossing with off-road walker approach found"
        return S
    S["chosen"] = chosen

    # Spawn-clearance + ground confirmation (separate from metadata).
    car_tf = carla.Transform(
        carla.Location(x=chosen["car_waypoint"]["x"], y=chosen["car_waypoint"]["y"],
                       z=chosen["car_waypoint"]["z"] + 0.5),
        carla.Rotation(yaw=chosen["car_waypoint"]["yaw"]))
    car_actor = world.try_spawn_actor(bps.filter("vehicle.*")[0], car_tf)
    S["car_spawn_clear"] = car_actor is not None
    walk_tf = carla.Transform(
        carla.Location(x=chosen["walker_candidate"]["x"],
                       y=chosen["walker_candidate"]["y"],
                       z=chosen["walker_candidate"]["z"]),
        carla.Rotation(yaw=90.0))
    walk_actor = world.try_spawn_actor(bps.filter("walker.pedestrian.*")[0], walk_tf)
    S["walker_spawn_clear"] = walk_actor is not None
    if walk_actor is not None:
        for _ in range(5):
            world.tick()
        wtf = walk_actor.get_transform()
        S["walker_ground_transform"] = {
            "x": wtf.location.x, "y": wtf.location.y, "z": wtf.location.z,
            "pitch": wtf.rotation.pitch, "roll": wtf.rotation.roll,
            "yaw": wtf.rotation.yaw,
        }
    if car_actor is not None:
        ctf = car_actor.get_transform()
        S["car_ground_transform"] = {
            "x": ctf.location.x, "y": ctf.location.y, "z": ctf.location.z,
            "pitch": ctf.rotation.pitch, "roll": ctf.rotation.roll,
            "yaw": ctf.rotation.yaw,
        }
        car_actor.destroy()
    if walk_actor is not None:
        walk_actor.destroy()

    S["crosswalk_config"] = {
        "map": map_short,
        "road": {
            "crossing_x": chosen["centroid"]["x"],
            "center_y": chosen["centroid"]["y"],
            "crossing_half_width": chosen["crossing_half_width"],
            "half_width": chosen["half_width"],
        },
        "car": {
            "blueprint": bps.filter("vehicle.*")[0].id,
            "location": {"x": chosen["car_waypoint"]["x"],
                         "y": chosen["car_waypoint"]["y"],
                         "z": chosen["car_waypoint"]["z"]},
            "yaw": chosen["car_waypoint"]["yaw"],
        },
        "walker": {
            "blueprint": bps.filter("walker.pedestrian.*")[0].id,
            "location": {"x": chosen["walker_candidate"]["x"],
                         "y": chosen["walker_candidate"]["y"],
                         "z": chosen["walker_ground_transform"]["z"]
                         if S.get("walker_ground_transform") else chosen["walker_candidate"]["z"]},
            "yaw": 90.0,
        },
    }
    return S


@_modal_function(image=image, volumes={VOL: volume}, timeout=1200, cpu=2.0, memory=4096)
def prep_permissions():
    """One-time: hand the CARLA tree to uid 1000 so the non-root server
    user (UE4 refuses root) can execute it from the Volume."""
    # RETIRED (T21 fix round 3, Sol r3): this function remained
    # directly callable after its local wrapper was removed and
    # chowned/chmodded the cached CARLA tree and committed the
    # volume without verifying either pin. It now returns a fatal
    # before any mutation; the body below is unreachable record.
    # Permission setup for launches happens inside the pin-gated GPU
    # runners (nonroot_setup) on their fresh extraction.
    R = {"steps": {},
         "fatal": "prep_permissions retired (T21 fix round 3): "
                  "mutated cached artifacts without pin verification; "
                  "use stage0_main/survey5_main"}
    print(json.dumps(R, indent=2))
    return R

    R = {"steps": {}}
    R["steps"]["chown"] = _run(
        f"chown -R 1000:1000 {CARLA_DIR} && "
        f"chmod 755 {CARLA_DIR}/CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping && "
        f"ls -l {CARLA_DIR}/CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping",
        timeout=1100)
    volume.commit()
    print(json.dumps(R, indent=2))
    return R


# prep_main and stage1_main local wrappers removed in T21 fix round 2
# (Sol r2). Removing a wrapper does not unregister the @app.function
# (Sol r3), so stage1 (round 2) and prep_permissions (round 3) each
# return a retired fatal before any use; see the guards at their
# tops. Both bodies remain as unreachable record.


@_modal_local_entrypoint()
def stage0_main():
    print(json.dumps(stage0.remote(), indent=2, default=str))


def _survey_junction(world, cmap, bps, map_short):
    """Derive one unsignalized crossing from junction geometry.

    Town01's OpenDRIVE carries no crosswalk polygons in 0.9.16
    (get_crosswalks() == []), so the stripe is placed at a junction
    entry on a +x-aligned approach lane and every dimension is measured
    from waypoints, not assumed. The OPG preflight crosswalk-metadata
    check will disposition this honestly as unmapped.
    """
    import math

    import carla

    S = {"method": "junction-derived (no OpenDRIVE crosswalk polygons on this map)"}
    try:
        S["crosswalk_polygon_count"] = len(cmap.get_crosswalks())
    except Exception as e:
        S["crosswalks_error"] = f"{type(e).__name__}: {e}"

    def yaw_close(yaw, target=0.0, tol=20.0):
        return abs((yaw - target + 180.0) % 360.0 - 180.0) <= tol

    wps = cmap.generate_waypoints(2.0)
    S["waypoints_generated"] = len(wps)
    approaches = []
    for wp in wps:
        if wp.is_junction or not yaw_close(wp.transform.rotation.yaw):
            continue
        nxt = wp.next(2.0)
        if nxt and nxt[0].is_junction:
            approaches.append(wp)
    S["plus_x_junction_approaches"] = len(approaches)
    if not approaches:
        S["chosen"] = None
        S["note"] = "no +x-aligned junction approach found"
        return S

    # Prefer an approach with a long straight run-up (car spawn 12 m back
    # must stay on the same +x lane, outside the junction).
    chosen = None
    for wp in approaches:
        prev = wp.previous(12.0)
        if not prev:
            continue
        car_wp = prev[0]
        if car_wp.is_junction or not yaw_close(car_wp.transform.rotation.yaw):
            continue
        entry = wp.next(2.0)[0]
        # Stripe centre: 1.5 m inside the junction entry along +x.
        crossing_x = entry.transform.location.x + 1.5
        yc = wp.transform.location.y
        # Measure road y-extent at the crossing by scanning for driving
        # lanes across y (exact lookups, no projection).
        ys = []
        y = yc - 20.0
        while y <= yc + 20.0:
            hit = cmap.get_waypoint(
                carla.Location(x=crossing_x, y=y, z=wp.transform.location.z),
                project_to_road=False, lane_type=carla.LaneType.Driving)
            if hit is not None:
                ys.append(y)
            y += 0.5
        if not ys:
            continue
        y_min, y_max = min(ys), max(ys)
        center_y = (y_min + y_max) / 2.0
        half_width = (y_max - y_min) / 2.0
        walker_y = y_min - 2.0
        walker_loc = carla.Location(x=crossing_x, y=walker_y,
                                    z=wp.transform.location.z + 0.5)
        if cmap.get_waypoint(walker_loc, project_to_road=False,
                             lane_type=carla.LaneType.Driving) is not None:
            continue
        chosen = {
            "junction_id": entry.junction_id,
            "entry_waypoint": {"x": entry.transform.location.x,
                               "y": entry.transform.location.y,
                               "z": entry.transform.location.z,
                               "yaw": entry.transform.rotation.yaw,
                               "road_id": entry.road_id, "lane_id": entry.lane_id},
            "approach_waypoint": {"x": wp.transform.location.x,
                                  "y": wp.transform.location.y,
                                  "z": wp.transform.location.z,
                                  "yaw": wp.transform.rotation.yaw,
                                  "road_id": wp.road_id, "lane_id": wp.lane_id,
                                  "lane_width": wp.lane_width},
            "car_waypoint": {"x": car_wp.transform.location.x,
                             "y": car_wp.transform.location.y,
                             "z": car_wp.transform.location.z,
                             "yaw": car_wp.transform.rotation.yaw,
                             "road_id": car_wp.road_id, "lane_id": car_wp.lane_id},
            "crossing_x": crossing_x, "center_y": center_y,
            "road_y_range": [y_min, y_max], "half_width": half_width,
            "crossing_half_width": 1.5,
            "walker_candidate": {"x": crossing_x, "y": walker_y,
                                 "z": wp.transform.location.z + 0.5},
        }
        break
    if chosen is None:
        S["chosen"] = None
        S["note"] = "no approach satisfied run-up/road-extent/walker checks"
        return S
    S["chosen"] = chosen

    car_tf = carla.Transform(
        carla.Location(x=chosen["car_waypoint"]["x"], y=chosen["car_waypoint"]["y"],
                       z=chosen["car_waypoint"]["z"] + 0.5),
        carla.Rotation(yaw=chosen["car_waypoint"]["yaw"]))
    car_actor = world.try_spawn_actor(bps.filter("vehicle.*")[0], car_tf)
    S["car_spawn_clear"] = car_actor is not None
    walk_tf = carla.Transform(
        carla.Location(x=chosen["walker_candidate"]["x"],
                       y=chosen["walker_candidate"]["y"],
                       z=chosen["walker_candidate"]["z"]),
        carla.Rotation(yaw=90.0))
    walk_actor = world.try_spawn_actor(bps.filter("walker.pedestrian.*")[0], walk_tf)
    S["walker_spawn_clear"] = walk_actor is not None
    for _ in range(5):
        world.tick()
    if walk_actor is not None:
        wtf = walk_actor.get_transform()
        S["walker_ground_transform"] = {
            "x": wtf.location.x, "y": wtf.location.y, "z": wtf.location.z,
            "pitch": wtf.rotation.pitch, "roll": wtf.rotation.roll,
            "yaw": wtf.rotation.yaw}
    if car_actor is not None:
        ctf = car_actor.get_transform()
        S["car_ground_transform"] = {
            "x": ctf.location.x, "y": ctf.location.y, "z": ctf.location.z,
            "pitch": ctf.rotation.pitch, "roll": ctf.rotation.roll,
            "yaw": ctf.rotation.yaw}
        car_actor.destroy()
    if walk_actor is not None:
        walk_actor.destroy()

    S["crosswalk_config"] = {
        "map": map_short,
        "road": {"crossing_x": chosen["crossing_x"],
                 "center_y": chosen["center_y"],
                 "crossing_half_width": chosen["crossing_half_width"],
                 "half_width": chosen["half_width"]},
        "car": {"blueprint": bps.filter("vehicle.*")[0].id,
                "location": {"x": chosen["car_waypoint"]["x"],
                             "y": chosen["car_waypoint"]["y"],
                             "z": chosen["car_waypoint"]["z"]},
                "yaw": chosen["car_waypoint"]["yaw"]},
        "walker": {"blueprint": bps.filter("walker.pedestrian.*")[0].id,
                   "location": {"x": chosen["walker_candidate"]["x"],
                                "y": chosen["walker_candidate"]["y"],
                                "z": S["walker_ground_transform"]["z"]
                                if S.get("walker_ground_transform")
                                else chosen["walker_candidate"]["z"]},
                   "yaw": 90.0},
    }
    return S


# ---------------------------------------------------------------------------
# T21 fix round (Sol r1 ACCEPT-WITH-FIXES): exact planned-transform spawn
# clearance, sustained ground support, stripe/corridor ground survey,
# role traversals, signal + blueprint-attribute review, carla.command
# import-path check, off-container reachability (Q5), exit-status shutdown.
# ---------------------------------------------------------------------------

try:
    coord = (modal.Dict.from_name("opg-t21-fix-coord", create_if_missing=True)
             if modal is not None else None)
except Exception:
    # Fix round 8 (Sol r8 defect 12): SDK construction beyond
    # App/Volume/Image (Dict.from_name here) must not crash
    # module import or --offline-check; degrade to no coord.
    # fix_round records off_container as not received without it.
    coord = None

# Exact planned transforms from the surveyed anchor (config a4e724c0…).
CAR_PLANNED = {"x": 132.9597930908203, "y": 1.9531891345977783, "z": 0.0,
               "yaw": 0.0061187744140625}
WALKER_PLANNED = {"x": 148.4597930908203, "y": -5.545530200004578,
                  "z": 1.05713951587677, "yaw": 90.0}
ORIGIN = {"x": 148.4597930908203, "y": 0.20446979999542236}
CAR_GOAL_X = 159.9598
WALKER_GOAL_Y = 8.9545
STRIPE_HALF = 1.5


@_modal_function(image=image, timeout=300, cpu=1.0, memory=2048)
def off_container_probe():
    """Q5: from a separate container, try to reach the server container."""
    # RETIRED (T21 fix round 3, Sol r3): the Q5 off-container
    # evidence is already recorded (map-survey.md section 2) and
    # its pairing wrapper (fix_main) was removed in fix round 2, so
    # no live flow calls this. Retired so every registered function
    # is pin-gated fail-closed or fatal-returning; body below is
    # unreachable record. fix_round, if invoked directly, records
    # off_container as not received.
    out = {"fatal": "off_container_probe retired (T21 fix round 3): "
                    "Q5 evidence recorded; no live pairing remains"}
    print(json.dumps(out, indent=2))
    return out

    import socket as _sock

    ready = coord.get("ready") or {}
    out = {"ready_seen": ready, "attempts": []}
    for ip in ready.get("ips", []):
        for port in (2000, 2001):
            t0 = time.time()
            try:
                with _sock.create_connection((ip, port), timeout=5):
                    res = "connected"
            except OSError as e:
                res = f"{type(e).__name__}: {e}"
            out["attempts"].append({"ip": ip, "port": port, "result": res,
                                    "seconds": round(time.time() - t0, 2)})
    coord["off_container"] = out
    print(json.dumps(out, indent=2))
    return out


@_modal_function(image=image, volumes={VOL: volume}, timeout=1200, gpu="T4",
              cpu=4.0, memory=16384)
def fix_round():
    import os
    import socket
    import subprocess

    R = {"stage": "fix_round", "steps": {}, "timings": {}}
    t_all = time.time()

    R["steps"]["env"] = _run(
        "uname -srm; python3 --version; nvidia-smi | head -20")
    _run("mkdir -p /tmp/vkicd && printf '%s' "
         "'{\"file_format_version\":\"1.0.0\",\"ICD\":"
         "{\"library_path\":\"libGLX_nvidia.so.0\",\"api_version\":\"1.3.0\"}}' "
         "> /tmp/vkicd/nvidia_icd.json")
    icd = "/tmp/vkicd/nvidia_icd.json"
    R["steps"]["vulkan"] = _run(
        f"VK_ICD_FILENAMES={icd} vulkaninfo --summary 2>&1 | "
        "grep -E 'deviceName|driverName|apiVersion|deviceType|GPU[0-9]' | head -20")

    # Fix 3: verify tarball hash before any use; fail hard on mismatch.
    R["steps"]["tarball_hash"] = _run(f"sha256sum {TARBALL}", timeout=600)
    if not _tarball_hash_ok(R["steps"]["tarball_hash"]):
        R["fatal"] = "tarball sha256 mismatch; refusing to extract"
        print(json.dumps(R, indent=2))
        return R

    local_dir = "/tmp/carla-local"
    R["steps"]["local_copy"] = _run(
        f"mkdir -p {local_dir} && tar -xzf {TARBALL} -C {local_dir} "
        "CarlaUE4 Engine CarlaUE4.sh VERSION PythonAPI && "
        f"ls {local_dir} && du -sh {local_dir}",
        timeout=1000)
    if R["steps"]["local_copy"]["exit"] != 0:
        R["fatal"] = "tarball extraction failed; refusing to install or launch"
        print(json.dumps(R, indent=2))
        return R
    # Fix 3: verify exact wheel hash; missing wheel is fatal (no fallback).
    R["steps"]["wheel_hash"] = _run(
        f"WHL={local_dir}/PythonAPI/carla/dist/{WHEEL_NAME}; "
        "test -f \"$WHL\" || { echo missing_wheel; exit 3; }; "
        f"echo \"{EXPECTED_WHEEL_SHA256}  $WHL\" | sha256sum -c -",
        timeout=300)
    if R["steps"]["wheel_hash"]["exit"] != 0:
        R["fatal"] = "wheel missing or hash mismatch; refusing to install"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["client_install"] = _run(
        f"python3 -m pip install -q {local_dir}/PythonAPI/carla/dist/{WHEEL_NAME} && "
        "python3 -c \"import carla; print('carla import ok')\"",
        timeout=600)
    if R["steps"]["client_install"]["exit"] != 0:
        R["fatal"] = "client install failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R
    # Fail-closed && chain (fix round 4, Sol r4): any mkdir/chown/
    # chmod/useradd failure exits nonzero and the gate below refuses
    # launch; the old semicolon form returned the final `id` status.
    R["steps"]["nonroot_setup"] = _run(_nonroot_setup_cmd(local_dir),
                                       timeout=900)
    if R["steps"]["nonroot_setup"]["exit"] != 0:
        R["fatal"] = "non-root server setup failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R

    log_path = "/tmp/carla_server_fix.log"
    log_f = open(log_path, "w")
    os.chmod(log_path, 0o666)
    env = dict(os.environ, HOME="/home/carla", XDG_RUNTIME_DIR="/tmp/xdg",
               VK_ICD_FILENAMES=icd)
    t0 = time.time()
    proc = subprocess.Popen(
        ["runuser", "-u", "carla", "--", "./CarlaUE4.sh", "-RenderOffScreen",
         "-nosound", "-carla-rpc-port=2000", "-quality-level=Low"],
        cwd=local_dir, stdout=log_f, stderr=subprocess.STDOUT, env=env)
    R["server_pid"] = proc.pid
    port_open = False
    while time.time() - t0 < 300:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", 2000), timeout=2):
                port_open = True
                break
        except OSError:
            time.sleep(5)
    R["timings"]["server_port_wait_s"] = round(time.time() - t0, 1)
    R["server_port_open"] = port_open
    R["server_alive"] = proc.poll() is None
    R["steps"]["ports"] = _run(
        "grep -E ':(07D0|07D1) ' /proc/net/tcp /proc/net/tcp6 2>/dev/null; "
        "hostname -I")

    if port_open:
        # Q5: publish this container's addresses for the off-container probe.
        ips = []
        try:
            ips.append(socket.gethostbyname(socket.gethostname()))
        except OSError:
            pass
        hi = _run("hostname -I")["stdout"].split()
        for ip in hi:
            if ip not in ips:
                ips.append(ip)
        coord["ready"] = {"ips": ips, "ports": [2000, 2001]}
        R["published_ips"] = ips
        try:
            R["probe"] = _fix_probe_client(R)
        except Exception as e:
            import traceback

            R["probe_error"] = f"{type(e).__name__}: {e}"
            R["probe_traceback"] = traceback.format_exc()[-4000:]
        # Collect the off-container result (prober runs concurrently).
        for _ in range(24):
            oc = coord.get("off_container")
            if oc:
                R["off_container"] = oc
                break
            time.sleep(5)
        else:
            R["off_container"] = "not_received_within_120s"

    import signal as _signal

    try:
        proc.send_signal(_signal.SIGINT)
        _rc = proc.wait(timeout=30)
        R["shutdown_returncode"] = _rc
        R["shutdown"] = "sigint_clean" if _rc == 0 else f"sigint_exit_{_rc}"
    except Exception:
        try:
            proc.terminate()
            R["shutdown_returncode"] = proc.wait(timeout=30)
            R["shutdown"] = "terminate_after_sigint_timeout"
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            R["shutdown"] = "kill_after_terminate_timeout"
    log_f.close()
    R["steps"]["server_log_tail"] = _run(f"tail -40 {log_path}")
    R["timings"]["total_s"] = round(time.time() - t_all, 1)
    print(json.dumps(R, indent=2, default=str))
    return R


def _fix_probe_client(R):
    import math

    import carla

    P = {}
    R["probe"] = P
    client = carla.Client("127.0.0.1", 2000)
    client.set_timeout(60.0)
    P["client_version"] = client.get_client_version()
    P["server_version"] = client.get_server_version()

    # Q7 completion: carla.command import path (presence only; batch
    # execution remains T24 scope).
    cmd = {}
    try:
        import carla.command as _cc

        cmd["import_ok"] = True
        cmd["module_file"] = getattr(_cc, "__file__", None)
        for name in ("ApplyVehicleControl", "ApplyWalkerControl",
                     "DestroyActor", "SpawnActor"):
            cmd[name] = hasattr(_cc, name)
        cmd["apply_batch_sync"] = hasattr(client, "apply_batch_sync")
    except Exception as e:
        cmd["import_ok"] = False
        cmd["error"] = f"{type(e).__name__}: {e}"
    P["carla_command_import"] = cmd

    t0 = time.time()
    world = client.load_world("Town01")
    P["load_world_s"] = round(time.time() - t0, 2)
    cmap = world.get_map()
    P["map"] = cmap.name
    bps = world.get_blueprint_library()

    # Signal status at the crossing (Fix 2).
    tls = world.get_actors().filter("traffic.traffic_light*")
    tl_info = []
    for a in tls:
        loc = a.get_transform().location
        d = math.hypot(loc.x - ORIGIN["x"], loc.y - ORIGIN["y"])
        tl_info.append({"id": a.type_id, "x": loc.x, "y": loc.y,
                        "dist_to_origin_m": round(d, 2)})
    tl_info.sort(key=lambda r: r["dist_to_origin_m"])
    P["traffic_lights"] = {"count": len(tl_info), "nearest": tl_info[:5],
                           "within_30m": [r for r in tl_info
                                          if r["dist_to_origin_m"] <= 30.0]}

    # Blueprint attributes (Fix 2: record allowed attributes).
    bp_info = {}
    for bid in ("vehicle.audi.a2", "walker.pedestrian.0022",
                "sensor.other.collision"):
        found = bps.find(bid)
        if found is None:
            bp_info[bid] = {"present": False}
            continue
        attrs = {}
        for a in found:
            attrs[a.id] = {"modifiable": bool(a.is_modifiable),
                           "recommended": list(a.recommended_values)[:6]}
        bp_info[bid] = {"present": True, "attributes": attrs}
    P["blueprints"] = bp_info

    # Synchronous session at OPG cadence.
    settings = world.get_settings()
    settings.synchronous_mode = True
    settings.fixed_delta_seconds = 0.05
    world.apply_settings(settings)

    def tf(d):
        return carla.Transform(
            carla.Location(d["x"], d["y"], d["z"]),
            carla.Rotation(pitch=0.0, roll=0.0, yaw=d["yaw"]))

    def snap(actor):
        t = actor.get_transform()
        v = actor.get_velocity()
        return {"x": t.location.x, "y": t.location.y, "z": t.location.z,
                "pitch": t.rotation.pitch, "roll": t.rotation.roll,
                "yaw": t.rotation.yaw,
                "speed": math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)}

    # Fix 1: spawn at the EXACT planned transforms; record attempted and
    # settled transforms separately; sustained support over >=100 ticks.
    spawn = {"attempted": {"car": CAR_PLANNED, "walker": WALKER_PLANNED}}
    car = world.try_spawn_actor(bps.find("vehicle.audi.a2"), tf(CAR_PLANNED))
    spawn["car_spawn_clear_exact"] = car is not None
    walker = world.try_spawn_actor(bps.find("walker.pedestrian.0022"),
                                   tf(WALKER_PLANNED))
    spawn["walker_spawn_clear_exact"] = walker is not None
    samples = {"car": [], "walker": []}
    if car is not None and walker is not None:
        for tick in range(0, 121):
            world.tick()
            if tick % 10 == 0:
                samples["car"].append({"tick": tick, **snap(car)})
                samples["walker"].append({"tick": tick, **snap(walker)})

        def summarize(rows):
            zs = [r["z"] for r in rows]
            return {"samples": rows, "z_min": min(zs), "z_max": max(zs),
                    "z_range": round(max(zs) - min(zs), 4),
                    "max_abs_pitch": max(abs(r["pitch"]) for r in rows),
                    "max_abs_roll": max(abs(r["roll"]) for r in rows),
                    "max_speed": max(r["speed"] for r in rows),
                    "settled_tick120": rows[-1]}

        spawn["sustained_120_ticks"] = {"car": summarize(samples["car"]),
                                        "walker": summarize(samples["walker"])}
    P["exact_spawn"] = spawn

    # Ground survey by downward raycast (direct observation, not metadata):
    # stripe centreline + edges, both goal corridors, curb/sidewalk labels.
    def ground_at(x, y):
        try:
            hits = world.cast_ray(carla.Location(x, y, 5.0),
                                  carla.Location(x, y, -5.0))
        except Exception as e:
            return {"x": x, "y": y, "error": f"{type(e).__name__}: {e}"}
        if not hits:
            return {"x": x, "y": y, "hit": None}
        h = hits[0]
        return {"x": x, "y": y, "z": round(h.location.z, 4),
                "label": str(h.label), "hits": len(hits)}

    ground = {"centreline": [], "stripe_edges": [], "car_corridor": []}
    y = WALKER_PLANNED["y"]
    while y <= WALKER_GOAL_Y + 1e-9:
        ground["centreline"].append(ground_at(ORIGIN["x"], round(y, 4)))
        y += 0.5
    for dx in (-STRIPE_HALF, STRIPE_HALF):
        yy = WALKER_PLANNED["y"]
        while yy <= WALKER_GOAL_Y + 1e-9:
            ground["stripe_edges"].append(
                ground_at(ORIGIN["x"] + dx, round(yy, 4)))
            yy += 1.0
    xx = CAR_PLANNED["x"]
    while xx <= CAR_GOAL_X + 1e-9:
        ground["car_corridor"].append(ground_at(round(xx, 4), CAR_PLANNED["y"]))
        xx += 2.0
    P["ground_raycast"] = ground

    # Walker settle probes at key points (independent of raycast):
    # teleport a probe walker, settle 10 ticks, record resting z.
    settle_pts = [
        ("walker_spawn", ORIGIN["x"], WALKER_PLANNED["y"]),
        ("south_sidewalk", ORIGIN["x"], -4.5),
        ("south_road_edge", ORIGIN["x"], -3.5455),
        ("stripe_centre", ORIGIN["x"], ORIGIN["y"]),
        ("north_road_edge", ORIGIN["x"], 3.9545),
        ("north_sidewalk", ORIGIN["x"], 5.5),
        ("walker_goal", ORIGIN["x"], WALKER_GOAL_Y),
        ("stripe_west_edge_mid", ORIGIN["x"] - STRIPE_HALF, ORIGIN["y"]),
        ("stripe_east_edge_mid", ORIGIN["x"] + STRIPE_HALF, ORIGIN["y"]),
    ]
    probe_walker = world.try_spawn_actor(
        bps.find("walker.pedestrian.0022"),
        carla.Transform(carla.Location(ORIGIN["x"], WALKER_PLANNED["y"], 1.0),
                        carla.Rotation(yaw=90.0)))
    settles = []
    if probe_walker is not None:
        for name, px, py in settle_pts:
            probe_walker.set_transform(carla.Transform(
                carla.Location(px, py, 1.0), carla.Rotation(yaw=90.0)))
            for _ in range(10):
                world.tick()
            s = snap(probe_walker)
            settles.append({"point": name, "x": px, "y": py, **s})
        probe_walker.destroy()
    P["walker_settle_probes"] = settles

    # Role traversals (placement review by role): walker crosses the full
    # stripe to its goal; car drives its corridor to its goal.
    traversal = {}
    if walker is not None:
        ctrl = carla.WalkerControl(carla.Vector3D(0.0, 1.0, 0.0), 1.4)
        zs, reached, ticks = [], False, 0
        for ticks in range(1, 401):
            walker.apply_control(ctrl)
            world.tick()
            loc = walker.get_transform().location
            zs.append(loc.z)
            if loc.y >= WALKER_GOAL_Y:
                reached = True
                break
        end = snap(walker)
        traversal["walker"] = {"reached_goal": reached, "ticks": ticks,
                               "z_min": min(zs), "z_max": max(zs),
                               "end": end}
    if car is not None:
        ctrl = carla.VehicleControl(throttle=0.35, steer=0.0, brake=0.0)
        zs, reached, ticks = [], False, 0
        for ticks in range(1, 601):
            car.apply_control(ctrl)
            world.tick()
            loc = car.get_transform().location
            zs.append(loc.z)
            if loc.x >= CAR_GOAL_X:
                reached = True
                break
        car.apply_control(carla.VehicleControl(throttle=0.0, brake=1.0))
        end = snap(car)
        traversal["car"] = {"reached_goal": reached, "ticks": ticks,
                            "z_min": min(zs), "z_max": max(zs), "end": end}
    P["traversals"] = traversal

    if walker is not None:
        walker.destroy()
    if car is not None:
        car.destroy()

    # Restore settings and verify.
    settings = world.get_settings()
    settings.synchronous_mode = False
    settings.fixed_delta_seconds = None
    world.apply_settings(settings)
    back = world.get_settings()
    P["settings_restored"] = {
        "synchronous_mode": back.synchronous_mode,
        "fixed_delta_seconds": back.fixed_delta_seconds}
    return P


# fix_main entry point removed in T21 fix round 2 (Sol r2): fix_round
# is a superseded intermediate runner (its tarball/wheel gates were
# already fail-closed; extraction/install/nonroot exit gates
# added in fix round 3, Sol r3); the function remains for the
# record. The final
# runner is survey5_main.


# ---------------------------------------------------------------------------
# T21 fix round, run 2: signal-status-driven crossing selection. Run 1
# found a traffic light 7.06 m from the junction-54 stripe centre, so this
# run enumerates every +x junction approach with its nearest traffic
# light and stop-waypoint evidence, selects a genuinely unsignalized
# approach if one exists, and redoes the full survey there (exact
# planned-transform spawns, sustained support, raycast ground survey
# before any actor exists, settle probes, calibrated walker traversal,
# car traversal, config + preflight/plan/prepare chain). If no
# unsignalized approach exists, it records that and completes the
# calibrated traversal evidence at junction 54 instead.
# ---------------------------------------------------------------------------

WALKER_ORIGIN_OFFSET = 0.9515  # measured run 1: origin z minus ground z


@_modal_function(image=image, volumes={VOL: volume}, timeout=1200, gpu="T4",
              cpu=4.0, memory=16384)
def survey2():
    import os
    import socket
    import subprocess

    R = {"stage": "survey2", "steps": {}, "timings": {}}
    t_all = time.time()
    R["steps"]["env"] = _run("uname -srm; python3 --version; nvidia-smi | head -20")
    _run("mkdir -p /tmp/vkicd && printf '%s' "
         "'{\"file_format_version\":\"1.0.0\",\"ICD\":"
         "{\"library_path\":\"libGLX_nvidia.so.0\",\"api_version\":\"1.3.0\"}}' "
         "> /tmp/vkicd/nvidia_icd.json")
    icd = "/tmp/vkicd/nvidia_icd.json"
    R["steps"]["tarball_hash"] = _run(f"sha256sum {TARBALL}", timeout=600)
    if not _tarball_hash_ok(R["steps"]["tarball_hash"]):
        R["fatal"] = "tarball sha256 mismatch; refusing to extract"
        print(json.dumps(R, indent=2))
        return R
    local_dir = "/tmp/carla-local"
    R["steps"]["local_copy"] = _run(
        f"mkdir -p {local_dir} && tar -xzf {TARBALL} -C {local_dir} "
        "CarlaUE4 Engine CarlaUE4.sh VERSION PythonAPI && ls " + local_dir,
        timeout=1000)
    if R["steps"]["local_copy"]["exit"] != 0:
        R["fatal"] = "tarball extraction failed; refusing to install or launch"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["wheel_hash"] = _run(
        f"WHL={local_dir}/PythonAPI/carla/dist/{WHEEL_NAME}; "
        "test -f \"$WHL\" || { echo missing_wheel; exit 3; }; "
        f"echo \"{EXPECTED_WHEEL_SHA256}  $WHL\" | sha256sum -c -",
        timeout=300)
    if R["steps"]["wheel_hash"]["exit"] != 0:
        R["fatal"] = "wheel missing or hash mismatch; refusing to install"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["client_install"] = _run(
        f"python3 -m pip install -q {local_dir}/PythonAPI/carla/dist/{WHEEL_NAME} && "
        "python3 -c \"import carla; print('carla import ok')\"",
        timeout=600)
    if R["steps"]["client_install"]["exit"] != 0:
        R["fatal"] = "client install failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R
    # Fail-closed && chain (fix round 4, Sol r4): any mkdir/chown/
    # chmod/useradd failure exits nonzero and the gate below refuses
    # launch; the old semicolon form returned the final `id` status.
    R["steps"]["nonroot_setup"] = _run(_nonroot_setup_cmd(local_dir),
                                       timeout=900)
    if R["steps"]["nonroot_setup"]["exit"] != 0:
        R["fatal"] = "non-root server setup failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R
    log_path = "/tmp/carla_server_survey2.log"
    log_f = open(log_path, "w")
    os.chmod(log_path, 0o666)
    env = dict(os.environ, HOME="/home/carla", XDG_RUNTIME_DIR="/tmp/xdg",
               VK_ICD_FILENAMES=icd)
    t0 = time.time()
    proc = subprocess.Popen(
        ["runuser", "-u", "carla", "--", "./CarlaUE4.sh", "-RenderOffScreen",
         "-nosound", "-carla-rpc-port=2000", "-quality-level=Low"],
        cwd=local_dir, stdout=log_f, stderr=subprocess.STDOUT, env=env)
    port_open = False
    while time.time() - t0 < 300:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", 2000), timeout=2):
                port_open = True
                break
        except OSError:
            time.sleep(5)
    R["timings"]["server_port_wait_s"] = round(time.time() - t0, 1)
    R["server_port_open"] = port_open
    if port_open:
        try:
            R["probe"] = _survey2_client(R)
        except Exception as e:
            import traceback

            R["probe_error"] = f"{type(e).__name__}: {e}"
            R["probe_traceback"] = traceback.format_exc()[-4000:]
    import signal as _signal

    try:
        proc.send_signal(_signal.SIGINT)
        _rc = proc.wait(timeout=30)
        R["shutdown_returncode"] = _rc
        R["shutdown"] = "sigint_clean" if _rc == 0 else f"sigint_exit_{_rc}"
    except Exception:
        try:
            proc.terminate()
            R["shutdown_returncode"] = proc.wait(timeout=30)
            R["shutdown"] = "terminate_after_sigint_timeout"
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            R["shutdown"] = "kill_after_terminate_timeout"
    log_f.close()
    R["steps"]["server_log_tail"] = _run(f"tail -40 {log_path}")
    R["timings"]["total_s"] = round(time.time() - t_all, 1)
    print(json.dumps(R, indent=2, default=str))
    return R


def _survey2_client(R):
    import hashlib
    import math
    import os
    import subprocess

    import carla

    P = {"steps": {}}
    R["probe"] = P
    client = carla.Client("127.0.0.1", 2000)
    client.set_timeout(60.0)
    P["client_version"] = client.get_client_version()
    P["server_version"] = client.get_server_version()
    t0 = time.time()
    world = client.load_world("Town01")
    P["load_world_s"] = round(time.time() - t0, 2)
    cmap = world.get_map()
    P["map"] = cmap.name
    bps = world.get_blueprint_library()

    def yaw_close(yaw, target=0.0, tol=20.0):
        return abs((yaw - target + 180.0) % 360.0 - 180.0) <= tol

    # Traffic lights with stop waypoints (signal-status evidence).
    tls = []
    for a in world.get_actors().filter("traffic.traffic_light*"):
        loc = a.get_transform().location
        stops = []
        try:
            for w in a.get_stop_waypoints():
                stops.append({"x": w.transform.location.x,
                              "y": w.transform.location.y,
                              "road_id": w.road_id, "lane_id": w.lane_id})
        except Exception as e:
            stops = [{"error": f"{type(e).__name__}: {e}"}]
        tls.append({"x": loc.x, "y": loc.y, "stop_waypoints": stops})
    P["traffic_light_count"] = len(tls)

    def nearest_tl(x, y):
        best = None
        for tl in tls:
            d = math.hypot(tl["x"] - x, tl["y"] - y)
            if best is None or d < best[0]:
                best = (d, tl)
        return best

    def nearest_stop_wp(x, y):
        best = None
        for tl in tls:
            for s in tl["stop_waypoints"]:
                if "x" not in s:
                    continue
                d = math.hypot(s["x"] - x, s["y"] - y)
                if best is None or d < best:
                    best = d
        return best

    # Enumerate +x junction approaches with signal evidence.
    wps = cmap.generate_waypoints(2.0)
    candidates = []
    for wp in wps:
        if wp.is_junction or not yaw_close(wp.transform.rotation.yaw):
            continue
        nxt = wp.next(2.0)
        if not (nxt and nxt[0].is_junction):
            continue
        prev = wp.previous(12.0)
        if not prev:
            continue
        car_wp = prev[0]
        if car_wp.is_junction or not yaw_close(car_wp.transform.rotation.yaw):
            continue
        entry = nxt[0]
        crossing_x = entry.transform.location.x + 1.5
        yc = wp.transform.location.y
        ys = []
        y = yc - 20.0
        while y <= yc + 20.0:
            hit = cmap.get_waypoint(
                carla.Location(x=crossing_x, y=y, z=wp.transform.location.z),
                project_to_road=False, lane_type=carla.LaneType.Driving)
            if hit is not None:
                ys.append(y)
            y += 0.5
        if not ys:
            continue
        y_min, y_max = min(ys), max(ys)
        walker_y = y_min - 2.0
        walker_loc = carla.Location(x=crossing_x, y=walker_y,
                                    z=wp.transform.location.z + 0.5)
        if cmap.get_waypoint(walker_loc, project_to_road=False,
                             lane_type=carla.LaneType.Driving) is not None:
            continue
        center_y = (y_min + y_max) / 2.0
        ntl = nearest_tl(crossing_x, center_y)
        nstop = nearest_stop_wp(crossing_x, center_y)
        candidates.append({
            "junction_id": entry.junction_id,
            "road_id": wp.road_id, "lane_id": wp.lane_id,
            "lane_width": wp.lane_width,
            "approach_yaw": wp.transform.rotation.yaw,
            "crossing_x": crossing_x, "center_y": center_y,
            "road_y_range": [y_min, y_max],
            "half_width": (y_max - y_min) / 2.0,
            "car_waypoint": {"x": car_wp.transform.location.x,
                             "y": car_wp.transform.location.y,
                             "z": car_wp.transform.location.z,
                             "yaw": car_wp.transform.rotation.yaw,
                             "road_id": car_wp.road_id,
                             "lane_id": car_wp.lane_id},
            "walker_y": walker_y,
            "nearest_tl_m": round(ntl[0], 2) if ntl else None,
            "nearest_stop_wp_m": round(nstop, 2) if nstop is not None else None,
            "unsignalized": bool(ntl and ntl[0] > 30.0
                                 and (nstop is None or nstop > 25.0)),
        })
    P["candidates"] = candidates
    chosen = next((c for c in candidates if c["unsignalized"]), None)
    P["unsignalized_found"] = chosen is not None
    if chosen is None:
        # Fall back to junction 54 for calibrated traversal evidence only.
        chosen = next((c for c in candidates if c["junction_id"] == 54),
                      candidates[0] if candidates else None)
        P["fallback_note"] = ("no unsignalized +x approach on Town01; "
                              "evidence completed at junction 54, which is "
                              "signal-controlled")
    if chosen is None:
        P["fatal"] = "no +x junction approach satisfied geometry checks"
        return P
    P["chosen"] = chosen
    cx, cy = chosen["crossing_x"], chosen["center_y"]
    y_min, y_max = chosen["road_y_range"]
    walker_y = chosen["walker_y"]
    car_goal_x = cx + 1.5 + 10.0
    walker_goal_y = cy + chosen["half_width"] + 5.0

    # Raycast ground survey BEFORE any actor exists (no actor hits):
    # ground = lowest hit; overhead hits recorded separately.
    def ground_at(x, y):
        try:
            hits = world.cast_ray(carla.Location(x, y, 5.0),
                                  carla.Location(x, y, -5.0))
        except Exception as e:
            return {"x": x, "y": y, "error": f"{type(e).__name__}: {e}"}
        if not hits:
            return {"x": x, "y": y, "ground": None}
        pts = [{"z": round(h.location.z, 4), "label": str(h.label)}
               for h in hits]
        ground = min(pts, key=lambda p: p["z"])
        overhead = [p for p in pts if p["z"] > ground["z"] + 0.3]
        return {"x": x, "y": y, "ground": ground, "overhead": overhead}

    ground = {"centreline": [], "stripe_edges": [], "car_corridor": []}
    y = walker_y
    while y <= walker_goal_y + 1e-9:
        ground["centreline"].append(ground_at(cx, round(y, 4)))
        y += 0.5
    for dx in (-1.5, 1.5):
        yy = walker_y
        while yy <= walker_goal_y + 1e-9:
            ground["stripe_edges"].append(ground_at(cx + dx, round(yy, 4)))
            yy += 1.0
    xx = chosen["car_waypoint"]["x"]
    while xx <= car_goal_x + 1e-9:
        ground["car_corridor"].append(
            ground_at(round(xx, 4), chosen["car_waypoint"]["y"]))
        xx += 2.0
    P["ground_raycast"] = ground
    spawn_ground = ground_at(cx, walker_y)
    gz = (spawn_ground.get("ground") or {}).get("z", 0.0)

    car_planned = {"x": chosen["car_waypoint"]["x"],
                   "y": chosen["car_waypoint"]["y"],
                   "z": chosen["car_waypoint"]["z"],
                   "yaw": chosen["car_waypoint"]["yaw"]}
    walker_planned = {"x": cx, "y": walker_y,
                      "z": round(gz + WALKER_ORIGIN_OFFSET, 10), "yaw": 90.0}
    P["planned"] = {"car": car_planned, "walker": walker_planned,
                    "walker_ground_z": gz,
                    "car_goal_x": car_goal_x, "walker_goal_y": walker_goal_y}

    settings = world.get_settings()
    settings.synchronous_mode = True
    settings.fixed_delta_seconds = 0.05
    world.apply_settings(settings)

    def tf(d):
        return carla.Transform(carla.Location(d["x"], d["y"], d["z"]),
                               carla.Rotation(pitch=0.0, roll=0.0,
                                              yaw=d["yaw"]))

    def snap(actor):
        t = actor.get_transform()
        v = actor.get_velocity()
        return {"x": t.location.x, "y": t.location.y, "z": t.location.z,
                "pitch": t.rotation.pitch, "roll": t.rotation.roll,
                "yaw": t.rotation.yaw,
                "speed": math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)}

    spawn = {"attempted": {"car": car_planned, "walker": walker_planned}}
    car = world.try_spawn_actor(bps.find("vehicle.audi.a2"), tf(car_planned))
    spawn["car_spawn_clear_exact"] = car is not None
    walker = world.try_spawn_actor(bps.find("walker.pedestrian.0022"),
                                   tf(walker_planned))
    spawn["walker_spawn_clear_exact"] = walker is not None
    if car is not None and walker is not None:
        samples = {"car": [], "walker": []}
        for tick in range(0, 121):
            world.tick()
            if tick % 10 == 0:
                samples["car"].append({"tick": tick, **snap(car)})
                samples["walker"].append({"tick": tick, **snap(walker)})

        def summarize(rows):
            zs = [r["z"] for r in rows]
            return {"samples": rows, "z_min": min(zs), "z_max": max(zs),
                    "z_range": round(max(zs) - min(zs), 4),
                    "max_abs_pitch": max(abs(r["pitch"]) for r in rows),
                    "max_abs_roll": max(abs(r["roll"]) for r in rows),
                    "max_speed": max(r["speed"] for r in rows),
                    "settled_tick120": rows[-1]}

        spawn["sustained_120_ticks"] = {"car": summarize(samples["car"]),
                                        "walker": summarize(samples["walker"])}
    P["exact_spawn"] = spawn

    # Settle probes at key points.
    settle_pts = [
        ("walker_spawn", cx, walker_y),
        ("south_sidewalk", cx, y_min - 1.0),
        ("south_road_edge", cx, y_min),
        ("stripe_centre", cx, cy),
        ("north_road_edge", cx, y_max),
        ("north_sidewalk", cx, y_max + 1.5),
        ("walker_goal", cx, walker_goal_y),
        ("stripe_west_edge_mid", cx - 1.5, cy),
        ("stripe_east_edge_mid", cx + 1.5, cy),
    ]
    probe_walker = world.try_spawn_actor(
        bps.find("walker.pedestrian.0022"),
        carla.Transform(carla.Location(cx, walker_y, gz + 1.0),
                        carla.Rotation(yaw=90.0)))
    settles = []
    if probe_walker is not None:
        for name, px, py in settle_pts:
            probe_walker.set_transform(carla.Transform(
                carla.Location(px, py, gz + 1.0), carla.Rotation(yaw=90.0)))
            for _ in range(10):
                world.tick()
            settles.append({"point": name, "x": px, "y": py,
                            **snap(probe_walker)})
        probe_walker.destroy()
    P["walker_settle_probes"] = settles

    # Walker control calibration: measure displacement for two input
    # directions, solve for the input that yields world +y motion.
    traversal = {}
    if walker is not None:
        def calibrate(dx, dy):
            walker.set_transform(tf(walker_planned))
            for _ in range(5):
                world.tick()
            start = snap(walker)
            ctrl = carla.WalkerControl(carla.Vector3D(dx, dy, 0.0), 1.0)
            for _ in range(10):
                walker.apply_control(ctrl)
                world.tick()
            end = snap(walker)
            return {"input": [dx, dy],
                    "disp": [round(end["x"] - start["x"], 4),
                             round(end["y"] - start["y"], 4)]}

        c1 = calibrate(1.0, 0.0)
        c2 = calibrate(0.0, 1.0)
        # displacement = M . input (per 10 ticks at speed 1.0)
        m00, m10 = c1["disp"][0], c1["disp"][1]
        m01, m11 = c2["disp"][0], c2["disp"][1]
        det = m00 * m11 - m01 * m10
        calib = {"probes": [c1, c2], "det": det}
        if abs(det) > 1e-9:
            # input yielding world +y unit displacement direction
            ix = (-m01) / det
            iy = (m00) / det
            norm = math.hypot(ix, iy)
            ix, iy = ix / norm, iy / norm
            step = math.hypot(m00 * ix + m01 * iy, m10 * ix + m11 * iy) / 10.0
            speed_param = round(0.07 / step, 4) if step > 0 else 1.4
            calib.update({"dir_for_plus_y": [round(ix, 4), round(iy, 4)],
                          "step_per_tick_at_speed1": round(step, 4),
                          "speed_param_for_1p4ms": speed_param})
            walker.set_transform(tf(walker_planned))
            for _ in range(5):
                world.tick()
            ctrl = carla.WalkerControl(carla.Vector3D(ix, iy, 0.0),
                                       speed_param)
            zs, max_dev, reached, ticks = [], 0.0, False, 0
            for ticks in range(1, 601):
                walker.apply_control(ctrl)
                world.tick()
                loc = walker.get_transform().location
                zs.append(loc.z)
                max_dev = max(max_dev, abs(loc.x - cx))
                if loc.y >= walker_goal_y:
                    reached = True
                    break
            traversal["walker"] = {
                "reached_goal": reached, "ticks": ticks,
                "z_min": min(zs), "z_max": max(zs),
                "max_x_deviation_m": round(max_dev, 3),
                "within_stripe": bool(max_dev <= 1.5),
                "end": snap(walker)}
        P["walker_calibration"] = calib
    if car is not None:
        ctrl = carla.VehicleControl(throttle=0.35, steer=0.0, brake=0.0)
        zs, reached, ticks = [], False, 0
        for ticks in range(1, 601):
            car.apply_control(ctrl)
            world.tick()
            loc = car.get_transform().location
            zs.append(loc.z)
            if loc.x >= car_goal_x:
                reached = True
                break
        car.apply_control(carla.VehicleControl(throttle=0.0, brake=1.0))
        traversal["car"] = {"reached_goal": reached, "ticks": ticks,
                            "z_min": min(zs), "z_max": max(zs),
                            "end": snap(car)}
    P["traversals"] = traversal
    if walker is not None:
        walker.destroy()
    if car is not None:
        car.destroy()

    # Config + OPG chain (same invocations as stage 1).
    cfg = {
        "map": "Town01",
        "road": {"crossing_x": cx, "center_y": cy,
                 "crossing_half_width": 1.5,
                 "half_width": chosen["half_width"]},
        "car": {"blueprint": "vehicle.audi.a2",
                "location": {"x": car_planned["x"], "y": car_planned["y"],
                             "z": car_planned["z"]},
                "yaw": car_planned["yaw"]},
        "walker": {"blueprint": "walker.pedestrian.0022",
                   "location": {"x": walker_planned["x"],
                                "y": walker_planned["y"],
                                "z": walker_planned["z"]},
                   "yaw": 90.0},
    }
    P["crosswalk_config"] = cfg
    P["crosswalk_sha256"] = hashlib.sha256(
        json.dumps(cfg, sort_keys=True).encode()).hexdigest()
    with open("/tmp/crosswalk.json", "w") as f:
        json.dump(cfg, f, indent=2)
    env = dict(os.environ, PYTHONPATH="/root")
    for name, cmd in [
        ("preflight_offline", "python3 -m opg.carla_preflight /tmp/crosswalk.json"),
        ("preflight_live", "python3 -m opg.carla_preflight /tmp/crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3"),
    ]:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=120, env=env)
        P["steps"][name] = {"exit": p.returncode, "stdout": p.stdout[-4000:],
                            "stderr": p.stderr[-1500:]}
    p = subprocess.run(
        f"python3 -m opg carla-plan /tmp/crosswalk.json --car-goal-x {car_goal_x} "
        f"--walker-goal-y {walker_goal_y} --ticks 120 --timeout 30",
        shell=True, capture_output=True, text=True, timeout=120, env=env)
    P["steps"]["carla_plan"] = {"exit": p.returncode,
                                "stdout": p.stdout[-4000:],
                                "stderr": p.stderr[-1500:]}
    if p.returncode == 0:
        try:
            plan = json.loads(p.stdout)
            P["plan"] = plan
            P["plan_digest"] = hashlib.sha256(
                json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            with open("/tmp/episode-plan.json", "w") as f:
                json.dump(plan, f)
            p2 = subprocess.run(
                "python3 -m opg carla-prepare /tmp/episode-plan.json "
                "--inspect-local --port 2000 --timeout 3",
                shell=True, capture_output=True, text=True, timeout=120,
                env=env)
            P["steps"]["carla_prepare"] = {"exit": p2.returncode,
                                           "stdout": p2.stdout[-4000:],
                                           "stderr": p2.stderr[-1500:]}
        except Exception as e:
            P["plan_error"] = f"{type(e).__name__}: {e}"

    settings = world.get_settings()
    settings.synchronous_mode = False
    settings.fixed_delta_seconds = None
    world.apply_settings(settings)
    back = world.get_settings()
    P["settings_restored"] = {"synchronous_mode": back.synchronous_mode,
                              "fixed_delta_seconds": back.fixed_delta_seconds}
    return P


# survey2_main entry point removed in T21 fix round 2 (Sol r2):
# survey2 is a superseded intermediate runner (its tarball/wheel gates
# were already fail-closed; extraction/install/nonroot exit
# gates added in fix round 3, Sol r3); the function remains for
# the record. The
# final runner is survey5_main.


# ---------------------------------------------------------------------------
# T21 fix round, run 3. Run 2 established every +x junction approach on
# Town01 is signal-controlled (nearest traffic light 5.7-8.6 m, stop
# waypoints 10.8-15.7 m), and its lowest-hit ground rule was wrong
# (cast_ray also reports sub-surface geometry; the walkable surface is
# the HIGHEST hit). Run 3: (A) fresh server + Town02 signal survey; if an
# unsignalized +x approach exists, full survey there. (B) otherwise
# restart the server, load Town01, and complete junction-54 evidence
# with corrected ground logic, per-point settle teleports, a guardrail
# obstruction grid, and grounded walker calibration + traversal.
# ---------------------------------------------------------------------------


@_modal_function(image=image, volumes={VOL: volume}, timeout=1500, gpu="T4",
              cpu=4.0, memory=16384)
def survey3():
    import os
    import socket
    import subprocess

    R = {"stage": "survey3", "steps": {}, "timings": {}}
    t_all = time.time()
    R["steps"]["env"] = _run("uname -srm; python3 --version; nvidia-smi | head -20")
    _run("mkdir -p /tmp/vkicd && printf '%s' "
         "'{\"file_format_version\":\"1.0.0\",\"ICD\":"
         "{\"library_path\":\"libGLX_nvidia.so.0\",\"api_version\":\"1.3.0\"}}' "
         "> /tmp/vkicd/nvidia_icd.json")
    icd = "/tmp/vkicd/nvidia_icd.json"
    R["steps"]["tarball_hash"] = _run(f"sha256sum {TARBALL}", timeout=600)
    if not _tarball_hash_ok(R["steps"]["tarball_hash"]):
        R["fatal"] = "tarball sha256 mismatch; refusing to extract"
        print(json.dumps(R, indent=2))
        return R
    local_dir = "/tmp/carla-local"
    R["steps"]["local_copy"] = _run(
        f"mkdir -p {local_dir} && tar -xzf {TARBALL} -C {local_dir} "
        "CarlaUE4 Engine CarlaUE4.sh VERSION PythonAPI && ls " + local_dir,
        timeout=1000)
    if R["steps"]["local_copy"]["exit"] != 0:
        R["fatal"] = "tarball extraction failed; refusing to install or launch"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["wheel_hash"] = _run(
        f"WHL={local_dir}/PythonAPI/carla/dist/{WHEEL_NAME}; "
        "test -f \"$WHL\" || { echo missing_wheel; exit 3; }; "
        f"echo \"{EXPECTED_WHEEL_SHA256}  $WHL\" | sha256sum -c -",
        timeout=300)
    if R["steps"]["wheel_hash"]["exit"] != 0:
        R["fatal"] = "wheel missing or hash mismatch; refusing to install"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["client_install"] = _run(
        f"python3 -m pip install -q {local_dir}/PythonAPI/carla/dist/{WHEEL_NAME} && "
        "python3 -c \"import carla; print('carla import ok')\"",
        timeout=600)
    if R["steps"]["client_install"]["exit"] != 0:
        R["fatal"] = "client install failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R
    # Fail-closed && chain (fix round 4, Sol r4): any mkdir/chown/
    # chmod/useradd failure exits nonzero and the gate below refuses
    # launch; the old semicolon form returned the final `id` status.
    R["steps"]["nonroot_setup"] = _run(_nonroot_setup_cmd(local_dir),
                                       timeout=900)
    if R["steps"]["nonroot_setup"]["exit"] != 0:
        R["fatal"] = "non-root server setup failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R

    env = dict(os.environ, HOME="/home/carla", XDG_RUNTIME_DIR="/tmp/xdg",
               VK_ICD_FILENAMES=icd)
    log_path = "/tmp/carla_server_survey3.log"
    log_f = open(log_path, "w")
    os.chmod(log_path, 0o666)

    def start_server():
        t0 = time.time()
        proc = subprocess.Popen(
            ["runuser", "-u", "carla", "--", "./CarlaUE4.sh", "-RenderOffScreen",
             "-nosound", "-carla-rpc-port=2000", "-quality-level=Low"],
            cwd=local_dir, stdout=log_f, stderr=subprocess.STDOUT, env=env)
        ok = False
        while time.time() - t0 < 300:
            if proc.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", 2000), timeout=2):
                    ok = True
                    break
            except OSError:
                time.sleep(5)
        return proc, ok, round(time.time() - t0, 1)

    def stop_server(proc):
        import signal as _signal

        try:
            proc.send_signal(_signal.SIGINT)
            rc = proc.wait(timeout=30)
            return ("sigint_clean" if rc == 0 else f"sigint_exit_{rc}"), rc
        except Exception:
            try:
                proc.terminate()
                return "terminate_after_sigint_timeout", proc.wait(timeout=30)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                return "kill_after_terminate_timeout", None

    proc, ok, wait_s = start_server()
    R["town02_server"] = {"port_open": ok, "wait_s": wait_s}
    if ok:
        try:
            R["town02"] = _survey3_map("Town02", full_if_unsignalized=True)
        except Exception as e:
            import traceback

            R["town02_error"] = f"{type(e).__name__}: {e}"
            R["town02_traceback"] = traceback.format_exc()[-4000:]
    R["town02_shutdown"] = stop_server(proc)
    time.sleep(5)

    if not (R.get("town02") or {}).get("surveyed_crossing"):
        proc, ok, wait_s = start_server()
        R["town01_server"] = {"port_open": ok, "wait_s": wait_s}
        if ok:
            try:
                R["town01_j54"] = _survey3_map("Town01", full_if_unsignalized=False,
                                               force_junction=54)
            except Exception as e:
                import traceback

                R["town01_error"] = f"{type(e).__name__}: {e}"
                R["town01_traceback"] = traceback.format_exc()[-4000:]
        R["town01_shutdown"] = stop_server(proc)
    log_f.close()
    R["steps"]["server_log_tail"] = _run(f"tail -40 {log_path}")
    R["timings"]["total_s"] = round(time.time() - t_all, 1)
    print(json.dumps(R, indent=2, default=str))
    return R


def _survey3_map(map_name, full_if_unsignalized, force_junction=None):
    import hashlib
    import math
    import os
    import subprocess

    import carla

    P = {"steps": {}, "map_requested": map_name}
    client = carla.Client("127.0.0.1", 2000)
    client.set_timeout(60.0)
    P["client_version"] = client.get_client_version()
    P["server_version"] = client.get_server_version()
    t0 = time.time()
    world = client.load_world(map_name)
    P["load_world_s"] = round(time.time() - t0, 2)
    cmap = world.get_map()
    P["map"] = cmap.name
    try:
        P["opendrive_sha256"] = hashlib.sha256(
            cmap.to_opendrive().encode()).hexdigest()
        P["crosswalk_polygon_count"] = len(cmap.get_crosswalks())
    except Exception as e:
        P["map_meta_error"] = f"{type(e).__name__}: {e}"
    bps = world.get_blueprint_library()

    def yaw_close(yaw, target=0.0, tol=20.0):
        return abs((yaw - target + 180.0) % 360.0 - 180.0) <= tol

    tls = []
    for a in world.get_actors().filter("traffic.traffic_light*"):
        loc = a.get_transform().location
        stops = []
        try:
            for w in a.get_stop_waypoints():
                stops.append({"x": w.transform.location.x,
                              "y": w.transform.location.y,
                              "road_id": w.road_id, "lane_id": w.lane_id})
        except Exception as e:
            stops = [{"error": f"{type(e).__name__}: {e}"}]
        tls.append({"x": loc.x, "y": loc.y, "stop_waypoints": stops})
    P["traffic_light_count"] = len(tls)

    def nearest_tl(x, y):
        best = None
        for tl in tls:
            d = math.hypot(tl["x"] - x, tl["y"] - y)
            if best is None or d < best:
                best = d
        return best

    def nearest_stop_wp(x, y):
        best = None
        for tl in tls:
            for s in tl["stop_waypoints"]:
                if "x" not in s:
                    continue
                d = math.hypot(s["x"] - x, s["y"] - y)
                if best is None or d < best:
                    best = d
        return best

    wps = cmap.generate_waypoints(2.0)
    candidates = []
    for wp in wps:
        if wp.is_junction or not yaw_close(wp.transform.rotation.yaw):
            continue
        nxt = wp.next(2.0)
        if not (nxt and nxt[0].is_junction):
            continue
        prev = wp.previous(12.0)
        if not prev:
            continue
        car_wp = prev[0]
        if car_wp.is_junction or not yaw_close(car_wp.transform.rotation.yaw):
            continue
        entry = nxt[0]
        crossing_x = entry.transform.location.x + 1.5
        yc = wp.transform.location.y
        ys = []
        y = yc - 20.0
        while y <= yc + 20.0:
            hit = cmap.get_waypoint(
                carla.Location(x=crossing_x, y=y, z=wp.transform.location.z),
                project_to_road=False, lane_type=carla.LaneType.Driving)
            if hit is not None:
                ys.append(y)
            y += 0.5
        if not ys:
            continue
        y_min, y_max = min(ys), max(ys)
        walker_y = y_min - 2.0
        walker_loc = carla.Location(x=crossing_x, y=walker_y,
                                    z=wp.transform.location.z + 0.5)
        if cmap.get_waypoint(walker_loc, project_to_road=False,
                             lane_type=carla.LaneType.Driving) is not None:
            continue
        center_y = (y_min + y_max) / 2.0
        ntl = nearest_tl(crossing_x, center_y)
        nstop = nearest_stop_wp(crossing_x, center_y)
        candidates.append({
            "junction_id": entry.junction_id,
            "road_id": wp.road_id, "lane_id": wp.lane_id,
            "lane_width": wp.lane_width,
            "approach_yaw": wp.transform.rotation.yaw,
            "crossing_x": crossing_x, "center_y": center_y,
            "road_y_range": [y_min, y_max],
            "half_width": (y_max - y_min) / 2.0,
            "car_waypoint": {"x": car_wp.transform.location.x,
                             "y": car_wp.transform.location.y,
                             "z": car_wp.transform.location.z,
                             "yaw": car_wp.transform.rotation.yaw,
                             "road_id": car_wp.road_id,
                             "lane_id": car_wp.lane_id},
            "walker_y": walker_y,
            "nearest_tl_m": round(ntl, 2) if ntl is not None else None,
            "nearest_stop_wp_m": round(nstop, 2) if nstop is not None else None,
            "unsignalized": bool((ntl is None or ntl > 30.0)
                                 and (nstop is None or nstop > 25.0)),
        })
    P["candidates"] = candidates
    if force_junction is not None:
        chosen = next((c for c in candidates
                       if c["junction_id"] == force_junction), None)
    elif full_if_unsignalized:
        chosen = next((c for c in candidates if c["unsignalized"]), None)
    else:
        chosen = None
    if chosen is None:
        P["surveyed_crossing"] = False
        P["note"] = "no unsignalized +x approach on this map"
        return P
    P["chosen"] = chosen
    cx, cy = chosen["crossing_x"], chosen["center_y"]
    y_min, y_max = chosen["road_y_range"]
    walker_y = chosen["walker_y"]
    car_goal_x = cx + 1.5 + 10.0
    walker_goal_y = cy + chosen["half_width"] + 5.0

    # Ground = HIGHEST cast_ray hit (walkable surface); lower hits are
    # sub-surface geometry and are recorded but never used as ground.
    def ground_at(x, y):
        try:
            hits = world.cast_ray(carla.Location(x, y, 5.0),
                                  carla.Location(x, y, -5.0))
        except Exception as e:
            return {"x": x, "y": y, "error": f"{type(e).__name__}: {e}"}
        if not hits:
            return {"x": x, "y": y, "ground": None}
        pts = [{"z": round(h.location.z, 4), "label": str(h.label)}
               for h in hits]
        ground = max(pts, key=lambda p: p["z"])
        return {"x": x, "y": y, "ground": ground,
                "subsurface": [p for p in pts if p["z"] < ground["z"] - 0.3]}

    ground = {"centreline": [], "stripe_edges": [], "car_corridor": [],
              "guardrail_grid": []}
    y = walker_y
    while y <= walker_goal_y + 1e-9:
        ground["centreline"].append(ground_at(cx, round(y, 4)))
        y += 0.5
    for dx in (-1.5, 1.5):
        yy = walker_y
        while yy <= walker_goal_y + 1e-9:
            ground["stripe_edges"].append(ground_at(cx + dx, round(yy, 4)))
            yy += 1.0
    xx = chosen["car_waypoint"]["x"]
    while xx <= car_goal_x + 1e-9:
        ground["car_corridor"].append(
            ground_at(round(xx, 4), chosen["car_waypoint"]["y"]))
        xx += 2.0
    # Guardrail/obstruction grid across the south approach band.
    gx = cx - 1.5
    while gx <= cx + 1.5 + 1e-9:
        gy = y_min - 2.5
        while gy <= y_min + 0.5 + 1e-9:
            g = ground_at(round(gx, 4), round(gy, 4))
            if (g.get("ground") or {}).get("label") == "GuardRail":
                ground["guardrail_grid"].append(g)
            gy += 0.25
        gx += 0.5
    P["ground_raycast"] = ground
    spawn_ground = ground_at(cx, walker_y)
    gz = (spawn_ground.get("ground") or {}).get("z", 0.0)

    car_planned = {"x": chosen["car_waypoint"]["x"],
                   "y": chosen["car_waypoint"]["y"],
                   "z": chosen["car_waypoint"]["z"],
                   "yaw": chosen["car_waypoint"]["yaw"]}
    walker_planned = {"x": cx, "y": walker_y,
                      "z": round(gz + WALKER_ORIGIN_OFFSET, 10), "yaw": 90.0}
    P["planned"] = {"car": car_planned, "walker": walker_planned,
                    "walker_ground_z": gz,
                    "car_goal_x": car_goal_x, "walker_goal_y": walker_goal_y}

    settings = world.get_settings()
    settings.synchronous_mode = True
    settings.fixed_delta_seconds = 0.05
    world.apply_settings(settings)

    def tf(d):
        return carla.Transform(carla.Location(d["x"], d["y"], d["z"]),
                               carla.Rotation(pitch=0.0, roll=0.0,
                                              yaw=d["yaw"]))

    def snap(actor):
        t = actor.get_transform()
        v = actor.get_velocity()
        return {"x": t.location.x, "y": t.location.y, "z": t.location.z,
                "pitch": t.rotation.pitch, "roll": t.rotation.roll,
                "yaw": t.rotation.yaw,
                "speed": math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)}

    spawn = {"attempted": {"car": car_planned, "walker": walker_planned}}
    car = world.try_spawn_actor(bps.find("vehicle.audi.a2"), tf(car_planned))
    spawn["car_spawn_clear_exact"] = car is not None
    walker = world.try_spawn_actor(bps.find("walker.pedestrian.0022"),
                                   tf(walker_planned))
    spawn["walker_spawn_clear_exact"] = walker is not None
    if car is not None and walker is not None:
        samples = {"car": [], "walker": []}
        for tick in range(0, 121):
            world.tick()
            if tick % 10 == 0:
                samples["car"].append({"tick": tick, **snap(car)})
                samples["walker"].append({"tick": tick, **snap(walker)})

        def summarize(rows):
            zs = [r["z"] for r in rows]
            return {"samples": rows, "z_min": min(zs), "z_max": max(zs),
                    "z_range": round(max(zs) - min(zs), 4),
                    "max_abs_pitch": max(abs(r["pitch"]) for r in rows),
                    "max_abs_roll": max(abs(r["roll"]) for r in rows),
                    "max_speed": max(r["speed"] for r in rows),
                    "settled_tick120": rows[-1]}

        spawn["sustained_120_ticks"] = {"car": summarize(samples["car"]),
                                        "walker": summarize(samples["walker"])}
    P["exact_spawn"] = spawn

    settle_pts = [
        ("walker_spawn", cx, walker_y),
        ("south_sidewalk", cx, y_min - 1.0),
        ("south_road_edge", cx, y_min),
        ("stripe_centre", cx, cy),
        ("north_road_edge", cx, y_max),
        ("north_sidewalk", cx, y_max + 1.5),
        ("walker_goal", cx, walker_goal_y),
        ("stripe_west_edge_mid", cx - 1.5, cy),
        ("stripe_east_edge_mid", cx + 1.5, cy),
    ]
    probe_walker = world.try_spawn_actor(
        bps.find("walker.pedestrian.0022"),
        carla.Transform(carla.Location(cx, walker_y, gz + 1.0),
                        carla.Rotation(yaw=90.0)))
    settles = []
    if probe_walker is not None:
        for name, px, py in settle_pts:
            pg = ground_at(px, py)
            pz = (pg.get("ground") or {}).get("z", 0.0)
            probe_walker.set_transform(carla.Transform(
                carla.Location(px, py, pz + 1.0), carla.Rotation(yaw=90.0)))
            for _ in range(10):
                world.tick()
            settles.append({"point": name, "x": px, "y": py,
                            "raycast_ground_z": pz, **snap(probe_walker)})
        probe_walker.destroy()
    P["walker_settle_probes"] = settles

    traversal = {}
    if walker is not None:
        def grounded():
            s = snap(walker)
            return abs(s["z"] - walker_planned["z"]) < 0.5 and s["speed"] < 1.0

        def calibrate(dx, dy):
            walker.set_transform(tf(walker_planned))
            for _ in range(10):
                world.tick()
            start = snap(walker)
            ctrl = carla.WalkerControl(carla.Vector3D(dx, dy, 0.0), 1.0)
            for _ in range(10):
                walker.apply_control(ctrl)
                world.tick()
            end = snap(walker)
            return {"input": [dx, dy], "start_z": start["z"],
                    "disp": [round(end["x"] - start["x"], 4),
                             round(end["y"] - start["y"], 4)]}

        calib = {"grounded_before": grounded()}
        if calib["grounded_before"]:
            c1 = calibrate(1.0, 0.0)
            c2 = calibrate(0.0, 1.0)
            m00, m10 = c1["disp"][0], c1["disp"][1]
            m01, m11 = c2["disp"][0], c2["disp"][1]
            det = m00 * m11 - m01 * m10
            calib.update({"probes": [c1, c2], "det": det})
            if abs(det) > 1e-6:
                ix = (-m01) / det
                iy = (m00) / det
                norm = math.hypot(ix, iy)
                ix, iy = ix / norm, iy / norm
                step = math.hypot(m00 * ix + m01 * iy,
                                  m10 * ix + m11 * iy) / 10.0
                speed_param = round(0.07 / step, 4) if step > 0 else 1.4
                calib.update({"dir_for_plus_y": [round(ix, 4), round(iy, 4)],
                              "step_per_tick_at_speed1": round(step, 4),
                              "speed_param_for_1p4ms": speed_param})
                walker.set_transform(tf(walker_planned))
                for _ in range(10):
                    world.tick()
                ctrl = carla.WalkerControl(carla.Vector3D(ix, iy, 0.0),
                                           speed_param)
                zs, max_dev, reached, ticks = [], 0.0, False, 0
                for ticks in range(1, 601):
                    walker.apply_control(ctrl)
                    world.tick()
                    loc = walker.get_transform().location
                    zs.append(loc.z)
                    max_dev = max(max_dev, abs(loc.x - cx))
                    if loc.y >= walker_goal_y:
                        reached = True
                        break
                traversal["walker"] = {
                    "reached_goal": reached, "ticks": ticks,
                    "z_min": min(zs), "z_max": max(zs),
                    "max_x_deviation_m": round(max_dev, 3),
                    "within_stripe": bool(max_dev <= 1.5),
                    "end": snap(walker)}
        P["walker_calibration"] = calib
    if car is not None:
        ctrl = carla.VehicleControl(throttle=0.35, steer=0.0, brake=0.0)
        zs, reached, ticks = [], False, 0
        for ticks in range(1, 601):
            car.apply_control(ctrl)
            world.tick()
            loc = car.get_transform().location
            zs.append(loc.z)
            if loc.x >= car_goal_x:
                reached = True
                break
        car.apply_control(carla.VehicleControl(throttle=0.0, brake=1.0))
        traversal["car"] = {"reached_goal": reached, "ticks": ticks,
                            "z_min": min(zs), "z_max": max(zs),
                            "end": snap(car)}
    P["traversals"] = traversal
    if walker is not None:
        walker.destroy()
    if car is not None:
        car.destroy()

    cfg = {
        "map": map_name,
        "road": {"crossing_x": cx, "center_y": cy,
                 "crossing_half_width": 1.5,
                 "half_width": chosen["half_width"]},
        "car": {"blueprint": "vehicle.audi.a2",
                "location": {"x": car_planned["x"], "y": car_planned["y"],
                             "z": car_planned["z"]},
                "yaw": car_planned["yaw"]},
        "walker": {"blueprint": "walker.pedestrian.0022",
                   "location": {"x": walker_planned["x"],
                                "y": walker_planned["y"],
                                "z": walker_planned["z"]},
                   "yaw": 90.0},
    }
    P["crosswalk_config"] = cfg
    P["crosswalk_sha256"] = hashlib.sha256(
        json.dumps(cfg, sort_keys=True).encode()).hexdigest()
    with open("/tmp/crosswalk.json", "w") as f:
        json.dump(cfg, f, indent=2)
    env = dict(os.environ, PYTHONPATH="/root")
    for name, cmd in [
        ("preflight_offline", "python3 -m opg.carla_preflight /tmp/crosswalk.json"),
        ("preflight_live", "python3 -m opg.carla_preflight /tmp/crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3"),
    ]:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=120, env=env)
        P["steps"][name] = {"exit": p.returncode, "stdout": p.stdout[-4000:],
                            "stderr": p.stderr[-1500:]}
    p = subprocess.run(
        f"python3 -m opg carla-plan /tmp/crosswalk.json --car-goal-x {car_goal_x} "
        f"--walker-goal-y {walker_goal_y} --ticks 120 --timeout 30",
        shell=True, capture_output=True, text=True, timeout=120, env=env)
    P["steps"]["carla_plan"] = {"exit": p.returncode,
                                "stdout": p.stdout[-4000:],
                                "stderr": p.stderr[-1500:]}
    if p.returncode == 0:
        try:
            plan = json.loads(p.stdout)
            P["plan"] = plan
            P["plan_digest"] = hashlib.sha256(
                json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            with open("/tmp/episode-plan.json", "w") as f:
                json.dump(plan, f)
            p2 = subprocess.run(
                "python3 -m opg carla-prepare /tmp/episode-plan.json "
                "--inspect-local --port 2000 --timeout 3",
                shell=True, capture_output=True, text=True, timeout=120,
                env=env)
            P["steps"]["carla_prepare"] = {"exit": p2.returncode,
                                           "stdout": p2.stdout[-4000:],
                                           "stderr": p2.stderr[-1500:]}
        except Exception as e:
            P["plan_error"] = f"{type(e).__name__}: {e}"

    settings = world.get_settings()
    settings.synchronous_mode = False
    settings.fixed_delta_seconds = None
    world.apply_settings(settings)
    back = world.get_settings()
    P["settings_restored"] = {"synchronous_mode": back.synchronous_mode,
                              "fixed_delta_seconds": back.fixed_delta_seconds}
    P["surveyed_crossing"] = True
    return P


# survey3_main entry point removed in T21 fix round 2 (Sol r2):
# survey3 is a superseded intermediate runner (its tarball/wheel gates
# were already fail-closed; extraction/install/nonroot exit
# gates added in fix round 3, Sol r3); the function remains for
# the record. The
# final runner is survey5_main.

# ---------------------------------------------------------------------------
# T21 fix round, run 4. Runs 2-3 established every +x JUNCTION approach
# on Town01 and Town02 is signal-controlled. Run 4 scans Town01 for a
# genuinely unsignalized MID-BLOCK +x crossing (straight non-junction
# lane, no traffic light within 30 m, no stop waypoint within 25 m,
# sidewalk ground on both sides); if none qualifies, it completes the
# junction-54 evidence with corrected ground logic and grounded walker
# calibration. Single fresh server (run 3's restart raced teardown).
# ---------------------------------------------------------------------------


@_modal_function(image=image, volumes={VOL: volume}, timeout=1500, gpu="T4",
              cpu=4.0, memory=16384)
def survey4():
    import os
    import socket
    import subprocess

    R = {"stage": "survey4", "steps": {}, "timings": {}}
    t_all = time.time()
    R["steps"]["env"] = _run("uname -srm; python3 --version; nvidia-smi | head -20")
    _run("mkdir -p /tmp/vkicd && printf '%s' "
         "'{\"file_format_version\":\"1.0.0\",\"ICD\":"
         "{\"library_path\":\"libGLX_nvidia.so.0\",\"api_version\":\"1.3.0\"}}' "
         "> /tmp/vkicd/nvidia_icd.json")
    icd = "/tmp/vkicd/nvidia_icd.json"
    R["steps"]["tarball_hash"] = _run(f"sha256sum {TARBALL}", timeout=600)
    if not _tarball_hash_ok(R["steps"]["tarball_hash"]):
        R["fatal"] = "tarball sha256 mismatch; refusing to extract"
        print(json.dumps(R, indent=2))
        return R
    local_dir = "/tmp/carla-local"
    R["steps"]["local_copy"] = _run(
        f"mkdir -p {local_dir} && tar -xzf {TARBALL} -C {local_dir} "
        "CarlaUE4 Engine CarlaUE4.sh VERSION PythonAPI && ls " + local_dir,
        timeout=1000)
    if R["steps"]["local_copy"]["exit"] != 0:
        R["fatal"] = "tarball extraction failed; refusing to install or launch"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["wheel_hash"] = _run(
        f"WHL={local_dir}/PythonAPI/carla/dist/{WHEEL_NAME}; "
        "test -f \"$WHL\" || { echo missing_wheel; exit 3; }; "
        f"echo \"{EXPECTED_WHEEL_SHA256}  $WHL\" | sha256sum -c -",
        timeout=300)
    if R["steps"]["wheel_hash"]["exit"] != 0:
        R["fatal"] = "wheel missing or hash mismatch; refusing to install"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["client_install"] = _run(
        f"python3 -m pip install -q {local_dir}/PythonAPI/carla/dist/{WHEEL_NAME} && "
        "python3 -c \"import carla; print('carla import ok')\"",
        timeout=600)
    if R["steps"]["client_install"]["exit"] != 0:
        R["fatal"] = "client install failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R
    # Fail-closed && chain (fix round 4, Sol r4): any mkdir/chown/
    # chmod/useradd failure exits nonzero and the gate below refuses
    # launch; the old semicolon form returned the final `id` status.
    R["steps"]["nonroot_setup"] = _run(_nonroot_setup_cmd(local_dir),
                                       timeout=900)
    if R["steps"]["nonroot_setup"]["exit"] != 0:
        R["fatal"] = "non-root server setup failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R
    log_path = "/tmp/carla_server_survey4.log"
    log_f = open(log_path, "w")
    os.chmod(log_path, 0o666)
    env = dict(os.environ, HOME="/home/carla", XDG_RUNTIME_DIR="/tmp/xdg",
               VK_ICD_FILENAMES=icd)
    t0 = time.time()
    proc = subprocess.Popen(
        ["runuser", "-u", "carla", "--", "./CarlaUE4.sh", "-RenderOffScreen",
         "-nosound", "-carla-rpc-port=2000", "-quality-level=Low"],
        cwd=local_dir, stdout=log_f, stderr=subprocess.STDOUT, env=env)
    port_open = False
    while time.time() - t0 < 300:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", 2000), timeout=2):
                port_open = True
                break
        except OSError:
            time.sleep(5)
    R["timings"]["server_port_wait_s"] = round(time.time() - t0, 1)
    R["server_port_open"] = port_open
    if port_open:
        try:
            R["probe"] = _survey4_client(R)
        except Exception as e:
            import traceback

            R["probe_error"] = f"{type(e).__name__}: {e}"
            R["probe_traceback"] = traceback.format_exc()[-4000:]
    import signal as _signal

    try:
        proc.send_signal(_signal.SIGINT)
        _rc = proc.wait(timeout=30)
        R["shutdown_returncode"] = _rc
        R["shutdown"] = "sigint_clean" if _rc == 0 else f"sigint_exit_{_rc}"
    except Exception:
        try:
            proc.terminate()
            R["shutdown_returncode"] = proc.wait(timeout=30)
            R["shutdown"] = "terminate_after_sigint_timeout"
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            R["shutdown"] = "kill_after_terminate_timeout"
    log_f.close()
    R["steps"]["server_log_tail"] = _run(f"tail -40 {log_path}")
    R["timings"]["total_s"] = round(time.time() - t_all, 1)
    print(json.dumps(R, indent=2, default=str))
    return R


def _survey4_client(R):
    import hashlib
    import math
    import os
    import subprocess

    import carla

    P = {"steps": {}}
    R["probe"] = P
    client = carla.Client("127.0.0.1", 2000)
    client.set_timeout(60.0)
    P["client_version"] = client.get_client_version()
    P["server_version"] = client.get_server_version()
    t0 = time.time()
    world = client.load_world("Town01")
    P["load_world_s"] = round(time.time() - t0, 2)
    cmap = world.get_map()
    P["map"] = cmap.name
    P["opendrive_sha256"] = hashlib.sha256(cmap.to_opendrive().encode()).hexdigest()
    P["crosswalk_polygon_count"] = len(cmap.get_crosswalks())
    bps = world.get_blueprint_library()

    def yaw_close(yaw, target=0.0, tol=20.0):
        return abs((yaw - target + 180.0) % 360.0 - 180.0) <= tol

    tls = []
    for a in world.get_actors().filter("traffic.traffic_light*"):
        loc = a.get_transform().location
        stops = []
        try:
            for w in a.get_stop_waypoints():
                stops.append({"x": w.transform.location.x,
                              "y": w.transform.location.y,
                              "road_id": w.road_id, "lane_id": w.lane_id})
        except Exception as e:
            stops = [{"error": f"{type(e).__name__}: {e}"}]
        tls.append({"x": loc.x, "y": loc.y, "stop_waypoints": stops})
    P["traffic_light_count"] = len(tls)

    def nearest_tl(x, y):
        best = None
        for tl in tls:
            d = math.hypot(tl["x"] - x, tl["y"] - y)
            if best is None or d < best:
                best = d
        return best

    def nearest_stop_wp(x, y):
        best = None
        for tl in tls:
            for s in tl["stop_waypoints"]:
                if "x" not in s:
                    continue
                d = math.hypot(s["x"] - x, s["y"] - y)
                if best is None or d < best:
                    best = d
        return best

    def ground_label(x, y):
        try:
            hits = world.cast_ray(carla.Location(x, y, 5.0),
                                  carla.Location(x, y, -5.0))
        except Exception:
            return None, None
        if not hits:
            return None, None
        h = max(hits, key=lambda p: p.location.z)
        return round(h.location.z, 4), str(h.label)

    # Mid-block scan: straight +x non-junction lane stretches far from
    # any signal, with sidewalk ground on both sides of the road.
    wps = cmap.generate_waypoints(2.0)
    midblock = []
    seen = set()
    for wp in wps:
        if wp.is_junction or not yaw_close(wp.transform.rotation.yaw):
            continue
        key = (wp.road_id, wp.lane_id)
        if key in seen:
            continue
        nxt = wp.next(25.0)
        prv = wp.previous(20.0)
        if not nxt or not prv:
            continue
        if nxt[0].is_junction or prv[0].is_junction:
            continue
        if nxt[0].road_id != wp.road_id or prv[0].road_id != wp.road_id:
            continue
        crossing_x = wp.transform.location.x
        yc = wp.transform.location.y
        ntl = nearest_tl(crossing_x, yc)
        nstop = nearest_stop_wp(crossing_x, yc)
        if ntl is not None and ntl <= 30.0:
            continue
        if nstop is not None and nstop <= 25.0:
            continue
        ys = []
        y = yc - 20.0
        while y <= yc + 20.0:
            hit = cmap.get_waypoint(
                carla.Location(x=crossing_x, y=y, z=wp.transform.location.z),
                project_to_road=False, lane_type=carla.LaneType.Driving)
            if hit is not None:
                ys.append(y)
            y += 0.5
        if not ys:
            continue
        y_min, y_max = min(ys), max(ys)
        walker_y = y_min - 2.0
        walker_loc = carla.Location(x=crossing_x, y=walker_y,
                                    z=wp.transform.location.z + 0.5)
        if cmap.get_waypoint(walker_loc, project_to_road=False,
                             lane_type=carla.LaneType.Driving) is not None:
            continue
        gz_s, lab_s = ground_label(crossing_x, walker_y)
        gz_n, lab_n = ground_label(crossing_x, y_max + 2.0)
        seen.add(key)
        midblock.append({
            "kind": "midblock", "junction_id": None,
            "road_id": wp.road_id, "lane_id": wp.lane_id,
            "lane_width": wp.lane_width,
            "approach_yaw": wp.transform.rotation.yaw,
            "crossing_x": crossing_x, "center_y": (y_min + y_max) / 2.0,
            "road_y_range": [y_min, y_max],
            "half_width": (y_max - y_min) / 2.0,
            "car_waypoint": {"x": prv[0].transform.location.x,
                             "y": prv[0].transform.location.y,
                             "z": prv[0].transform.location.z,
                             "yaw": prv[0].transform.rotation.yaw,
                             "road_id": prv[0].road_id,
                             "lane_id": prv[0].lane_id},
            "walker_y": walker_y,
            "nearest_tl_m": round(ntl, 2) if ntl is not None else None,
            "nearest_stop_wp_m": round(nstop, 2) if nstop is not None else None,
            "unsignalized": True,
            "south_ground": {"z": gz_s, "label": lab_s},
            "north_ground": {"z": gz_n, "label": lab_n},
            "sidewalks_both_sides": bool(lab_s == "Sidewalks" and lab_n == "Sidewalks"),
        })
    P["midblock_candidates"] = midblock
    chosen = next((c for c in midblock if c["sidewalks_both_sides"]), None)
    if chosen is None:
        chosen = midblock[0] if midblock else None
    if chosen is None:
        # Fallback: junction 54 (signal-controlled; recorded as such).
        for wp in wps:
            if wp.is_junction or not yaw_close(wp.transform.rotation.yaw):
                continue
            nxt = wp.next(2.0)
            if not (nxt and nxt[0].is_junction and nxt[0].junction_id == 54):
                continue
            prv = wp.previous(12.0)
            if not prv:
                continue
            entry = nxt[0]
            crossing_x = entry.transform.location.x + 1.5
            yc = wp.transform.location.y
            ys = []
            y = yc - 20.0
            while y <= yc + 20.0:
                hit = cmap.get_waypoint(
                    carla.Location(x=crossing_x, y=y, z=wp.transform.location.z),
                    project_to_road=False, lane_type=carla.LaneType.Driving)
                if hit is not None:
                    ys.append(y)
                y += 0.5
            y_min, y_max = min(ys), max(ys)
            chosen = {
                "kind": "junction54_fallback", "junction_id": 54,
                "road_id": wp.road_id, "lane_id": wp.lane_id,
                "lane_width": wp.lane_width,
                "approach_yaw": wp.transform.rotation.yaw,
                "crossing_x": crossing_x, "center_y": (y_min + y_max) / 2.0,
                "road_y_range": [y_min, y_max],
                "half_width": (y_max - y_min) / 2.0,
                "car_waypoint": {"x": prv[0].transform.location.x,
                                 "y": prv[0].transform.location.y,
                                 "z": prv[0].transform.location.z,
                                 "yaw": prv[0].transform.rotation.yaw,
                                 "road_id": prv[0].road_id,
                                 "lane_id": prv[0].lane_id},
                "walker_y": y_min - 2.0,
                "nearest_tl_m": round(nearest_tl(crossing_x, (y_min + y_max) / 2.0), 2),
                "nearest_stop_wp_m": round(nearest_stop_wp(crossing_x, (y_min + y_max) / 2.0), 2),
                "unsignalized": False,
            }
            break
    P["chosen"] = chosen
    map_name = "Town01"
    cx, cy = chosen["crossing_x"], chosen["center_y"]
    y_min, y_max = chosen["road_y_range"]
    walker_y = chosen["walker_y"]
    car_goal_x = cx + 1.5 + 10.0
    walker_goal_y = cy + chosen["half_width"] + 5.0

    # Ground = HIGHEST cast_ray hit (walkable surface); lower hits are
    # sub-surface geometry and are recorded but never used as ground.
    def ground_at(x, y):
        try:
            hits = world.cast_ray(carla.Location(x, y, 5.0),
                                  carla.Location(x, y, -5.0))
        except Exception as e:
            return {"x": x, "y": y, "error": f"{type(e).__name__}: {e}"}
        if not hits:
            return {"x": x, "y": y, "ground": None}
        pts = [{"z": round(h.location.z, 4), "label": str(h.label)}
               for h in hits]
        ground = max(pts, key=lambda p: p["z"])
        return {"x": x, "y": y, "ground": ground,
                "subsurface": [p for p in pts if p["z"] < ground["z"] - 0.3]}

    ground = {"centreline": [], "stripe_edges": [], "car_corridor": [],
              "guardrail_grid": []}
    y = walker_y
    while y <= walker_goal_y + 1e-9:
        ground["centreline"].append(ground_at(cx, round(y, 4)))
        y += 0.5
    for dx in (-1.5, 1.5):
        yy = walker_y
        while yy <= walker_goal_y + 1e-9:
            ground["stripe_edges"].append(ground_at(cx + dx, round(yy, 4)))
            yy += 1.0
    xx = chosen["car_waypoint"]["x"]
    while xx <= car_goal_x + 1e-9:
        ground["car_corridor"].append(
            ground_at(round(xx, 4), chosen["car_waypoint"]["y"]))
        xx += 2.0
    # Guardrail/obstruction grid across the south approach band.
    gx = cx - 1.5
    while gx <= cx + 1.5 + 1e-9:
        gy = y_min - 2.5
        while gy <= y_min + 0.5 + 1e-9:
            g = ground_at(round(gx, 4), round(gy, 4))
            if (g.get("ground") or {}).get("label") == "GuardRail":
                ground["guardrail_grid"].append(g)
            gy += 0.25
        gx += 0.5
    P["ground_raycast"] = ground
    spawn_ground = ground_at(cx, walker_y)
    gz = (spawn_ground.get("ground") or {}).get("z", 0.0)

    car_planned = {"x": chosen["car_waypoint"]["x"],
                   "y": chosen["car_waypoint"]["y"],
                   "z": chosen["car_waypoint"]["z"],
                   "yaw": chosen["car_waypoint"]["yaw"]}
    walker_planned = {"x": cx, "y": walker_y,
                      "z": round(gz + WALKER_ORIGIN_OFFSET, 10), "yaw": 90.0}
    P["planned"] = {"car": car_planned, "walker": walker_planned,
                    "walker_ground_z": gz,
                    "car_goal_x": car_goal_x, "walker_goal_y": walker_goal_y}

    settings = world.get_settings()
    settings.synchronous_mode = True
    settings.fixed_delta_seconds = 0.05
    world.apply_settings(settings)

    def tf(d):
        return carla.Transform(carla.Location(d["x"], d["y"], d["z"]),
                               carla.Rotation(pitch=0.0, roll=0.0,
                                              yaw=d["yaw"]))

    def snap(actor):
        t = actor.get_transform()
        v = actor.get_velocity()
        return {"x": t.location.x, "y": t.location.y, "z": t.location.z,
                "pitch": t.rotation.pitch, "roll": t.rotation.roll,
                "yaw": t.rotation.yaw,
                "speed": math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)}

    spawn = {"attempted": {"car": car_planned, "walker": walker_planned}}
    car = world.try_spawn_actor(bps.find("vehicle.audi.a2"), tf(car_planned))
    spawn["car_spawn_clear_exact"] = car is not None
    walker = world.try_spawn_actor(bps.find("walker.pedestrian.0022"),
                                   tf(walker_planned))
    spawn["walker_spawn_clear_exact"] = walker is not None
    if car is not None and walker is not None:
        samples = {"car": [], "walker": []}
        for tick in range(0, 121):
            world.tick()
            if tick % 10 == 0:
                samples["car"].append({"tick": tick, **snap(car)})
                samples["walker"].append({"tick": tick, **snap(walker)})

        def summarize(rows):
            zs = [r["z"] for r in rows]
            return {"samples": rows, "z_min": min(zs), "z_max": max(zs),
                    "z_range": round(max(zs) - min(zs), 4),
                    "max_abs_pitch": max(abs(r["pitch"]) for r in rows),
                    "max_abs_roll": max(abs(r["roll"]) for r in rows),
                    "max_speed": max(r["speed"] for r in rows),
                    "settled_tick120": rows[-1]}

        spawn["sustained_120_ticks"] = {"car": summarize(samples["car"]),
                                        "walker": summarize(samples["walker"])}
    P["exact_spawn"] = spawn

    settle_pts = [
        ("walker_spawn", cx, walker_y),
        ("south_sidewalk", cx, y_min - 1.0),
        ("south_road_edge", cx, y_min),
        ("stripe_centre", cx, cy),
        ("north_road_edge", cx, y_max),
        ("north_sidewalk", cx, y_max + 1.5),
        ("walker_goal", cx, walker_goal_y),
        ("stripe_west_edge_mid", cx - 1.5, cy),
        ("stripe_east_edge_mid", cx + 1.5, cy),
    ]
    probe_walker = world.try_spawn_actor(
        bps.find("walker.pedestrian.0022"),
        carla.Transform(carla.Location(cx, walker_y, gz + 1.0),
                        carla.Rotation(yaw=90.0)))
    settles = []
    if probe_walker is not None:
        for name, px, py in settle_pts:
            pg = ground_at(px, py)
            pz = (pg.get("ground") or {}).get("z", 0.0)
            probe_walker.set_transform(carla.Transform(
                carla.Location(px, py, pz + 1.0), carla.Rotation(yaw=90.0)))
            for _ in range(10):
                world.tick()
            settles.append({"point": name, "x": px, "y": py,
                            "raycast_ground_z": pz, **snap(probe_walker)})
        probe_walker.destroy()
    P["walker_settle_probes"] = settles

    traversal = {}
    if walker is not None:
        def grounded():
            s = snap(walker)
            return abs(s["z"] - walker_planned["z"]) < 0.5 and s["speed"] < 1.0

        def calibrate(dx, dy):
            walker.set_transform(tf(walker_planned))
            for _ in range(10):
                world.tick()
            start = snap(walker)
            ctrl = carla.WalkerControl(carla.Vector3D(dx, dy, 0.0), 1.0)
            for _ in range(10):
                walker.apply_control(ctrl)
                world.tick()
            end = snap(walker)
            return {"input": [dx, dy], "start_z": start["z"],
                    "disp": [round(end["x"] - start["x"], 4),
                             round(end["y"] - start["y"], 4)]}

        calib = {"grounded_before": grounded()}
        if calib["grounded_before"]:
            c1 = calibrate(1.0, 0.0)
            c2 = calibrate(0.0, 1.0)
            m00, m10 = c1["disp"][0], c1["disp"][1]
            m01, m11 = c2["disp"][0], c2["disp"][1]
            det = m00 * m11 - m01 * m10
            calib.update({"probes": [c1, c2], "det": det})
            if abs(det) > 1e-6:
                ix = (-m01) / det
                iy = (m00) / det
                norm = math.hypot(ix, iy)
                ix, iy = ix / norm, iy / norm
                step = math.hypot(m00 * ix + m01 * iy,
                                  m10 * ix + m11 * iy) / 10.0
                speed_param = round(0.07 / step, 4) if step > 0 else 1.4
                calib.update({"dir_for_plus_y": [round(ix, 4), round(iy, 4)],
                              "step_per_tick_at_speed1": round(step, 4),
                              "speed_param_for_1p4ms": speed_param})
                walker.set_transform(tf(walker_planned))
                for _ in range(10):
                    world.tick()
                ctrl = carla.WalkerControl(carla.Vector3D(ix, iy, 0.0),
                                           speed_param)
                zs, max_dev, reached, ticks = [], 0.0, False, 0
                for ticks in range(1, 601):
                    walker.apply_control(ctrl)
                    world.tick()
                    loc = walker.get_transform().location
                    zs.append(loc.z)
                    max_dev = max(max_dev, abs(loc.x - cx))
                    if loc.y >= walker_goal_y:
                        reached = True
                        break
                traversal["walker"] = {
                    "reached_goal": reached, "ticks": ticks,
                    "z_min": min(zs), "z_max": max(zs),
                    "max_x_deviation_m": round(max_dev, 3),
                    "within_stripe": bool(max_dev <= 1.5),
                    "end": snap(walker)}
        P["walker_calibration"] = calib
    if car is not None:
        ctrl = carla.VehicleControl(throttle=0.35, steer=0.0, brake=0.0)
        zs, reached, ticks = [], False, 0
        for ticks in range(1, 601):
            car.apply_control(ctrl)
            world.tick()
            loc = car.get_transform().location
            zs.append(loc.z)
            if loc.x >= car_goal_x:
                reached = True
                break
        car.apply_control(carla.VehicleControl(throttle=0.0, brake=1.0))
        traversal["car"] = {"reached_goal": reached, "ticks": ticks,
                            "z_min": min(zs), "z_max": max(zs),
                            "end": snap(car)}
    P["traversals"] = traversal
    if walker is not None:
        walker.destroy()
    if car is not None:
        car.destroy()

    cfg = {
        "map": map_name,
        "road": {"crossing_x": cx, "center_y": cy,
                 "crossing_half_width": 1.5,
                 "half_width": chosen["half_width"]},
        "car": {"blueprint": "vehicle.audi.a2",
                "location": {"x": car_planned["x"], "y": car_planned["y"],
                             "z": car_planned["z"]},
                "yaw": car_planned["yaw"]},
        "walker": {"blueprint": "walker.pedestrian.0022",
                   "location": {"x": walker_planned["x"],
                                "y": walker_planned["y"],
                                "z": walker_planned["z"]},
                   "yaw": 90.0},
    }
    P["crosswalk_config"] = cfg
    P["crosswalk_sha256"] = hashlib.sha256(
        json.dumps(cfg, sort_keys=True).encode()).hexdigest()
    with open("/tmp/crosswalk.json", "w") as f:
        json.dump(cfg, f, indent=2)
    env = dict(os.environ, PYTHONPATH="/root")
    for name, cmd in [
        ("preflight_offline", "python3 -m opg.carla_preflight /tmp/crosswalk.json"),
        ("preflight_live", "python3 -m opg.carla_preflight /tmp/crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3"),
    ]:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=120, env=env)
        P["steps"][name] = {"exit": p.returncode, "stdout": p.stdout[-4000:],
                            "stderr": p.stderr[-1500:]}
    p = subprocess.run(
        f"python3 -m opg carla-plan /tmp/crosswalk.json --car-goal-x {car_goal_x} "
        f"--walker-goal-y {walker_goal_y} --ticks 120 --timeout 30",
        shell=True, capture_output=True, text=True, timeout=120, env=env)
    P["steps"]["carla_plan"] = {"exit": p.returncode,
                                "stdout": p.stdout[-4000:],
                                "stderr": p.stderr[-1500:]}
    if p.returncode == 0:
        try:
            plan = json.loads(p.stdout)
            P["plan"] = plan
            P["plan_digest"] = hashlib.sha256(
                json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            with open("/tmp/episode-plan.json", "w") as f:
                json.dump(plan, f)
            p2 = subprocess.run(
                "python3 -m opg carla-prepare /tmp/episode-plan.json "
                "--inspect-local --port 2000 --timeout 3",
                shell=True, capture_output=True, text=True, timeout=120,
                env=env)
            P["steps"]["carla_prepare"] = {"exit": p2.returncode,
                                           "stdout": p2.stdout[-4000:],
                                           "stderr": p2.stderr[-1500:]}
        except Exception as e:
            P["plan_error"] = f"{type(e).__name__}: {e}"

    settings = world.get_settings()
    settings.synchronous_mode = False
    settings.fixed_delta_seconds = None
    world.apply_settings(settings)
    back = world.get_settings()
    P["settings_restored"] = {"synchronous_mode": back.synchronous_mode,
                              "fixed_delta_seconds": back.fixed_delta_seconds}
    P["surveyed_crossing"] = True
    return P




# survey4_main entry point removed in T21 fix round 2 (Sol r2):
# survey4 is a superseded intermediate runner (its tarball/wheel gates
# were already fail-closed; extraction/install/nonroot exit
# gates added in fix round 3, Sol r3); the function remains for
# the record. The
# final runner is survey5_main.

# ---------------------------------------------------------------------------
# T21 fix round, run 4. Runs 2-3 established every +x JUNCTION approach
# on Town01 and Town02 is signal-controlled. Run 4 scans Town01 for a
# genuinely unsignalized MID-BLOCK +x crossing (straight non-junction
# lane, no traffic light within 30 m, no stop waypoint within 25 m,
# sidewalk ground on both sides); if none qualifies, it completes the
# junction-54 evidence with corrected ground logic and grounded walker
# calibration. Single fresh server (run 3's restart raced teardown).
# ---------------------------------------------------------------------------


@_modal_function(image=image, volumes={VOL: volume}, timeout=1500, gpu="T4",
              cpu=4.0, memory=16384)
def survey5():
    import os
    import socket
    import subprocess

    R = {"stage": "survey5", "steps": {}, "timings": {}}
    t_all = time.time()
    R["steps"]["env"] = _run("uname -srm; python3 --version; nvidia-smi | head -20")
    _run("mkdir -p /tmp/vkicd && printf '%s' "
         "'{\"file_format_version\":\"1.0.0\",\"ICD\":"
         "{\"library_path\":\"libGLX_nvidia.so.0\",\"api_version\":\"1.3.0\"}}' "
         "> /tmp/vkicd/nvidia_icd.json")
    icd = "/tmp/vkicd/nvidia_icd.json"
    R["steps"]["tarball_hash"] = _run(f"sha256sum {TARBALL}", timeout=600)
    if not _tarball_hash_ok(R["steps"]["tarball_hash"]):
        R["fatal"] = "tarball sha256 mismatch; refusing to extract"
        print(json.dumps(R, indent=2))
        return R
    local_dir = "/tmp/carla-local"
    R["steps"]["local_copy"] = _run(
        f"mkdir -p {local_dir} && tar -xzf {TARBALL} -C {local_dir} "
        "CarlaUE4 Engine CarlaUE4.sh VERSION PythonAPI && ls " + local_dir,
        timeout=1000)
    if R["steps"]["local_copy"]["exit"] != 0:
        R["fatal"] = "tarball extraction failed; refusing to install or launch"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["wheel_hash"] = _run(
        f"WHL={local_dir}/PythonAPI/carla/dist/{WHEEL_NAME}; "
        "test -f \"$WHL\" || { echo missing_wheel; exit 3; }; "
        f"echo \"{EXPECTED_WHEEL_SHA256}  $WHL\" | sha256sum -c -",
        timeout=300)
    if R["steps"]["wheel_hash"]["exit"] != 0:
        R["fatal"] = "wheel missing or hash mismatch; refusing to install"
        print(json.dumps(R, indent=2))
        return R
    R["steps"]["client_install"] = _run(
        f"python3 -m pip install -q {local_dir}/PythonAPI/carla/dist/{WHEEL_NAME} && "
        "python3 -c \"import carla; print('carla import ok')\"",
        timeout=600)
    if R["steps"]["client_install"]["exit"] != 0:
        R["fatal"] = "client install failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R
    # Fail-closed && chain (fix round 4, Sol r4): any mkdir/chown/
    # chmod/useradd failure exits nonzero and the gate below refuses
    # launch; the old semicolon form returned the final `id` status.
    R["steps"]["nonroot_setup"] = _run(_nonroot_setup_cmd(local_dir),
                                       timeout=900)
    if R["steps"]["nonroot_setup"]["exit"] != 0:
        R["fatal"] = "non-root server setup failed; refusing to launch"
        print(json.dumps(R, indent=2))
        return R
    log_path = "/tmp/carla_server_survey5.log"
    log_f = open(log_path, "w")
    os.chmod(log_path, 0o666)
    env = dict(os.environ, HOME="/home/carla", XDG_RUNTIME_DIR="/tmp/xdg",
               VK_ICD_FILENAMES=icd)
    t0 = time.time()
    proc = subprocess.Popen(
        ["runuser", "-u", "carla", "--", "./CarlaUE4.sh", "-RenderOffScreen",
         "-nosound", "-carla-rpc-port=2000", "-quality-level=Low"],
        cwd=local_dir, stdout=log_f, stderr=subprocess.STDOUT, env=env)
    port_open = False
    while time.time() - t0 < 300:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", 2000), timeout=2):
                port_open = True
                break
        except OSError:
            time.sleep(5)
    R["timings"]["server_port_wait_s"] = round(time.time() - t0, 1)
    R["server_port_open"] = port_open
    if port_open:
        try:
            R["probe"] = _survey5_client(R)
        except Exception as e:
            import traceback

            R["probe_error"] = f"{type(e).__name__}: {e}"
            R["probe_traceback"] = traceback.format_exc()[-4000:]
    import signal as _signal

    try:
        proc.send_signal(_signal.SIGINT)
        _rc = proc.wait(timeout=30)
        R["shutdown_returncode"] = _rc
        R["shutdown"] = "sigint_clean" if _rc == 0 else f"sigint_exit_{_rc}"
    except Exception:
        try:
            proc.terminate()
            R["shutdown_returncode"] = proc.wait(timeout=30)
            R["shutdown"] = "terminate_after_sigint_timeout"
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            R["shutdown"] = "kill_after_terminate_timeout"
    log_f.close()
    R["steps"]["server_log_tail"] = _run(f"tail -40 {log_path}")
    R["timings"]["total_s"] = round(time.time() - t_all, 1)
    print(json.dumps(R, indent=2, default=str))
    return R


def _survey5_client(R):
    import hashlib
    import math
    import os
    import subprocess

    import carla

    P = {"steps": {}}
    R["probe"] = P
    client = carla.Client("127.0.0.1", 2000)
    client.set_timeout(60.0)
    P["client_version"] = client.get_client_version()
    P["server_version"] = client.get_server_version()
    t0 = time.time()
    world = client.load_world("Town01")
    P["load_world_s"] = round(time.time() - t0, 2)
    cmap = world.get_map()
    P["map"] = cmap.name
    P["opendrive_sha256"] = hashlib.sha256(cmap.to_opendrive().encode()).hexdigest()
    P["crosswalk_polygon_count"] = len(cmap.get_crosswalks())
    bps = world.get_blueprint_library()

    def yaw_close(yaw, target=0.0, tol=20.0):
        return abs((yaw - target + 180.0) % 360.0 - 180.0) <= tol

    tls = []
    for a in world.get_actors().filter("traffic.traffic_light*"):
        loc = a.get_transform().location
        stops = []
        try:
            for w in a.get_stop_waypoints():
                stops.append({"x": w.transform.location.x,
                              "y": w.transform.location.y,
                              "road_id": w.road_id, "lane_id": w.lane_id})
        except Exception as e:
            stops = [{"error": f"{type(e).__name__}: {e}"}]
        tls.append({"x": loc.x, "y": loc.y, "stop_waypoints": stops})
    P["traffic_light_count"] = len(tls)

    def nearest_tl(x, y):
        best = None
        for tl in tls:
            d = math.hypot(tl["x"] - x, tl["y"] - y)
            if best is None or d < best:
                best = d
        return best

    def nearest_stop_wp(x, y):
        best = None
        for tl in tls:
            for s in tl["stop_waypoints"]:
                if "x" not in s:
                    continue
                d = math.hypot(s["x"] - x, s["y"] - y)
                if best is None or d < best:
                    best = d
        return best

    def ground_label(x, y):
        try:
            hits = world.cast_ray(carla.Location(x, y, 5.0),
                                  carla.Location(x, y, -5.0))
        except Exception:
            return None, None
        if not hits:
            return None, None
        h = max(hits, key=lambda p: p.location.z)
        return round(h.location.z, 4), str(h.label)

    # Mid-block scan: straight +x non-junction lane stretches far from
    # any signal, with sidewalk ground on both sides of the road.
    wps = cmap.generate_waypoints(2.0)
    midblock = []
    seen = set()
    for wp in wps:
        if wp.is_junction or not yaw_close(wp.transform.rotation.yaw):
            continue
        key = (wp.road_id, wp.lane_id)
        if key in seen:
            continue
        nxt = wp.next(25.0)
        prv = wp.previous(20.0)
        if not nxt or not prv:
            continue
        if nxt[0].is_junction or prv[0].is_junction:
            continue
        if nxt[0].road_id != wp.road_id or prv[0].road_id != wp.road_id:
            continue
        crossing_x = wp.transform.location.x
        yc = wp.transform.location.y
        ntl = nearest_tl(crossing_x, yc)
        nstop = nearest_stop_wp(crossing_x, yc)
        if ntl is not None and ntl <= 30.0:
            continue
        if nstop is not None and nstop <= 25.0:
            continue
        ys = []
        y = yc - 20.0
        while y <= yc + 20.0:
            hit = cmap.get_waypoint(
                carla.Location(x=crossing_x, y=y, z=wp.transform.location.z),
                project_to_road=False, lane_type=carla.LaneType.Driving)
            if hit is not None:
                ys.append(y)
            y += 0.5
        if not ys:
            continue
        y_min, y_max = min(ys), max(ys)
        walker_y = y_min - 2.0
        walker_loc = carla.Location(x=crossing_x, y=walker_y,
                                    z=wp.transform.location.z + 0.5)
        if cmap.get_waypoint(walker_loc, project_to_road=False,
                             lane_type=carla.LaneType.Driving) is not None:
            continue
        gz_s, lab_s = ground_label(crossing_x, walker_y)
        gz_n, lab_n = ground_label(crossing_x, y_max + 2.0)
        seen.add(key)
        midblock.append({
            "kind": "midblock", "junction_id": None,
            "road_id": wp.road_id, "lane_id": wp.lane_id,
            "lane_width": wp.lane_width,
            "approach_yaw": wp.transform.rotation.yaw,
            "crossing_x": crossing_x, "center_y": (y_min + y_max) / 2.0,
            "road_y_range": [y_min, y_max],
            "half_width": (y_max - y_min) / 2.0,
            "car_waypoint": {"x": prv[0].transform.location.x,
                             "y": prv[0].transform.location.y,
                             "z": prv[0].transform.location.z,
                             "yaw": prv[0].transform.rotation.yaw,
                             "road_id": prv[0].road_id,
                             "lane_id": prv[0].lane_id},
            "walker_y": walker_y,
            "nearest_tl_m": round(ntl, 2) if ntl is not None else None,
            "nearest_stop_wp_m": round(nstop, 2) if nstop is not None else None,
            "unsignalized": True,
            "south_ground": {"z": gz_s, "label": lab_s},
            "north_ground": {"z": gz_n, "label": lab_n},
            "sidewalks_both_sides": bool(lab_s == "Sidewalks" and lab_n == "Sidewalks"),
        })
    P["midblock_candidates"] = midblock
    chosen = next((c for c in midblock if c["sidewalks_both_sides"]), None)
    if chosen is None:
        chosen = midblock[0] if midblock else None
    if chosen is None:
        # Fallback: junction 54 (signal-controlled; recorded as such).
        for wp in wps:
            if wp.is_junction or not yaw_close(wp.transform.rotation.yaw):
                continue
            nxt = wp.next(2.0)
            if not (nxt and nxt[0].is_junction and nxt[0].junction_id == 54):
                continue
            prv = wp.previous(12.0)
            if not prv:
                continue
            entry = nxt[0]
            crossing_x = entry.transform.location.x + 1.5
            yc = wp.transform.location.y
            ys = []
            y = yc - 20.0
            while y <= yc + 20.0:
                hit = cmap.get_waypoint(
                    carla.Location(x=crossing_x, y=y, z=wp.transform.location.z),
                    project_to_road=False, lane_type=carla.LaneType.Driving)
                if hit is not None:
                    ys.append(y)
                y += 0.5
            y_min, y_max = min(ys), max(ys)
            chosen = {
                "kind": "junction54_fallback", "junction_id": 54,
                "road_id": wp.road_id, "lane_id": wp.lane_id,
                "lane_width": wp.lane_width,
                "approach_yaw": wp.transform.rotation.yaw,
                "crossing_x": crossing_x, "center_y": (y_min + y_max) / 2.0,
                "road_y_range": [y_min, y_max],
                "half_width": (y_max - y_min) / 2.0,
                "car_waypoint": {"x": prv[0].transform.location.x,
                                 "y": prv[0].transform.location.y,
                                 "z": prv[0].transform.location.z,
                                 "yaw": prv[0].transform.rotation.yaw,
                                 "road_id": prv[0].road_id,
                                 "lane_id": prv[0].lane_id},
                "walker_y": y_min - 2.0,
                "nearest_tl_m": round(nearest_tl(crossing_x, (y_min + y_max) / 2.0), 2),
                "nearest_stop_wp_m": round(nearest_stop_wp(crossing_x, (y_min + y_max) / 2.0), 2),
                "unsignalized": False,
            }
            break
    P["chosen"] = chosen
    map_name = "Town01"
    cx, cy = chosen["crossing_x"], chosen["center_y"]
    y_min, y_max = chosen["road_y_range"]
    walker_y = chosen["walker_y"]
    car_goal_x = cx + 1.5 + 10.0
    walker_goal_y = cy + chosen["half_width"] + 5.0

    # Ground = HIGHEST cast_ray hit (walkable surface); lower hits are
    # sub-surface geometry and are recorded but never used as ground.
    def ground_at(x, y):
        try:
            hits = world.cast_ray(carla.Location(x, y, 5.0),
                                  carla.Location(x, y, -5.0))
        except Exception as e:
            return {"x": x, "y": y, "error": f"{type(e).__name__}: {e}"}
        if not hits:
            return {"x": x, "y": y, "ground": None}
        pts = [{"z": round(h.location.z, 4), "label": str(h.label)}
               for h in hits]
        walkable = [p for p in pts if p["label"] in ("Roads", "Sidewalks")]
        ground = (max(walkable, key=lambda p: p["z"]) if walkable
                  else max(pts, key=lambda p: p["z"]))
        return {"x": x, "y": y, "ground": ground,
                "overhead": [p for p in pts if p["z"] > ground["z"] + 0.3],
                "subsurface": [p for p in pts if p["z"] < ground["z"] - 0.3]}

    ground = {"centreline": [], "stripe_edges": [], "car_corridor": [],
              "guardrail_grid": []}
    y = walker_y
    while y <= walker_goal_y + 1e-9:
        ground["centreline"].append(ground_at(cx, round(y, 4)))
        y += 0.5
    for dx in (-1.5, 1.5):
        yy = walker_y
        while yy <= walker_goal_y + 1e-9:
            ground["stripe_edges"].append(ground_at(cx + dx, round(yy, 4)))
            yy += 1.0
    xx = chosen["car_waypoint"]["x"]
    while xx <= car_goal_x + 1e-9:
        ground["car_corridor"].append(
            ground_at(round(xx, 4), chosen["car_waypoint"]["y"]))
        xx += 2.0
    # Guardrail/obstruction grid across the south approach band.
    gx = cx - 1.5
    while gx <= cx + 1.5 + 1e-9:
        gy = y_min - 2.5
        while gy <= y_min + 0.5 + 1e-9:
            g = ground_at(round(gx, 4), round(gy, 4))
            if (g.get("ground") or {}).get("label") == "GuardRail":
                ground["guardrail_grid"].append(g)
            gy += 0.25
        gx += 0.5
    P["ground_raycast"] = ground
    spawn_ground = ground_at(cx, walker_y)
    gz = (spawn_ground.get("ground") or {}).get("z", 0.0)

    car_planned = {"x": chosen["car_waypoint"]["x"],
                   "y": chosen["car_waypoint"]["y"],
                   "z": chosen["car_waypoint"]["z"],
                   "yaw": chosen["car_waypoint"]["yaw"]}
    walker_planned = {"x": cx, "y": walker_y,
                      "z": round(gz + WALKER_ORIGIN_OFFSET, 10), "yaw": 90.0}
    P["planned"] = {"car": car_planned, "walker": walker_planned,
                    "walker_ground_z": gz,
                    "car_goal_x": car_goal_x, "walker_goal_y": walker_goal_y}

    settings = world.get_settings()
    settings.synchronous_mode = True
    settings.fixed_delta_seconds = 0.05
    world.apply_settings(settings)

    def tf(d):
        return carla.Transform(carla.Location(d["x"], d["y"], d["z"]),
                               carla.Rotation(pitch=0.0, roll=0.0,
                                              yaw=d["yaw"]))

    def snap(actor):
        t = actor.get_transform()
        v = actor.get_velocity()
        return {"x": t.location.x, "y": t.location.y, "z": t.location.z,
                "pitch": t.rotation.pitch, "roll": t.rotation.roll,
                "yaw": t.rotation.yaw,
                "speed": math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)}

    spawn = {"attempted": {"car": car_planned, "walker": walker_planned}}
    car = world.try_spawn_actor(bps.find("vehicle.audi.a2"), tf(car_planned))
    spawn["car_spawn_clear_exact"] = car is not None
    walker = world.try_spawn_actor(bps.find("walker.pedestrian.0022"),
                                   tf(walker_planned))
    spawn["walker_spawn_clear_exact"] = walker is not None
    if car is not None and walker is not None:
        samples = {"car": [], "walker": []}
        for tick in range(0, 121):
            world.tick()
            if tick % 10 == 0:
                samples["car"].append({"tick": tick, **snap(car)})
                samples["walker"].append({"tick": tick, **snap(walker)})

        def summarize(rows):
            zs = [r["z"] for r in rows]
            return {"samples": rows, "z_min": min(zs), "z_max": max(zs),
                    "z_range": round(max(zs) - min(zs), 4),
                    "max_abs_pitch": max(abs(r["pitch"]) for r in rows),
                    "max_abs_roll": max(abs(r["roll"]) for r in rows),
                    "max_speed": max(r["speed"] for r in rows),
                    "settled_tick120": rows[-1]}

        spawn["sustained_120_ticks"] = {"car": summarize(samples["car"]),
                                        "walker": summarize(samples["walker"])}
    P["exact_spawn"] = spawn

    settle_pts = [
        ("walker_spawn", cx, walker_y),
        ("south_sidewalk", cx, y_min - 1.0),
        ("south_road_edge", cx, y_min),
        ("stripe_centre", cx, cy),
        ("north_road_edge", cx, y_max),
        ("north_sidewalk", cx, y_max + 1.5),
        ("walker_goal", cx, walker_goal_y),
        ("stripe_west_edge_mid", cx - 1.5, cy),
        ("stripe_east_edge_mid", cx + 1.5, cy),
    ]
    probe_walker = world.try_spawn_actor(
        bps.find("walker.pedestrian.0022"),
        carla.Transform(carla.Location(cx, walker_y, gz + 1.0),
                        carla.Rotation(yaw=90.0)))
    # Settle ground comes from the PRE-ACTOR raycast table (raycasts with
    # actors present can hit the actors themselves); teleport straight to
    # ground+origin-offset so no drop is involved.
    def table_ground(px, py):
        best = None
        for row in ground["centreline"] + ground["stripe_edges"]:
            if abs(row["x"] - px) < 1e-6 and abs(row["y"] - py) < 0.26:
                if best is None or abs(row["y"] - py) < abs(best["y"] - py):
                    best = row
        if best is not None:
            return (best.get("ground") or {}).get("z", 0.0)
        pg = ground_at(px, py)
        return (pg.get("ground") or {}).get("z", 0.0)

    settles = []
    if probe_walker is not None:
        for name, px, py in settle_pts:
            pz = table_ground(px, py)
            probe_walker.set_transform(carla.Transform(
                carla.Location(px, py, pz + WALKER_ORIGIN_OFFSET),
                carla.Rotation(yaw=90.0)))
            for _ in range(20):
                world.tick()
            s = snap(probe_walker)
            settles.append({"point": name, "x": px, "y": py,
                            "raycast_ground_z": pz,
                            "expected_origin_z": round(pz + WALKER_ORIGIN_OFFSET, 4),
                            "supported": bool(abs(s["z"] - (pz + WALKER_ORIGIN_OFFSET)) < 0.05
                                              and s["speed"] < 0.1),
                            **s})
        probe_walker.destroy()
    P["walker_settle_probes"] = settles

    traversal = {}
    if walker is not None:
        def grounded():
            s = snap(walker)
            return abs(s["z"] - walker_planned["z"]) < 0.5 and s["speed"] < 1.0

        def calibrate(dx, dy):
            walker.set_transform(tf(walker_planned))
            for _ in range(10):
                world.tick()
            start = snap(walker)
            ctrl = carla.WalkerControl(carla.Vector3D(dx, dy, 0.0), 1.0)
            for _ in range(10):
                walker.apply_control(ctrl)
                world.tick()
            end = snap(walker)
            return {"input": [dx, dy], "start_z": start["z"],
                    "disp": [round(end["x"] - start["x"], 4),
                             round(end["y"] - start["y"], 4)]}

        calib = {"grounded_before": grounded()}
        if calib["grounded_before"]:
            c1 = calibrate(1.0, 0.0)
            c2 = calibrate(0.0, 1.0)
            m00, m10 = c1["disp"][0], c1["disp"][1]
            m01, m11 = c2["disp"][0], c2["disp"][1]
            det = m00 * m11 - m01 * m10
            calib.update({"probes": [c1, c2], "det": det})
            if abs(det) > 1e-6:
                ix = (-m01) / det
                iy = (m00) / det
                norm = math.hypot(ix, iy)
                ix, iy = ix / norm, iy / norm
                step = math.hypot(m00 * ix + m01 * iy,
                                  m10 * ix + m11 * iy) / 10.0
                speed_param = round(0.07 / step, 4) if step > 0 else 1.4
                calib.update({"dir_for_plus_y": [round(ix, 4), round(iy, 4)],
                              "step_per_tick_at_speed1": round(step, 4),
                              "speed_param_for_1p4ms": speed_param})
                walker.set_transform(tf(walker_planned))
                for _ in range(10):
                    world.tick()
                # Closed-loop: each tick, aim at (cx, walker_goal_y) and
                # map the desired world direction through the calibrated
                # inverse, so heading drift cannot accumulate.
                zs, max_dev, reached, ticks = [], 0.0, False, 0
                for ticks in range(1, 601):
                    loc = walker.get_transform().location
                    dxw, dyw = cx - loc.x, walker_goal_y - loc.y
                    n = math.hypot(dxw, dyw) or 1.0
                    dxw, dyw = dxw / n, dyw / n
                    jx = (m11 * dxw - m01 * dyw) / det
                    jy = (-m10 * dxw + m00 * dyw) / det
                    jn = math.hypot(jx, jy) or 1.0
                    ctrl = carla.WalkerControl(
                        carla.Vector3D(jx / jn, jy / jn, 0.0), speed_param)
                    walker.apply_control(ctrl)
                    world.tick()
                    loc = walker.get_transform().location
                    zs.append(loc.z)
                    max_dev = max(max_dev, abs(loc.x - cx))
                    if loc.y >= walker_goal_y:
                        reached = True
                        break
                traversal["walker"] = {
                    "reached_goal": reached, "ticks": ticks,
                    "z_min": min(zs), "z_max": max(zs),
                    "max_x_deviation_m": round(max_dev, 3),
                    "within_stripe": bool(max_dev <= 1.5),
                    "end": snap(walker)}
        P["walker_calibration"] = calib
    if car is not None:
        ctrl = carla.VehicleControl(throttle=0.6, steer=0.0, brake=0.0)
        zs, reached, ticks = [], False, 0
        for ticks in range(1, 901):
            car.apply_control(ctrl)
            world.tick()
            loc = car.get_transform().location
            zs.append(loc.z)
            if loc.x >= car_goal_x:
                reached = True
                break
        car.apply_control(carla.VehicleControl(throttle=0.0, brake=1.0))
        traversal["car"] = {"reached_goal": reached, "ticks": ticks,
                            "z_min": min(zs), "z_max": max(zs),
                            "end": snap(car)}
    P["traversals"] = traversal
    if walker is not None:
        walker.destroy()
    if car is not None:
        car.destroy()

    cfg = {
        "map": map_name,
        "road": {"crossing_x": cx, "center_y": cy,
                 "crossing_half_width": 1.5,
                 "half_width": chosen["half_width"]},
        "car": {"blueprint": "vehicle.audi.a2",
                "location": {"x": car_planned["x"], "y": car_planned["y"],
                             "z": car_planned["z"]},
                "yaw": car_planned["yaw"]},
        "walker": {"blueprint": "walker.pedestrian.0022",
                   "location": {"x": walker_planned["x"],
                                "y": walker_planned["y"],
                                "z": walker_planned["z"]},
                   "yaw": 90.0},
    }
    P["crosswalk_config"] = cfg
    P["crosswalk_sha256"] = hashlib.sha256(
        json.dumps(cfg, sort_keys=True).encode()).hexdigest()
    with open("/tmp/crosswalk.json", "w") as f:
        json.dump(cfg, f, indent=2)
    env = dict(os.environ, PYTHONPATH="/root")
    for name, cmd in [
        ("preflight_offline", "python3 -m opg.carla_preflight /tmp/crosswalk.json"),
        ("preflight_live", "python3 -m opg.carla_preflight /tmp/crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3"),
    ]:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=120, env=env)
        P["steps"][name] = {"exit": p.returncode, "stdout": p.stdout[-4000:],
                            "stderr": p.stderr[-1500:]}
    p = subprocess.run(
        f"python3 -m opg carla-plan /tmp/crosswalk.json --car-goal-x {car_goal_x} "
        f"--walker-goal-y {walker_goal_y} --ticks 120 --timeout 30",
        shell=True, capture_output=True, text=True, timeout=120, env=env)
    P["steps"]["carla_plan"] = {"exit": p.returncode,
                                "stdout": p.stdout[-4000:],
                                "stderr": p.stderr[-1500:]}
    if p.returncode == 0:
        try:
            plan = json.loads(p.stdout)
            P["plan"] = plan
            P["plan_digest"] = hashlib.sha256(
                json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            with open("/tmp/episode-plan.json", "w") as f:
                json.dump(plan, f)
            p2 = subprocess.run(
                "python3 -m opg carla-prepare /tmp/episode-plan.json "
                "--inspect-local --port 2000 --timeout 3",
                shell=True, capture_output=True, text=True, timeout=120,
                env=env)
            P["steps"]["carla_prepare"] = {"exit": p2.returncode,
                                           "stdout": p2.stdout[-4000:],
                                           "stderr": p2.stderr[-1500:]}
        except Exception as e:
            P["plan_error"] = f"{type(e).__name__}: {e}"

    settings = world.get_settings()
    settings.synchronous_mode = False
    settings.fixed_delta_seconds = None
    world.apply_settings(settings)
    back = world.get_settings()
    P["settings_restored"] = {"synchronous_mode": back.synchronous_mode,
                              "fixed_delta_seconds": back.fixed_delta_seconds}
    P["surveyed_crossing"] = True
    return P




@_modal_local_entrypoint()
def survey5_main():
    print(json.dumps(survey5.remote(), indent=2, default=str))


# --- Offline mock checks (T21 fix rounds 4-6, Sol r4-r6) ---
#
# Run locally, no Modal calls, no network, no Modal SDK required
# (the SDK import is guarded, fix round 5):
#   python3 modal_probe.py --offline-check
# Proves the r4 fixes without spending: (1) the non-root setup
# command exits nonzero when any of mkdir/chown/chmod/useradd fails
# (PATH-shimmed stubs), so the runners' exit gate blocks Popen;
# (2) _extraction_complete trusts only a marker carrying the pinned
# tarball hash plus the launcher -- a markerless partial tree (the
# background-commit case), a mismatched marker, and a marker without
# the launcher are all incomplete. Proves the r5 fix: (3) the
# strengthened inventory fails on an empty Maps directory, a
# missing expected map file, a missing server binary, and a wheel
# hash mismatch, and passes a complete tree; (4)
# _validate_and_mark_tree invalidates a pre-existing marker before
# inventory, so marker+launcher with a failing inventory leaves NO
# marker, while a complete tree gets a fresh marker carrying the
# pinned tarball hash. Proves the r6 fixes: (5) the inventory
# rejects symlinked launcher/binary/maps, zero-byte launcher/
# binary/maps, a non-ELF binary, and an undersized ELF binary, and
# the exact r6 repro tree (binary symlinked outside the tree,
# zero-byte launcher/maps, pinned wheel, current-hash marker)
# loses its marker; (6) source order keeps marker invalidation
# before the re-extraction rm -rf. Proves the r7 fixes: (7) the
# structural inventory rejects garbage at plausible sizes, a
# truncated ELF, a wrong-architecture ELF, missing Engine/ or
# VERSION, non-executable or non-shebang launcher/binary, maps
# without the package magic, and a hardlinked binary; (8) a
# non-UTF8 marker reads as incomplete and inventory filesystem
# errors fail closed; (9) the tarball hash gate requires exit 0
# and an exact first-field match; (10) a present-but-broken
# Modal SDK (plain ImportError, App raising) still lets
# --offline-check pass. Also scans this file's source
# so the semicolon setup form, the CarlaUE4.sh-only trust, and the
# marker-retention path cannot creep back into a runner.
def _offline_checks():
    import os
    import subprocess
    import tempfile

    checks = []

    def check(name, ok):
        checks.append((name, bool(ok)))
        print(f"{'PASS' if ok else 'FAIL'}  {name}")

    def sh(cmd, env=None):
        return subprocess.run(cmd, shell=True, capture_output=True,
                              text=True, env=env).returncode

    with tempfile.TemporaryDirectory() as td:
        shim = os.path.join(td, "shim")
        os.mkdir(shim)
        local = os.path.join(td, "carla-local")
        os.makedirs(os.path.join(local, "CarlaUE4"))
        os.makedirs(os.path.join(local, "Engine"))

        def stub(name, code):
            path = os.path.join(shim, name)
            with open(path, "w") as f:
                f.write(f"#!/bin/sh\nexit {code}\n")
            os.chmod(path, 0o755)

        env = dict(os.environ, PATH=shim + os.pathsep + os.environ["PATH"])
        cmd = _nonroot_setup_cmd(local)

        # All steps succeed -> exit 0 (mkdir is real; chown/chmod/id
        # stubbed because the sandbox user cannot chown to carla).
        stub("id", 0); stub("useradd", 0); stub("chown", 0); stub("chmod", 0)
        check("nonroot setup: all steps ok -> exit 0", sh(cmd, env) == 0)
        # Each failing step -> nonzero (the r4 mock: chown+chmod fail
        # while final id succeeds must NOT yield 0).
        stub("chown", 1)
        check("nonroot setup: chown fails -> nonzero", sh(cmd, env) != 0)
        stub("chown", 0); stub("chmod", 1)
        check("nonroot setup: chmod fails -> nonzero", sh(cmd, env) != 0)
        stub("chmod", 0); stub("id", 1); stub("useradd", 1)
        check("nonroot setup: useradd fails -> nonzero", sh(cmd, env) != 0)
        stub("id", 0)
        blocker = os.path.join(local, "CarlaUE4", "Saved")
        os.rmdir(blocker)  # created by the successful run above
        with open(blocker, "w") as f:
            f.write("not a directory")
        check("nonroot setup: mkdir blocked -> nonzero", sh(cmd, env) != 0)

        # Marker logic against a fake Volume tree.
        tree = os.path.join(td, "tree")
        os.mkdir(tree)
        marker = os.path.join(tree, ".opg-extraction-complete")
        launcher = os.path.join(tree, "CarlaUE4.sh")
        check("marker: empty tree incomplete",
              not _extraction_complete(marker, launcher))
        with open(launcher, "w") as f:
            f.write("#!/bin/sh\n")
        check("marker: launcher alone (partial tree) incomplete",
              not _extraction_complete(marker, launcher))
        with open(marker, "w") as f:
            f.write("0" * 64 + "\n")
        check("marker: mismatched hash incomplete",
              not _extraction_complete(marker, launcher))
        with open(marker, "w") as f:
            f.write(EXPECTED_TARBALL_SHA256 + "\n")
        check("marker: pinned hash + launcher complete",
              _extraction_complete(marker, launcher))
        os.remove(launcher)
        check("marker: pinned hash without launcher incomplete",
              not _extraction_complete(marker, launcher))

        # Strengthened inventory + marker invalidation (fix
        # rounds 5-7, Sol r5-r7) against fake extracted trees.
        # Fake artifacts are structurally valid (complete x86-64
        # ELF, package-magic maps, shebang launcher, execute
        # bits, Engine/ + VERSION) so the complete tree passes
        # the r7 structural inventory.
        import hashlib
        import struct

        def fake_elf(total=MIN_BINARY_BYTES, machine=EM_X86_64,
                     etype=2, entry=0x400000, pflags=5, filesz=None,
                     memsz=None, vaddr=0x400000, offset=0, align=0x1000,
                     interp=None):
            # Fix round 8: parametrized so each Sol r8 ELF defect
            # (ET_REL, non-exec entry segment, BSS entry,
            # memsz<filesz, vaddr/offset incongruence, virtual
            # wrap, unterminated PT_INTERP) is one mutation.
            if filesz is None:
                filesz = total
            if memsz is None:
                memsz = filesz
            phoff = 64
            shoff = total - 64
            phnum = 2 if interp is not None else 1
            ident = ELF_MAGIC + bytes([2, 1, 1, 0]) + b"\x00" * 8
            ehdr = ident + struct.pack(
                "<HHIQQQIHHHHHH", etype, machine, 1, entry,
                phoff, shoff, 0, 64, 56, phnum, 64, 1, 0)
            phdr = struct.pack("<IIQQQQQQ", 1, pflags, offset, vaddr,
                               vaddr, filesz, memsz, align)
            body = bytearray(total)
            body[:len(ehdr)] = ehdr
            body[phoff:phoff + len(phdr)] = phdr
            if interp is not None:
                interp_off = phoff + 2 * 56
                body[interp_off:interp_off + len(interp)] = interp
                phdr2 = struct.pack("<IIQQQQQQ", 3, 4, interp_off,
                                    vaddr + interp_off, vaddr + interp_off,
                                    len(interp), len(interp), 1)
                body[phoff + 56:phoff + 112] = phdr2
            return bytes(body)

        def fake_umap(total_header_size=None, name_offset=None,
                      name_count=1):
            # Sane UE4 package summary prefix (fix round 8):
            # legacy -7, UE3 864, UE4 522, no custom versions,
            # folder "/Game", one name in a name table inside
            # the header (fix round 9: the table sits after the
            # summary prefix and within TotalHeaderSize, as in
            # real packages; parametrized so the contradictory
            # 1-byte-header/zero-offset case is one mutation).
            folder = b"/Game\x00"
            summary_len = 4 + 16 + 4 + 4 + 4 + len(folder) + 4 + 4 + 4
            name_entry = struct.pack("<i", 5) + b"None\x00" + b"\x00" * 4
            if name_offset is None:
                name_offset = summary_len
            if total_header_size is None:
                total_header_size = summary_len + len(name_entry)
            head = UMAP_MAGIC + struct.pack(
                "<iiii", -7, 864, 522, 0)
            head += struct.pack("<i", 0)  # custom version count
            head += struct.pack("<i", total_header_size)
            head += struct.pack("<i", len(folder)) + folder
            head += struct.pack("<Iii", 0, name_count, name_offset)
            assert len(head) == summary_len
            head += name_entry
            return head + b"\x00" * (MIN_MAP_BYTES - len(head))

        def make_tree(root, wheel_bytes=b"fake wheel bytes",
                      maps=("Town01.umap", "Town02.umap"),
                      binary=True, launcher=True):
            os.makedirs(os.path.join(
                root, "PythonAPI", "carla", "dist"), exist_ok=True)
            with open(os.path.join(root, "PythonAPI", "carla",
                                   "dist", WHEEL_NAME), "wb") as f:
                f.write(wheel_bytes)
            if binary:
                os.makedirs(os.path.join(
                    root, "CarlaUE4", "Binaries", "Linux"),
                    exist_ok=True)
                binary_path = os.path.join(root, SERVER_BINARY_REL)
                with open(binary_path, "wb") as f:
                    f.write(fake_elf())
                os.chmod(binary_path, 0o755)
            maps_dir = os.path.join(root, MAPS_REL)
            os.makedirs(maps_dir, exist_ok=True)
            for name in maps:
                with open(os.path.join(maps_dir, name), "wb") as f:
                    f.write(fake_umap())
            if launcher:
                launcher_path = os.path.join(root, "CarlaUE4.sh")
                with open(launcher_path, "w") as f:
                    f.write("#!/bin/sh\n# fake CarlaUE4 launcher\n"
                            "exec ./CarlaUE4/Binaries/Linux/"
                            "CarlaUE4-Linux-Shipping \"$@\"\n")
                os.chmod(launcher_path, 0o755)
            # Fix round 8: Engine/ must carry runtime payload.
            engine_bin = os.path.join(root, "Engine", "Binaries", "Linux")
            os.makedirs(engine_bin, exist_ok=True)
            with open(os.path.join(engine_bin, "libfake-runtime.so"), "wb") as f:
                f.write(b"\x7fELF fake runtime payload\n" * 16)
            with open(os.path.join(root, "VERSION"), "w") as f:
                f.write("0.9.16\n")
            return hashlib.sha256(wheel_bytes).hexdigest()

        good = os.path.join(td, "good-tree")
        good_wheel_sha = make_tree(good)
        check("inventory: complete tree passes",
              _inventory_tree(good, good_wheel_sha)["ok"])

        empty_maps = os.path.join(td, "empty-maps-tree")
        sha = make_tree(empty_maps, maps=())
        check("inventory: empty Maps directory fails",
              not _inventory_tree(empty_maps, sha)["ok"])

        missing_map = os.path.join(td, "missing-map-tree")
        sha = make_tree(missing_map, maps=("Town01.umap",))
        check("inventory: missing expected map file fails",
              not _inventory_tree(missing_map, sha)["ok"])

        no_binary = os.path.join(td, "no-binary-tree")
        sha = make_tree(no_binary, binary=False)
        check("inventory: missing server binary fails",
              not _inventory_tree(no_binary, sha)["ok"])

        check("inventory: wheel hash mismatch fails",
              not _inventory_tree(good, "0" * 64)["ok"])

        # Fix round 6 (Sol r6) adversarial cases: symlinks and
        # zero-byte/placeholder artifacts must fail inventory.
        def mutate_tree(name, mutate):
            root = os.path.join(td, name)
            sha = make_tree(root)
            mutate(root)
            return _inventory_tree(root, sha)["ok"]

        def _replace(path, write):
            os.remove(path)
            write(path)

        def _write_bytes(data):
            def _w(path):
                with open(path, "wb") as f:
                    f.write(data)
            return _w

        def _write_empty(path):
            with open(path, "wb"):
                pass

        check("inventory: symlinked server binary fails",
              not mutate_tree("symlink-binary-tree", lambda r: _replace(
                  os.path.join(r, SERVER_BINARY_REL),
                  lambda p: os.symlink("/bin/true", p))))
        check("inventory: zero-byte launcher fails",
              not mutate_tree("empty-launcher-tree", lambda r: _replace(
                  os.path.join(r, "CarlaUE4.sh"), _write_empty)))
        check("inventory: symlinked launcher fails",
              not mutate_tree("symlink-launcher-tree", lambda r: _replace(
                  os.path.join(r, "CarlaUE4.sh"),
                  lambda p: os.symlink("/bin/true", p))))
        check("inventory: zero-byte expected maps fail",
              not mutate_tree("empty-maps-files-tree", lambda r: [
                  _replace(os.path.join(r, MAPS_REL, m), _write_empty)
                  for m in EXPECTED_MAP_FILES]))
        check("inventory: symlinked expected map fails",
              not mutate_tree("symlink-map-tree", lambda r: _replace(
                  os.path.join(r, MAPS_REL, "Town01.umap"),
                  lambda p: os.symlink("/bin/true", p))))
        check("inventory: non-ELF server binary fails",
              not mutate_tree("nonelf-binary-tree", lambda r: _replace(
                  os.path.join(r, SERVER_BINARY_REL),
                  _write_bytes(b"NOPE" + b"\x00" * MIN_BINARY_BYTES))))
        check("inventory: undersized ELF server binary fails",
              not mutate_tree("tiny-binary-tree", lambda r: _replace(
                  os.path.join(r, SERVER_BINARY_REL),
                  _write_bytes(ELF_MAGIC + b"\x00" * 64))))
        check("inventory: zero-byte server binary fails",
              not mutate_tree("empty-binary-tree", lambda r: _replace(
                  os.path.join(r, SERVER_BINARY_REL), _write_empty)))

        # Fix round 7 (D-1/D-2) structural cases: garbage at
        # plausible sizes, truncation, wrong architecture,
        # missing Engine/VERSION, exec/shebang/magic, hardlinks.
        def _chmod(path, mode):
            os.chmod(path, mode)

        check("inventory: truncated ELF (segment bounds) fails",
              not mutate_tree("truncated-elf-tree", lambda r: (
                  _replace(os.path.join(r, SERVER_BINARY_REL),
                           _write_bytes(fake_elf()[:2 * 1024 * 1024])),
                  _chmod(os.path.join(r, SERVER_BINARY_REL), 0o755))))
        check("inventory: wrong-architecture ELF fails",
              not mutate_tree("wrongarch-elf-tree", lambda r: (
                  _replace(os.path.join(r, SERVER_BINARY_REL),
                           _write_bytes(fake_elf(machine=0x28))),
                  _chmod(os.path.join(r, SERVER_BINARY_REL), 0o755))))
        check("inventory: ELF magic + padding fails",
              not mutate_tree("padded-elf-tree", lambda r: (
                  _replace(os.path.join(r, SERVER_BINARY_REL),
                           _write_bytes(ELF_MAGIC + b"\x00" * MIN_BINARY_BYTES)),
                  _chmod(os.path.join(r, SERVER_BINARY_REL), 0o755))))
        check("inventory: missing Engine directory fails",
              not mutate_tree("no-engine-tree", lambda r: __import__(
                  "shutil").rmtree(os.path.join(r, "Engine"))))
        check("inventory: missing VERSION file fails",
              not mutate_tree("no-version-tree", lambda r: os.remove(
                  os.path.join(r, "VERSION"))))
        check("inventory: non-executable launcher fails",
              not mutate_tree("noexec-launcher-tree", lambda r: _chmod(
                  os.path.join(r, "CarlaUE4.sh"), 0o644)))
        check("inventory: non-executable server binary fails",
              not mutate_tree("noexec-binary-tree", lambda r: _chmod(
                  os.path.join(r, SERVER_BINARY_REL), 0o644)))
        check("inventory: non-shebang launcher fails",
              not mutate_tree("noshebang-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(b"echo hi\n" + b"#" * 100)),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))
        check("inventory: map without package magic fails",
              not mutate_tree("badmagic-map-tree", lambda r: _replace(
                  os.path.join(r, MAPS_REL, "Town01.umap"),
                  _write_bytes(b"\x00" * MIN_MAP_BYTES))))
        _ext_binary = os.path.join(td, "external-binary")
        with open(_ext_binary, "wb") as f:
            f.write(fake_elf())
        os.chmod(_ext_binary, 0o755)
        check("inventory: hardlinked server binary fails",
              not mutate_tree("hardlink-binary-tree", lambda r: _replace(
                  os.path.join(r, SERVER_BINARY_REL),
                  lambda p: os.link(_ext_binary, p))))

        # Fix round 8 (Sol r8 defects 1-4): ELF load/entry
        # metadata, PT_INTERP, launcher usability, Engine
        # payload, VERSION content, .umap header sanity.
        def _elf_tree(name, data):
            return not mutate_tree(name, lambda r: (
                _replace(os.path.join(r, SERVER_BINARY_REL),
                         _write_bytes(data)),
                _chmod(os.path.join(r, SERVER_BINARY_REL), 0o755)))

        check("inventory: ET_REL binary fails",
              _elf_tree("etrel-elf-tree", fake_elf(etype=1)))
        check("inventory: non-executable entry segment fails",
              _elf_tree("noexec-seg-elf-tree", fake_elf(pflags=4)))
        check("inventory: BSS entry fails",
              _elf_tree("bss-entry-elf-tree", fake_elf(
                  entry=0x401800, filesz=0x1000, memsz=0x2000)))
        check("inventory: memsz<filesz fails",
              _elf_tree("memsz-elf-tree", fake_elf(
                  filesz=0x2000, memsz=0x1000)))
        check("inventory: vaddr/offset incongruence fails",
              _elf_tree("incongruent-elf-tree", fake_elf(
                  vaddr=0x400123, offset=0, align=0x1000)))
        check("inventory: virtual extent wrap fails",
              _elf_tree("wrap-elf-tree", fake_elf(
                  vaddr=(1 << 64) - 0x800, filesz=0x1000,
                  memsz=0x1000, entry=(1 << 64) - 0x800, align=1)))
        check("inventory: unterminated PT_INTERP fails",
              _elf_tree("interp-elf-tree", fake_elf(
                  interp=b"/lib64/ld-linux-x86-64.so.2")))
        check("inventory: terminated PT_INTERP passes",
              mutate_tree("interp-ok-elf-tree", lambda r: (
                  _replace(os.path.join(r, SERVER_BINARY_REL),
                           _write_bytes(fake_elf(
                               interp=b"/lib64/ld-linux-x86-64.so.2\x00"))),
                  _chmod(os.path.join(r, SERVER_BINARY_REL), 0o755))))

        def _launcher_tree(name, data, mode=0o755):
            return not mutate_tree(name, lambda r: (
                _replace(os.path.join(r, "CarlaUE4.sh"),
                         _write_bytes(data)),
                _chmod(os.path.join(r, "CarlaUE4.sh"), mode)))

        _invoke = (b"exec ./CarlaUE4/Binaries/Linux/"
                   b"CarlaUE4-Linux-Shipping \"$@\"\n")
        check("inventory: missing-interpreter launcher fails",
              _launcher_tree("badinterp-launcher-tree",
                             b"#!/missing/interpreter\n" + _invoke
                             + b"#" * 64))
        check("inventory: CRLF shebang launcher fails",
              _launcher_tree("crlf-launcher-tree",
                             b"#!/bin/sh\r\n" + _invoke + b"#" * 64))
        check("inventory: exec-only (0111) launcher fails",
              _launcher_tree("exec-only-launcher-tree",
                             b"#!/bin/sh\n" + _invoke + b"#" * 64,
                             mode=0o111))
        check("inventory: exit-0 stub launcher fails",
              _launcher_tree("stub-launcher-tree",
                             b"#!/bin/sh\nexit 0\n" + b"#" * 64))
        check("inventory: filename-mention-only launcher fails",
              _launcher_tree("mention-launcher-tree",
                             b"#!/bin/sh\necho CarlaUE4-Linux-Shipping\n"
                             + b"#" * 64))
        check("inventory: empty Engine directory fails",
              not mutate_tree("empty-engine-tree", lambda r: os.remove(
                  os.path.join(r, "Engine", "Binaries", "Linux",
                               "libfake-runtime.so"))))
        check("inventory: wrong VERSION content fails",
              not mutate_tree("bad-version-tree", lambda r: _replace(
                  os.path.join(r, "VERSION"), _write_bytes(b"9.9.9\n"))))
        check("inventory: magic+zero .umap header fails",
              not mutate_tree("zeroed-umap-tree", lambda r: _replace(
                  os.path.join(r, MAPS_REL, "Town01.umap"),
                  _write_bytes(UMAP_MAGIC
                               + b"\x00" * (MIN_MAP_BYTES - 4)))))

        # Fix round 9 (Sol r9 defects 3-6): ELF segment end at
        # exactly 2^64, launcher target resolution + CRLF
        # command lines, FIFO Engine payload, contradictory
        # .umap summary prefix.
        check("inventory: ELF segment end at 2^64 fails",
              _elf_tree("end64-elf-tree", fake_elf(
                  vaddr=(1 << 64) - 0x1000, filesz=0x1000,
                  memsz=0x1000, entry=(1 << 64) - 0x1000, align=1)))
        check("inventory: launcher invoking missing target fails",
              _launcher_tree("missing-target-launcher-tree",
                             b"#!/bin/sh\nexec ./missing/"
                             b"CarlaUE4-Linux-Shipping \"$@\"\n"
                             + b"#" * 64))
        check("inventory: bare-name launcher command fails",
              _launcher_tree("bare-name-launcher-tree",
                             b"#!/bin/sh\nCarlaUE4-Linux-Shipping\n"
                             + b"#" * 64))
        check("inventory: CRLF command launcher fails",
              _launcher_tree("crlf-command-launcher-tree",
                             b"#!/bin/sh\n./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\r\n"
                             + b"#" * 64))
        check("inventory: non-derived variable launcher fails",
              _launcher_tree("home-var-launcher-tree",
                             b"#!/bin/sh\n\"$HOME/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: UE4 variable launcher passes",
              mutate_tree("ue4-var-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(
                               b"#!/bin/sh\n"
                               b"UE4_TRUE_SCRIPT_NAME=$(echo \"$0\" "
                               b"| xargs readlink -f)\n"
                               b"UE4_PROJECT_ROOT=$(dirname "
                               b"\"$UE4_TRUE_SCRIPT_NAME\")\n"
                               b"chmod +x \"$UE4_PROJECT_ROOT/"
                               b"CarlaUE4/Binaries/Linux/"
                               b"CarlaUE4-Linux-Shipping\"\n"
                               b"\"$UE4_PROJECT_ROOT/CarlaUE4/"
                               b"Binaries/Linux/"
                               b"CarlaUE4-Linux-Shipping\" "
                               b"CarlaUE4 \"$@\"\n")),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))

        # Fix round 10 (Sol r10 defects 1-2): component-walking
        # resolution with fully tracked assignment suffixes,
        # and a carriage-return scan covering lines after the
        # invocation.
        check("inventory: $0-derived missing-suffix launcher fails",
              _launcher_tree("missing-suffix-launcher-tree",
                             b"#!/bin/sh\nROOT=\"$(dirname \"$0\")"
                             b"/missing\"\n\"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: missing-component .. launcher fails",
              _launcher_tree("missing-dotdot-launcher-tree",
                             b"#!/bin/sh\nexec ./missing/../CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             + b"#" * 64))
        check("inventory: reassigned-to-missing launcher fails",
              _launcher_tree("reassigned-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\")\n"
                             b"ROOT=$ROOT/missing\nexec \"$ROOT/"
                             b"CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: CRLF after invocation launcher fails",
              _launcher_tree("crlf-after-launcher-tree",
                             b"#!/bin/sh\n./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\ntrue\r\n"
                             + b"#" * 64))
        check("inventory: existing-component .. launcher passes",
              mutate_tree("dotdot-ok-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(
                               b"#!/bin/sh\nexec ./CarlaUE4/../"
                               b"CarlaUE4/Binaries/Linux/"
                               b"CarlaUE4-Linux-Shipping \"$@\"\n"
                               + b"#" * 64)),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))
        check("inventory: tracked dirname variable launcher passes",
              mutate_tree("tracked-var-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(
                               b"#!/bin/sh\nROOT=$(dirname \"$0\")\n"
                               b"exec \"$ROOT/CarlaUE4/Binaries/"
                               b"Linux/CarlaUE4-Linux-Shipping\" "
                               b"\"$@\"\n")),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))

        # Fix round 11 (Sol r11 defects 1-3): kernel symlink
        # semantics before `..`, assignment tracking that
        # matches the shell (dirname operand suffix, trailing
        # comments, literal values, cd/pwd), and a whole-file
        # carriage-return scan with a space/tab comment rule.
        def _symlink_dotdot(root):
            os.makedirs(os.path.join(root, "nested", "deeper"))
            os.symlink("nested/deeper", os.path.join(root, "link"))
            _replace(os.path.join(root, "CarlaUE4.sh"),
                     _write_bytes(
                         b"#!/bin/sh\nexec ./link/../CarlaUE4/"
                         b"Binaries/Linux/"
                         b"CarlaUE4-Linux-Shipping\n" + b"#" * 64))
            _chmod(os.path.join(root, "CarlaUE4.sh"), 0o755)

        check("inventory: symlink .. launcher fails",
              not mutate_tree("symlink-dotdot-launcher-tree",
                              _symlink_dotdot))

        def _symlink_dotdot_ok(root):
            os.symlink("CarlaUE4", os.path.join(root, "link2"))
            _replace(os.path.join(root, "CarlaUE4.sh"),
                     _write_bytes(
                         b"#!/bin/sh\nexec ./link2/../CarlaUE4/"
                         b"Binaries/Linux/"
                         b"CarlaUE4-Linux-Shipping \"$@\"\n"
                         + b"#" * 64))
            _chmod(os.path.join(root, "CarlaUE4.sh"), 0o755)

        check("inventory: symlink .. to real dir launcher passes",
              mutate_tree("symlink-dotdot-ok-launcher-tree",
                          _symlink_dotdot_ok))
        check("inventory: dirname operand suffix launcher fails",
              _launcher_tree("dirname-suffix-launcher-tree",
                             b"#!/bin/sh\nROOT=\"$(dirname "
                             b"\"$0/missing/child\")\"\nexec "
                             b"\"$ROOT/CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: comment reassignment launcher fails",
              _launcher_tree("comment-reassign-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\")\n"
                             b"ROOT=/missing # alternate root\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: literal ROOT launcher fails",
              not mutate_tree("literal-root-launcher-tree",
                              lambda r: (
                                  _replace(
                                      os.path.join(r, "CarlaUE4.sh"),
                                      _write_bytes(
                                          b"#!/bin/sh\nROOT="
                                          + r.encode()
                                          + b"\nexec \"$ROOT/"
                                          b"CarlaUE4/Binaries/"
                                          b"Linux/"
                                          b"CarlaUE4-Linux-"
                                          b"Shipping\"\n"
                                          + b"#" * 64)),
                                  _chmod(os.path.join(
                                      r, "CarlaUE4.sh"), 0o755))))
        check("inventory: cd/pwd variable launcher passes",
              mutate_tree("cd-pwd-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(
                               b"#!/bin/sh\nROOT=\"$(cd "
                               b"\"$(dirname \"$0\")\" && pwd)\"\n"
                               b"exec \"$ROOT/CarlaUE4/Binaries/"
                               b"Linux/CarlaUE4-Linux-Shipping\" "
                               b"\"$@\"\n")),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))
        check("inventory: cd missing variable launcher fails",
              _launcher_tree("cd-missing-launcher-tree",
                             b"#!/bin/sh\nROOT=\"$(cd "
                             b"\"$(dirname \"$0\")/missing\" "
                             b"&& pwd)\"\nexec \"$ROOT/CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: CRLF beyond 256 KiB launcher fails",
              _launcher_tree("crlf-late-launcher-tree",
                             b"#!/bin/sh\nexec ./CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             + b"#" * (300 * 1024) + b"\ntrue\r\n"))
        check("inventory: CR-hash line launcher fails",
              _launcher_tree("cr-hash-launcher-tree",
                             b"#!/bin/sh\nexec ./CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             b"\r# not a comment\n" + b"#" * 64))
        check("inventory: oversize launcher fails",
              _launcher_tree("oversize-launcher-tree",
                             b"#!/bin/sh\nexec ./CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             + b"#" * (1100 * 1024) + b"\n"))

        # Fix round 12 (Sol r12 defects 1-5): the walker's
        # symlink budget is the kernel's (40 traversals per
        # lookup, not per component); assignments in pipeline,
        # background, or conditional segments do not persist
        # to the shell that runs the invocation; single-quoted
        # text never expands; readlink resolves only as a
        # structurally exact command on $0; cd/pwd and dirname
        # operate on logical spellings, not physical paths.
        def _symlink_budget(root, count):
            os.symlink(".", os.path.join(root, "l"))
            _replace(os.path.join(root, "CarlaUE4.sh"),
                     _write_bytes(
                         b"#!/bin/sh\nexec ."
                         + b"/l" * count
                         + b"/CarlaUE4/Binaries/Linux/"
                         b"CarlaUE4-Linux-Shipping \"$@\"\n"
                         + b"#" * 64))
            _chmod(os.path.join(root, "CarlaUE4.sh"), 0o755)

        check("inventory: 41 symlink traversals launcher fails",
              not mutate_tree("symlink-budget41-launcher-tree",
                              lambda r: _symlink_budget(r, 41)))
        check("inventory: 40 symlink traversals launcher passes",
              mutate_tree("symlink-budget40-launcher-tree",
                          lambda r: _symlink_budget(r, 40)))
        check("inventory: pipeline assignment launcher fails",
              _launcher_tree("pipeline-assign-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\") "
                             b"| cat\nexec \"$ROOT/CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: background assignment launcher fails",
              _launcher_tree("background-assign-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\") "
                             b"&\nexec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: conditional assignment launcher fails",
              _launcher_tree("conditional-assign-launcher-tree",
                             b"#!/bin/sh\n: || ROOT=$(dirname "
                             b"\"$0\")\nexec \"$ROOT/CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: && assignment launcher passes",
              mutate_tree("and-assign-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(
                               b"#!/bin/sh\nROOT=$(dirname \"$0\") "
                               b"&& exec \"$ROOT/CarlaUE4/"
                               b"Binaries/Linux/"
                               b"CarlaUE4-Linux-Shipping\" "
                               b"\"$@\"\n")),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))
        check("inventory: single-quoted substitution fails",
              _launcher_tree("squote-subst-launcher-tree",
                             b"#!/bin/sh\nROOT='$(dirname \"$0\")'\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: single-quoted invocation fails",
              _launcher_tree("squote-invoke-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\")\n"
                             b"exec '$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping'\n"
                             + b"#" * 64))
        check("inventory: dirname single-quoted operand fails",
              _launcher_tree("squote-dirname-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname '$0')\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: printf readlink launcher fails",
              _launcher_tree("printf-readlink-launcher-tree",
                             b"#!/bin/sh\nNAME=$(printf \"%s\" "
                             b"readlink \"$0\")\nROOT=$(dirname "
                             b"\"$NAME\")\nexec \"$ROOT/CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: readlink of /missing launcher fails",
              _launcher_tree("readlink-missing-launcher-tree",
                             b"#!/bin/sh\nNAME=$(echo \"$0\" | "
                             b"readlink -f /missing)\n"
                             b"ROOT=$(dirname \"$NAME\")\nexec "
                             b"\"$ROOT/CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: direct readlink launcher passes",
              mutate_tree("direct-readlink-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"NAME=$(readlink -f \"$0\")\n"
                                      b"ROOT=$(dirname \"$NAME\")\n"
                                      b"exec \"$ROOT/CarlaUE4/"
                                      b"Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n")),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))

        def _logical_cd(root, data):
            os.makedirs(os.path.join(root, "nested"))
            os.symlink(".", os.path.join(root, "nested", "link"))
            _replace(os.path.join(root, "CarlaUE4.sh"),
                     _write_bytes(data))
            _chmod(os.path.join(root, "CarlaUE4.sh"), 0o755)

        check("inventory: logical cd symlink .. launcher fails",
              not mutate_tree("logical-cd-launcher-tree",
                              lambda r: _logical_cd(
                                  r, b"#!/bin/sh\nROOT=\"$(cd "
                                  b"\"$(dirname \"$0\")/nested/"
                                  b"link/..\" && pwd)\"\nexec "
                                  b"\"$ROOT/CarlaUE4/Binaries/"
                                  b"Linux/"
                                  b"CarlaUE4-Linux-Shipping\"\n"
                                  + b"#" * 64)))
        check("inventory: logical cd plain .. launcher passes",
              mutate_tree("logical-cd-ok-launcher-tree",
                          lambda r: _logical_cd(
                              r, b"#!/bin/sh\nROOT=\"$(cd "
                              b"\"$(dirname \"$0\")/nested/..\" "
                              b"&& pwd)\"\nexec \"$ROOT/CarlaUE4/"
                              b"Binaries/Linux/"
                              b"CarlaUE4-Linux-Shipping\" "
                              b"\"$@\"\n")))
        check("inventory: dirname of symlink spelling fails",
              not mutate_tree("dirname-spelling-launcher-tree",
                              lambda r: _logical_cd(
                                  r, b"#!/bin/sh\nDIR=\"$(dirname "
                                  b"\"$0\")/nested/link\"\n"
                                  b"ROOT=$(dirname \"$DIR\")\nexec "
                                  b"\"$ROOT/CarlaUE4/Binaries/"
                                  b"Linux/"
                                  b"CarlaUE4-Linux-Shipping\"\n"
                                  + b"#" * 64)))
        check("inventory: dirname of plain spelling passes",
              mutate_tree("dirname-spelling-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nDIR=\"$(dirname "
                                      b"\"$0\")/CarlaUE4/Binaries\"\n"
                                      b"ROOT=$(dirname \"$DIR\")\n"
                                      b"exec \"$ROOT/Binaries/"
                                      b"Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n")),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: plain readlink launcher fails",
              _launcher_tree("plain-readlink-launcher-tree",
                             b"#!/bin/sh\nNAME=$(readlink \"$0\")\n"
                             b"ROOT=$(dirname \"$NAME\")\nexec "
                             b"\"$ROOT/CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: multi-assignment launcher passes",
              mutate_tree("multi-assign-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nA=$(dirname "
                                      b"\"$0\") ROOT=$A\nexec "
                                      b"\"$ROOT/CarlaUE4/Binaries/"
                                      b"Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n")),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: env-prefix assignment does not persist",
              _launcher_tree("env-prefix-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\") "
                             b"true\nexec \"$ROOT/CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: quoted && assignment launcher passes",
              mutate_tree("quoted-and-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(
                               b"#!/bin/sh\nROOT=\"$(dirname "
                               b"\"$0\")\" && exec \"$ROOT/"
                               b"CarlaUE4/Binaries/Linux/"
                               b"CarlaUE4-Linux-Shipping\" "
                               b"\"$@\"\n")),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))
        check("inventory: substitution invocation passes",
              mutate_tree("subst-invoke-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(
                               b"#!/bin/sh\nexec \"$(dirname "
                               b"\"$0\")/CarlaUE4/Binaries/"
                               b"Linux/"
                               b"CarlaUE4-Linux-Shipping\" "
                               b"\"$@\"\n")),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))
        check("inventory: nested dirname launcher passes",
              mutate_tree("nested-dirname-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nROOT=$(dirname "
                                      b"\"$(dirname \"$0\")/"
                                      b"CarlaUE4\")\nexec "
                                      b"\"$ROOT/CarlaUE4/Binaries/"
                                      b"Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n")),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))

        # Fix round 13 (Sol r13 defects 1-5 + residual b):
        # trailing-separator ENOTDIR, operator scope across
        # line continuations, export prior-value expansion,
        # quote-boundary variable pieces, structural xargs
        # options, pwd -P of the logical directory, and
        # backtick substitutions under the $() allowlist.
        def _trailing_slash_link(root, target):
            os.makedirs(os.path.join(root, "alt"))
            os.symlink(target, os.path.join(
                root, "alt", "CarlaUE4-Linux-Shipping"))
            _replace(os.path.join(root, "CarlaUE4.sh"),
                     _write_bytes(
                         b"#!/bin/sh\nexec ./alt/"
                         b"CarlaUE4-Linux-Shipping \"$@\"\n"
                         + b"#" * 64))
            _chmod(os.path.join(root, "CarlaUE4.sh"), 0o755)

        check("inventory: trailing-slash symlink target fails",
              not mutate_tree(
                  "trailing-slash-link-tree",
                  lambda r: _trailing_slash_link(
                      r, "../CarlaUE4/Binaries/Linux/"
                      "CarlaUE4-Linux-Shipping/")))
        check("inventory: plain symlink to binary passes",
              mutate_tree(
                  "plain-link-tree",
                  lambda r: _trailing_slash_link(
                      r, "../CarlaUE4/Binaries/Linux/"
                      "CarlaUE4-Linux-Shipping")))
        check("inventory: || newline assignment launcher fails",
              _launcher_tree("or-newline-launcher-tree",
                             b"#!/bin/sh\nROOT=/missing\ntrue ||\n"
                             b"ROOT=$(dirname \"$0\")\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: pipeline newline assignment fails",
              _launcher_tree("pipe-newline-launcher-tree",
                             b"#!/bin/sh\ntrue |\n"
                             b"ROOT=$(dirname \"$0\")\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: backslash-continued invocation passes",
              mutate_tree("backslash-cont-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nROOT=$(dirname "
                                      b"\"$0\")\nexec \"$ROOT/"
                                      b"CarlaUE4/Binaries/Linux/\\\n"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n")),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: export prior-value expansion fails",
              _launcher_tree("export-prior-launcher-tree",
                             b"#!/bin/sh\nexport A=$(dirname "
                             b"\"$0\") ROOT=$A\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: export of prior assignment passes",
              mutate_tree("export-prior-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nA=$(dirname "
                                      b"\"$0\")\nexport ROOT=$A\n"
                                      b"exec \"$ROOT/CarlaUE4/"
                                      b"Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n")),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        # The split-variable fixture keeps its quotes
        # matched (fix round 14, Sol r14 non-blocking): the
        # earlier form ended the exec line with an unmatched
        # quote, so the line was skipped without ever
        # exercising the "$RO" + literal OT boundary. With
        # matched quotes the word expands RO (unset, or
        # /missing in the variant) and must fail on the
        # expansion itself.
        check("inventory: split variable name launcher fails",
              _launcher_tree("split-var-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\")\n"
                             b"exec \"$RO\"OT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\n"
                             + b"#" * 64))
        check("inventory: split variable with RO set fails",
              _launcher_tree("split-var-set-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\")\n"
                             b"RO=/missing\n"
                             b"exec \"$RO\"OT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\n"
                             + b"#" * 64))
        check("inventory: quoted variable piece launcher passes",
              mutate_tree("quoted-piece-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nROOT=$(dirname "
                                      b"\"$0\")\nexec \"$ROOT\"/"
                                      b"CarlaUE4/Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping "
                                      b"\"$@\"\n")),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: xargs -n readlink launcher fails",
              _launcher_tree("xargs-n-launcher-tree",
                             b"#!/bin/sh\nNAME=$(echo \"$0\" | "
                             b"xargs -n readlink -f)\n"
                             b"ROOT=$(dirname \"$NAME\")\nexec "
                             b"\"$ROOT/CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: xargs -r readlink launcher passes",
              mutate_tree("xargs-r-launcher-tree", lambda r: (
                  _replace(os.path.join(r, "CarlaUE4.sh"),
                           _write_bytes(
                               b"#!/bin/sh\nNAME=$(echo \"$0\" | "
                               b"xargs -r readlink -f)\n"
                               b"ROOT=$(dirname \"$NAME\")\n"
                               b"exec \"$ROOT/CarlaUE4/Binaries/"
                               b"Linux/CarlaUE4-Linux-Shipping\" "
                               b"\"$@\"\n")),
                  _chmod(os.path.join(r, "CarlaUE4.sh"), 0o755))))

        # Fix round 14 (Sol r14 defects 1-2): logical-line
        # joining must not invent an invocation (backslash
        # plus trailing spaces is an escaped space, not a
        # continuation; a `#` opening a continued line is
        # literal text), and the xargs NUL-delimiter flags
        # are incompatible with a plain echo producer.
        check("inventory: backslash-space line end fails",
              _launcher_tree("backslash-space-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\")\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/\\  \n"
                             b"CarlaUE4-Linux-Shipping\" \"$@\"\n"
                             + b"#" * 64))
        check("inventory: continued hash suffix fails",
              _launcher_tree("continued-hash-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\")\n"
                             b"exec \"$ROOT\"/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\\\n"
                             b"#suffix \"$@\"\n"
                             + b"#" * 64))
        check("inventory: xargs -0 readlink launcher fails",
              _launcher_tree("xargs-zero-launcher-tree",
                             b"#!/bin/sh\nNAME=$(echo \"$0\" | "
                             b"xargs -0 readlink -f)\n"
                             b"ROOT=$(dirname \"$NAME\")\nexec "
                             b"\"$ROOT/CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: xargs --null readlink fails",
              _launcher_tree("xargs-null-launcher-tree",
                             b"#!/bin/sh\nNAME=$(echo \"$0\" | "
                             b"xargs --null readlink -f)\n"
                             b"ROOT=$(dirname \"$NAME\")\nexec "
                             b"\"$ROOT/CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))

        # Fix round 15 (Sol r15 defects 1-2): quote state
        # carries across physical lines, so an apparent exec
        # inside a multiline quoted assignment is value text
        # the shell never runs; an unterminated quote fails
        # the whole launcher closed; a quote that closes on
        # a later line leaves following commands live.
        check("inventory: single-quoted multiline assignment fails",
              _launcher_tree("squote-multiline-launcher-tree",
                             b"#!/bin/sh\nNOTE='\\\n"
                             b"exec \"./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             b"'\n" + b"#" * 64))
        check("inventory: double-quoted multiline assignment fails",
              _launcher_tree("dquote-multiline-launcher-tree",
                             b"#!/bin/sh\nNOTE=\"\\\\\n"
                             b"exec \"./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\"\n"
                             b"\"\n" + b"#" * 64))
        check("inventory: unterminated quote launcher fails",
              _launcher_tree("unterminated-quote-launcher-tree",
                             b"#!/bin/sh\nexec ./CarlaUE4/"
                             b"Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             b"NOTE='abc\n" + b"#" * 64))
        check("inventory: closed multiline single quote passes",
              mutate_tree("squote-multiline-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nNOTE='hello\n"
                                      b"world'\n"
                                      b"exec ./CarlaUE4/Binaries/"
                                      b"Linux/"
                                      b"CarlaUE4-Linux-Shipping "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: closed multiline double quote passes",
              mutate_tree("dquote-multiline-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nNOTE=\"hello\n"
                                      b"world\"\n"
                                      b"exec ./CarlaUE4/Binaries/"
                                      b"Linux/"
                                      b"CarlaUE4-Linux-Shipping "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        # Fix round 16 (Sol r16 defects 1-3): an escaped
        # space keeps the following `#` inside the word, so
        # `NOTE=prefix\ #'` opens a quote whose body is not
        # a command; a newline inside $() separates
        # commands, so an uncontinued `dirname` newline
        # `"$0"` does not resolve while a backslash- or
        # operator-continued substitution does; and an
        # unquoted heredoc operator fails the launcher
        # closed, so a heredoc body cannot supply the
        # apparent invocation. A `<<` inside quotes or a
        # comment is text, not an operator.
        check("inventory: escaped space before hash assignment fails",
              _launcher_tree("escaped-hash-launcher-tree",
                             b"#!/bin/sh\nNOTE=prefix\\ #'\n"
                             b"exec ./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             b"' # '\n" + b"#" * 64))
        check("inventory: escaped space assignment passes",
              mutate_tree("escaped-space-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"NOTE=prefix\\ value\n"
                                      b"exec ./CarlaUE4/Binaries/"
                                      b"Linux/"
                                      b"CarlaUE4-Linux-Shipping "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: multiline dirname without continuation fails",
              _launcher_tree("multiline-dirname-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname\n"
                             b"\"$0\")\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\" "
                             b"\"$@\"\n" + b"#" * 64))
        check("inventory: continued substitution launcher passes",
              mutate_tree("continued-subst-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"ROOT=$(dirname \\\n"
                                      b"\"$0\")\n"
                                      b"exec \"$ROOT/CarlaUE4/"
                                      b"Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: substitution trailing newline passes",
              mutate_tree("subst-trailing-newline-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"ROOT=$(dirname \"$0\"\n"
                                      b")\n"
                                      b"exec \"$ROOT/CarlaUE4/"
                                      b"Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: cd newline pwd substitution passes",
              mutate_tree("cd-newline-pwd-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"ROOT=$(cd \"$(dirname "
                                      b"\"$0\")\"\npwd)\n"
                                      b"exec \"$ROOT/CarlaUE4/"
                                      b"Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: cd split from operand fails",
              _launcher_tree("cd-split-operand-launcher-tree",
                             b"#!/bin/sh\nROOT=$(cd\n"
                             b"\"$(dirname \"$0\")\" && pwd)\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\" "
                             b"\"$@\"\n" + b"#" * 64))
        check("inventory: heredoc body invocation fails",
              _launcher_tree("heredoc-body-launcher-tree",
                             b"#!/bin/sh\n: <<'EOF'\n"
                             b"exec ./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             b"EOF\n" + b"#" * 64))
        check("inventory: herestring launcher fails",
              _launcher_tree("herestring-launcher-tree",
                             b"#!/bin/sh\ncat <<<\"x\"\n"
                             b"exec ./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping \"$@\"\n"
                             + b"#" * 64))
        check("inventory: quoted heredoc marker passes",
              mutate_tree("quoted-heredoc-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"NOTE=\"<<EOF\"\n"
                                      b"# <<EOF\n"
                                      b"exec ./CarlaUE4/Binaries/"
                                      b"Linux/"
                                      b"CarlaUE4-Linux-Shipping "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))

        # Fix round 17 (Sol r17 defects 1-3): heredoc
        # detection follows the innermost context, so a
        # heredoc inside a $() nested in ${...} fails
        # closed instead of certifying its body, while
        # `<<` as ${...} word text stays text; a dangling
        # pipe or conditional, or a `;` with no command
        # before it, makes a substitution a syntax error
        # rather than a resolvable dirname/readlink, while
        # a trailing `;` stays one valid command; and a
        # backslash-newline inside backticks is the inner
        # shell's continuation, so a continued backtick
        # dirname resolves.
        check("inventory: heredoc inside braced substitution fails",
              _launcher_tree("braced-heredoc-launcher-tree",
                             b"#!/bin/sh\nNOTE=${X:-$(cat <<'EOF'\n"
                             b")}\n"
                             b"exec ./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             b"EOF\n"
                             b")}\n" + b"#" * 64))
        check("inventory: heredoc in quoted braced substitution fails",
              _launcher_tree("quoted-braced-heredoc-launcher-tree",
                             b"#!/bin/sh\nNOTE=\"${X:-$(cat <<'EOF'\n"
                             b")}\n"
                             b"exec ./CarlaUE4/Binaries/Linux/"
                             b"CarlaUE4-Linux-Shipping\n"
                             b"EOF\n"
                             b")}\"\n" + b"#" * 64))
        check("inventory: braced default shift text passes",
              mutate_tree("braced-shift-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"NOTE=${X:-<<}\n"
                                      b"exec ./CarlaUE4/Binaries/"
                                      b"Linux/"
                                      b"CarlaUE4-Linux-Shipping "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: dangling pipe dirname fails",
              _launcher_tree("dangling-pipe-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\" |\n)\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: dangling conditional dirname fails",
              _launcher_tree("dangling-cond-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\" &&\n)\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: double semicolon dirname fails",
              _launcher_tree("double-semi-launcher-tree",
                             b"#!/bin/sh\nROOT=$(dirname \"$0\";;)\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: dirname trailing semicolon passes",
              mutate_tree("dirname-semi-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"ROOT=$(dirname \"$0\";)\n"
                                      b"exec \"$ROOT/CarlaUE4/"
                                      b"Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: readlink pipeline trailing semicolon passes",
              mutate_tree("readlink-semi-ok-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\n"
                                      b"NAME=$(echo \"$0\" | "
                                      b"xargs readlink -f;)\n"
                                      b"ROOT=$(dirname \"$NAME\")\n"
                                      b"exec \"$ROOT/CarlaUE4/"
                                      b"Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))
        check("inventory: dangling pipe readlink fails",
              _launcher_tree("dangling-readlink-launcher-tree",
                             b"#!/bin/sh\nNAME=$(readlink -f \"$0\" |)\n"
                             b"ROOT=$(dirname \"$NAME\")\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))
        check("inventory: dangling pipe at EOF fails",
              _launcher_tree("dangling-eof-launcher-tree",
                             b"#!/bin/sh\nexec ./CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping |\n"
                             + b"#" * 64))
        check("inventory: backtick continuation dirname passes",
              mutate_tree("backtick-continued-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nROOT=`dirname \\\n"
                                      b"\"$0\"`\n"
                                      b"exec \"$ROOT/CarlaUE4/"
                                      b"Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n" + b"#" * 64)),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))

        # Fix round 18 (Sol r18 defect 1): `$((` opens an
        # arithmetic frame, so a shift inside it is not a
        # heredoc — braced, top-level, double-quoted, and
        # nested arithmetic all certify with a valid
        # invocation, as dash and bash evaluate them. The
        # frame closes only on `))` at inner-paren depth
        # zero: a spaced or missing close stays
        # unterminated and fails closed, a heredoc inside
        # a $() nested in arithmetic still fails closed
        # (the nested frame is a command context again),
        # and arithmetic as a ROOT source fails closed
        # because arithmetic is frame-balanced, never a
        # $0-derived path.
        def _arith_ok_tree(name, note_lines):
            return mutate_tree(name, lambda r: (
                _replace(os.path.join(r, "CarlaUE4.sh"),
                         _write_bytes(
                             b"#!/bin/sh\n" + note_lines
                             + b"exec ./CarlaUE4/Binaries/"
                             b"Linux/"
                             b"CarlaUE4-Linux-Shipping "
                             b"\"$@\"\n" + b"#" * 64)),
                _chmod(os.path.join(r, "CarlaUE4.sh"),
                       0o755)))

        check("inventory: braced arithmetic shift passes",
              _arith_ok_tree(
                  "braced-arith-launcher-tree",
                  b"NOTE=${X:-$((1 << 2))}\n"))
        check("inventory: top-level arithmetic shift passes",
              _arith_ok_tree(
                  "toplevel-arith-launcher-tree",
                  b"NOTE=$((1 << 2))\n"))
        check("inventory: arithmetic nested parens passes",
              _arith_ok_tree(
                  "arith-parens-launcher-tree",
                  b"NOTE=$(((1+2) << 3))\n"))
        check("inventory: quoted arithmetic shift passes",
              _arith_ok_tree(
                  "quoted-arith-launcher-tree",
                  b"NOTE=\"$((1 << 2))\"\n"))
        check("inventory: nested arithmetic passes",
              _arith_ok_tree(
                  "nested-arith-launcher-tree",
                  b"NOTE=$(( $((1 << 2)) + 1 ))\n"))
        check("inventory: arithmetic braced operand passes",
              _arith_ok_tree(
                  "arith-braced-operand-launcher-tree",
                  b"NOTE=$(( ${X:-1} << 2 ))\n"))
        check("inventory: arithmetic cmdsub operand passes",
              _arith_ok_tree(
                  "arith-cmdsub-operand-launcher-tree",
                  b"NOTE=$(( $(echo 5) + 1 ))\n"))
        check("inventory: arithmetic pipe and and passes",
              _arith_ok_tree(
                  "arith-ops-launcher-tree",
                  b"NOTE=$((1 | 2))\n"
                  b"NOTE2=$((1 && 2))\n"))
        check("inventory: multiline arithmetic passes",
              _arith_ok_tree(
                  "multiline-arith-launcher-tree",
                  b"NOTE=$((1 +\n2))\n"))
        check("inventory: braced arithmetic in cmdsub passes",
              _arith_ok_tree(
                  "cmdsub-braced-arith-launcher-tree",
                  b"NOTE=$(echo ${X:-$((1 << 2))})\n"))
        check("inventory: heredoc in cmdsub in arithmetic fails",
              _launcher_tree(
                  "arith-heredoc-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=$(( $(cat <<'EOF'\n"
                  b"5\n"
                  b"EOF\n"
                  b") + 1 ))\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: unterminated arithmetic fails",
              _launcher_tree(
                  "unterminated-arith-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=$((1 << 2)\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: spaced arithmetic close fails",
              _launcher_tree(
                  "spaced-arith-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=$((1) )\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: arithmetic ROOT source fails",
              _launcher_tree(
                  "arith-root-launcher-tree",
                  b"#!/bin/sh\n"
                  b"ROOT=$((1 << 2))\n"
                  b"exec \"$ROOT/CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\"\n"
                  + b"#" * 64))

        # Fix round 19 (Sol r19 defect 1): a ${...} span
        # inside arithmetic is scanned as its own balanced
        # span — quotes inside its word are live and its
        # parens never move the outer arithmetic depth, as
        # _scan_arith already delegated the span. Counting
        # them rejected `NOTE=$(( ${X:-"("} + 1 ))` (dash
        # and bash assign 2) and certified a launcher whose
        # only exec sat inside a quoted default word
        # (bash assigns 2 without reaching it; dash errors
        # on the arithmetic text — neither runs it). A
        # heredoc inside a $() nested in the span is still
        # a command context and fails closed, and an
        # unterminated span fails closed at EOF.
        check("inventory: braced paren in arithmetic passes",
              _arith_ok_tree(
                  "arith-braced-paren-launcher-tree",
                  b"X=1\n"
                  b"NOTE=$(( ${X:-\"(\"} + 1 ))\n"))
        check("inventory: braced close paren in arithmetic passes",
              _arith_ok_tree(
                  "arith-braced-close-launcher-tree",
                  b"X=1\n"
                  b"NOTE=$(( ${X:-')'} + 1 ))\n"))
        check("inventory: braced cmdsub parens in arithmetic passes",
              _arith_ok_tree(
                  "arith-braced-cmdsub-launcher-tree",
                  b"X=1\n"
                  b"NOTE=$(( ${X:-$(echo '(')} + 1 ))\n"))
        check("inventory: braced length in arithmetic passes",
              _arith_ok_tree(
                  "arith-braced-length-launcher-tree",
                  b"X=hello\n"
                  b"NOTE=$(( ${#X} + 1 ))\n"))
        check("inventory: nested braced paren in arithmetic passes",
              _arith_ok_tree(
                  "arith-nested-braced-launcher-tree",
                  b"X=1\n"
                  b"NOTE=$(( ${X:-${Y:-'('}} + 1 ))\n"))
        check("inventory: braced shift text in arithmetic passes",
              _arith_ok_tree(
                  "arith-braced-shift-launcher-tree",
                  b"X=1\n"
                  b"NOTE=$(( ${X:-<<} + 1 ))\n"))
        check("inventory: braced quoted body in arithmetic fails",
              _launcher_tree(
                  "arith-braced-body-launcher-tree",
                  b"#!/bin/sh\n"
                  b"X=1\n"
                  b"NOTE=$(( ${X:-' )) }\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  b"# ' } + 1 ))\n"
                  + b"#" * 64))
        check("inventory: heredoc in braced cmdsub in arithmetic fails",
              _launcher_tree(
                  "arith-braced-heredoc-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=$(( ${X:-$(cat <<'EOF'\n"
                  b"5\n"
                  b"EOF\n"
                  b")} + 1 ))\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: unterminated braced in arithmetic fails",
              _launcher_tree(
                  "arith-braced-unterm-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=$(( ${X:-1 + 2 ))\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))

        # Fix round 20 (Sol r20 defect 1): a ${...} span
        # is its own frame in _scan_line and _split_ops,
        # sharing _scan_balanced's span boundary: the
        # span's word re-quotes from scratch, so a `}`
        # inside quotes in the word is text and only an
        # unquoted `}` in the span's own quoting context
        # closes it. Counting a double-quoted `}`
        # against a bare brace level closed
        # `NOTE=$(( ${X:-"}"'('} + 1 ))` early and then
        # counted the single-quoted `(` as arithmetic
        # depth (dash and bash assign 2), and _split_ops
        # swallowed a separator after the span. The same
        # frame rule covers braced spans outside
        # arithmetic: parens, `<<`, and `#` inside a
        # span are word text in $() interiors and at top
        # level too, while a heredoc inside a $() nested
        # in the span still fails closed. Bash assigns
        # the single-quoted-brace arithmetic case; dash's
        # arithmetic parser rejects that operand, which
        # stays inside the frame-balance-only arithmetic
        # scope (residual k).
        check("inventory: braced dq brace in arithmetic passes",
              _arith_ok_tree(
                  "arith-braced-dq-brace-launcher-tree",
                  b"X=1\n"
                  b"NOTE=$(( ${X:-\"}\"'('} + 1 ))\n"))
        check("inventory: braced dq brace semicolon passes",
              mutate_tree(
                  "arith-braced-dq-brace-semi-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=$(( ${X:-\"}\"'('} "
                                   b"+ 1 )); exec ./CarlaUE4/"
                                   b"Binaries/Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: braced sq brace in arithmetic passes",
              _arith_ok_tree(
                  "arith-braced-sq-brace-launcher-tree",
                  b"X=1\n"
                  b"NOTE=$(( ${X:-'}'} + 1 ))\n"))
        check("inventory: nested dq braced in arithmetic passes",
              _arith_ok_tree(
                  "arith-nested-dq-braced-launcher-tree",
                  b"X=1; Y=9\n"
                  b"NOTE=$(( ${X:-\"${Y}\"} + 1 ))\n"))
        check("inventory: toplevel dq brace passes",
              mutate_tree(
                  "toplevel-dq-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=${X:-\"}\"}\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: toplevel dq brace semicolon passes",
              mutate_tree(
                  "toplevel-dq-brace-semi-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=${X:-\"}\"}; exec "
                                   b"./CarlaUE4/Binaries/Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: quoted dollarbrace in braced span passes",
              mutate_tree(
                  "quoted-dollarbrace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=${X:-'${'}\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: cmdsub bare parens in braced span passes",
              mutate_tree(
                  "cmdsub-braced-parens-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=$(echo ${X:-((})\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: cmdsub dq brace passes",
              mutate_tree(
                  "cmdsub-dq-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=$(echo ${X:-\"}\"})\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: cmdsub sq brace passes",
              mutate_tree(
                  "cmdsub-sq-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=$(echo ${X:-'}'})\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: cmdsub hash in braced span passes",
              mutate_tree(
                  "cmdsub-braced-hash-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=$(echo ${X:-#})\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: toplevel dq parens in braced span passes",
              mutate_tree(
                  "toplevel-dq-parens-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=${X:-\"))\"}\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: outer dq sq brace passes",
              mutate_tree(
                  "outer-dq-sq-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-'}'}\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: braced dq body in arithmetic fails",
              _launcher_tree(
                  "arith-braced-dq-body-launcher-tree",
                  b"#!/bin/sh\n"
                  b"X=1\n"
                  b"NOTE=$(( ${X:-\" )) }\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  b"\" } + 1 ))\n"
                  + b"#" * 64))
        check("inventory: braced dq body toplevel fails",
              _launcher_tree(
                  "toplevel-dq-body-launcher-tree",
                  b"#!/bin/sh\n"
                  b"X=1\n"
                  b"NOTE=${X:-\" }\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  b"\"}\n"
                  + b"#" * 64))
        check("inventory: heredoc after dq brace in braced span fails",
              _launcher_tree(
                  "braced-dq-heredoc-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=${X:-\"}\"$(cat <<'EOF'\n"
                  b"5\n"
                  b"EOF\n"
                  b")}\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))

        # Fix round 21 (Sol r21 defect 1): a braced span
        # entered from double quotes keeps the enclosing
        # double-quote context for its word: a single
        # quote there is literal text, a double quote
        # opens a nested double-quoted string whose `}`
        # is text, and an unquoted `}` closes the span.
        # Clearing the quote on `${` entry (fix round
        # 20) made the apostrophe in
        # `NOTE="${X:-don't}"; exec ...` open a single
        # quote and hid the launch command, although
        # dash and bash assign `don't` and run the
        # exec. A span entered unquoted keeps fresh
        # quoting, so the same apostrophe unquoted is
        # an unterminated single quote and fails. The
        # frame rule is shared by _scan_line,
        # _split_ops, and _scan_balanced/_scan_arith, so
        # every scanner agrees on the span boundary,
        # including $() and $(( entered from double
        # quotes (command interiors re-quote fresh;
        # arithmetic inherits the enclosing context for
        # its braced spans).
        check("inventory: dq braced apostrophe semicolon passes",
              mutate_tree(
                  "dq-braced-apostrophe-semi-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-don't}\"; "
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq braced apostrophe passes",
              mutate_tree(
                  "dq-braced-apostrophe-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-don't}\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq nested dq brace passes",
              mutate_tree(
                  "dq-nested-dq-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-\"}\"}\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq sq literal brace passes",
              mutate_tree(
                  "dq-sq-literal-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-'}'}\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq braced cmdsub dq brace passes",
              mutate_tree(
                  "dq-braced-cmdsub-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-$(echo "
                                   b"\"}\")}\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq nested braced apostrophe passes",
              mutate_tree(
                  "dq-nested-braced-apostrophe-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-${Y:-don't}}\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: cmdsub dq braced apostrophe passes",
              mutate_tree(
                  "cmdsub-dq-braced-apostrophe-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"$(echo "
                                   b"\"${X:-don't}\")\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq arithmetic braced passes",
              mutate_tree(
                  "dq-arith-braced-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"$(( ${X:-2} + 1 ))\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq arithmetic braced dq paren passes",
              mutate_tree(
                  "dq-arith-braced-dq-paren-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"X=1\n"
                                   b"NOTE=\"$(( ${X:-\"(\"} "
                                   b"+ 1 ))\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq nested dq braced apostrophe passes",
              mutate_tree(
                  "dq-nested-dq-braced-apostrophe-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-\"${Y:-don't}\"}\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: dq bare brace in braced span passes",
              mutate_tree(
                  "dq-bare-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=\"${X:-{}\"\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: unquoted bare brace in braced span passes",
              mutate_tree(
                  "unquoted-bare-brace-launcher-tree",
                  lambda r: (
                      _replace(os.path.join(r, "CarlaUE4.sh"),
                               _write_bytes(
                                   b"#!/bin/sh\n"
                                   b"NOTE=${X:-{}\n"
                                   b"exec ./CarlaUE4/Binaries/"
                                   b"Linux/"
                                   b"CarlaUE4-Linux-Shipping "
                                   b"\"$@\"\n" + b"#" * 64)),
                      _chmod(os.path.join(r, "CarlaUE4.sh"),
                             0o755))))
        check("inventory: unquoted braced apostrophe fails",
              _launcher_tree(
                  "unquoted-braced-apostrophe-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=${X:-don't}\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq braced body exec hidden fails",
              _launcher_tree(
                  "dq-braced-body-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X:-'\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  b"'}\"\n"
                  + b"#" * 64))
        check("inventory: heredoc in dq braced cmdsub fails",
              _launcher_tree(
                  "dq-braced-heredoc-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X:-$(cat <<'EOF'\n"
                  b"5\n"
                  b"EOF\n"
                  b")}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))

        # Fix round 22 (Sol r22 defect 1): braced-span
        # word quoting is operator-aware. The default,
        # assign, error, and alternate words keep the
        # enclosing double-quote context (an apostrophe
        # is literal), while trim, substitution, and
        # case-modification patterns and substring
        # offsets parse with fresh quoting even inside
        # double quotes: single quotes there quote a
        # literal `"` or `}`, and an unmatched
        # apostrophe is a syntax error in dash and
        # bash. Applying the default-word rule to trim
        # patterns (fix round 21) hid the launch
        # command after `NOTE="${X%'"'}"; exec ...`
        # and treated `NOTE="${X%'}"; exec ...` as
        # balanced. The head parse (indirection and
        # length markers, name, subscript, operator)
        # is shared by _scan_line, _split_ops, and
        # _scan_balanced/_expansion, so every scanner
        # agrees on the span boundary. One lexical
        # quirk is preserved: a double quote inside
        # single quotes in a substitution pattern of
        # a double-quote-entered span loses the
        # closing `}` in dash and bash, so that span
        # fails closed although the same quoting in
        # a trim pattern scans complete.
        def _dq_braced_tree(name, note, semi=False):
            return mutate_tree(
                name, lambda r: (
                    _replace(os.path.join(r, "CarlaUE4.sh"),
                             _write_bytes(
                                 b"#!/bin/sh\n"
                                 + note
                                 + (b"; " if semi else b"\n")
                                 + b"exec ./CarlaUE4/Binaries/"
                                 b"Linux/"
                                 b"CarlaUE4-Linux-Shipping "
                                 b"\"$@\"\n" + b"#" * 64)),
                    _chmod(os.path.join(r, "CarlaUE4.sh"),
                           0o755)))

        check("inventory: dq trim sq dq semicolon passes",
              _dq_braced_tree(
                  "dq-trim-sq-dq-semi-launcher-tree",
                  b"NOTE=\"${X%\'\"\'}\"", semi=True))
        check("inventory: dq trim sq dq passes",
              _dq_braced_tree(
                  "dq-trim-sq-dq-launcher-tree",
                  b"NOTE=\"${X%\'\"\'}\""))
        check("inventory: dq trim hash sq dq passes",
              _dq_braced_tree(
                  "dq-trim-hash-sq-dq-launcher-tree",
                  b"NOTE=\"${X#\'\"\'}\""))
        check("inventory: dq trim hashhash sq dq passes",
              _dq_braced_tree(
                  "dq-trim-hashhash-sq-dq-launcher-tree",
                  b"NOTE=\"${X##\'\"\'}\""))
        check("inventory: dq trim pctpct sq dq passes",
              _dq_braced_tree(
                  "dq-trim-pctpct-sq-dq-launcher-tree",
                  b"NOTE=\"${X%%\'\"\'}\""))
        check("inventory: dq trim dq brace passes",
              _dq_braced_tree(
                  "dq-trim-dq-brace-launcher-tree",
                  b"NOTE=\"${X%\"}\"}\""))
        check("inventory: dq trim sq brace passes",
              _dq_braced_tree(
                  "dq-trim-sq-brace-launcher-tree",
                  b"NOTE=\"${X%\'}\'}\""))
        check("inventory: dq subst sq brace passes",
              _dq_braced_tree(
                  "dq-subst-sq-brace-launcher-tree",
                  b"NOTE=\"${X/\'}\'/y}\""))
        check("inventory: dq subst repl sq brace passes",
              _dq_braced_tree(
                  "dq-subst-repl-sq-brace-launcher-tree",
                  b"NOTE=\"${X/b/\'}\'}\""))
        check("inventory: dq subst dq brace passes",
              _dq_braced_tree(
                  "dq-subst-dq-brace-launcher-tree",
                  b"NOTE=\"${X/\"}\"/y}\""))
        check("inventory: dq assign apostrophe passes",
              _dq_braced_tree(
                  "dq-assign-apostrophe-launcher-tree",
                  b"NOTE=\"${X:=don't}\""))
        check("inventory: dq alternate apostrophe passes",
              _dq_braced_tree(
                  "dq-alternate-apostrophe-launcher-tree",
                  b"NOTE=\"${X:+don't}\""))
        check("inventory: dq nested trim sq dq passes",
              _dq_braced_tree(
                  "dq-nested-trim-sq-dq-launcher-tree",
                  b"NOTE=\"${X:-${Y%\'\"\'}}\""))
        check("inventory: dq length passes",
              _dq_braced_tree(
                  "dq-length-launcher-tree",
                  b"NOTE=\"${#X}\""))
        check("inventory: dq positional trim sq dq passes",
              _dq_braced_tree(
                  "dq-positional-trim-sq-dq-tree",
                  b"NOTE=\"${1%\'\"\'}\""))
        check("inventory: unquoted trim sq dq passes",
              _dq_braced_tree(
                  "unquoted-trim-sq-dq-launcher-tree",
                  b"NOTE=${X%\'\"\'}\n".rstrip(b"\n")))
        check("inventory: unquoted trim sq brace passes",
              _dq_braced_tree(
                  "unquoted-trim-sq-brace-launcher-tree",
                  b"NOTE=${X%\'}\'}"))
        check("inventory: dq trim unmatched apostrophe fails",
              _launcher_tree(
                  "dq-trim-unmatched-apostrophe-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X%'}\"; "
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq trim dont fails",
              _launcher_tree(
                  "dq-trim-dont-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X%don't}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst dont fails",
              _launcher_tree(
                  "dq-subst-dont-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/b/don't}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst sq dq fails",
              _launcher_tree(
                  "dq-subst-sq-dq-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'\"\'/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq trim body exec hidden fails",
              _launcher_tree(
                  "dq-trim-body-launcher-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X%'\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  b"'}\"\n"
                  + b"#" * 64))

        # Fix round 23 (Sol r23 defects 1-2): the
        # substitution phantom double quote is
        # balance-aware, and unknown operators and
        # malformed subscripts keep their shell
        # frame boundaries. A double quote inside
        # single quotes in a substitution pattern
        # toggles the phantom state: an even count
        # (`'""'`, or two single-quoted segments
        # with one each) restores the balance and
        # the span closes, while an odd count
        # (`'"'`, `'"""'`) leaves the closing `}`
        # quoted in dash and bash. Making the
        # first such double quote permanently
        # unclosable (fix round 22) rejected
        # `NOTE="${X:-${Y/'""'/y}}"`, which both
        # shells skip past to the exec. An unknown
        # operator's word scans with the enclosing
        # context, so the apostrophe in
        # `"${X:-${Y~'}}"` is literal and the
        # nested span closes, while the unquoted
        # `${Y~'}` leaves it unterminated. A bare
        # `}` in a subscript closes the span in
        # dash, so `"${X:-${Y[0}}"` reaches the
        # exec there although bash reports no
        # closing `}`; dash semantics win, as in
        # rounds 18-22.
        check("inventory: dq subst sq dq-dq passes",
              _dq_braced_tree(
                  "dq-subst-sq-dq-dq-launcher-tree",
                  b"NOTE=\"${X/\'\"\"\'/y}\""))
        check("inventory: dq subst sq dq-dq semicolon passes",
              _dq_braced_tree(
                  "dq-subst-sq-dq-dq-semi-launcher-tree",
                  b"NOTE=\"${X/\'\"\"\'/y}\"", semi=True))
        check("inventory: dq nested subst sq dq-dq passes",
              _dq_braced_tree(
                  "dq-nested-subst-sq-dq-dq-tree",
                  b"NOTE=\"${X:-${Y/\'\"\"\'/y}}\""))
        check("inventory: dq subst repl sq dq-dq passes",
              _dq_braced_tree(
                  "dq-subst-repl-sq-dq-dq-tree",
                  b"NOTE=\"${X/a/\'\"\"\'}\""))
        check("inventory: dq subst two sq dq passes",
              _dq_braced_tree(
                  "dq-subst-two-sq-dq-tree",
                  b"NOTE=\"${X/\'a\"\'b\'\"c\'/y}\""))
        check("inventory: dq subst phantom close passes",
              _dq_braced_tree(
                  "dq-subst-phantom-close-tree",
                  b"NOTE=\"${X/\'\"\'/y}\"}\""))
        check("inventory: dq subst dq sq dq passes",
              _dq_braced_tree(
                  "dq-subst-dq-sq-dq-tree",
                  b"NOTE=\"${X/\"\'\"/y}\""))
        check("inventory: dq unknown op apostrophe passes",
              _dq_braced_tree(
                  "dq-unknown-op-apostrophe-tree",
                  b"NOTE=\"${X:-${Y~'}}\""))
        check("inventory: dq unknown op top apostrophe passes",
              _dq_braced_tree(
                  "dq-unknown-op-top-apostrophe-tree",
                  b"NOTE=\"${Y~'}\""))
        check("inventory: dq no-name apostrophe passes",
              _dq_braced_tree(
                  "dq-no-name-apostrophe-tree",
                  b"NOTE=\"${X:-${~'}}\""))
        check("inventory: dq malformed subscript nested passes",
              _dq_braced_tree(
                  "dq-malformed-subscript-nested-tree",
                  b"NOTE=\"${X:-${Y[0}}\""))
        check("inventory: dq malformed subscript passes",
              _dq_braced_tree(
                  "dq-malformed-subscript-tree",
                  b"NOTE=\"${Y[0}\""))
        check("inventory: dq valid subscript passes",
              _dq_braced_tree(
                  "dq-valid-subscript-tree",
                  b"NOTE=\"${Y[0]}\""))
        check("inventory: dq subscript sq brace passes",
              _dq_braced_tree(
                  "dq-subscript-sq-brace-tree",
                  b"NOTE=\"${Y[\'}\']}\""))
        check("inventory: dq subscript nested passes",
              _dq_braced_tree(
                  "dq-subscript-nested-tree",
                  b"NOTE=\"${Y[${Z}]}\""))
        check("inventory: dq subst sq dq-dq-dq fails",
              _launcher_tree(
                  "dq-subst-sq-dq-dq-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'\"\"\"\'/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst sq dq extra brace fails",
              _launcher_tree(
                  "dq-subst-sq-dq-extra-brace-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'\"\'/y}Z}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: unquoted unknown op apostrophe fails",
              _launcher_tree(
                  "unquoted-unknown-op-apostrophe-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=${Y~'}; "
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subscript body exec hidden fails",
              _launcher_tree(
                  "dq-subscript-body-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${Y['\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  b"']}\"\n"
                  + b"#" * 64))

        # Fix round 24 (Sol r24 defect 1): an escaped
        # double quote inside single quotes does not
        # toggle the substitution phantom parity.
        # The parity toggles only on a double quote
        # preceded by an even-length backslash run
        # (zero, two, four, ...), matching the
        # double-quote layer the phantom comes from:
        # `\"` is an escaped quote, `\\"` is an
        # escaped backslash plus a live quote, and
        # `\\\"` is escaped again, in dash and bash
        # alike. Counting every double quote (fix
        # round 23) accepted
        # `NOTE="${X:-${Y/'"'/'\"'}}"`, whose
        # unescaped pattern quote opens the phantom
        # and whose escaped replacement quote leaves
        # it open, and rejected the inverse
        # `NOTE="${X:-${Y/'\"'/y}}"`, which both
        # shells skip past to the exec. The run is
        # the raw backslashes immediately before
        # the quote, so a single-quote boundary
        # resets it: `'\''"'` still toggles, while
        # `'\''\"'` does not.
        check("inventory: dq nested subst sq esc-dq passes",
              _dq_braced_tree(
                  "dq-nested-subst-sq-esc-dq-tree",
                  b"NOTE=\"${X:-${Y/\'\\\"\'/y}}\""))
        check("inventory: dq nested subst sq esc-dq semi passes",
              _dq_braced_tree(
                  "dq-nested-subst-sq-esc-dq-semi-tree",
                  b"NOTE=\"${X:-${Y/\'\\\"\'/y}}\"",
                  semi=True))
        check("inventory: dq subst sq esc-dq passes",
              _dq_braced_tree(
                  "dq-subst-sq-esc-dq-tree",
                  b"NOTE=\"${X/\'\\\"\'/y}\""))
        check("inventory: dq subst repl sq esc-dq passes",
              _dq_braced_tree(
                  "dq-subst-repl-sq-esc-dq-tree",
                  b"NOTE=\"${X/a/\'\\\"\'}\""))
        check("inventory: dq subst sq 3bs dq passes",
              _dq_braced_tree(
                  "dq-subst-sq-3bs-dq-tree",
                  b"NOTE=\"${X/'" + b"\\" * 3
                  + b"\"'/y}\""))
        check("inventory: dq subst sq esc-dq esc-dq passes",
              _dq_braced_tree(
                  "dq-subst-sq-esc-dq-esc-dq-tree",
                  b"NOTE=\"${X/\'\\\"\\\"\'/y}\""))
        check("inventory: dq subst sq esc-dq dq-dq passes",
              _dq_braced_tree(
                  "dq-subst-sq-esc-dq-dq-dq-tree",
                  b"NOTE=\"${X/\'\\\"\"\"\'/y}\""))
        check("inventory: dq nested subst dq 2bs-dq passes",
              _dq_braced_tree(
                  "dq-nested-subst-dq-2bs-dq-tree",
                  b"NOTE=\"${X:-${Y/\'\"\'/'" + b"\\" * 2
                  + b"\"'}}\""))
        check("inventory: dq subst bs-seg esc-dq passes",
              _dq_braced_tree(
                  "dq-subst-bs-seg-esc-dq-tree",
                  b"NOTE=\"${X/\'\\\'\'\\\"\'/y}\""))
        check("inventory: dq trim sq esc-dq passes",
              _dq_braced_tree(
                  "dq-trim-sq-esc-dq-tree",
                  b"NOTE=\"${X%\'\\\"\'}\""))
        check("inventory: unquoted subst sq esc-dq passes",
              _dq_braced_tree(
                  "unquoted-subst-sq-esc-dq-tree",
                  b"NOTE=${X/\'\\\"\'/y}"))
        check("inventory: dq subst sq cmdsub esc-dq passes",
              _dq_braced_tree(
                  "dq-subst-sq-cmdsub-esc-dq-tree",
                  b"NOTE=\"${X/\'$(a\\\"b)\'/y}\""))
        check("inventory: dq subst cmdsub sq esc-dq passes",
              _dq_braced_tree(
                  "dq-subst-cmdsub-sq-esc-dq-tree",
                  b"NOTE=\"${X:-${Y/$(printf "
                  b"\'\\\"\')/y}}\""))
        check("inventory: dq nested subst dq esc-dq fails",
              _launcher_tree(
                  "dq-nested-subst-dq-esc-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X:-${Y/\'\"\'/\'\\\"\'}}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq nested subst dq esc-dq semi fails",
              _launcher_tree(
                  "dq-nested-subst-dq-esc-dq-semi-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X:-${Y/\'\"\'/\'\\\"\'}}\"; "
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst sq 2bs dq fails",
              _launcher_tree(
                  "dq-subst-sq-2bs-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/'" + b"\\" * 2
                  + b"\"'/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst sq 4bs dq fails",
              _launcher_tree(
                  "dq-subst-sq-4bs-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/'" + b"\\" * 4
                  + b"\"'/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst sq esc-dq dq fails",
              _launcher_tree(
                  "dq-subst-sq-esc-dq-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'\\\"\"\'/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst sq dq esc-dq fails",
              _launcher_tree(
                  "dq-subst-sq-dq-esc-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'\"\\\"\'/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst repl sq 2bs dq fails",
              _launcher_tree(
                  "dq-subst-repl-sq-2bs-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'a\'/'" + b"\\" * 2
                  + b"\"'}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst esc-dq dq repl fails",
              _launcher_tree(
                  "dq-subst-esc-dq-dq-repl-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'\\\"\'/\'\"\'}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst bs-seg dq fails",
              _launcher_tree(
                  "dq-subst-bs-seg-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'\\\'\'\"\'/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst phantom esc-close fails",
              _launcher_tree(
                  "dq-subst-phantom-esc-close-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'\"\'\\\"/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))
        check("inventory: dq subst sq cmdsub dq fails",
              _launcher_tree(
                  "dq-subst-sq-cmdsub-dq-tree",
                  b"#!/bin/sh\n"
                  b"NOTE=\"${X/\'$(a\"b)\'/y}\"\n"
                  b"exec ./CarlaUE4/Binaries/Linux/"
                  b"CarlaUE4-Linux-Shipping\n"
                  + b"#" * 64))

        def _pwdp_tree(root, data):
            os.makedirs(os.path.join(root, "nested", "deeper"))
            os.symlink("nested/deeper", os.path.join(root, "link"))
            _replace(os.path.join(root, "CarlaUE4.sh"),
                     _write_bytes(data))
            _chmod(os.path.join(root, "CarlaUE4.sh"), 0o755)

        check("inventory: pwd -P after logical cd passes",
              mutate_tree("pwdp-logical-launcher-tree",
                          lambda r: _pwdp_tree(
                              r, b"#!/bin/sh\nROOT=$(cd "
                              b"\"$(dirname \"$0\")/link/..\" "
                              b"&& pwd -P)\nexec \"$ROOT/"
                              b"CarlaUE4/Binaries/Linux/"
                              b"CarlaUE4-Linux-Shipping\" "
                              b"\"$@\"\n")))
        check("inventory: pwd -P nested binary launcher fails",
              not mutate_tree("pwdp-nested-launcher-tree",
                              lambda r: _pwdp_tree(
                                  r, b"#!/bin/sh\nROOT=$(cd "
                                  b"\"$(dirname \"$0\")/link/..\" "
                                  b"&& pwd -P)\nexec \"$ROOT/"
                                  b"nested/CarlaUE4/Binaries/"
                                  b"Linux/"
                                  b"CarlaUE4-Linux-Shipping\"\n"
                                  + b"#" * 64)))
        check("inventory: backtick dirname launcher passes",
              mutate_tree("backtick-dirname-launcher-tree",
                          lambda r: (
                              _replace(os.path.join(
                                  r, "CarlaUE4.sh"),
                                  _write_bytes(
                                      b"#!/bin/sh\nROOT=`dirname "
                                      b"\"$0\"`\nexec \"$ROOT/"
                                      b"CarlaUE4/Binaries/Linux/"
                                      b"CarlaUE4-Linux-Shipping\" "
                                      b"\"$@\"\n")),
                              _chmod(os.path.join(
                                  r, "CarlaUE4.sh"), 0o755))))

        def _backtick_literal(root):
            os.makedirs(os.path.join(root, "`printf missing`"))
            _replace(os.path.join(root, "CarlaUE4.sh"),
                     _write_bytes(
                         b"#!/bin/sh\nexec \"./`printf missing`/"
                         b"../CarlaUE4/Binaries/Linux/"
                         b"CarlaUE4-Linux-Shipping\" \"$@\"\n"))
            _chmod(os.path.join(root, "CarlaUE4.sh"), 0o755)

        check("inventory: backtick component launcher fails",
              not mutate_tree("backtick-literal-launcher-tree",
                              _backtick_literal))
        check("inventory: backtick printf assignment fails",
              _launcher_tree("backtick-printf-launcher-tree",
                             b"#!/bin/sh\nROOT=`printf missing`\n"
                             b"exec \"$ROOT/CarlaUE4/Binaries/"
                             b"Linux/CarlaUE4-Linux-Shipping\"\n"
                             + b"#" * 64))

        def _fifo_engine(root):
            os.remove(os.path.join(
                root, "Engine", "Binaries", "Linux",
                "libfake-runtime.so"))
            os.mkfifo(os.path.join(
                root, "Engine", "Binaries", "Linux", "payload-pipe"))

        check("inventory: FIFO-only Engine payload fails",
              not mutate_tree("fifo-engine-tree", _fifo_engine))

        def _symlink_engine(root):
            os.remove(os.path.join(
                root, "Engine", "Binaries", "Linux",
                "libfake-runtime.so"))
            os.symlink("/bin/true", os.path.join(
                root, "Engine", "Binaries", "Linux", "payload-link"))

        check("inventory: symlink-only Engine payload fails",
              not mutate_tree("symlink-engine-tree", _symlink_engine))
        check("inventory: 1-byte-header .umap fails",
              not mutate_tree("tiny-header-umap-tree", lambda r: _replace(
                  os.path.join(r, MAPS_REL, "Town01.umap"),
                  _write_bytes(fake_umap(total_header_size=1,
                                         name_offset=0)))))
        check("inventory: name table inside summary .umap fails",
              not mutate_tree("name-in-summary-umap-tree",
                              lambda r: _replace(
                                  os.path.join(r, MAPS_REL, "Town01.umap"),
                                  _write_bytes(fake_umap(name_offset=10)))))
        check("inventory: absurd name count .umap fails",
              not mutate_tree("name-count-umap-tree", lambda r: _replace(
                  os.path.join(r, MAPS_REL, "Town01.umap"),
                  _write_bytes(fake_umap(name_count=100000)))))

        # Fix round 8 (defect 5): malformed marker state is
        # bounded — FIFO reads incomplete and invalidates
        # without blocking; a directory marker invalidates.
        _launcher = os.path.join(good, "CarlaUE4.sh")
        _fifo_marker = os.path.join(td, "fifo-marker")
        os.mkfifo(_fifo_marker)
        check("marker: FIFO marker incomplete, no block",
              _extraction_complete(_fifo_marker, _launcher) is False)
        check("marker: FIFO marker invalidates",
              _invalidate_marker(_fifo_marker)
              and not os.path.lexists(_fifo_marker))
        _dir_marker = os.path.join(td, "dir-marker")
        os.mkdir(_dir_marker)
        with open(os.path.join(_dir_marker, "junk"), "w") as f:
            f.write("x")
        check("marker: directory marker invalidates",
              _invalidate_marker(_dir_marker)
              and not os.path.lexists(_dir_marker))
        _big_marker = os.path.join(td, "big-marker")
        with open(_big_marker, "wb") as f:
            f.write(EXPECTED_TARBALL_SHA256.encode() + b"\n" + b"x" * 8192)
        check("marker: oversize marker incomplete",
              _extraction_complete(_big_marker, _launcher) is False)

        # The r7 garbage-plausible repro at validate level:
        # 64B non-shebang launcher, ELF-magic+2MB zeros binary,
        # 100KB zero maps, no exec bits. Validation must fail
        # AND leave no marker.
        r7 = os.path.join(td, "r7-tree")
        r7_sha = make_tree(r7)
        _replace(os.path.join(r7, "CarlaUE4.sh"),
                 _write_bytes(b"X" * 64))
        _chmod(os.path.join(r7, "CarlaUE4.sh"), 0o644)
        _replace(os.path.join(r7, SERVER_BINARY_REL),
                 _write_bytes(ELF_MAGIC + b"\x00" * (2 * 1024 * 1024)))
        _chmod(os.path.join(r7, SERVER_BINARY_REL), 0o644)
        for _m in EXPECTED_MAP_FILES:
            _replace(os.path.join(r7, MAPS_REL, _m),
                     _write_bytes(b"\x00" * (100 * 1024)))
        r7_marker = os.path.join(r7, ".opg-extraction-complete")
        with open(r7_marker, "w") as f:
            f.write(EXPECTED_TARBALL_SHA256 + "\n")
        ok, _details = _validate_and_mark_tree(
            r7, r7_marker, expected_wheel_sha256=r7_sha)
        check("validate: r7 garbage-plausible tree loses its marker",
              not ok and not os.path.exists(r7_marker)
              and not os.path.exists(r7_marker + ".tmp"))

        # Fix round 7 (D-3): a non-UTF8 marker reads as
        # incomplete instead of raising.
        _bad_marker = os.path.join(td, "binary-marker")
        with open(_bad_marker, "wb") as f:
            f.write(b"\xff\xfe\x00binarygarbage")
        _launcher = os.path.join(good, "CarlaUE4.sh")
        check("marker: non-UTF8 marker incomplete, no raise",
              _extraction_complete(_bad_marker, _launcher) is False)

        # Fix round 7 (D-4): inventory filesystem errors fail
        # closed (check False) instead of propagating.
        from unittest.mock import patch as _patch

        _wheel = os.path.join(good, "PythonAPI", "carla", "dist",
                              WHEEL_NAME)
        _real_open = open

        def _flaky_open(path, *a, **k):
            if str(path) == _wheel:
                raise PermissionError("mocked unreadable wheel")
            return _real_open(path, *a, **k)

        with _patch("builtins.open", _flaky_open):
            _inv = _inventory_tree(good, good_wheel_sha)
        check("inventory: unreadable wheel fails closed",
              _inv["ok"] is False and _inv["checks"]["wheel_sha256"] is False)
        with _patch("os.listdir",
                    side_effect=PermissionError("mocked listdir")):
            _inv = _inventory_tree(good, good_wheel_sha)
        check("inventory: listdir failure fails closed",
              _inv["ok"] is False and _inv["checks"]["expected_maps"] is False)

        # Fix round 7 (D-9): tarball hash gate semantics.
        check("hash gate: exit 0 + pin first field passes",
              _tarball_hash_ok({"exit": 0, "stdout":
                                EXPECTED_TARBALL_SHA256 + "  /vol/x"}))
        check("hash gate: exit 1 with pin in stdout fails",
              not _tarball_hash_ok({"exit": 1, "stdout":
                                    EXPECTED_TARBALL_SHA256 + "  /vol/x"}))
        check("hash gate: pin not in first field fails",
              not _tarball_hash_ok({"exit": 0, "stdout":
                                    "0" * 64 + " " + EXPECTED_TARBALL_SHA256}))
        check("hash gate: timeout exit fails",
              not _tarball_hash_ok({"exit": "timeout", "stdout":
                                    EXPECTED_TARBALL_SHA256}))

        # The exact r6 repro at validate level: pinned wheel,
        # binary symlinked outside the tree, zero-byte launcher
        # and maps, current-hash marker present. Validation must
        # fail AND leave no marker.
        r6 = os.path.join(td, "r6-tree")
        r6_sha = make_tree(r6)
        _replace(os.path.join(r6, SERVER_BINARY_REL),
                 lambda p: os.symlink("/bin/true", p))
        _replace(os.path.join(r6, "CarlaUE4.sh"), _write_empty)
        for _m in EXPECTED_MAP_FILES:
            _replace(os.path.join(r6, MAPS_REL, _m), _write_empty)
        r6_marker = os.path.join(r6, ".opg-extraction-complete")
        with open(r6_marker, "w") as f:
            f.write(EXPECTED_TARBALL_SHA256 + "\n")
        ok, _details = _validate_and_mark_tree(
            r6, r6_marker, expected_wheel_sha256=r6_sha)
        check("validate: r6 symlink/zero-byte tree loses its marker",
              not ok and not os.path.exists(r6_marker)
              and not os.path.exists(r6_marker + ".tmp"))

        # The r5 defect path: current-hash marker + launcher on an
        # incomplete tree. Validation must fail AND leave no
        # marker (or tmp marker) behind.
        bad = os.path.join(td, "bad-tree")
        os.mkdir(bad)
        bad_marker = os.path.join(bad, ".opg-extraction-complete")
        with open(os.path.join(bad, "CarlaUE4.sh"), "w") as f:
            f.write("#!/bin/sh\n")
        with open(bad_marker, "w") as f:
            f.write(EXPECTED_TARBALL_SHA256 + "\n")
        ok, _details = _validate_and_mark_tree(
            bad, bad_marker, expected_wheel_sha256=good_wheel_sha)
        check("validate: marker+launcher with failing inventory "
              "leaves NO marker",
              not ok and not os.path.exists(bad_marker)
              and not os.path.exists(bad_marker + ".tmp"))

        # Complete tree: marker written after inventory, carrying
        # the pinned tarball hash.
        good_marker = os.path.join(good, ".opg-extraction-complete")
        ok, _details = _validate_and_mark_tree(
            good, good_marker, expected_wheel_sha256=good_wheel_sha)
        marker_ok = False
        if os.path.isfile(good_marker):
            with open(good_marker) as f:
                marker_ok = f.read().strip() == EXPECTED_TARBALL_SHA256
        check("validate: complete tree gets marker with pinned hash",
              ok and marker_ok)

        # Re-validation of a certified tree renews the marker only
        # after the inventory passes again.
        ok, _details = _validate_and_mark_tree(
            good, good_marker, expected_wheel_sha256=good_wheel_sha)
        check("validate: certified tree re-validates and renews marker",
              ok and os.path.isfile(good_marker))

        # Damage a certified tree (delete the server binary): the
        # next validation must fail and strip the marker.
        os.remove(os.path.join(good, SERVER_BINARY_REL))
        ok, _details = _validate_and_mark_tree(
            good, good_marker, expected_wheel_sha256=good_wheel_sha)
        check("validate: damaged certified tree loses its marker",
              not ok and not os.path.exists(good_marker))

    # Fix round 7 (D-8): a present-but-broken Modal SDK must not
    # crash --offline-check. Re-run this file as a subprocess
    # with fake `modal` modules (plain ImportError at import;
    # App construction raising) and require exit 0. The child
    # skips its own subprocess checks via OPG_T21_OFFLINE_CHILD.
    if not os.environ.get("OPG_T21_OFFLINE_CHILD"):
        import sys as _sys

        with tempfile.TemporaryDirectory() as _td:
            for _name, _body in (
                ("importerror",
                 'raise ImportError("modal present but broken")\n'),
                ("appraise",
                 "class App:\n"
                 "    def __init__(self, *a, **k):\n"
                 "        raise RuntimeError('App failed')\n"),
                # Fix round 8 (defect 12): App/Volume/Image and
                # decorators succeed but Dict.from_name raises.
                ("dictraise",
                 "class _Fn:\n"
                 "    def function(self, *a, **k):\n"
                 "        return lambda f: f\n"
                 "    def local_entrypoint(self, *a, **k):\n"
                 "        return lambda f: f\n"
                 "class App(_Fn):\n"
                 "    def __init__(self, *a, **k):\n"
                 "        pass\n"
                 "class _Vol:\n"
                 "    @staticmethod\n"
                 "    def from_name(*a, **k):\n"
                 "        return object()\n"
                 "Volume = _Vol\n"
                 "class _Img:\n"
                 "    @staticmethod\n"
                 "    def from_registry(*a, **k):\n"
                 "        return _Img()\n"
                 "    def apt_install(self, *a, **k):\n"
                 "        return self\n"
                 "    def add_local_dir(self, *a, **k):\n"
                 "        return self\n"
                 "Image = _Img\n"
                 "class _Dict:\n"
                 "    @staticmethod\n"
                 "    def from_name(*a, **k):\n"
                 "        raise RuntimeError('Dict failed')\n"
                 "Dict = _Dict\n"),
                # Fix round 9 (defect 7): constructors succeed
                # but App.function()/local_entrypoint() raise at
                # registration time.
                ("fnraise",
                 "class _Fn:\n"
                 "    def function(self, *a, **k):\n"
                 "        raise RuntimeError('function failed')\n"
                 "    def local_entrypoint(self, *a, **k):\n"
                 "        raise RuntimeError('entrypoint failed')\n"
                 "class App(_Fn):\n"
                 "    def __init__(self, *a, **k):\n"
                 "        pass\n"
                 "class _Vol:\n"
                 "    @staticmethod\n"
                 "    def from_name(*a, **k):\n"
                 "        return object()\n"
                 "Volume = _Vol\n"
                 "class _Img:\n"
                 "    @staticmethod\n"
                 "    def from_registry(*a, **k):\n"
                 "        return _Img()\n"
                 "    def apt_install(self, *a, **k):\n"
                 "        return self\n"
                 "    def add_local_dir(self, *a, **k):\n"
                 "        return self\n"
                 "Image = _Img\n"
                 "class _Dict:\n"
                 "    @staticmethod\n"
                 "    def from_name(*a, **k):\n"
                 "        return object()\n"
                 "Dict = _Dict\n"),
            ):
                _fake = os.path.join(_td, _name)
                os.mkdir(_fake)
                with open(os.path.join(_fake, "modal.py"), "w") as f:
                    f.write(_body)
                _env = dict(os.environ, PYTHONPATH=_fake,
                            OPG_T21_OFFLINE_CHILD="1")
                _p = subprocess.run(
                    [_sys.executable, os.path.abspath(__file__),
                     "--offline-check"],
                    capture_output=True, text=True, env=_env,
                    timeout=600)
                check(f"sdk: broken modal ({_name}) offline-check "
                      "still passes", _p.returncode == 0)
            # Fix round 9 (defect 7): the decorator guard itself,
            # exercised without --offline-check in argv (so the
            # offline import short-circuit cannot mask it):
            # importing the module with a registration-raising
            # SDK must succeed and leave plain callables behind.
            _import_code = (
                "import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location("
                "'modal_probe_fnraise', sys.argv[1])\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "assert callable(mod._offline_checks)\n"
                "assert callable(mod.stage0)\n"
                "print('import-ok')\n")
            _env = dict(os.environ,
                        PYTHONPATH=os.path.join(_td, "fnraise"))
            _p = subprocess.run(
                [_sys.executable, "-c", _import_code,
                 os.path.abspath(__file__)],
                capture_output=True, text=True, env=_env, timeout=600)
            check("sdk: registration-raising modal imports "
                  "(fix round 9, defect 7)",
                  _p.returncode == 0 and "import-ok" in _p.stdout)

    # Source scan: every runner uses the fail-closed builder, the
    # semicolon form is gone, stage0 gates on the marker, the r5
    # invalidation ordering holds (invalidate -> inventory ->
    # marker write), the r6 inventory hardening and pre-extraction
    # invalidation are present, with a guarded Modal import.
    src = open(__file__).read()
    check("source: >=6 runners use _nonroot_setup_cmd",
          src.count("_nonroot_setup_cmd(local_dir)") >= 6)
    check("source: no semicolon nonroot setup remains",
          ("chmod 700 /tmp/xdg" + "; id carla") not in src)
    check("source: stage0 gates extraction on _extraction_complete",
          "if _extraction_complete():" in src)
    check("source: stage0 no longer trusts CarlaUE4.sh alone",
          ("os.path.exists(f\"{CARLA_DIR}" + '/CarlaUE4.sh\")') not in src)
    check("source: stage0 certifies via _validate_and_mark_tree",
          "_validate_and_mark_tree()" in src)
    _helper = src[src.index("def _validate_and_mark_tree"):]
    check("source: marker invalidated before inventory, written after",
          _helper.index("_invalidate_marker(marker_path)")
          < _helper.index("_inventory_tree(")
          < _helper.index('marker_path + ".tmp"'))
    check("source: inventory checks server binary and expected maps",
          "SERVER_BINARY_REL" in src and "EXPECTED_MAP_FILES" in src
          and '"server_binary"' in src and '"expected_maps"' in src)
    check("source: inventory rejects symlinks via lstat regular-file "
          "check with size floors and ELF magic",
          "_regular_file_ok" in src and "os.lstat" in src
          and "stat.S_ISREG" in src and "ELF_MAGIC" in src
          and "MIN_BINARY_BYTES" in src and "MIN_MAP_BYTES" in src
          and "MIN_LAUNCHER_BYTES" in src)
    check("source: r7 structural inventory (ELF parse, package "
          "magic, single-link, Engine/VERSION)",
          "_elf_x86_64_ok" in src and "EM_X86_64" in src
          and "UMAP_MAGIC" in src and "st_nlink" in src
          and '"engine_dir"' in src and '"version_file"' in src)
    check("source: tarball hash gates use exact-match helper",
          "_tarball_hash_ok" in src
          and ("EXPECTED_TARBALL_SHA256" + " in ") not in src)
    _stage0 = src[src.index("def stage0():"):]
    check("source: marker invalidated before re-extraction rm -rf",
          _stage0.index('"marker_invalidated_before_extract"')
          < _stage0.index("rm -rf"))
    check("source: Modal SDK import guarded for offline runs",
          "except ImportError:" in src)
    _stage0_body = _stage0[:_stage0.index("\n@_modal_function")]
    _producer_src = src[:src.index("def _offline_checks")]
    check("source: stage0 resumes a mismatched cached tarball "
          "(fix round 8, defect 6)",
          "download_redownload" in _stage0_body
          and "cached tarball sha256 mismatch" not in _stage0_body)
    check("source: plan digests use canonical separators "
          "(fix round 8, defect 9)",
          "json.dumps(plan, sort_keys=True).encode()" not in _producer_src
          and 'separators=(",", ":")' in _producer_src)
    check("source: Modal registration guarded, offline import "
          "skips SDK (fix round 9, defect 7)",
          "def _modal_function" in _producer_src
          and "def _modal_local_entrypoint" in _producer_src
          and '"--offline-check" in sys.argv' in _producer_src
          and "@app.function(" not in _producer_src
          and "@app.local_entrypoint(" not in _producer_src)

    failed = [n for n, ok in checks if not ok]
    print(f"offline checks: {len(checks) - len(failed)}/{len(checks)} pass")
    return 1 if failed else 0


if __name__ == "__main__":
    import sys

    if "--offline-check" in sys.argv:
        raise SystemExit(_offline_checks())
    print("modal_probe.py is a Modal fixture; run with --offline-check "
          "for the local mock checks, or via `modal run` for live stages.")
