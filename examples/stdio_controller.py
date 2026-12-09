"""Deterministic stand-in for a trusted controller, with no policy SDK imports."""

import argparse
import json
import subprocess
import sys


def _action(role, ego):
    if role == "car":
        drive = ego["x"] < 5
        return {"steer": 0, "throttle": 0.2 if drive else 0, "brake": 0 if drive else 1}
    return {"dx": 0, "dy": 1, "speed": 0.75 if ego["y"] < 5 else 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("car", "walker"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--seconds", type=float, default=5.0)
    args = parser.parse_args(argv)
    if not 0 < args.seconds <= 30 or not 1 <= args.port <= 65535:
        parser.error("example requires a duration in (0, 30] and a valid port")
    command = [sys.executable, "-m", "opg.policy_stdio", args.role,
               "--port", str(args.port), "--seconds", str(args.seconds)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            while line := child.stdout.readline(4097):
                if len(line) > 4096 or not line.endswith(b"\n"):
                    raise ValueError("wrong frame size")
                frame = json.loads(line)
                if (frame["schema"] != "opg.policy-stdio.v1" or frame["type"] != "observation"
                        or frame["role"] != args.role):
                    raise ValueError("wrong frame type")
                reply = {key: frame[key] for key in ("schema", "request_id", "tick", "role")}
                reply.update(type="action", action=_action(args.role, frame["ego"]))
                child.stdin.write((json.dumps(reply, allow_nan=False) + "\n").encode("utf8"))
                child.stdin.flush()
        except (ValueError, KeyError, TypeError, OSError):
            print("stdio-controller: bridge stopped or sent an unexpected frame", file=sys.stderr)
            return 2
        finally:
            child.stdin.close()
        return child.wait()


if __name__ == "__main__":
    raise SystemExit(main())
