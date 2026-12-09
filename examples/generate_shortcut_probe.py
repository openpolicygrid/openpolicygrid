"""Predeclare and reproduce a scoped-observation shortcut in two frozen stumps."""

import argparse
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path

from examples.generate_decision_reference import _record, _write
from opg.client import LiveClientError
from opg.decision_fit import fit_decisions
from opg.decision_probes import probe_decisions
from opg.decision_score import score_decisions
from opg.decision_split import build_split
from opg.issued_decision_export import export_issued_decisions
from opg.policy_input import VECTOR_ORDER
from opg.scenario import Pose, Scenario

SCHEMA = "opg.shortcut-probe.v1"
RECORDINGS = (("train-a", -15, 10), ("train-b", -17, 14), ("holdout", -16, 12))
CONSTRAINT = "peer.visible"
PEER = "gap"
TEACHER_FIRST_ACTION = {"steer": 0.0, "throttle": 0.0, "brake": 1.0}
ACTION_TOLERANCE = 1e-12


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _first_match(action):
    return {
        "action": action,
        "exact_equal": action == TEACHER_FIRST_ACTION,
        "matches_within_tolerance": all(
            math.isclose(value, TEACHER_FIRST_ACTION[key], rel_tol=0, abs_tol=ACTION_TOLERANCE)
            for key, value in action.items()
        ),
    }


def generate(output):
    """Generate a fixed intervention on a toy input, not a policy competition."""
    output = Path(output)
    output.mkdir(mode=0o700)
    control = Scenario(37, Pose(-16, -1.8, 0, 0), Pose(0, -6, math.pi / 2, 0), horizon_ticks=120)
    challenge = replace(control, walker=replace(control.walker, y=-5.75))
    scenarios = {"reference_y": control, "shifted_y": challenge}
    # Write the two variants and intended contrast before any fit or scoring.
    design = output / "design.json"
    _write(design, {
        "schema": SCHEMA,
        "training_visible_peer_y_m": -6.0,
        "recordings": [{"name": name, "car_x_m": start, "peer_arrival_decision": arrival}
                       for name, start, arrival in RECORDINGS],
        "fit_features": {"unconstrained": "all", "visibility_only": CONSTRAINT},
        "fixed_peer": PEER,
        "scenarios": {name: scene.manifest() for name, scene in scenarios.items()},
        "teacher_first_action_when_peer_visible": TEACHER_FIRST_ACTION,
        "action_absolute_tolerance": ACTION_TOLERANCE,
    })
    files = [design]
    exports = []
    for name, start_x, arrival in RECORDINGS:
        trace = output / f"{name}.jsonl"
        issued = output / f"{name}-issued.json"
        _record(trace, start_x, arrival)
        with trace.open("rb") as stream:
            data = export_issued_decisions(stream, role="car")
        if len(data["rows"]) != 24:
            raise RuntimeError("Expected 24 issued decisions per recording")
        for row in data["rows"]:
            visible = row["observation"]["nearby"]
            if visible and visible[0]["y"] != -6.0:
                raise RuntimeError("Scripted visible-peer training geometry changed")
        _write(issued, data)
        exports.append(issued)
        files.extend((trace, issued))

    training, holdout = exports[:2], exports[2:]
    split = build_split(training, holdout)
    split_file = output / "split.json"
    _write(split_file, split)
    files.append(split_file)
    fits = {
        "unconstrained": fit_decisions(split, training),
        "visibility_only": fit_decisions(split, training, feature_name=CONSTRAINT),
    }
    for name, fit in fits.items():
        path = output / f"{name}-fit.json"
        _write(path, fit)
        files.append(path)
    results = {}
    for name, fit in fits.items():
        scores = score_decisions(split, fit, holdout)["heldout_action_fit"]
        runs = {}
        for condition, scene in scenarios.items():
            variant, = probe_decisions(fit, scene, fixed=PEER, include_scripted_teacher=True)["variants"]
            first = variant["stump_decisions"][0]
            if first["tick"] != 0 or not first["peer_visible"]:
                raise RuntimeError("Expected both fixed starts to have a visible peer")
            runs[condition] = {
                "scenario_sha256": variant["scenario_sha256"],
                "first_action": _first_match(first["action"]),
                "closed_loop_metrics": {
                    "fitted": variant["metrics"]["stump"],
                    "scripted_teacher": variant["metrics"]["scripted_teacher"],
                },
            }
        results[name] = {
            "selected_feature": VECTOR_ORDER[fit["stump"]["feature_index"]],
            "heldout_action_fit": scores,
            "fresh_starts": runs,
        }
    summary = output / "summary.json"
    report = {
        "schema": SCHEMA,
        "scope": "scripted_kinematic_shortcut_diagnostic_not_generalization_or_safety",
        "design_sha256": _sha(design),
        "split_sha256": _sha(split_file),
        "results": results,
    }
    _write(summary, report)
    files.append(summary)
    _write(output / "manifest.json", {path.name: _sha(path) for path in files})
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new local output directory")
    args = parser.parse_args(argv)
    try:
        generate(args.output)
    except (OSError, RuntimeError, ValueError, LiveClientError) as exc:
        parser.exit(2, f"Shortcut probe failed ({type(exc).__name__}); no files were overwritten.\n")
    print("Saved predeclared input contrast, frozen fits, and separate holdout and rollout results.")


if __name__ == "__main__":
    main()
