"""Drive one fresh local scenario from a standalone, deterministic example policy."""

import argparse
import json
import os
import select
import subprocess
import sys
from time import monotonic


_VERSION = "opg.policy-stdio.v1"
_LIMIT = 4096


def _action(role, ego):
    if role == "car":
        drive = ego["x"] < 5
        return {"steer": 0, "throttle": 0.2 if drive else 0, "brake": 0 if drive else 1}
    return {"dx": 0, "dy": 1, "speed": 0.75 if ego["y"] < 5 else 0}


def _frames(fd, deadline):
    pending = bytearray()
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise TimeoutError
        chunk = os.read(fd, _LIMIT + 1 - len(pending))
        if not chunk:
            if pending:
                raise ValueError("Incomplete frame")
            return
        pending.extend(chunk)
        while (end := pending.find(b"\n")) != -1:
            if end >= _LIMIT:
                raise ValueError("Frame exceeds limit")
            line = bytes(pending[:end])
            del pending[:end + 1]
            yield json.loads(line)
        if len(pending) >= _LIMIT:
            raise ValueError("Frame exceeds limit")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("car", "walker"))
    parser.add_argument("scenario")
    parser.add_argument("result")
    args = parser.parse_args(argv)
    if os.name != "posix":
        parser.error("the example requires POSIX pipes")
    command = [
        sys.executable, "-m", "opg.policy_offline",
        args.role, args.scenario, args.result, "--run-timeout", "12",
    ]
    try:
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            deadline = monotonic() + 15
            try:
                for expected_tick, frame in enumerate(_frames(child.stdout.fileno(), deadline)):
                    if (type(frame) is not dict or frame.get("schema") != _VERSION
                            or frame.get("type") != "observation" or frame.get("role") != args.role
                            or type(frame.get("tick")) is not int or frame["tick"] != expected_tick
                            or type(frame.get("request_id")) is not int
                            or frame["request_id"] != expected_tick + 1):
                        raise ValueError("Unexpected observation")
                    reply = {key: frame[key] for key in ("schema", "request_id", "tick", "role")}
                    reply.update(type="action", action=_action(args.role, frame["ego"]))
                    child.stdin.write((json.dumps(reply, allow_nan=False) + "\n").encode("utf8"))
                    child.stdin.flush()
                child.stdin.close()
                return child.wait(timeout=max(0, deadline - monotonic()))
            finally:
                if child.poll() is None:
                    child.kill()
    except KeyboardInterrupt:
        return 130
    except (ValueError, TypeError, KeyError, OSError, subprocess.TimeoutExpired):
        print("offline-stdio-controller: bridge did not complete normally", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
