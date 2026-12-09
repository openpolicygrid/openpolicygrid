"""Drive two matched loopback arms using fixed caller-owned example controllers."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from opg.crossing_case import HORIZON_TICKS
from opg.crossing_experiment import _private_dir
from opg.external_crossing_plan import make_external_crossing_plan
from opg.policy_wire import MAX_LINE_BYTES, SCHEMA
from opg.practice import _stop, _write_json


_ARMS = ("baseline", "candidate")
_ROLES = ("car", "walker")
_ARM_DEADLINE_SECONDS = 25
_REQUEST_FIELDS = {"schema", "type", "request_id", "tick", "role", "ego", "nearby", "road"}


def _action(role, arm, nearby):
    peer = nearby[0] if nearby else None
    if role == "car":
        go = arm == "candidate" and peer is not None and peer["y"] >= -3.6
        return {"steer": 0, "throttle": .65 if go else 0, "brake": 0 if go else 1}
    if arm == "baseline":
        return {"dx": 0, "dy": 0, "speed": 0}
    speed = 1.4 if peer is not None and peer["x"] >= -7 else .65
    return {"dx": 0, "dy": 1, "speed": speed}


def _controller(role, arm):
    count = 0
    incoming = sys.stdin.buffer
    outgoing = sys.stdout.buffer
    try:
        while raw := incoming.readline(MAX_LINE_BYTES + 1):
            if len(raw) > MAX_LINE_BYTES or not raw.endswith(b"\n") or count >= HORIZON_TICKS:
                raise ValueError("Unexpected observation length or count")
            request = json.loads(raw)
            if (not isinstance(request, dict) or request.keys() != _REQUEST_FIELDS
                    or request["schema"] != SCHEMA or request["type"] != "observation"
                    or request["role"] != role or request["tick"] != count
                    or request["request_id"] != count + 1):
                raise ValueError("Unexpected observation protocol")
            reply = {key: request[key] for key in ("schema", "request_id", "tick", "role")}
            reply.update(type="action", action=_action(role, arm, request["nearby"]))
            outgoing.write((json.dumps(reply, allow_nan=False) + "\n").encode("ascii"))
            outgoing.flush()
            count += 1
        if count != HORIZON_TICKS:
            raise ValueError("The room did not complete the required decision exchanges")
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        print("Example controller stopped before a valid complete exchange sequence.", file=sys.stderr)
        return 2
    return 0


def _run_arm(plan_path, role, arm, output):
    """Own both private pipes, and launch only fixed checked-in code."""
    controller = runner = None
    descriptors = []
    try:
        try:
            request_read, request_write = os.pipe()
            descriptors.extend((request_read, request_write))
            reply_read, reply_write = os.pipe()
            descriptors.extend((reply_read, reply_write))
            controller = subprocess.Popen(
                [sys.executable, "-m", "examples.external_crossing_demo", "--controller", role, arm],
                stdin=request_read, stdout=reply_write,
            )
            runner = subprocess.Popen(
                [sys.executable, "-m", "opg.external_crossing_arm", str(plan_path), arm, str(output)],
                stdin=reply_read, stdout=request_write,
            )
        finally:
            # Only the two children should retain pipe handles after launch.
            for fd in descriptors:
                os.close(fd)

        deadline = time.monotonic() + _ARM_DEADLINE_SECONDS
        while time.monotonic() < deadline:
            arm_exit, controller_exit = runner.poll(), controller.poll()
            if arm_exit not in (None, 0):
                raise RuntimeError(f"The {arm} arm recording failed (exit {arm_exit})")
            if controller_exit not in (None, 0):
                raise RuntimeError(f"The {arm} controller failed (exit {controller_exit})")
            if arm_exit == controller_exit == 0:
                return
            time.sleep(.025)
        raise RuntimeError(f"The {arm} arm exceeded its example deadline")
    finally:
        try:
            if runner is not None:
                # Give the arm recorder a chance to stop its room cleanly first.
                _stop(runner, signal.SIGTERM)
        finally:
            if controller is not None:
                _stop(controller, signal.SIGTERM)


def run_demo(output, *, role="car", seed=13):
    from opg.external_crossing_compare import compare_external_crossing

    if os.name != "posix":
        raise ValueError("The example requires separate POSIX pipes")
    plan = make_external_crossing_plan(seed, role, "demo-baseline", "demo-reactive")
    output = Path(output).absolute()
    _private_dir(output)
    plan_path = output / "plan.json"
    _write_json(plan_path, plan)
    for arm in _ARMS:
        _run_arm(plan_path, role, arm, output / arm)
    result = compare_external_crossing(plan_path, output / "baseline", output / "candidate")
    _write_json(output / "comparison.json", result)
    return result


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if list(args[:1]) == ["--controller"]:
        if len(args) != 3 or args[1] not in _ROLES or args[2] not in _ARMS:
            return 2
        return _controller(args[1], args[2])

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new private experiment directory")
    parser.add_argument("--role", choices=_ROLES, default="car")
    parser.add_argument("--seed", type=int, default=13)
    options = parser.parse_args(args)

    def interrupt(_sig, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        run_demo(options.output, role=options.role, seed=options.seed)
    except KeyboardInterrupt:
        print("External crossing example interrupted.", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"External crossing example: {exc}\n")
    finally:
        signal.signal(signal.SIGTERM, previous)
    print("Saved a verified matched local crossing comparison.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
