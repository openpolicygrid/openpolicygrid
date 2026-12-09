"""Run a scripted two-policy local trial and verify its recording."""
import argparse
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from opg.capture_resolve import load_ticket

_READY = re.compile(r"^OpenPolicyGrid kinematic-dev: http://127\.0\.0\.1:(\d+)/$", re.M)
_FILES = ("trace.jsonl", "receipt.json", "capture-ticket.json",
          "trial-audit.json", "capture-study.json")


def _stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def _capture(port, room, peers):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and room.poll() is None:
        if any(peer.poll() is not None for peer in peers):
            break
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
        try:
            conn.request("GET", "/capture-ticket")
            reply = conn.getresponse()
            if reply.status == 200:
                return load_ticket(io.BytesIO(reply.read(4097)))
            if reply.status != 409:
                raise RuntimeError("Capture endpoint did not return an eligible ticket")
        finally:
            conn.close()
        time.sleep(0.01)
    raise RuntimeError("No eligible capture ticket was returned during the paired trial")


def _run_trial(stage, live_start):
    directory = Path(__file__).resolve().parent
    command = [sys.executable, "-m", "opg", "server", "--port", "0",
               "--paired-start", "--trace", str(stage / "trace.jsonl"),
               "--receipt", str(stage / "receipt.json")]
    if live_start is not None:
        command += ["--live-start", str(live_start)]
    peers = []
    announcement = stage / ".room-ready"
    with announcement.open("wb") as stdout:
        room = subprocess.Popen(command, stdout=stdout, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and room.poll() is None:
                line = _READY.search(announcement.read_text(encoding="utf-8"))
                if line:
                    break
                time.sleep(0.01)
            else:
                raise RuntimeError("The local room did not start")
            port = int(line[1])
            for role in ("car", "walker"):
                peers.append(subprocess.Popen(
                    [sys.executable, "-m", "opg", "live-rule",
                     str(directory / f"{role}_rule_policy.json"), "--port", str(port),
                     "--paired-start", "--seconds", "2.5"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ))
            ticket = _capture(port, room, peers)
            deadline = time.monotonic() + 7
            for peer in peers:
                if peer.wait(timeout=max(0, deadline - time.monotonic())) != 0:
                    raise RuntimeError("A paired policy did not finish successfully")
            if room.poll() is not None:
                raise RuntimeError("The local room stopped unexpectedly")
            room.terminate()
            if room.wait(timeout=5) != 0:
                raise RuntimeError("The local room did not shut down cleanly")
        finally:
            for child in peers:
                _stop(child)
            _stop(room)
    return ticket


def _write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n",
                    encoding="utf-8")


def _verify(stage, ticket):
    _write_json(stage / "capture-ticket.json", ticket)
    common = [sys.executable, "-m", "opg"]
    trace = str(stage / "trace.jsonl")
    commands = (
        ("trial-audit.json", ["trial-audit", trace, "--receipt", str(stage / "receipt.json")]),
        ("capture-study.json", ["capture-study", trace, str(stage / "capture-ticket.json"),
                                "--role", "walker", "--baseline", "gap",
                                "--candidate", "walk", "--fixed", "yield", "--ticks", "100"]),
    )
    for name, args in commands:
        with (stage / name).open("wb") as output:
            subprocess.run(common + args, check=True, timeout=6,
                           stdout=output, stderr=subprocess.DEVNULL)
    _write_json(stage / "manifest.json", {
        "schema": "opg.paired-reference.v1",
        "files": {name: hashlib.sha256((stage / name).read_bytes()).hexdigest()
                  for name in _FILES},
    })


def generate(output, *, live_start=None):
    """Publish a new reference directory only after both offline checks pass."""
    if os.name != "posix":
        raise RuntimeError("This reference uses POSIX clean-stop semantics")
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError("Output already exists; choose a new directory")
    with tempfile.TemporaryDirectory(prefix=".opg-paired-reference-",
                                     dir=output.parent.resolve(strict=True)) as temp:
        stage = Path(temp)
        ticket = _run_trial(stage, live_start)
        _verify(stage, ticket)
        output.mkdir()
        moved = []
        try:
            for name in (*_FILES, "manifest.json"):
                (stage / name).replace(output / name)
                moved.append(name)
        except OSError:
            for name in moved:
                (output / name).unlink()
            output.rmdir()
            raise
    return ticket["tick"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new destination directory")
    parser.add_argument("--live-start", type=Path, help="optional validated local pose config")
    args = parser.parse_args(argv)
    try:
        tick = generate(args.output, live_start=args.live_start)
    except (OSError, RuntimeError, ValueError, http.client.HTTPException,
            subprocess.SubprocessError) as exc:
        parser.exit(1, f"Paired reference: {exc}\n")
    print(f"Audited both first actions on simulation tick 1; captured exact tick {tick}.")
    print("Scripted local kinematic loopback only; no human, browser, or CARLA input.")


if __name__ == "__main__":
    main()
