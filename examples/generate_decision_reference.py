"""Generate a local, scripted observation-to-policy reference."""
import argparse
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread

from opg.client import LiveClient, LiveClientError
from opg.decision_fit import fit_decisions
from opg.decision_score import score_decisions
from opg.decision_split import build_split
from opg.engine import ToyEngine
from opg.issued_decision_export import export_issued_decisions
from opg.live_start import SCHEMA as START_SCHEMA
from opg.scenario import Scenario
from opg.server import Room, handlers

SCHEMA = "opg.decision-reference.v1"


def _write(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def _record(path, start_x, peer_arrival):
    # HTTP routes and physics are real; the fixture, not a wall-clock
    # scheduler, advances the room between scripted requests.
    engine = ToyEngine(live_start={
        "schema": START_SCHEMA,
        "car": {"x": start_x, "y": -1.8, "yaw": 0, "speed": 0},
        "walker": {"x": 0, "y": -6, "yaw": 0, "speed": 0},
    })
    try:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            room = Room(engine, stream, clock=lambda: 0, decision_receipts=True)
            with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as server:
                thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
                thread.start()
                url = f"http://127.0.0.1:{server.server_port}"
                peer = LiveClient("walker", url=url, timeout=1)
                joined = False
                try:
                    with LiveClient("car", url=url, timeout=1) as car:
                        with room.lock:
                            room.advance()
                        for index in range(24):
                            if index == peer_arrival:
                                peer.join()
                                joined = True
                                with room.lock:
                                    room.advance()
                            observation = car.observe()
                            tick = observation["tick"]
                            brake = bool(observation["nearby"])
                            car.submit({"steer": 0, "throttle": 0 if brake else .65,
                                        "brake": 1 if brake else 0},
                                       tick=tick + 1, source_observation_tick=tick,
                                       observation_receipt=observation["observation_receipt"])
                            with room.lock:
                                room.advance()
                finally:
                    try:
                        if joined:
                            peer.release()
                    finally:
                        server.shutdown()
                        thread.join(timeout=2)
    finally:
        engine.close()


def generate(output):
    """Create trace, split, fitted model, score, and integrity manifest."""
    output = Path(output)
    output.mkdir(mode=0o700)
    exports = []
    for name, start_x, arrival in (("train-a", -15, 10), ("train-b", -17, 14),
                                   ("holdout", -16, 12)):
        trace = output / f"{name}.jsonl"
        _record(trace, start_x, arrival)
        with trace.open("rb") as stream:
            data = export_issued_decisions(stream, role="car")
        if len(data["rows"]) != 24:
            raise RuntimeError("Expected 24 issued decisions per recording")
        issued = output / f"{name}-issued.json"
        _write(issued, data)
        exports.append(issued)

    train, holdout = exports[:2], exports[2:]
    split = build_split(train, holdout)
    _write(output / "split.json", split)
    fit = fit_decisions(split, train)
    _write(output / "fit.json", fit)
    scenario = Scenario.seeded(37, 120)
    _write(output / "scenario.json", scenario.manifest())
    score = score_decisions(split, fit, holdout, scenario=scenario, fixed="gap")
    _write(output / "score.json", score)
    _write(output / "manifest.json", {
        "schema": SCHEMA, "scope": "scripted_local_kinematic_reference_not_human_or_safety_evidence",
        "files": {name: hashlib.sha256((output / name).read_bytes()).hexdigest()
                  for name in ("train-a.jsonl", "train-b.jsonl", "holdout.jsonl",
                               "train-a-issued.json", "train-b-issued.json", "holdout-issued.json",
                               "split.json", "fit.json", "scenario.json", "score.json")},
    })
    return score


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new local output directory")
    args = parser.parse_args(argv)
    try:
        generate(args.output)
    except (OSError, RuntimeError, ValueError, LiveClientError) as exc:
        parser.exit(2, f"Decision reference failed ({type(exc).__name__}); no files were overwritten.\n")
    print("Saved scripted recordings, fit, held-out scores, and fresh kinematic comparison.")


if __name__ == "__main__":
    main()
