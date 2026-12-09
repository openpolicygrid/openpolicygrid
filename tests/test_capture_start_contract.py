"""Pin the captured-start invariants in docs/research/case-invariants.md."""

import copy
import hashlib
import io
import json
import math
import os
from pathlib import Path
import tempfile
import unittest

from opg.capture_resolve import resolve_capture
from opg.capture_scenario import capture_scenario
from opg.captured_policy_case import make_captured_policy_case, verify_captured_policy_case
from opg.engine import ROAD
from opg.live_start import live_start_digest, normalize_live_start
from opg.policy_plan import build_plan, load_scenario, scenario_digest
from opg.scenario import BACKEND, STEP_SECONDS, Scenario
from test_captured_policy_case import capture_inputs

RECORDING_ID = "ab" * 16
CAR_POSE = {"x": -3.5, "y": -1.8, "yaw": 0.0, "speed": 8.0}
WALKER_POSE = {"x": 0.0, "y": -2.0, "yaw": math.pi / 2, "speed": 1.4}


def make_records(car=None, walker=None, ticks=(1, 2, 3)):
    car = CAR_POSE if car is None else car
    walker = WALKER_POSE if walker is None else walker
    records = [{"type": "manifest", "schema": 1, "step_seconds": STEP_SECONDS,
                "road": ROAD, "backend": BACKEND, "recording_id": RECORDING_ID}]
    for tick in ticks:
        actors = [
            {"id": "car-private", "role": "car", **car},
            {"id": "walker-private", "role": "walker", **walker},
        ]
        records.append({
            "tick": tick, "road": ROAD, "backend": BACKEND, "actors": actors,
            "applied": {a["id"]: {"role": a["role"], "source": "command"} for a in actors},
        })
    return records


def encode(records, tick=2, frame_hash_tick=None):
    frames = [json.dumps(record).encode() + b"\n" for record in records]
    hashed = tick if frame_hash_tick is None else frame_hash_tick
    index = next(i for i, record in enumerate(records) if record.get("tick") == hashed)
    ticket = {"schema": "opg.capture-ticket.v1", "recording_id": RECORDING_ID,
              "tick": tick, "frame_sha256": hashlib.sha256(frames[index]).hexdigest()}
    return b"".join(frames), ticket


class CaptureStartContractTests(unittest.TestCase):
    def test_permitted_extreme_geometry_accepted_and_reproduced_numerically(self):
        car = {"x": -40, "y": -25, "yaw": 1_000_000, "speed": 12}
        walker = {"x": 40, "y": -25, "yaw": math.pi / 2 + 2 * math.pi, "speed": 2.5}
        raw, ticket = encode(make_records(car, walker))
        scenario = capture_scenario(io.BytesIO(raw), ticket, seed=3, ticks=17)
        self.assertEqual((scenario.car.x, scenario.car.y, scenario.car.yaw, scenario.car.speed),
                         (-40.0, -25.0, 1_000_000.0, 12.0))
        self.assertEqual((scenario.walker.x, scenario.walker.y, scenario.walker.speed),
                         (40.0, -25.0, 2.5))
        self.assertAlmostEqual(scenario.walker.yaw, math.pi / 2 + 2 * math.pi)
        # Numeric verification through the existing normalizers, not digests alone.
        self.assertEqual(Scenario.from_manifest(scenario.manifest()), scenario)
        live = normalize_live_start({"schema": "opg.live-start.v1",
                                     "car": car, "walker": walker})
        self.assertEqual(live["car"], {"x": -40.0, "y": -25.0, "yaw": 1_000_000.0, "speed": 12.0})
        self.assertEqual(live["walker"]["speed"], 2.5)
        # Representation-only canonicalization: int and float forms agree.
        as_floats = {"schema": "opg.live-start.v1",
                     "car": {key: float(value) for key, value in car.items()},
                     "walker": walker}
        self.assertEqual(live_start_digest(as_floats),
                         live_start_digest({"schema": "opg.live-start.v1",
                                            "car": car, "walker": walker}))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            path.write_text(json.dumps(scenario.manifest()))
            self.assertEqual(load_scenario(path), scenario)

    def test_near_goal_boundary_geometry_accepted(self):
        car = {"x": 9.999, "y": 25, "yaw": -1_000_000, "speed": 0}
        walker = {"x": -40, "y": 4.999, "yaw": -math.pi / 2, "speed": 0}
        raw, ticket = encode(make_records(car, walker))
        scenario = capture_scenario(io.BytesIO(raw), ticket)
        self.assertEqual(scenario.car.x, 9.999)
        self.assertEqual(scenario.walker.y, 4.999)

    def test_outside_model_input_rejected_even_with_matching_hash(self):
        def mutated(role, field, value):
            records = make_records()
            actor = next(a for a in records[2]["actors"] if a["role"] == role)
            actor[field] = value
            return records

        cases = [
            mutated("car", "x", 40.0001),
            mutated("car", "x", 10),          # at the car goal, not before it
            mutated("car", "y", -25.0001),
            mutated("car", "speed", 12.0001),
            mutated("car", "speed", float("nan")),
            mutated("walker", "y", 5),        # at the walker goal
            mutated("walker", "speed", 2.5001),
            mutated("walker", "yaw", 1_000_001),
        ]
        road_changed = make_records()
        road_changed[2]["road"] = {**ROAD, "half_width": 5}
        cases.append(road_changed)
        backend_changed = make_records()
        backend_changed[2]["backend"] = "other-backend"
        cases.append(backend_changed)
        for records in cases:
            with self.subTest(records=records[2]):
                raw, ticket = encode(records)
                with self.assertRaises(ValueError):
                    resolve_capture(io.BytesIO(raw), ticket)

    def test_wrong_frame_digest_and_frame_swap_rejected(self):
        raw, ticket = encode(make_records())
        with self.assertRaisesRegex(ValueError, "frame digest"):
            resolve_capture(io.BytesIO(raw), {**ticket, "frame_sha256": "0" * 64})
        # Right hash at the wrong tick, and another frame's hash at this tick.
        _, swapped = encode(make_records(), tick=3, frame_hash_tick=2)
        with self.assertRaisesRegex(ValueError, "frame digest"):
            resolve_capture(io.BytesIO(raw), swapped)
        _, swapped = encode(make_records(), tick=2, frame_hash_tick=3)
        with self.assertRaisesRegex(ValueError, "frame digest"):
            resolve_capture(io.BytesIO(raw), swapped)

    def test_missing_frame_never_interpolated_and_pair_must_be_ready(self):
        raw, ticket = encode(make_records(ticks=(1, 3)), tick=3)
        gap_ticket = {**ticket, "tick": 2}
        with self.assertRaises(ValueError):
            resolve_capture(io.BytesIO(raw), gap_ticket)
        raw, ticket = encode(make_records())
        with self.assertRaisesRegex(ValueError, "missing"):
            resolve_capture(io.BytesIO(raw), {**ticket, "tick": 9})
        # Only one role applied a command at or before the capture tick.
        records = make_records()
        for record in records[1:3]:
            record["applied"]["walker-private"]["source"] = "fallback"
        raw, ticket = encode(records)
        with self.assertRaisesRegex(ValueError, "had not applied"):
            resolve_capture(io.BytesIO(raw), ticket)
        # A replaced actor resets pair evidence.
        records = make_records()
        records[2]["actors"][1]["id"] = "walker-replacement"
        records[2]["applied"] = {
            "car-private": {"role": "car", "source": "command"},
            "walker-replacement": {"role": "walker", "source": "fallback"},
        }
        raw, ticket = encode(records)
        with self.assertRaisesRegex(ValueError, "had not applied"):
            resolve_capture(io.BytesIO(raw), ticket)

    def test_inconsistent_role_swaps_fail_but_actor_order_is_irrelevant(self):
        raw, ticket = encode(make_records())
        baseline = resolve_capture(io.BytesIO(raw), ticket, seed=3, ticks=17)
        # Actor order in the frame does not matter: extraction is role-keyed.
        reordered = make_records()
        reordered[2]["actors"].reverse()
        raw, ticket = encode(reordered)
        self.assertEqual(resolve_capture(io.BytesIO(raw), ticket, seed=3, ticks=17)["scenario_sha256"],
                         baseline["scenario_sha256"])
        # Relabelled poses against the issued ticket break the frame digest.
        relabelled = make_records()
        relabelled[2]["actors"][0]["role"] = "walker"
        relabelled[2]["actors"][1]["role"] = "car"
        raw_swapped, _ = encode(relabelled)
        _, issued = encode(make_records())
        with self.assertRaisesRegex(ValueError, "frame digest"):
            resolve_capture(io.BytesIO(raw_swapped), issued)
        # With a re-issued ticket, unmatched applied roles break pair readiness.
        raw, ticket = encode(relabelled)
        with self.assertRaisesRegex(ValueError, "had not applied"):
            resolve_capture(io.BytesIO(raw), ticket)
        # Fully consistent relabelling at 8 m/s still fails the walker
        # speed cap: the car pose travels above the 2.5 m/s walker bound.
        # The at-or-under-cap case passes under a re-issued ticket; that
        # boundary is pinned by
        # test_slow_pose_relabel_passes_under_reissued_ticket_boundary.
        consistent = copy.deepcopy(relabelled)
        consistent[2]["applied"]["car-private"]["role"] = "walker"
        consistent[2]["applied"]["walker-private"]["role"] = "car"
        raw, ticket = encode(consistent)
        with self.assertRaisesRegex(ValueError, "walker.speed"):
            resolve_capture(io.BytesIO(raw), ticket)

    def test_slow_pose_relabel_passes_under_reissued_ticket_boundary(self):
        # Boundary evidence, not a success claim. The chain is unsigned,
        # so role binding proves integrity against the issued frame and
        # ticket; it cannot establish that a claimed role matches the
        # original actor's real-world identity. A car pose at or under
        # the 2.5 m/s walker cap, consistently relabelled with a
        # re-issued ticket, passes derivation.
        slow_car = {**CAR_POSE, "speed": 2.0}
        relabelled = make_records(car=slow_car)
        relabelled[2]["actors"][0]["role"] = "walker"
        relabelled[2]["actors"][1]["role"] = "car"
        relabelled[2]["applied"]["car-private"]["role"] = "walker"
        relabelled[2]["applied"]["walker-private"]["role"] = "car"
        raw, reissued = encode(relabelled)
        # Against the originally issued ticket the same relabel still
        # breaks the frame binding; the boundary is specific to a
        # re-issued unsigned ticket asserting the new assignment.
        _, issued = encode(make_records(car=slow_car))
        with self.assertRaisesRegex(ValueError, "frame digest"):
            resolve_capture(io.BytesIO(raw), issued)
        # Under the re-issued ticket derivation succeeds, and the pose
        # recorded for the car becomes the walker start (and vice versa).
        scenario = capture_scenario(io.BytesIO(raw), reissued, seed=3, ticks=17)
        self.assertEqual((scenario.walker.x, scenario.walker.y,
                          scenario.walker.yaw, scenario.walker.speed),
                         (slow_car["x"], slow_car["y"], slow_car["yaw"], 2.0))
        self.assertEqual((scenario.car.x, scenario.car.y,
                          scenario.car.yaw, scenario.car.speed),
                         (WALKER_POSE["x"], WALKER_POSE["y"],
                          WALKER_POSE["yaw"], WALKER_POSE["speed"]))
        # Indistinguishable from a trace authored with these role
        # assignments from the start: the unsigned chain cannot tell
        # the relabel from an original.
        authored_raw, authored_ticket = encode(
            make_records(car=WALKER_POSE, walker=slow_car))
        self.assertEqual(
            resolve_capture(io.BytesIO(raw), reissued, seed=3, ticks=17)["scenario_sha256"],
            resolve_capture(io.BytesIO(authored_raw), authored_ticket,
                            seed=3, ticks=17)["scenario_sha256"])

    def test_exact_byte_binding_separate_from_semantic_digest(self):
        raw, ticket = encode(make_records())
        lines = raw.splitlines(keepends=True)
        # Whitespace-only change in the captured line: same parsed frame,
        # different bytes, refused by the byte binding.
        spaced = lines[2].replace(b'"tick": 2', b'"tick":  2', 1)
        self.assertEqual(json.loads(spaced), json.loads(lines[2]))
        with self.assertRaisesRegex(ValueError, "frame digest"):
            resolve_capture(io.BytesIO(b"".join(lines[:2] + [spaced] + lines[3:])), ticket)
        # A byte change after the capture tick keeps the scenario but
        # changes the whole-trace byte hash.
        later = b"".join(lines[:3] + [lines[3].replace(b'"tick": 3', b'"tick":  3', 1)])
        before = resolve_capture(io.BytesIO(raw), ticket, seed=3, ticks=17)
        after = resolve_capture(io.BytesIO(later), ticket, seed=3, ticks=17)
        self.assertEqual(after["scenario_sha256"], before["scenario_sha256"])
        self.assertEqual(after["frame_sha256"], before["frame_sha256"])
        self.assertNotEqual(after["trace_sha256"], before["trace_sha256"])
        # Semantic digest: reformatting is invisible, a pose change is not.
        scenario = capture_scenario(io.BytesIO(raw), ticket, seed=3, ticks=17)
        manifest = scenario.manifest()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            path.write_text(json.dumps(manifest, indent=4))
            self.assertEqual(scenario_digest(load_scenario(path)), before["scenario_sha256"])
            moved = copy.deepcopy(manifest)
            moved["initial"]["car"]["x"] += 0.001
            path.write_text(json.dumps(moved))
            self.assertNotEqual(scenario_digest(load_scenario(path)), before["scenario_sha256"])

    def test_horizon_and_seed_frozen_into_derivation(self):
        raw, ticket = encode(make_records())
        short = capture_scenario(io.BytesIO(raw), ticket, seed=3, ticks=17)
        longer = capture_scenario(io.BytesIO(raw), ticket, seed=3, ticks=18)
        reseeded = capture_scenario(io.BytesIO(raw), ticket, seed=4, ticks=17)
        self.assertEqual(short.manifest()["initial"], longer.manifest()["initial"])
        self.assertEqual(short.manifest()["initial"], reseeded.manifest()["initial"])
        self.assertNotEqual(scenario_digest(short), scenario_digest(longer))
        self.assertNotEqual(scenario_digest(short), scenario_digest(reseeded))
        plan = build_plan("car", short, fixed="gap",
                          baseline_label="before", candidate_label="after")
        self.assertEqual(plan["horizon_ticks"], 17)
        self.assertEqual(plan["scenario_sha256"], scenario_digest(short))
        self.assertEqual(set(plan["arms"]), {"baseline", "candidate"})

    def test_doc_states_the_invariants(self):
        doc = (Path(__file__).resolve().parents[1]
               / "docs" / "research" / "case-invariants.md").read_text()
        for phrase in (
            "fresh initialization, not a human replay",
            "human intent", "perception history", "controller hidden state",
            "3-D pose", "tire dynamics", "never interpolated",
            "metres", "radians", "Immutable offline horizon",
            "frame_sha256", "trace_sha256", "scenario_sha256",
            "One scenario for both arms", "does not",
            "translate a live capture into CARLA",
            "cannot establish", "re-issued unsigned ticket",
            "boundary evidence", "not authorship",
        ):
            self.assertIn(phrase, doc)


@unittest.skipUnless(os.name == "posix", "requires POSIX owner-private safe-open operations")
class CapturedCaseStartTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.sources, _ = capture_inputs(self.directory / "capture-a")

    def build(self, output, sources=None, **overrides):
        settings = {"role": "car", "fixed": "gap", "baseline_label": "before",
                    "candidate_label": "after", "seed": 17, "ticks": 30}
        settings.update(overrides)
        return make_captured_policy_case(
            *(self.sources if sources is None else sources), output, **settings)

    def test_both_arms_and_both_roles_share_one_scenario(self):
        car_case = self.build(self.directory / "case-car")
        walker_case = self.build(self.directory / "case-walker",
                                 role="walker", fixed="yield",
                                 baseline_label="first", candidate_label="second")
        self.assertEqual(car_case["scenario_sha256"], walker_case["scenario_sha256"])
        self.assertNotEqual(car_case["plan_sha256"], walker_case["plan_sha256"])
        for case, output in ((car_case, self.directory / "case-car"),
                             (walker_case, self.directory / "case-walker")):
            self.assertEqual(case["plan"]["scenario_sha256"], case["scenario_sha256"])
            self.assertEqual(set(case["plan"]["arms"]), {"baseline", "candidate"})
            scenario = load_scenario(output / "scenario.json")
            self.assertEqual(scenario_digest(scenario), case["scenario_sha256"])
            self.assertEqual(Scenario.from_manifest(scenario.manifest()), scenario)
            self.assertEqual(verify_captured_policy_case(output), case)

    def test_clean_chain_required_before_extraction(self):
        interrupted, _ = capture_inputs(self.directory / "interrupted", reason="actor_left")
        output = self.directory / "case-interrupted"
        with self.assertRaisesRegex(ValueError, "graceful termination"):
            self.build(output, interrupted)
        self.assertFalse(output.exists())
        other, _ = capture_inputs(self.directory / "capture-b")
        foreign_receipt = [self.sources[0], self.sources[1], other[2], self.sources[3]]
        output = self.directory / "case-foreign"
        with self.assertRaises(ValueError):
            self.build(output, foreign_receipt)
        self.assertFalse(output.exists())

    def test_frame_byte_change_refused_at_its_own_binding(self):
        trace = self.sources[0]
        lines = trace.read_bytes().splitlines(keepends=True)
        capture_tick = json.loads(self.sources[1].read_text())["tick"]
        # Byte change in the captured frame line breaks the frame binding.
        changed = list(lines)
        changed[capture_tick] = changed[capture_tick].replace(b'"tick":', b'"tick": ', 1)
        trace.write_bytes(b"".join(changed))
        output = self.directory / "case-frame"
        with self.assertRaisesRegex(ValueError, "frame digest"):
            self.build(output)
        self.assertFalse(output.exists())
        # Byte change after the capture tick breaks the trace binding.
        changed = list(lines)
        changed[-1] = changed[-1].replace(b'"tick":', b'"tick": ', 1)
        trace.write_bytes(b"".join(changed))
        output = self.directory / "case-trace"
        with self.assertRaises(ValueError):
            self.build(output)
        self.assertFalse(output.exists())

    def test_case_horizon_cannot_be_edited_in_place(self):
        output = self.directory / "case"
        self.build(output)
        manifest_path = output / "captured-policy-case.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["horizon_ticks"] = 31
        manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
        with self.assertRaisesRegex(ValueError, "rederived"):
            verify_captured_policy_case(output)


if __name__ == "__main__":
    unittest.main()
