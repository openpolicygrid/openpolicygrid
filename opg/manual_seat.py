"""Control one manual seat in a trusted local paired-start room from a terminal."""
import argparse
from contextlib import suppress
import math
import os
from pathlib import Path
import select
import signal
import sys
import time

from .client import LiveClient, LiveClientError, RoomHTTPError, RoomTransportError, TickRejected
from .room_status import RoomStatusError, fetch_room_status
from .scenario import BACKEND
from .seat_file import load_seat_invite

_MAX_LINE = 48
_READ_SIZE = 256
_POLL_SECONDS = .018
_IO_TIMEOUT = .35
_ACTIONS = {
    "car": {
        "brake": {"steer": 0, "throttle": 0, "brake": 1},
        "forward": {"steer": 0, "throttle": .4, "brake": 0},
        "steer-left": {"steer": -.35, "throttle": .25, "brake": 0},
        "steer-right": {"steer": .35, "throttle": .25, "brake": 0},
    },
    "walker": {
        "stop": {"dx": 0, "dy": 0, "speed": 0},
        "forward": {"dx": 0, "dy": 1, "speed": 1.25},
        "back": {"dx": 0, "dy": -1, "speed": 1},
        "left": {"dx": -1, "dy": 0, "speed": 1},
        "right": {"dx": 1, "dy": 0, "speed": 1},
    },
}
_NEUTRAL = {"car": "brake", "walker": "stop"}


class _Lines:
    """Read bounded ASCII lines without blocking the lease or action loop."""

    def __init__(self, fd):
        self.fd = fd
        self.buffer = bytearray()
        self.discard = False
        self.eof = False

    def poll(self, seconds):
        if not select.select([self.fd], [], [], seconds)[0]:
            return []
        data = os.read(self.fd, _READ_SIZE)
        if not data:
            self.eof = True
            return []
        commands = []
        for byte in data:
            if byte == 10:
                if self.discard:
                    commands.append(None)
                else:
                    try:
                        commands.append(self.buffer.decode("ascii").strip(" \t\r"))
                    except UnicodeDecodeError:
                        commands.append(None)
                self.buffer.clear()
                self.discard = False
            elif not self.discard:
                if len(self.buffer) >= _MAX_LINE:
                    self.buffer.clear()
                    self.discard = True
                else:
                    self.buffer.append(byte)
        return commands


def _pose_summary(actor, role):
    if (not isinstance(actor, dict) or actor.get("role") != role
            or any(type(actor.get(key)) not in (int, float)
                   or not -1000 <= actor[key] <= 1000 for key in ("x", "y", "speed"))):
        return "sample unavailable"
    return f"x {actor['x']:.1f} m, y {actor['y']:.1f} m, speed {actor['speed']:.1f} m/s"


def _seat_status(role, observation, readiness, current, accepted, rejection):
    tick = observation["tick"]
    peer = "walker" if role == "car" else "car"
    if readiness is not None and readiness["phase"] == "staging":
        ready = readiness["ready"]
        state = "WAITING" if ready[role] else "STAGING"
        you_word, peer_word = ("ready" if ready[seat] else "not ready" for seat in (role, peer))
        stage = f"{state} (you {you_word}; {peer} {peer_word})"
    elif tick > 0:
        stage = "RUNNING"
    else:
        stage = "PAIRED RELEASE CHANGE (sample predates release)"
    local = _pose_summary(observation["ego"], role)
    nearby = observation["nearby"]
    other = (_pose_summary(nearby[0], peer) if len(nearby) == 1
             else "no peer in scoped sample" if not nearby else "sample unavailable")
    scheduling = (f"{accepted[0]} for tick {accepted[1]} (acknowledged, not verified applied)"
                  if accepted is not None else "none for a running tick")
    text = (f"{stage} | sample tick {tick} | {role}: {local} | nearby {peer}: {other} | "
            f"selected: {current} | last accepted schedule: {scheduling}")
    if rejection is not None:
        text += f" | {rejection[0]} not scheduled for tick {rejection[1]} (stale window or occupied slot)"
    return text


def run_manual_seat(role, *, port=8765, seconds=75, seat_invites=None, input_fd=0,
                    output=None, stopping=lambda: False, status_interval=None):
    """Join one independent manual slot; never infer readiness from inactivity."""
    if os.name != "posix":
        raise ValueError("Manual seat requires a POSIX terminal or pipe")
    if role not in _ACTIONS or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Choose car or walker and a valid local port")
    if type(seconds) not in (int, float) or not .25 <= seconds <= 3600 or not math.isfinite(seconds):
        raise ValueError("Session seconds must be between 0.25 and 3600")
    if status_interval is not None and (
        type(status_interval) not in (int, float) or not .5 <= status_interval <= 60
        or not math.isfinite(status_interval)
    ):
        raise ValueError("Status interval must be between 0.5 and 60 seconds")
    if type(input_fd) is not int or input_fd < 0:
        raise ValueError("A valid terminal or pipe input is required")
    os.fstat(input_fd)
    if output is None:
        output = sys.stdout

    def tell(message):
        print(message, file=output, flush=True)

    invite = load_seat_invite(seat_invites, role) if seat_invites is not None else None
    actor = LiveClient(role, mode="manual", url=f"http://127.0.0.1:{port}", timeout=_IO_TIMEOUT)
    status = fetch_room_status(port=port, timeout=_IO_TIMEOUT)
    state = actor.trial_status()
    if status["backend"] != BACKEND or state["mode"] != "paired-start" or state["phase"] != "staging":
        raise ValueError("Start a local kinematic paired-start room and join during staging")
    source = _Lines(input_fd)
    if stopping():
        return "signal"
    actor.join(invite=invite)
    del invite
    deadline = time.monotonic() + seconds
    running = False
    current = _NEUTRAL[role]
    last_tick = 0
    accepted = rejection = None
    next_status = None if status_interval is None else time.monotonic() + status_interval
    keep_seat = True

    try:
        tell(f"Joined {role} as manual. STAGING: type ready to stage {_NEUTRAL[role]}.")
        tell("After start: " + ", ".join(_ACTIONS[role]) + ", neutral. Type status or quit at any time.")
        tell("For a clean recording, stop the room launcher before either seat quits.")
        while time.monotonic() < deadline:
            if stopping():
                return "signal"
            commands = source.poll(min(_POLL_SECONDS, max(0, deadline - time.monotonic())))
            if stopping():
                return "signal"
            if source.eof:
                return "input_closed"
            if "quit" in commands:
                return "quit"

            observation = actor.observe()
            tick = observation["tick"]
            if observation["ego"] is None or tick < last_tick:
                raise RuntimeError("Manual seat received a missing or out-of-order observation")
            if tick > 0 and not running:
                running = True
                tell("Both seats are ready. The trial is running; movement requires a named command.")

            invalid = malformed = show_status = False
            ready_sent = False
            for command in commands:
                if command == "status":
                    show_status = True
                elif command == "ready":
                    if running:
                        tell("Already running; ready is only for staging.")
                        continue
                    if ready_sent:
                        continue
                    try:
                        actor.ready(dict(_ACTIONS[role][_NEUTRAL[role]]))
                    except RoomHTTPError as exc:
                        # A repeated ready can race a peer's last staging action.
                        # Do not leave a strict room because it already started.
                        if exc.status != 409:
                            raise
                        tell("Ready was not accepted; use status to check the room phase.")
                        continue
                    ready_sent = True
                    tell("Neutral ready acknowledged. Waiting for the other seat or paired release.")
                elif command in _ACTIONS[role] or command == "neutral":
                    selected = _NEUTRAL[role] if command == "neutral" else command
                    if running or selected == _NEUTRAL[role]:
                        current = selected
                        if running:
                            tell(f"Selected {current} locally; use status to check scheduling.")
                    else:
                        tell("Movement is available only after the trial starts.")
                elif command is None:
                    malformed = True
                elif command:
                    invalid = True
            if malformed:
                tell("Ignored non-ASCII or oversized input; use a short command.")
            if invalid:
                tell("Ignored unknown command; use status or one of the listed controls.")
            if running and tick > last_tick:
                last_tick = tick
                if stopping():
                    return "signal"
                proof = observation.get("observation_receipt")
                kwargs = {} if proof is None else {"observation_receipt": proof}
                try:
                    target = actor.submit(dict(_ACTIONS[role][current]), tick=tick + 1,
                                          source_observation_tick=tick, **kwargs)
                except TickRejected:
                    # Never shift a late command to a different tick or claim what was applied.
                    rejection = (current, tick + 1)
                else:
                    accepted = (current, target)
                    rejection = None
            now = time.monotonic()
            if show_status or (next_status is not None and now >= next_status):
                if next_status is not None:
                    next_status = now + status_interval
                readiness = None if running else actor.trial_status()
                tell(_seat_status(role, observation, readiness, current, accepted, rejection))
        return "session_timeout" if running else "timed_out_waiting_for_pair"
    except RoomTransportError:
        # A listener disappearance does not tell us whether the room saved evidence.
        keep_seat = False
        return "room_unavailable"
    except RoomHTTPError as exc:
        if exc.status != 503:
            raise
        keep_seat = False
        return "room_stopped"
    finally:
        if keep_seat:
            with suppress(LiveClientError):
                actor.release()


_OUTCOMES = {
    "signal": "Manual seat stopped by signal.",
    "input_closed": "Manual input closed; left the seat if the room was still active.",
    "quit": "Manual seat ended.",
    "session_timeout": "Manual session timed out; left the seat if the room was still active.",
    "timed_out_waiting_for_pair": "Timed out waiting for a paired start.",
    "room_unavailable": "Room ended or became unreachable. Check the launcher for the recording outcome.",
    "room_stopped": "Room stopped. Check the launcher for the recording outcome.",
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=_ACTIONS)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--seconds", type=float, default=75, help="maximum local session duration")
    parser.add_argument("--seat-invites", type=Path, metavar="FILE",
                        help="read only this role's code from the private invite file")
    parser.add_argument("--status-interval", type=float, metavar="SECONDS",
                        help="opt in to sampled feedback every 0.5 to 60 seconds")
    args = parser.parse_args(argv)
    signaled = []

    def stop(signum, _frame):
        if not signaled:
            signaled.append(signum)

    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    for sig in previous:
        signal.signal(sig, stop)
    try:
        outcome = run_manual_seat(args.role, port=args.port, seconds=args.seconds,
                                  seat_invites=args.seat_invites, input_fd=sys.stdin.fileno(),
                                  stopping=lambda: bool(signaled),
                                  status_interval=args.status_interval)
    except (OSError, LiveClientError, RoomStatusError, RuntimeError, ValueError):
        parser.exit(2, "Manual seat: room, role, input, or private invite file refused the session.\n")
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    print(_OUTCOMES[outcome])
    if outcome == "signal":
        return 128 + signaled[0]
    return 1 if outcome.endswith("timeout") or outcome == "timed_out_waiting_for_pair" else 0


if __name__ == "__main__":
    raise SystemExit(main())
