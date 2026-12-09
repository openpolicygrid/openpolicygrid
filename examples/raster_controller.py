"""Drive a local role from a synthetic occupancy sketch, not a trained model."""

import argparse
import json
import os
import select
import subprocess
import sys
from time import monotonic

from examples.offline_stdio_controller import _frames
from opg.policy_raster import RASTER_SCHEMA, rasterize


def decide(request):
    """Example only: hold unless a marked peer is outside a small center region."""
    sketch = rasterize(request)
    role = sketch["role"]
    peer = "walker" if role == "car" else "car"
    center = sketch["size"] // 2
    cells = sketch["planes"][peer]
    close = any(cells[y][x] for y in range(center - 2, center + 3)
                for x in range(center - 2, center + 3))
    move = sketch["peer_state"] == "marked" and not close
    if role == "car":
        return {"steer": 0, "throttle": 0.2 if move else 0, "brake": 0 if move else 1}
    return {"dx": 0, "dy": 1 if move else 0, "speed": 0.75 if move else 0}


def reply_to(request):
    action = decide(request)
    return {**{key: request[key] for key in ("schema", "request_id", "tick", "role")},
            "type": "action", "action": action}


def _run(command, role, duration):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        deadline = monotonic() + duration
        write_fd = child.stdin.fileno()
        os.set_blocking(write_fd, False)
        last_tick = -1
        try:
            for seq, request in enumerate(_frames(child.stdout.fileno(), deadline), 1):
                if (type(request) is not dict or request.get("role") != role
                        or type(request.get("request_id")) is not int or request["request_id"] != seq
                        or type(request.get("tick")) is not int or request["tick"] <= last_tick):
                    raise ValueError("Unexpected observation sequence")
                reply = reply_to(request)
                last_tick = request["tick"]
                line = (json.dumps(reply, allow_nan=False) + "\n").encode("utf-8")
                remaining = deadline - monotonic()
                if remaining <= 0 or not select.select([], [write_fd], [], remaining)[1]:
                    raise TimeoutError
                if os.write(write_fd, line) != len(line):
                    raise OSError("Incomplete reply write")
            child.stdin.close()
            return child.wait(timeout=max(0, deadline - monotonic()))
        finally:
            if child.poll() is None:
                child.kill()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog=f"Controller-side adapter: {RASTER_SCHEMA}")
    commands = parser.add_subparsers(dest="mode", required=True)
    offline = commands.add_parser("offline")
    offline.add_argument("role", choices=("car", "walker"))
    offline.add_argument("scenario")
    offline.add_argument("result")
    live = commands.add_parser("live")
    live.add_argument("role", choices=("car", "walker"))
    live.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if os.name != "posix":
        parser.error("the example requires POSIX pipes")
    if args.mode == "offline":
        cmd = ["opg.policy_offline", args.role, args.scenario, args.result, "--run-timeout", "12"]
    else:
        cmd = ["opg.policy_stdio", args.role, "--port", str(args.port), "--seconds", "5"]
    try:
        return _run([sys.executable, "-m", *cmd], args.role, 15)
    except KeyboardInterrupt:
        return 130
    except (ValueError, TypeError, KeyError, RecursionError, OSError, subprocess.TimeoutExpired):
        print("raster-controller: bridge did not complete normally", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
