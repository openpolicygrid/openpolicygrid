"""T17 contract tests: fair responsive comparisons as the default claim.

These are synthetic mechanism tests. They run hand-built fixture
controllers on a hand-built start (seed 777) that is outside the T03
frozen cohort (seeds 0-11), and they exercise matching, identity,
reset, responsiveness, and denominator rules. They are not T03
protocol outcome or screening runs: no familiar or held-out stage is
executed, no cohort manifest is scored, and no separation claim is
made. The T03 rollout gate (independent-authorship evidence or
re-freeze before any outcome run) is untouched by this file.

The matching gate below is a test-layer contract fixture, in the same
spirit as the T14 consent fixture: it states the pair-key, identity,
reset-receipt, counterpart-mode, and denominator rules that a primary
contrast must satisfy (it does not require or validate a
responsiveness witness; witness qualification belongs to the
T03/T18 protocol layer), and the tests ground each rule in real runtime
behavior (`opg.evaluate`, `opg.policy_plan`, `opg.policy_compare`,
`opg.policy_spec`, `opg.external_crossing_plan`) wherever the runtime
already enforces it. Where the runtime does not yet enforce a rule
(counterpart code digest, latency class, reset receipts), the gate
refuses and the matching matrix records the gap honestly.
"""

import copy
import hashlib
import io
import json
import math
import random
import unittest
from dataclasses import asdict
from pathlib import Path

from examples.policy_sdk_v1.common import illustrative_action
from opg.engine import ROAD
from opg.evaluate import (
    RUNNER_VERSION,
    LocalPolicy,
    PolicyError,
    TimingDelay,
    compare,
    run,
)
from opg.external_crossing_plan import (
    make_external_crossing_plan,
    validate_external_crossing_plan,
)
from opg.policy_compare import compare_arms
from opg.policy_offline import RESULT_SCHEMA
from opg.policy_plan import ARM_SCHEMA, build_plan, plan_digest, scenario_digest
from opg.policy_spec import compile_spec, load_spec, spec_digest
from opg.scenario import BACKEND, STEP_SECONDS, Pose, Scenario
from opg.server import FALLBACK

_REPO = Path(__file__).resolve().parent.parent
FROZEN_COHORT_SEEDS = range(12)  # T03 freeze: seeds 0-11; never used here.
FIXTURE_SEED = 777


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _file_digest(relative):
    return hashlib.sha256((_REPO / relative).read_bytes()).hexdigest()


def _joint_success(metrics):
    return bool(metrics["dual_completion"]
                and metrics["approximate_overlap_episodes"] == 0)


# ---------------------------------------------------------------------------
# Fixture controllers (synthetic; not T03 stage execution)
# ---------------------------------------------------------------------------

def _scenario(seed=FIXTURE_SEED, horizon=400, car_x=-14.0):
    return Scenario(seed, Pose(car_x, -1.8, 0.0, 0.0),
                    Pose(0.0, -6.0, math.pi / 2, 0.0), horizon_ticks=horizon)


def _stop_car_factory(ctx):
    def act(obs):
        if obs.car.x >= -10.5:
            return {"steer": 0, "throttle": 0, "brake": 1}
        return {"steer": 0, "throttle": 0.5, "brake": 0}
    return act


def _fast_car_factory(ctx):
    return lambda obs: {"steer": 0, "throttle": 0.85, "brake": 0}


STOP_CAR = LocalPolicy("fixture-stop-car", _stop_car_factory)
FAST_CAR = LocalPolicy("fixture-fast-car", _fast_car_factory)


def sdk_walker_policy(radius=22.0, wait_band=8.0):
    """T12 SDK walker behind a scoped-observation adapter.

    The adapter projects the evaluator's full pre-step observation to
    the SDK's scoped shape (ego + nearby peer within ``radius`` metres,
    mirroring ``opg.policy_offline._project``) and calls the SDK's
    ``illustrative_action``. ``wait_band`` is adapter configuration:
    the SDK default is 8 m; a different band is a different
    counterpart configuration and therefore a different identity.
    """
    def factory(ctx):
        if ctx.role != "walker":
            raise ValueError("SDK walker used for the wrong role")

        def act(obs):
            nearby = []
            if math.hypot(obs.car.x - obs.walker.x,
                          obs.car.y - obs.walker.y) <= radius:
                nearby.append({"role": "car", **asdict(obs.car)})
            request = {"ego": {"role": "walker", **asdict(obs.walker)},
                       "nearby": nearby, "road": dict(ROAD)}
            if wait_band == 8.0:
                return illustrative_action("walker", request)
            peer_close = bool(nearby) and abs(obs.car.x - obs.walker.x) < wait_band
            return {"dx": 0, "dy": 0 if peer_close else 1,
                    "speed": 0 if peer_close else 0.75}

        return act

    return LocalPolicy("sdk-walker-fixture", factory)


# ---------------------------------------------------------------------------
# Identity, pair key, and the matching gate (contract fixture)
# ---------------------------------------------------------------------------

def identity(label, code_descriptor, config=None):
    """Executable identity: code digest + configuration digest.

    The label is a human declaration only; it never enters the digest.
    """
    config = {} if config is None else config
    return {"label": label,
            "code_digest": _digest(code_descriptor),
            "config_digest": _digest(config)}


def _identity_digest(ident):
    return _digest({"code_digest": ident["code_digest"],
                    "config_digest": ident["config_digest"]})


def sdk_walker_identity(radius=22.0, wait_band=8.0, label="sdk-walker"):
    return {"label": label,
            "code_digest": _file_digest("examples/policy_sdk_v1/common.py"),
            "config_digest": _digest({"adapter": "scoped_nearby",
                                      "nearby_radius_m": radius,
                                      "wait_band_m": wait_band})}


def pair_key(*, scenario, role="car", counterpart=None,
             counterpart_mode="fresh_responsive", latency=None,
             observation=None, run_settings=None, backend_build=None):
    counterpart = sdk_walker_identity() if counterpart is None else counterpart
    return {
        "backend_build": backend_build or {
            "backend": BACKEND, "runner": RUNNER_VERSION,
            "step_seconds": STEP_SECONDS,
            "build_digest": _file_digest("opg/evaluate.py")},
        "scenario_sha256": scenario_digest(scenario),
        "role": role,
        "counterpart": {**counterpart, "mode": counterpart_mode},
        "seed": scenario.seed,
        "horizon_ticks": scenario.horizon_ticks,
        "observation_capabilities": observation or {
            "changed_role": "full_numeric_prestep",
            "counterpart": "scoped_nearby_22m"},
        "latency_mode": latency or {"mode": "synchronous"},
        "run_settings": run_settings or {
            "warmup_ticks": 0, "abstention": "neutral_brake_or_stop",
            "external_stochasticity": "none",
            "arm_order": "baseline_then_candidate"},
    }


def fresh_execution(key):
    """Execution record: counterpart policy executed afresh this arm."""
    return {"kind": "fresh_policy", "fresh_per_arm": True,
            "counterpart_digest": _identity_digest(key["counterpart"])}


def replay_execution(key, recorded_actions):
    """Execution record: recorded counterpart actions replayed."""
    return {"kind": "recorded_replay", "fresh_per_arm": False,
            "counterpart_digest": _identity_digest(key["counterpart"]),
            "recorded_actions_digest": _digest(
                {str(tick): action
                 for tick, action in sorted(recorded_actions.items())})}


def fixed_execution(key):
    """Execution record: constant counterpart action, no observation."""
    return {"kind": "fixed_action", "fresh_per_arm": False,
            "counterpart_digest": _identity_digest(key["counterpart"])}


def derived_counterpart_mode(execution):
    """Counterpart mode is derived from how the arm was executed,
    never from a caller-supplied label."""
    if execution is None:
        return None
    if execution.get("kind") == "fresh_policy" and execution.get("fresh_per_arm"):
        return "fresh_responsive"
    if execution.get("kind") == "recorded_replay":
        return "replay_negative_control"
    if execution.get("kind") == "fixed_action":
        return "fixed_action"
    return "unknown_execution"


def arm_record(arm, ident, key, *, status="complete", metrics=None,
               steps=None, stateful=False, reset_receipt=None,
               fresh_state_digest=None, counterpart_execution=None,
               counterpart_stateful=False, counterpart_reset_receipt=None,
               counterpart_fresh_state_digest=None):
    if counterpart_execution is None:
        counterpart_execution = fresh_execution(key)
    return {"arm": arm, "identity": ident, "pair_key": key,
            "status": status, "metrics": metrics,
            "steps": key["horizon_ticks"] if steps is None else steps,
            "stateful": stateful, "reset_receipt": reset_receipt,
            "fresh_state_digest": fresh_state_digest,
            "counterpart_execution": counterpart_execution,
            "counterpart_stateful": counterpart_stateful,
            "counterpart_reset_receipt": counterpart_reset_receipt,
            "counterpart_fresh_state_digest": counterpart_fresh_state_digest}


def reset_receipt(arm, key, ident, state_digest):
    return {"arm": arm, "seed": key["seed"],
            "controller_digest": _identity_digest(ident),
            "state_digest": state_digest}


_KEY_FIELDS = ("backend_build", "scenario_sha256", "role", "counterpart",
               "seed", "horizon_ticks", "observation_capabilities",
               "latency_mode", "run_settings")
_FIELD_REASONS = {"counterpart": "counterpart_identity_mismatch",
                  "latency_mode": "latency_mode_mismatch",
                  "observation_capabilities": "observation_capability_mismatch"}


def _counterpart_key_equal(left, right):
    """Counterpart identity equality is digest equality; the label
    is a human declaration and never part of identity."""
    fields = ("code_digest", "config_digest", "mode")
    return all(left.get(f) == right.get(f) for f in fields)


def _metric_bounds_refusal(name, record):
    """Metric counts must lie within bounds set by the horizon."""
    horizon = record["pair_key"]["horizon_ticks"]
    metrics = record["metrics"]
    if not isinstance(metrics, dict):
        return f"metric_out_of_bounds:{name}:metrics"
    episodes = metrics.get("approximate_overlap_episodes")
    if (not isinstance(episodes, int) or isinstance(episodes, bool)
            or not 0 <= episodes <= horizon + 1):
        return f"metric_out_of_bounds:{name}:approximate_overlap_episodes"
    if not isinstance(metrics.get("dual_completion"), bool):
        return f"metric_out_of_bounds:{name}:dual_completion"
    co_occupancy = metrics.get("co_occupancy_ticks")
    if co_occupancy is not None and not 0 <= co_occupancy <= horizon:
        return f"metric_out_of_bounds:{name}:co_occupancy_ticks"
    for field in ("car_completion_seconds", "walker_completion_seconds"):
        value = metrics.get(field)
        if value is not None and not 0 <= value <= horizon * STEP_SECONDS + 1e-9:
            return f"metric_out_of_bounds:{name}:{field}"
    return None


def _receipt_refusal(name, record, *, stateful, receipt, fresh_digest,
                     ident, missing_reason, mismatch_reason):
    if not stateful:
        return None
    if not isinstance(fresh_digest, str) or not fresh_digest:
        return f"undeclared_fresh_state_digest:{name}"
    if receipt is None:
        return f"{missing_reason}:{name}"
    expected = reset_receipt(name, record["pair_key"], ident, fresh_digest)
    if receipt != expected:
        return f"{mismatch_reason}:{name}"
    return None


def evaluate_pair(baseline, candidate):
    """Apply the T17 matching rules; emit a contrast only if all pass."""
    records = {"baseline": baseline, "candidate": candidate}
    denominator = {"attempted": 1, "evaluable": 0, "missing": []}

    def refuse(status, reason):
        return {"status": status, "reason": reason, "contrast": None,
                "denominator": denominator}

    present = [r for r in records.values() if r is not None]
    if len(present) == 2 and present[0]["arm"] == present[1]["arm"]:
        return refuse("non_evaluable",
                      f"duplicate_arm:{present[0]['arm']}")

    for name, record in records.items():
        if record is None:
            denominator["missing"].append(name)
            return refuse("missing_pair", f"arm_missing:{name}")
        if record["arm"] != name:
            return refuse("non_evaluable", f"arm_name_mismatch:{name}")
        if record["status"] != "complete":
            denominator["missing"].append(name)
            return refuse("missing_pair", f"arm_{record['status']}:{name}")
        if record["steps"] != record["pair_key"]["horizon_ticks"]:
            return refuse("non_evaluable", f"denominator_mismatch:{name}")
        bounds = _metric_bounds_refusal(name, record)
        if bounds is not None:
            return refuse("non_evaluable", bounds)
        # Counterpart mode is bound to execution, not to the declared
        # label: a replay executed arm tagged fresh_responsive is
        # refused as a primary contrast.
        derived = derived_counterpart_mode(record["counterpart_execution"])
        declared = record["pair_key"]["counterpart"]["mode"]
        if derived != declared:
            return refuse("non_evaluable",
                          f"counterpart_mode_mismatch:{name}:{derived}")
        if derived != "fresh_responsive":
            return refuse("non_evaluable",
                          "non_responsive_counterpart:" + derived)
        if (record["counterpart_execution"].get("counterpart_digest")
                != _identity_digest(record["pair_key"]["counterpart"])):
            return refuse("non_evaluable",
                          f"counterpart_execution_digest_mismatch:{name}")
        if not record["pair_key"]["run_settings"].get("external_stochasticity"):
            return refuse("non_evaluable", f"undisclosed_stochasticity:{name}")
        refusal = _receipt_refusal(
            name, record, stateful=record["stateful"],
            receipt=record["reset_receipt"],
            fresh_digest=record["fresh_state_digest"],
            ident=record["identity"],
            missing_reason="missing_reset_receipt",
            mismatch_reason="reset_receipt_mismatch")
        if refusal is not None:
            return refuse("non_evaluable", refusal)
        refusal = _receipt_refusal(
            name, record, stateful=record["counterpart_stateful"],
            receipt=record["counterpart_reset_receipt"],
            fresh_digest=record["counterpart_fresh_state_digest"],
            ident=record["pair_key"]["counterpart"],
            missing_reason="missing_counterpart_reset_receipt",
            mismatch_reason="counterpart_reset_receipt_mismatch")
        if refusal is not None:
            return refuse("non_evaluable", refusal)

    for field in _KEY_FIELDS:
        if field == "counterpart":
            if not _counterpart_key_equal(baseline["pair_key"][field],
                                          candidate["pair_key"][field]):
                return refuse("non_evaluable", "counterpart_identity_mismatch")
        elif baseline["pair_key"][field] != candidate["pair_key"][field]:
            return refuse("non_evaluable",
                          _FIELD_REASONS.get(field, f"pair_key_mismatch:{field}"))

    if _identity_digest(baseline["identity"]) == _identity_digest(candidate["identity"]):
        return refuse("non_evaluable", "non_distinct_identity")

    denominator["evaluable"] = 1
    left, right = baseline["metrics"], candidate["metrics"]
    contrast = {
        "joint_success_delta": int(_joint_success(right)) - int(_joint_success(left)),
        "overlap_episodes_delta": (right["approximate_overlap_episodes"]
                                   - left["approximate_overlap_episodes"]),
        "dual_completion_delta": int(right["dual_completion"]) - int(left["dual_completion"]),
    }
    return {"status": "evaluable", "reason": None, "contrast": contrast,
            "denominator": denominator}


def negative_control_report(record):
    """A replay arm may be reported only as a labeled negative control."""
    if derived_counterpart_mode(record["counterpart_execution"]) != "replay_negative_control":
        raise ValueError("negative control requires a replay counterpart")
    return {"class": "negative_control", "responsive": False,
            "arm": record["arm"],
            "joint_success": _joint_success(record["metrics"]),
            "approximate_overlap_episodes":
                record["metrics"]["approximate_overlap_episodes"]}


# ---------------------------------------------------------------------------
# Runtime arm builder (grounds denominator/identity rules in opg.policy_compare)
# ---------------------------------------------------------------------------

def _runtime_car(throttle):
    def factory(ctx):
        return lambda obs: {"steer": 0, "throttle": throttle, "brake": 0}
    return LocalPolicy("external-pipe", factory)


def _runtime_arm(plan, scenario, name, throttle):
    outcome = run(scenario, _runtime_car(throttle), plan["fixed_opposite_policy"])
    ticks = plan["horizon_ticks"]
    result = {"schema": RESULT_SCHEMA, "backend": BACKEND,
              "scope": "fresh_scoped_kinematic_simulation",
              "wire_schema": plan["wire_schema"], "external_role": "car",
              "external_identity": "not_verified",
              "fixed_opposite_policy": plan["fixed_opposite_policy"],
              "abstention": "neutral_brake_or_stop", "decisions": ticks,
              "abstentions": 0, "scenario_sha256": plan["scenario_sha256"],
              "outcome": outcome}
    return {"schema": ARM_SCHEMA, "plan_sha256": plan_digest(plan),
            "arm": name, "label": plan["arms"][name], "steps": ticks,
            "status": "complete", "result": result}


STOP_IDENTITY = identity("stop-car-v1",
                         {"controller": "stop-before-crossing",
                          "brake_at_x": -10.5, "throttle": 0.5})
FAST_IDENTITY = identity("fast-car-v1",
                         {"controller": "constant-throttle", "throttle": 0.85})


class ResponsiveFixtureTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario()
        self.key = pair_key(scenario=self.scenario)

    def test_fixtures_avoid_frozen_cohort(self):
        self.assertNotIn(FIXTURE_SEED, FROZEN_COHORT_SEEDS)
        self.assertEqual(self.scenario.manifest()["source"], {"kind": "seeded"})
        self.assertEqual(self.scenario.seed, 777)

    def test_counterpart_reacts_after_car_perturbation(self):
        outcome = compare(self.scenario, STOP_CAR, FAST_CAR, sdk_walker_policy())
        witness = outcome["walker_response"]
        self.assertIsNotNone(witness)
        self.assertTrue(witness["after_car_divergence"])
        self.assertTrue(witness["car_observations_differ"])
        self.assertGreater(witness["action_tick"],
                           outcome["first_car_action_difference_tick"])
        # Same counterpart code in both arms; it crosses against the
        # stopping car and waits against the approaching car.
        self.assertEqual(witness["baseline_walker_action"],
                         {"dx": 0.0, "dy": 1.0, "speed": 0.75})
        self.assertEqual(witness["candidate_walker_action"],
                         {"dx": 0.0, "dy": 0.0, "speed": 0.0})
        self.assertEqual(outcome["baseline"]["policies"]["walker"],
                         outcome["candidate"]["policies"]["walker"])
        # Fresh trajectories: walker actions agree before the witness
        # tick and differ at it. Matching pre-witness actions show no
        # earlier divergence in these captures; they do not prove the
        # car divergence alone caused the reaction. The gate does not
        # require or validate this witness (see
        # test_gate_does_not_require_witness); witness qualification
        # belongs to the T03/T18 protocol layer.
        _, left = run(self.scenario, STOP_CAR, sdk_walker_policy(), capture=True)
        _, right = run(self.scenario, FAST_CAR, sdk_walker_policy(), capture=True)
        tick = witness["action_tick"]
        for a, b in zip(left, right):
            if a["tick"] < tick:
                self.assertEqual(a["actions"]["walker"], b["actions"]["walker"])
            elif a["tick"] == tick:
                self.assertNotEqual(a["actions"]["walker"], b["actions"]["walker"])
                break

    def test_gate_does_not_require_witness(self):
        # The T17 gate checks counterpart mode (derived from
        # execution), pair key, identity, receipts, and
        # denominators. It neither requires nor validates a
        # responsiveness witness: a pair whose arms show no
        # counterpart reaction is still admitted. Witness
        # qualification is a T03/T18 protocol-layer question.
        # Two genuinely fresh runs on a distant start: the walker
        # crosses identically in both arms (no reaction in this
        # pair), and the gate admits the pair with delta 0.
        scenario = _scenario(horizon=60, car_x=-30.0)
        key = pair_key(scenario=scenario)
        left, left_frames = run(scenario, STOP_CAR, sdk_walker_policy(),
                                capture=True)
        right, right_frames = run(scenario, FAST_CAR, sdk_walker_policy(),
                                  capture=True)
        self.assertEqual([f["actions"]["walker"] for f in left_frames],
                         [f["actions"]["walker"] for f in right_frames])
        baseline = arm_record("baseline", STOP_IDENTITY, key,
                              metrics=left["metrics"])
        candidate = arm_record("candidate", FAST_IDENTITY, key,
                               metrics=right["metrics"])
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "evaluable")
        self.assertEqual(verdict["contrast"]["joint_success_delta"], 0)
        self.assertEqual(verdict["contrast"]["overlap_episodes_delta"], 0)

    def test_valid_pair_produces_contrast(self):
        outcome = compare(self.scenario, STOP_CAR, FAST_CAR, sdk_walker_policy())
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=outcome["baseline"]["metrics"])
        candidate = arm_record("candidate", FAST_IDENTITY, self.key,
                               metrics=outcome["candidate"]["metrics"])
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "evaluable")
        self.assertEqual(verdict["denominator"],
                         {"attempted": 1, "evaluable": 1, "missing": []})
        self.assertEqual(verdict["contrast"]["joint_success_delta"], 1)
        self.assertEqual(verdict["contrast"]["overlap_episodes_delta"], 0)


class PairKeyRefusalTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario()
        self.key = pair_key(scenario=self.scenario)
        metrics = run(self.scenario, STOP_CAR, sdk_walker_policy())["metrics"]
        self.baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                                   metrics=metrics)
        self.candidate = arm_record("candidate", FAST_IDENTITY, self.key,
                                    metrics=metrics)

    def _mutated_candidate(self, mutate):
        candidate = copy.deepcopy(self.candidate)
        mutate(candidate["pair_key"])
        # The arm was executed under its declared key, so the
        # execution record binds the mutated counterpart digest.
        candidate["counterpart_execution"] = fresh_execution(
            candidate["pair_key"])
        return candidate

    def test_pair_key_field_mutations_refuse(self):
        mutations = {
            "backend_build": lambda k: k["backend_build"].update(
                build_digest=_digest("other-build")),
            "scenario_sha256": lambda k: k.update(
                scenario_sha256=scenario_digest(_scenario(car_x=-12.0))),
            "role": lambda k: k.update(role="walker"),
            "seed": lambda k: k.update(seed=778),
            "horizon_ticks": lambda k: k.update(horizon_ticks=399),
            "observation_capabilities": lambda k: k["observation_capabilities"].update(
                counterpart="scoped_nearby_4m"),
            "run_settings": lambda k: k["run_settings"].update(warmup_ticks=5),
        }
        for field, mutate in mutations.items():
            with self.subTest(field=field):
                candidate = self._mutated_candidate(mutate)
                if field == "horizon_ticks":
                    # Keep the arm internally consistent so the refusal
                    # comes from the pair-key comparison, not the
                    # denominator check (covered separately).
                    candidate["steps"] = candidate["pair_key"]["horizon_ticks"]
                verdict = evaluate_pair(self.baseline, candidate)
                self.assertEqual(verdict["status"], "non_evaluable")
                self.assertIsNone(verdict["contrast"])
                self.assertIn(field.split("_")[0], verdict["reason"])

    def test_changed_counterpart_version_refuses(self):
        candidate = self._mutated_candidate(
            lambda k: k.update(counterpart={
                **sdk_walker_identity(wait_band=5.0), "mode": "fresh_responsive"}))
        verdict = evaluate_pair(self.baseline, candidate)
        self.assertEqual(verdict["reason"], "counterpart_identity_mismatch")
        # The configuration change is behavioral, not cosmetic: with a
        # 5 m wait band the walker is still crossing at the tick where
        # the 8 m walker already waits for the fast car.
        _, wide = run(self.scenario, FAST_CAR, sdk_walker_policy(), capture=True)
        _, narrow = run(self.scenario, FAST_CAR,
                        sdk_walker_policy(wait_band=5.0), capture=True)
        wide_actions = [f["actions"]["walker"] for f in wide]
        narrow_actions = [f["actions"]["walker"] for f in narrow]
        self.assertNotEqual(wide_actions, narrow_actions)

    def test_counterpart_label_only_change_is_not_identity_mismatch(self):
        # Counterpart identity is code+config digests. A label-only
        # change with identical digests is the same counterpart and
        # must not refuse the pair.
        candidate = self._mutated_candidate(
            lambda k: k.update(counterpart={
                **sdk_walker_identity(label="renamed-walker"),
                "mode": "fresh_responsive"}))
        verdict = evaluate_pair(self.baseline, candidate)
        self.assertEqual(verdict["status"], "evaluable")

    def test_changed_latency_class_refuses(self):
        # TimingDelay is the evaluator's modeled delay semantics.
        # This fixture supports the modeled class distinction and
        # warm-up behaviour only; it is not evidence about real
        # latency behaviour.
        delay = TimingDelay("walker", observation_ticks=3, actuation_ticks=2)
        delayed, frames = run(self.scenario, FAST_CAR, sdk_walker_policy(),
                              capture=True, delay=delay)
        self.assertEqual(delayed["timing_delay"]["schema"],
                         "opg.simulated-timing-delay.v1")
        # Delay warm-up runs on two separate clocks. Actuation
        # clock: ticks 1-2 apply the neutral fallback (the actuation
        # queue is still empty); from tick 3, queued policy actions
        # apply. Observation clock: the walker still sees tick 0
        # while those first queued actions apply (ticks 3-4), and
        # its observation advances only from tick 5.
        for frame in frames[:2]:
            self.assertIsNone(frame["timing"]["applied_generated_tick"])
            self.assertEqual(frame["actions"]["walker"], FALLBACK["walker"])
        self.assertEqual(frames[2]["timing"]["applied_generated_tick"], 1)
        self.assertEqual(frames[2]["timing"]["observation_tick"], 0)
        self.assertEqual(frames[4]["timing"]["observation_tick"], 1)
        candidate_key = pair_key(
            scenario=self.scenario,
            latency={"mode": "simulated_delay", "role": "walker",
                     "observation_ticks": 3, "actuation_ticks": 2,
                     "warmup": "neutral_fallback_until_history_fills"})
        candidate = arm_record("candidate", FAST_IDENTITY, candidate_key,
                               metrics=delayed["metrics"])
        verdict = evaluate_pair(self.baseline, candidate)
        self.assertEqual(verdict["reason"], "latency_mode_mismatch")
        self.assertIsNone(verdict["contrast"])

    def test_observation_capability_change_refuses_and_changes_behavior(self):
        candidate = self._mutated_candidate(
            lambda k: k["observation_capabilities"].update(
                counterpart="scoped_nearby_4m"))
        verdict = evaluate_pair(self.baseline, candidate)
        self.assertEqual(verdict["reason"], "observation_capability_mismatch")
        # Behaviorally: a 4 m-radius walker never sees the approaching
        # car in time to wait, so its action stream differs.
        _, wide = run(self.scenario, FAST_CAR, sdk_walker_policy(), capture=True)
        _, narrow = run(self.scenario, FAST_CAR,
                        sdk_walker_policy(radius=4.0), capture=True)
        self.assertNotEqual([f["actions"]["walker"] for f in wide],
                            [f["actions"]["walker"] for f in narrow])

    def test_undisclosed_stochasticity_refuses(self):
        candidate = self._mutated_candidate(
            lambda k: k["run_settings"].pop("external_stochasticity"))
        baseline = copy.deepcopy(self.baseline)
        baseline["pair_key"]["run_settings"].pop("external_stochasticity")
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["reason"],
                         "undisclosed_stochasticity:baseline")


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario(horizon=120)
        self.key = pair_key(scenario=self.scenario)
        self.metrics = run(self.scenario, STOP_CAR, sdk_walker_policy())["metrics"]

    def test_identity_is_digest_not_label(self):
        same_code_a = identity("label-a", {"controller": "x", "throttle": 0.5})
        same_code_b = identity("label-b", {"controller": "x", "throttle": 0.5})
        baseline = arm_record("baseline", same_code_a, self.key,
                              metrics=self.metrics)
        candidate = arm_record("candidate", same_code_b, self.key,
                               metrics=self.metrics)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["reason"], "non_distinct_identity")

        # Same label, different code digest: distinct identities.
        other_code = identity("label-a", {"controller": "x", "throttle": 0.85})
        candidate = arm_record("candidate", other_code, self.key,
                               metrics=self.metrics)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "evaluable")

    def test_runtime_enforces_labels_only_gap(self):
        # Runtime: equal labels are refused at plan validation...
        with self.assertRaises(ValueError):
            build_plan("car", self.scenario, fixed="gap",
                       baseline_label="v1", candidate_label="v1")
        # ...but identical controller code under distinct labels
        # compares as "complete": executable identity is not verified
        # by the runtime (external_identity stays not_verified). The
        # T17 gate above refuses that pair; closing the runtime gap
        # needs a later card with opg/ write scope.
        plan = build_plan("car", self.scenario, fixed="gap",
                          baseline_label="code-a", candidate_label="code-b")
        baseline = _runtime_arm(plan, self.scenario, "baseline", 0.3)
        candidate = _runtime_arm(plan, self.scenario, "candidate", 0.3)
        report = compare_arms(plan, baseline, candidate)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["controller_identity"],
                         "operator_declaration_only")

    def test_rule_spec_digest_is_executable_identity(self):
        raw = (_REPO / "examples" / "walker_rule_policy.json").read_bytes()
        spec = load_spec(io.BytesIO(raw))
        digest = spec_digest(spec)
        self.assertEqual(compile_spec(spec, "walker").name, "rules-v1:" + digest)
        mutated = copy.deepcopy(spec)
        mutated["rules"][1]["action"]["speed"] = 1.3
        self.assertNotEqual(spec_digest(mutated), digest)
        # The T03 Stratum-1 car fixtures carry distinct spec digests
        # (identity mechanics only; no protocol stage is run here).
        car_a = load_spec(io.BytesIO(
            (_REPO / "examples" / "car_rule_policy.json").read_bytes()))
        car_b = load_spec(io.BytesIO(
            (_REPO / "examples" / "crossing_reactive_car.json").read_bytes()))
        self.assertNotEqual(spec_digest(car_a), spec_digest(car_b))


class ResetAndSeedTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario(horizon=120)
        self.key = pair_key(scenario=self.scenario)

    def test_stateful_controller_reset_receipt(self):
        state = {"runs": 0}

        def leaky_factory(ctx):
            state["runs"] += 1
            throttle = 0.85 if state["runs"] == 1 else 0.3
            return lambda obs: {"steer": 0, "throttle": throttle, "brake": 0}

        leaky = LocalPolicy("fixture-leaky-car", leaky_factory)
        leaky_identity = identity("leaky-v1", {"controller": "leaky",
                                               "external_state": "run-counter"})
        fresh_digest = _digest({"runs": 0})
        first = run(self.scenario, leaky, "gap")
        leaked = run(self.scenario, leaky, "gap")
        # Without a reset, external state leaks: the same controller
        # behaves differently in the second arm.
        self.assertNotEqual(first["metrics"], leaked["metrics"])

        baseline = arm_record("baseline", FAST_IDENTITY, self.key,
                              metrics=first["metrics"])
        unreceipted = arm_record("candidate", leaky_identity, self.key,
                                 metrics=leaked["metrics"], stateful=True,
                                 fresh_state_digest=fresh_digest)
        verdict = evaluate_pair(baseline, unreceipted)
        self.assertEqual(verdict["reason"], "missing_reset_receipt:candidate")

        # With an explicit reset + receipt, the arm reproduces the
        # fresh behavior and the pair is evaluable. This demonstrates
        # the receipt convention (perform reset, then issue receipt);
        # it does not prove a presented receipt is truthful — see
        # test_receipt_is_self_asserted_field_consistency_only.
        state["runs"] = 0
        reset_run = run(self.scenario, leaky, "gap")
        self.assertEqual(reset_run["metrics"], first["metrics"])
        receipted = arm_record(
            "candidate", leaky_identity, self.key,
            metrics=reset_run["metrics"], stateful=True,
            fresh_state_digest=fresh_digest,
            reset_receipt=reset_receipt("candidate", self.key,
                                        leaky_identity, fresh_digest))
        verdict = evaluate_pair(baseline, receipted)
        self.assertEqual(verdict["status"], "evaluable")

    def test_receipt_is_self_asserted_field_consistency_only(self):
        # Receipts are self-asserted records. The gate checks field
        # consistency (arm, seed, controller digest, declared fresh
        # state); it cannot verify that a reset actually occurred or
        # that the digest describes real state. A receipt issued
        # without performing the reset therefore passes the gate,
        # and the inconsistency is detectable only behaviorally:
        # the unreset arm's metrics differ from the fresh outcome.
        state = {"runs": 0}

        def leaky_factory(ctx):
            state["runs"] += 1
            throttle = 0.85 if state["runs"] == 1 else 0.3
            return lambda obs: {"steer": 0, "throttle": throttle, "brake": 0}

        leaky = LocalPolicy("fixture-leaky-car", leaky_factory)
        leaky_identity = identity("leaky-v1", {"controller": "leaky",
                                               "external_state": "run-counter"})
        fresh_digest = _digest({"runs": 0})
        fresh = run(self.scenario, leaky, "gap")
        unreset = run(self.scenario, leaky, "gap")  # no reset performed
        self.assertNotEqual(unreset["metrics"], fresh["metrics"])

        baseline = arm_record("baseline", FAST_IDENTITY, self.key,
                              metrics=fresh["metrics"])
        forged = arm_record(
            "candidate", leaky_identity, self.key,
            metrics=unreset["metrics"], stateful=True,
            fresh_state_digest=fresh_digest,
            reset_receipt=reset_receipt("candidate", self.key,
                                        leaky_identity, fresh_digest))
        # Field-consistent, so the gate admits it. Receipt
        # authenticity is outside this gate; only a behavioral
        # probe (fresh vs actual outcome, as above) exposes it.
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["status"], "evaluable")

    def test_stateful_requires_declared_fresh_state_digest(self):
        metrics = run(self.scenario, STOP_CAR, sdk_walker_policy())["metrics"]
        baseline = arm_record("baseline", FAST_IDENTITY, self.key,
                              metrics=metrics)
        # A receipt whose state_digest is None, matching an
        # undeclared (None) fresh-state digest, must not pass:
        # stateful controllers declare a non-empty fresh digest.
        undeclared = arm_record(
            "candidate", STOP_IDENTITY, self.key, metrics=metrics,
            stateful=True, fresh_state_digest=None,
            reset_receipt=reset_receipt("candidate", self.key,
                                        STOP_IDENTITY, None))
        verdict = evaluate_pair(baseline, undeclared)
        self.assertEqual(verdict["reason"],
                         "undeclared_fresh_state_digest:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_stateful_counterpart_requires_receipt(self):
        metrics = run(self.scenario, STOP_CAR, sdk_walker_policy())["metrics"]
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=metrics)
        fresh_digest = _digest({"counterpart_runs": 0})
        unreceipted = arm_record("candidate", FAST_IDENTITY, self.key,
                                 metrics=metrics,
                                 counterpart_stateful=True,
                                 counterpart_fresh_state_digest=fresh_digest)
        verdict = evaluate_pair(baseline, unreceipted)
        self.assertEqual(
            verdict["reason"],
            "missing_counterpart_reset_receipt:candidate")
        receipted = arm_record(
            "candidate", FAST_IDENTITY, self.key, metrics=metrics,
            counterpart_stateful=True,
            counterpart_fresh_state_digest=fresh_digest,
            counterpart_reset_receipt=reset_receipt(
                "candidate", self.key,
                self.key["counterpart"], fresh_digest))
        verdict = evaluate_pair(baseline, receipted)
        self.assertEqual(verdict["status"], "evaluable")

    def test_fresh_factory_is_the_runtime_reset_contract(self):
        def fresh_factory(ctx):
            calls = {"n": 0}

            def act(obs):
                calls["n"] += 1
                return {"steer": 0, "throttle": 0.85, "brake": 0}
            return act

        policy = LocalPolicy("fixture-fresh-car", fresh_factory)
        one = run(self.scenario, policy, "gap")
        two = run(self.scenario, policy, "gap")
        self.assertEqual(one["metrics"], two["metrics"])

    def test_seed_common_random_numbers(self):
        def stochastic_factory(ctx):
            rng = random.Random(ctx.seed)

            def act(obs):
                return {"steer": 0, "throttle": 0.5 + 0.3 * rng.random(),
                        "brake": 0}
            return act

        policy = LocalPolicy("fixture-stochastic-car", stochastic_factory)
        one = run(self.scenario, policy, "gap")
        two = run(self.scenario, policy, "gap")
        # Same scenario seed -> same per-role policy seed in both arms
        # (common random numbers), so a generator seeded by ctx.seed
        # is reproducible arm to arm when draw consumption matches.
        # Fairness under differing consumption is not established
        # (see test_differing_draw_consumption_diverges_stream).
        self.assertEqual(one["metrics"], two["metrics"])
        self.assertEqual(one["policies"]["car"]["seed"],
                         two["policies"]["car"]["seed"])
        other_seed = run(_scenario(seed=778, horizon=120), policy, "gap")
        self.assertNotEqual(other_seed["policies"]["car"]["seed"],
                            one["policies"]["car"]["seed"])
        self.assertNotEqual(other_seed["metrics"], one["metrics"])

    def test_differing_draw_consumption_diverges_stream(self):
        # Common random numbers pair arms draw-for-draw only while
        # consumption matches. If one arm consumes an extra draw,
        # subsequent draws from the same seeded stream diverge, so
        # CRN fairness under differing consumption is not
        # established by the shared seed alone.
        seed = run(self.scenario, STOP_CAR, "gap")["policies"]["car"]["seed"]
        matched = random.Random(seed)
        extra = random.Random(seed)
        matched_draws = [matched.random() for _ in range(4)]
        extra.random()  # one extra consumed draw
        extra_draws = [extra.random() for _ in range(4)]
        self.assertNotEqual(matched_draws, extra_draws)
        self.assertEqual(extra_draws[0], matched_draws[1])


class ReplayControlTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario()
        self.key = pair_key(scenario=self.scenario)

    def test_replay_counterpart_is_negative_control_only(self):
        baseline_result, frames = run(self.scenario, STOP_CAR,
                                      sdk_walker_policy(), capture=True)
        recorded = {f["tick"]: dict(f["actions"]["walker"]) for f in frames}

        def replay_factory(ctx):
            return lambda obs: dict(recorded[obs.tick + 1])

        replay_result, replay_frames = run(
            self.scenario, FAST_CAR,
            LocalPolicy("fixture-replay-walker", replay_factory), capture=True)
        # Replay cannot react: walker actions are byte-identical to
        # the baseline recording even though the car changed, and the
        # replayed crossing overlaps the car that the responsive
        # walker avoided.
        self.assertTrue(all(f["actions"]["walker"] == recorded[f["tick"]]
                            for f in replay_frames))
        responsive = run(self.scenario, FAST_CAR, sdk_walker_policy())
        self.assertEqual(responsive["metrics"]["approximate_overlap_episodes"], 0)
        self.assertGreaterEqual(
            replay_result["metrics"]["approximate_overlap_episodes"], 1)

        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=baseline_result["metrics"])
        replay_key = pair_key(scenario=self.scenario,
                              counterpart_mode="replay_negative_control")
        replay_arm = arm_record(
            "candidate", FAST_IDENTITY, replay_key,
            metrics=replay_result["metrics"],
            counterpart_execution=replay_execution(replay_key, recorded))
        verdict = evaluate_pair(baseline, replay_arm)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "non_responsive_counterpart:replay_negative_control")
        self.assertIsNone(verdict["contrast"])

        # Mode is bound to execution, not the declared label: the
        # same replay execution tagged fresh_responsive in the pair
        # key is refused as a primary contrast.
        mislabeled = arm_record(
            "candidate", FAST_IDENTITY, self.key,
            metrics=replay_result["metrics"],
            counterpart_execution=replay_execution(self.key, recorded))
        verdict = evaluate_pair(baseline, mislabeled)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_mode_mismatch:candidate:replay_negative_control")
        self.assertIsNone(verdict["contrast"])

        control = negative_control_report(replay_arm)
        self.assertEqual(control["class"], "negative_control")
        self.assertFalse(control["responsive"])

    def test_external_crossing_counterpart_is_fixed_action(self):
        plan = make_external_crossing_plan(13, "car", "first", "second")
        validate_external_crossing_plan(plan)
        # The external-crossing counterpart is a constant action: it
        # takes no observation and cannot react, so that workflow's
        # comparisons are fixed-counterpart comparisons, never
        # responsive-counterpart contrasts.
        self.assertEqual(set(plan["counterpart"]), {"role", "action"})
        self.assertEqual(plan["counterpart"]["action"],
                         {"dx": 0, "dy": 1, "speed": 1.4})
        metrics = run(self.scenario, STOP_CAR, sdk_walker_policy())["metrics"]
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=metrics)
        fixed_key = pair_key(scenario=self.scenario,
                             counterpart_mode="fixed_action")
        candidate = arm_record("candidate", FAST_IDENTITY, fixed_key,
                               metrics=metrics,
                               counterpart_execution=fixed_execution(fixed_key))
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["reason"],
                         "non_responsive_counterpart:fixed_action")


class DenominatorTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario(horizon=120)
        self.key = pair_key(scenario=self.scenario)
        self.plan = build_plan("car", self.scenario, fixed="gap",
                               baseline_label="slow-v1",
                               candidate_label="fast-v1")
        self.baseline_arm = _runtime_arm(self.plan, self.scenario,
                                         "baseline", 0.3)
        self.candidate_arm = _runtime_arm(self.plan, self.scenario,
                                          "candidate", 0.85)

    def test_missing_arm_records_missing_pair_no_contrast(self):
        report = compare_arms(self.plan, self.baseline_arm)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["missing_arms"], ["candidate"])
        self.assertNotIn("candidate_minus_baseline", report)

        metrics = self.baseline_arm["result"]["outcome"]["metrics"]
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=metrics)
        missing = arm_record("candidate", FAST_IDENTITY, self.key,
                             status="missing")
        verdict = evaluate_pair(baseline, missing)
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_missing:candidate")
        # Single-pair behaviour only: whether the downstream
        # >=10-evaluable-pair gate (T18/T19) consumes this
        # missing-pair record correctly is not verified by T17.
        self.assertIsNone(verdict["contrast"])
        self.assertEqual(verdict["denominator"],
                         {"attempted": 1, "evaluable": 0,
                          "missing": ["candidate"]})

    def test_absent_arm_is_missing_pair_not_exception(self):
        metrics = self.baseline_arm["result"]["outcome"]["metrics"]
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=metrics)
        verdict = evaluate_pair(baseline, None)
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_missing:candidate")
        self.assertIsNone(verdict["contrast"])
        self.assertEqual(verdict["denominator"]["missing"], ["candidate"])

    def test_duplicate_arm_names_refused(self):
        metrics = self.baseline_arm["result"]["outcome"]["metrics"]
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=metrics)
        duplicate = arm_record("baseline", FAST_IDENTITY, self.key,
                               metrics=metrics)
        verdict = evaluate_pair(baseline, duplicate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"], "duplicate_arm:baseline")
        self.assertIsNone(verdict["contrast"])

    def test_metric_bounds_validated_by_gate(self):
        metrics = self.baseline_arm["result"]["outcome"]["metrics"]
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=metrics)
        inflated = dict(metrics, approximate_overlap_episodes=999)
        candidate = arm_record("candidate", FAST_IDENTITY, self.key,
                               metrics=inflated)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "metric_out_of_bounds:candidate:approximate_overlap_episodes")
        self.assertIsNone(verdict["contrast"])

    def test_errored_arm_is_missing_pair(self):
        def broken_factory(ctx):
            def act(obs):
                raise RuntimeError("controller exploded")
            return act

        with self.assertRaises(PolicyError):
            run(self.scenario, LocalPolicy("fixture-broken-car", broken_factory),
                "gap")
        metrics = self.baseline_arm["result"]["outcome"]["metrics"]
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=metrics)
        errored = arm_record("candidate", FAST_IDENTITY, self.key,
                             status="error")
        verdict = evaluate_pair(baseline, errored)
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_error:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_inconsistent_denominators_refused(self):
        short = copy.deepcopy(self.candidate_arm)
        short["steps"] = self.plan["horizon_ticks"] - 1
        with self.assertRaises(ValueError):
            compare_arms(self.plan, self.baseline_arm, short)

        inflated = copy.deepcopy(self.candidate_arm)
        inflated["result"]["outcome"]["metrics"][
            "approximate_overlap_episodes"] = 999
        with self.assertRaises(ValueError):
            compare_arms(self.plan, self.baseline_arm, inflated)

        undecided = copy.deepcopy(self.candidate_arm)
        undecided["result"]["decisions"] = self.plan["horizon_ticks"] - 1
        with self.assertRaises(ValueError):
            compare_arms(self.plan, self.baseline_arm, undecided)

        metrics = self.baseline_arm["result"]["outcome"]["metrics"]
        baseline = arm_record("baseline", STOP_IDENTITY, self.key,
                              metrics=metrics)
        short_record = arm_record("candidate", FAST_IDENTITY, self.key,
                                  metrics=metrics, steps=119)
        verdict = evaluate_pair(baseline, short_record)
        self.assertEqual(verdict["reason"], "denominator_mismatch:candidate")

    def test_runtime_plan_binds_pair_key_subset(self):
        # The frozen plan binds scenario digest, seed, horizon, role,
        # fixed counterpart name, runner, and wire schema; arms that
        # disagree with any of them are refused by compare_arms.
        wrong_fixed = copy.deepcopy(self.candidate_arm)
        wrong_fixed["result"]["fixed_opposite_policy"] = "walk"
        with self.assertRaises(ValueError):
            compare_arms(self.plan, self.baseline_arm, wrong_fixed)

        wrong_start = copy.deepcopy(self.candidate_arm)
        wrong_start["result"]["outcome"]["scenario"] = _scenario(
            car_x=-12.0, horizon=120).manifest()
        with self.assertRaises(ValueError):
            compare_arms(self.plan, self.baseline_arm, wrong_start)

        other_plan = build_plan("car", _scenario(horizon=121), fixed="gap",
                                baseline_label="slow-v1",
                                candidate_label="fast-v1")
        self.assertNotEqual(plan_digest(other_plan), plan_digest(self.plan))


if __name__ == "__main__":
    unittest.main()
