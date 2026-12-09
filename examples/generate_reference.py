"""Run both live Python roles and write a local, trace-seeded reference example."""

import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from opg.compare_view import make_report, render_html
from opg.evidence import EvidenceError, bundle
from opg.evidence_verify import verify
from opg.live_loop import run_live_policy
from opg.scenario import from_trace


_READY = re.compile(r"^OpenPolicyGrid kinematic-dev: (http://127\.0\.0\.1:\d+)/$", re.M)


def _controller(role, url):
    def decide(_):
        if role == "car":
            return {"steer": 0, "throttle": 0.35, "brake": 0}
        return {"dx": 0, "dy": 1, "speed": 0.75}

    stats = run_live_policy(role, decide, seconds=2.0, lead_ticks=3, url=url)
    if stats.accepted == 0:
        raise RuntimeError("Controller did not receive an action acknowledgment")


def _stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _capture(trace, receipt, ready_file):
    children = []
    with ready_file.open("wb") as out:
        room = subprocess.Popen(
            [sys.executable, "-m", "opg.server", "--port", "0", "--trace",
             str(trace), "--receipt", str(receipt)],
            stdout=out, stderr=subprocess.DEVNULL,
        )
        try:
            until = time.monotonic() + 8
            while time.monotonic() < until and room.poll() is None:
                ready = _READY.search(ready_file.read_text(encoding="utf-8"))
                if ready:
                    break
                time.sleep(0.025)
            else:
                raise RuntimeError("Room did not announce its loopback port")

            for role in ("car", "walker"):
                child = subprocess.Popen(
                    [sys.executable, "-c",
                     "import sys; from examples.generate_reference import _controller;"
                     " _controller(*sys.argv[1:])", role, ready.group(1)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                children.append(child)
            deadline = time.monotonic() + 9
            for child in children:
                if child.wait(timeout=max(0, deadline - time.monotonic())):
                    raise RuntimeError("A live controller failed")
            if room.poll() is not None:
                raise RuntimeError("Room exited before clean-stop request")
            room.send_signal(signal.SIGTERM)
            if room.wait(timeout=6) != 0 or not receipt.is_file():
                raise RuntimeError("Room did not produce a clean-stop receipt")
        finally:
            for child in children:
                _stop(child)
            _stop(room)


def _paired_tick(trace):
    with trace.open(encoding="utf-8") as rows:
        next(rows)
        for line in rows:
            frame = json.loads(line)
            applied = {action["role"] for action in frame["applied"].values()
                       if action["source"] == "command" and action["mode"] == "policy"}
            if applied == {"car", "walker"}:
                return frame["tick"]
    raise RuntimeError("No tick contained newly applied commands from both live policies")


def generate(output):
    """Write one local reference run; publish only after all checks pass."""
    if os.name != "posix":
        raise RuntimeError("This example requires POSIX receipt and evidence verification")
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError("Output already exists; choose an unused directory")
    with tempfile.TemporaryDirectory(prefix=".opg-reference-",
                                     dir=output.parent.resolve(strict=True)) as path:
        stage = Path(path)
        private = stage / "local"
        private.mkdir(mode=0o700)
        trace, receipt = private / "trace.jsonl", private / "stop.json"
        _capture(trace, receipt, stage / "room-start.log")
        tick = _paired_tick(trace)
        with trace.open(encoding="utf-8") as rows:
            scenario = from_trace(rows, tick)
        comparison = make_report(scenario, role="walker")
        (private / "walker-comparison.html").write_text(render_html(comparison), encoding="utf-8")
        shared = stage / "shareable"
        manifest = bundle(trace, shared, include_timing=True, encounter_role="walker",
                          tick=tick, receipt=receipt)
        verification = verify(shared)
        if (verification["status"] != "matches_manifest"
                or any(manifest["sections"].get(section) != "included" for section in
                       ("timing_summary", "kinematic_encounter", "clean_stop_receipt"))):
            raise RuntimeError("Expected evidence reports did not pass verification")
        output.mkdir(mode=0o700)
        for directory in (private, shared):
            directory.rename(output / directory.name)
    return tick


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="unused destination (existing parent)")
    args = parser.parse_args(argv)
    try:
        tick = generate(args.output)
    except (OSError, RuntimeError, ValueError, EvidenceError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"OpenPolicyGrid reference: {exc}\n")
    print(f"Both scripted policy roles applied a new command at source tick {tick}.")
    print("Saved local raw artifacts separately from verified shareable reports.")
    print("Loopback kinematic run only; no browser, human input, CARLA, or safety verification.")


if __name__ == "__main__":
    main()
