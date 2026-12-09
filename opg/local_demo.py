"""Exercise the complete one-crosswalk workflow on loopback with scripted controls."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from .encounter import evaluate_encounter

ROLES = ("car", "walker")
MANUAL_ACTIONS = {
    "car": {"steer": 0, "throttle": 0.65, "brake": 0},
    "walker": {"dx": 0, "dy": 1, "speed": 1.25},
}
ANNOUNCEMENT = re.compile(r"^OpenPolicyGrid kinematic-dev: (http://127\.0\.0\.1:\d+)/$", re.M)


def _serve_child():
    """Use the production room lifecycle, with a cross-platform EOF shutdown."""
    from .engine import ToyEngine
    from .server import serve

    shutdown = threading.Event()

    def watch_parent():
        sys.stdin.buffer.read()
        shutdown.set()

    threading.Thread(target=watch_parent, daemon=True).start()
    serve(ToyEngine(), 0, sys.argv[1], shutdown)


def _force_stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def _room(trace, ready_log):
    with ready_log.open("wb") as output:
        child = subprocess.Popen(
            [sys.executable, "-c", "from opg.local_demo import _serve_child; _serve_child()", str(trace)],
            stdin=subprocess.PIPE, stdout=output,
        )
        try:
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and child.poll() is None:
                match = ANNOUNCEMENT.search(ready_log.read_text(encoding="utf-8"))
                if match:
                    yield match.group(1)
                    break
                time.sleep(0.025)
            else:
                raise RuntimeError("The local room did not announce a loopback port")
            child.stdin.close()
            if child.wait(timeout=4):
                raise RuntimeError("The local room did not shut down cleanly")
        finally:
            child.stdin.close()
            _force_stop(child)


def _script_manual(base, manual_role):
    # Do not let loopback traffic pick up a proxy configured in the caller's environment.
    opener = build_opener(ProxyHandler({}))
    token = None

    def call(endpoint, payload=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        with opener.open(Request(base + endpoint, data=body, headers=headers), timeout=2) as response:
            return json.load(response)

    token = call("/join", {"role": manual_role, "mode": "manual"})["token"]
    policy_role = "walker" if manual_role == "car" else "car"
    env = dict(os.environ, no_proxy="127.0.0.1,localhost", NO_PROXY="127.0.0.1,localhost")
    policy = None
    try:
        policy = subprocess.Popen(
            [sys.executable, "-m", "opg.policy", policy_role, "--url", base, "--seconds", "2.5"],
            stdout=subprocess.DEVNULL, env=env,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and policy.poll() is None:
            observed = call("/observation")
            if observed["ego"] and any(actor["role"] == policy_role for actor in observed["nearby"]):
                break
            time.sleep(0.025)
        else:
            raise RuntimeError("The independent policy did not join the local room")
        deadline = time.monotonic() + 1.75
        while time.monotonic() < deadline:
            if policy.poll() is not None:
                raise RuntimeError("The independent policy stopped before the encounter finished")
            observed = call("/observation")
            try:
                call("/action", {"tick": observed["tick"] + 2, "action": MANUAL_ACTIONS[manual_role]})
            except HTTPError as exc:
                # A busy host can advance the target tick between observation and submit.
                with exc:
                    detail = json.load(exc).get("error", "")
                if exc.code != 400 or "tick" not in detail.lower():
                    raise
            time.sleep(0.075)
        if policy.wait(timeout=4):
            raise RuntimeError("The independent policy exited unsuccessfully")
    finally:
        if policy is not None:
            _force_stop(policy)
        try:
            call("/leave", {})
        except OSError:
            pass


def generate(output, manual_role="car", compare_role=None):
    """Generate a trace, counterfactual report, and offline recorded playback."""
    if manual_role not in ROLES or (compare_role is not None and compare_role not in ROLES):
        raise ValueError("Choose car or walker")
    compare_role = manual_role if compare_role is None else compare_role
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Output directory already exists: {output}")
    with tempfile.TemporaryDirectory(prefix="opg-demo-") as home:
        home = Path(home)
        trace = home / "trace.jsonl"
        with _room(trace, home / "ready.log") as url:
            _script_manual(url, manual_role)
        with trace.open("rb") as stream:
            report = evaluate_encounter(stream, role=compare_role)
        (home / "encounter.json").write_text(
            json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        subprocess.run(
            [sys.executable, "-m", "opg.replay", str(trace), str(home / "playback.html")],
            check=True, timeout=10,
        )
        output.mkdir(mode=0o700)
        for name in ("trace.jsonl", "encounter.json", "playback.html"):
            shutil.copyfile(home / name, output / name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory in which to save three demo files")
    parser.add_argument("--manual-role", choices=ROLES, default="car")
    parser.add_argument("--compare-role", choices=ROLES, help="change this role's policy in the paired rerun (default: manual role)")
    args = parser.parse_args(argv)
    try:
        generate(args.output, args.manual_role, args.compare_role)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"OpenPolicyGrid demo: {exc}\n")
    print(f"Saved trace.jsonl, encounter.json, and playback.html to {args.output}")
    print("Scripted manual-mode and independent policy; no human/browser input or CARLA physics.")


if __name__ == "__main__":
    main()
