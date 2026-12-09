"""Generate a fresh matched comparison from two separate example policy sessions."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic

from .offline_stdio_controller import _frames


_SCHEMA = "opg.policy-stdio.v1"
_HORIZON = 80


def _opg(*args):
    return [sys.executable, "-m", "opg", *map(str, args)]


def _report(path, *args):
    output = subprocess.check_output(_opg(*args), timeout=4)
    with path.open("xb") as stream:
        stream.write(output)


def _drive(scenario, plan, result, arm):
    command = _opg("policy-offline", "car", scenario, result, "--plan", plan,
                   "--arm", arm, "--run-timeout", 8)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        deadline = monotonic() + 10
        try:
            count = 0
            for tick, frame in enumerate(_frames(child.stdout.fileno(), deadline)):
                if (tick >= _HORIZON or type(frame) is not dict
                        or frame.get("schema") != _SCHEMA or frame.get("type") != "observation"
                        or frame.get("role") != "car" or type(frame.get("tick")) is not int
                        or frame["tick"] != tick or type(frame.get("request_id")) is not int
                        or frame["request_id"] != tick + 1):
                    raise ValueError("Unexpected observation")
                move = arm == "candidate" and frame["ego"]["x"] < -3
                reply = {key: frame[key] for key in ("schema", "request_id", "tick", "role")}
                reply.update(type="action", action={"steer": 0, "throttle": int(move),
                                                   "brake": int(not move)})
                child.stdin.write((json.dumps(reply, allow_nan=False) + "\n").encode("utf8"))
                child.stdin.flush()
                count += 1
            child.stdin.close()
            if child.wait(timeout=max(0, deadline - monotonic())) != 0 or count != _HORIZON:
                raise ValueError("Arm did not complete")
        finally:
            if child.poll() is None:
                child.kill()


def generate(directory):
    """Create artifacts in a new directory. A failed run may leave partial evidence."""
    directory = Path(directory)
    directory.mkdir(mode=0o700)
    scenario, plan = directory / "scenario.json", directory / "plan.json"
    _report(scenario, "evaluate", "example", "--seed", 7, "--ticks", _HORIZON)
    _report(plan, "policy-plan", "car", scenario, "--fixed", "stopped",
            "--baseline-label", "hold", "--candidate-label", "approach")
    baseline, candidate = directory / "baseline.json", directory / "candidate.json"
    _drive(scenario, plan, baseline, "baseline")
    _drive(scenario, plan, candidate, "candidate")
    _report(directory / "comparison.json", "policy-compare", plan, baseline, candidate)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory; existing paths are refused")
    args = parser.parse_args(argv)
    if os.name != "posix":
        parser.error("the example requires POSIX pipes")
    try:
        generate(args.output)
    except KeyboardInterrupt:
        return 130
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
        print("policy-comparison-reference: run did not complete; use a new output directory",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
