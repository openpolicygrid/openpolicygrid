"""Build the stdlib-only OpenPolicyGrid loopback zip application."""

import argparse
import io
from pathlib import Path
import re
import zipfile


ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "__init__", "__main__", "capture_policy_room", "capture_resolve", "capture_status",
    "capture_study", "capture_ticket", "captured_policy_case", "captured_policy_compare",
    "captured_policy_handoff",
    "client", "encounter", "encounter_plan", "encounter_report", "encounter_study",
    "engine", "evaluate", "live_loop", "live_rule", "live_rule_adapter",
    "live_start", "manual_seat", "observation_receipts", "policy_spec", "portable_runtime",
    "preview_doctor", "preview_seat_spec", "preview_support",
    "paired_room", "termination_verify", "trial_end",
    "practice", "practice_review", "receipt", "room_check", "room_status", "scenario",
    "seat_file", "seat_invites", "server", "study", "trace_audit", "trial_audit",
    # Case publication and stable local artifact reads use these helpers;
    # their standalone commands are not part of the portable CLI.
    "evidence_verify", "paired_pack", "paired_verify",
    # The offline caller-pipe workflow reuses the plan and comparison contracts.
    "policy_compare", "policy_offline", "policy_plan", "policy_stdio", "policy_wire",
)
SOURCE_FILES = tuple(f"opg/{name}.py" for name in MODULES) + ("opg/index.html",)

BOOTSTRAP = r'''"""Entry point for the supported portable OpenPolicyGrid subset."""

import sys

if sys.version_info < (3, 10):
    sys.exit("OpenPolicyGrid portable requires Python 3.10 or newer.")

from pathlib import Path

from opg.portable_runtime import set_archive_path


COMMANDS = ("preview-doctor", "preview-support", "preview-seat-spec", "server", "practice", "paired-room", "termination-verify", "live-rule", "room-status", "room-check",
            "trial-audit", "capture-resolve", "capture-study", "encounter-report",
            "capture-policy-room", "captured-policy-case", "captured-policy-compare", "policy-offline",
            "manual-seat", "policy-stdio", "captured-policy-handoff")
SERVER_OPTIONS = (
    "--port", "--trace", "--receipt", "--live-start", "--paired-start",
    "--decision-receipts", "--seat-invites", "--strict-paired-continuity", "--termination",
)
HELP = """Usage: python openpolicygrid.pyz COMMAND [OPTIONS]

Portable setup and support: preview-doctor, preview-seat-spec, preview-support
Portable loopback commands: server, practice, paired-room, live-rule, room-status, room-check
Portable loopback seats: manual-seat, policy-stdio
Portable local reports: trial-audit, termination-verify, capture-resolve, capture-study, encounter-report
Portable captured policy workflow: capture-policy-room, captured-policy-case,
  policy-offline, captured-policy-compare, captured-policy-handoff
Run a command with --help for its options. For other commands, use the full
OpenPolicyGrid installation.
"""
SERVER_HELP = """Usage: python openpolicygrid.pyz server [OPTIONS]

Start the kinematic server on loopback only.
  --port PORT                  Local HTTP port (default: 8765)
  --trace PATH                 Trace output (default: session.jsonl)
  --receipt PATH               Optional clean-stop receipt
  --live-start PATH            Optional local starting-pose configuration
  --paired-start               Stage both actors before advancing the room
  --strict-paired-continuity   Stop on post-start departure or lease expiry
  --termination PATH           Write strict termination metadata
  --decision-receipts          Record issued observations with applied actions
  --seat-invites PATH          Require private single-use role invites

Native CARLA is not included in the portable build.
"""


def main(argv):
    if not argv or argv in (["-h"], ["--help"]):
        print(HELP, end="")
        return
    if argv == ["--version"]:
        print("openpolicygrid portable VERSION_SENTINEL")
        return
    if argv[0] not in COMMANDS:
        print("Command unavailable in the portable build. See --help or use the full installation.",
              file=sys.stderr)
        return 2
    if argv[0] == "server":
        if argv[1:] in (["-h"], ["--help"]):
            print(SERVER_HELP, end="")
            return
        for argument in argv[1:]:
            # No argparse abbreviations: they could otherwise select CARLA.
            if argument.startswith("-") and not argument.startswith("--"):
                # Negative numeric values are parsed/validated by the server.
                if not argument[1:].isdigit():
                    print("Server options must use their full names; see server --help.",
                          file=sys.stderr)
                    return 2
            if argument.startswith("--") and argument.partition("=")[0] not in SERVER_OPTIONS:
                print("Server option unavailable in the portable build; see server --help.",
                      file=sys.stderr)
                return 2
    set_archive_path(Path(__file__).resolve().parent)
    from opg.__main__ import main as dispatch

    return dispatch(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


def read_version(root):
    project = (root / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([0-9]+(?:\.[0-9]+){2})"\s*$', project, re.M)
    if not match:
        raise ValueError("Could not find a numeric project version in pyproject.toml")
    return match[1]


def source_bytes(root, name):
    path = root / name
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Expected an ordinary allowlisted project file: {name}")
    return path.read_bytes()


def build(output, *, root=ROOT):
    root = root.resolve()
    output = Path(output)
    if output.suffix != ".pyz":
        raise ValueError("Output filename must end with .pyz")
    version = read_version(root)
    files = {name: source_bytes(root, name) for name in SOURCE_FILES}
    files["__main__.py"] = BOOTSTRAP.replace("VERSION_SENTINEL", version).encode("utf-8")
    files[f"openpolicygrid-{version}.dist-info/METADATA"] = (
        f"Metadata-Version: 2.1\nName: openpolicygrid\nVersion: {version}\n"
        "Requires-Python: >=3.10\n"
    ).encode("ascii")

    # Fixed timestamps, ordering, permissions and storage. Build in memory before
    # creating a new output file so failed inputs never leave a partial archive.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in sorted(files.items()):
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content)
    with output.open("xb") as stream:
        stream.write(buffer.getbuffer())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new .pyz path (never overwritten)")
    args = parser.parse_args()
    try:
        build(args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Portable build: {exc}\n")


if __name__ == "__main__":
    main()
