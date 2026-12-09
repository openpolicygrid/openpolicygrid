"""T19 tests: uncertainty across encounters, not frames.

All fixtures are synthetic/offline: T18 encounter outcomes built from
hand-written position series on invented recordings. No T03 protocol
outcome, screening, or stage run is performed (rollout gate binding), no
human session, no CARLA execution. Seeds 0-11 (the T03 frozen cohort) are
never used; recording ids here are invented labels, not cohort starts.
"""

import copy
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from opg.encounter_outcomes import encounter_outcome

_REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "crosswalk_cohort", _REPO / "tools" / "study" / "crosswalk_cohort.py")
cohort = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cohort)

HORIZON = 4


def _trace(label):
    return hashlib.sha256(f"synthetic-trace:{label}".encode()).hexdigest()


def recording(rid, partition="held_out", frames=100, participant=None,
              trace=None):
    return {"recording_id": rid, "trace_sha256": trace or _trace(rid),
            "partition": partition, "frame_count": frames,
            "participant_id": participant}


def pair(rid, role="car", counterpart="walker-w", baseline="stopped",
         candidate="candidate-b", backend="kinematic"):
    return {"recording_id": rid, "changed_role": role,
            "counterpart_id": counterpart, "baseline_id": baseline,
            "candidate_id": candidate, "backend_class": backend}


def _role(reached):
    positions = [[float(i), 0.0] for i in range(HORIZON + 1)] if reached \
        else [[0.0, 0.0]] * (HORIZON + 1)
    return {"start": [0.0, 0.0], "target": [4.0, 0.0],
            "corridor_half_width": 1.0, "positions": positions}


def outcome(joint, status="completed", contact_class="kinematic_overlap",
            episodes=0):
    spec = {"horizon": HORIZON, "status": status,
            "roles": {"car": _role(joint), "walker": _role(joint)},
            "contact": {"evidence_class": contact_class,
                        "available": contact_class != "unknown",
                        "episodes": episodes}}
    return encounter_outcome(spec)


def encounter(rid, eid, baseline, candidate, role="car",
              counterpart="walker-w", frames=100, baseline_id="stopped",
              candidate_id="candidate-b"):
    # Present outcomes must carry the frozen arm identities.
    return {"recording_id": rid, "encounter_id": eid, "changed_role": role,
            "counterpart_id": counterpart, "frame_count": frames,
            "baseline": baseline, "candidate": candidate,
            "baseline_id": baseline_id, "candidate_id": candidate_id}


def manifest_for(recordings, pairs, **kwargs):
    return cohort.freeze_manifest(recordings, pairs, **kwargs)


def analyze(manifest, rows):
    """Analysis anchored to the supplied expected digest (in these
    fixtures, the digest returned at freeze time; independent pre-results
    recording is an operator obligation the code cannot establish)."""
    return cohort.analyze_cohort(
        manifest, rows,
        expected_manifest_sha256=manifest["manifest_sha256"])


def verify(manifest, rows, report, *, expected_manifest_sha256,
           expected_report_sha256):
    # Both anchors are required and explicit (Sol r6 item 3):
    # verification is only as strong as the independently retained
    # digests supplied here. This helper never derives an expected
    # digest from the manifest or report under test -- copying the
    # expected report digest from the report under review would let a
    # consistently recomputed replacement pass (anchor substitution;
    # see test_anchor_substitution_boundary). Callers pass the manifest
    # digest retained from before results (at freeze) and the report
    # digest retained at the original report's issuance.
    return cohort.verify_report(
        manifest, rows, report,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_report_sha256=expected_report_sha256)


def tuning(manifest, recording_ids):
    return cohort.check_tuning_allowed(
        manifest, recording_ids,
        expected_manifest_sha256=manifest["manifest_sha256"])


class FreezeRules(unittest.TestCase):
    def test_duplicate_recording_id_rejected(self):
        with self.assertRaises(ValueError):
            manifest_for([recording("r1"), recording("r1")], [pair("r1")])

    def test_duplicate_recording_trace_rejected(self):
        # Same trace bytes under a new id create no new independent unit.
        with self.assertRaises(ValueError):
            manifest_for(
                [recording("r1"), recording("r2", trace=_trace("r1"))],
                [pair("r1"), pair("r2")])

    def test_outcome_fields_refused_at_freeze(self):
        bad = recording("r1")
        bad["joint_completion"] = True
        with self.assertRaises(ValueError):
            manifest_for([bad], [pair("r1")])
        bad_pair = pair("r1")
        bad_pair["result"] = 1
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [bad_pair])

    def test_tampered_manifest_rejected(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        tampered = copy.deepcopy(manifest)
        tampered["recordings"][0]["partition"] = "train"
        with self.assertRaises(ValueError):
            analyze(tampered, [])

    def test_partitions_frozen_and_held_out_not_tuning_eligible(self):
        manifest = manifest_for(
            [recording("r1", "train"), recording("r2", "tune"),
             recording("r3", "held_out")],
            [pair("r1"), pair("r2"), pair("r3")])
        self.assertEqual(manifest["partitions"]["held_out"], ["r3"])
        self.assertTrue(tuning(manifest, ["r1", "r2"]))
        with self.assertRaises(ValueError):
            tuning(manifest, ["r3"])

    def test_duplicate_pair_and_unknown_recording_rejected(self):
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("r1"), pair("r1")])
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("ghost")])

    def test_same_baseline_candidate_rejected(self):
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")],
                         [pair("r1", candidate="stopped")])


class EncounterWeighting(unittest.TestCase):
    def setUp(self):
        self.manifest = manifest_for(
            [recording("r1"), recording("r2")], [pair("r1"), pair("r2")],
            controls=["stopped", "simple_yielding", "scripted_non_yield"])

    def test_within_recording_averaging_prevents_domination(self):
        # r1 contributes ten +1 encounters, r2 one -1 encounter. Encounter
        # pooling would give ~+0.82; recording weighting must give 0.
        rows = [encounter("r1", f"e{i}", outcome(False), outcome(True))
                for i in range(10)]
        rows.append(encounter("r2", "e0", outcome(True), outcome(False)))
        report = analyze(self.manifest, rows)
        stratum = report["strata"][0]
        self.assertEqual(
            stratum["estimate"]["mean_difference_recording_weighted"], 0.0)
        means = {r["recording_id"]: r["mean_difference"]
                 for r in stratum["recording_means"]}
        self.assertEqual(means, {"r1": 1.0, "r2": -1.0})

    def test_frame_count_never_changes_weighting(self):
        rows_a = [encounter("r1", "e0", outcome(False), outcome(True),
                            frames=10),
                  encounter("r2", "e0", outcome(True), outcome(False),
                            frames=10)]
        rows_b = [encounter("r1", "e0", outcome(False), outcome(True),
                            frames=100000),
                  encounter("r2", "e0", outcome(True), outcome(False),
                            frames=3)]
        est_a = analyze(self.manifest, rows_a)["strata"][0]
        est_b = analyze(self.manifest, rows_b)["strata"][0]
        self.assertEqual(est_a["estimate"], est_b["estimate"])
        self.assertEqual(est_a["recording_means"][0]["total_frames"], 10)
        self.assertEqual(est_b["recording_means"][0]["total_frames"], 100000)

    def test_raw_outcomes_and_differences_reported(self):
        rows = [encounter("r1", "e0", outcome(False), outcome(True))]
        report = analyze(self.manifest, rows)
        raw = report["strata"][0]["raw_pairs"][0]
        self.assertFalse(raw["baseline_joint_completion"])
        self.assertTrue(raw["candidate_joint_completion"])
        self.assertEqual(raw["difference"], 1)
        self.assertEqual(report["n_recordings"], 2)
        self.assertEqual(report["pairs_attempted"], 2)


class MissingAndDenominators(unittest.TestCase):
    def setUp(self):
        self.manifest = manifest_for(
            [recording("r1"), recording("r2")], [pair("r1"), pair("r2")])

    def test_removed_arm_marked_missing_never_zero(self):
        rows = [encounter("r1", "e0", outcome(True), None),
                encounter("r2", "e0", outcome(False), outcome(True))]
        report = analyze(self.manifest, rows)
        self.assertEqual(report["pairs_evaluable"], 1)
        self.assertEqual(report["pairs_missing"], 1)
        missing = report["missing_pairs"]
        self.assertEqual(missing[0]["recording_id"], "r1")
        self.assertIn("arm_missing:candidate", missing[0]["reason"])
        raw = report["strata"][0]["raw_pairs"][0]
        self.assertIsNone(raw["difference"])
        self.assertFalse(raw["evaluable"])
        # The missing pair does not drag the estimate toward zero: only
        # r2's +1 counts.
        self.assertEqual(
            report["strata"][0]["estimate"]
            ["mean_difference_recording_weighted"], 1.0)

    def test_pair_with_no_encounters_is_missing(self):
        rows = [encounter("r2", "e0", outcome(False), outcome(True))]
        report = analyze(self.manifest, rows)
        self.assertEqual(report["pairs_missing"], 1)
        self.assertEqual(report["missing_pairs"][0]["reason"],
                         "no_encounters")

    def test_abstained_interrupted_unknown_contact_stay_visible(self):
        rows = [
            encounter("r1", "e0", outcome(True, status="abstained"),
                      outcome(True)),
            encounter("r1", "e1", outcome(True, status="interrupted"),
                      outcome(True)),
            encounter("r2", "e0",
                      outcome(True, contact_class="unknown"),
                      outcome(True, contact_class="unknown")),
        ]
        report = analyze(self.manifest, rows)
        denoms = report["denominators"]
        self.assertEqual(denoms["encounters_attempted"], 3)
        self.assertEqual(denoms["encounters_evaluable"], 1)
        self.assertEqual(denoms["abstained_trials"], 1)
        self.assertEqual(denoms["interrupted_trials"], 1)
        self.assertEqual(denoms["unknown_contact_trials"], 2)
        self.assertIn("arm_not_measurable:baseline:abstained",
                      report["strata"][0]["raw_pairs"][0]["missing_reason"])

    def test_unfrozen_pairing_and_duplicate_encounter_rejected(self):
        with self.assertRaises(ValueError):
            analyze(
                self.manifest,
                [encounter("r1", "e0", outcome(True), outcome(True),
                           counterpart="other-w")])
        rows = [encounter("r1", "e0", outcome(True), outcome(True)),
                encounter("r1", "e0", outcome(True), outcome(True))]
        with self.assertRaises(ValueError):
            analyze(self.manifest, rows)

    def test_pairing_identity_mismatch_rejected(self):
        row = encounter("r1", "e0", outcome(True), outcome(True))
        row["candidate_id"] = "someone-else"
        with self.assertRaises(ValueError):
            analyze(self.manifest, [row])


class StrataAndScope(unittest.TestCase):
    def test_reversed_changed_role_separate_strata_never_pooled(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")],
            [pair("r1", role="car"), pair("r2", role="walker",
                                          counterpart="car-c")])
        rows = [encounter("r1", "e0", outcome(False), outcome(True)),
                encounter("r2", "e0", outcome(True), outcome(False),
                          role="walker", counterpart="car-c")]
        report = analyze(manifest, rows)
        self.assertEqual(len(report["strata"]), 2)
        roles = {s["changed_role"] for s in report["strata"]}
        self.assertEqual(roles, {"car", "walker"})
        self.assertIsNone(report["pooled_estimate"])
        estimates = {s["changed_role"]:
                     s["estimate"]["mean_difference_recording_weighted"]
                     for s in report["strata"]}
        self.assertEqual(estimates, {"car": 1.0, "walker": -1.0})

    def test_native_and_kinematic_never_combined(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")],
            [pair("r1", backend="kinematic"),
             pair("r2", backend="native")])
        rows = [
            encounter("r1", "e0", outcome(False), outcome(True)),
            encounter("r2", "e0",
                      outcome(False, contact_class="native_sensor"),
                      outcome(True, contact_class="native_sensor")),
        ]
        report = analyze(manifest, rows)
        backends = {s["backend_class"] for s in report["strata"]}
        self.assertEqual(backends, {"kinematic", "native"})
        self.assertIsNone(report["pooled_estimate"])
        self.assertIn("never pooled", report["pooled_reason"])

    def test_contact_difference_needs_same_evidence_class(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        rows = [encounter("r1", "e0",
                          outcome(True, contact_class="native_sensor",
                                  episodes=2),
                          outcome(True, episodes=0))]
        report = analyze(manifest, rows)
        raw = report["strata"][0]["raw_pairs"][0]
        self.assertIsNone(raw["contact_episodes_difference"])

    def test_controls_descriptive_in_declared_order_no_ranking(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")],
            [pair("r1", baseline="scripted_non_yield"),
             pair("r2", baseline="stopped")],
            controls=["stopped", "scripted_non_yield"])
        rows = [encounter("r1", "e0", outcome(True), outcome(True),
                          baseline_id="scripted_non_yield"),
                encounter("r2", "e0", outcome(False), outcome(True))]
        report = analyze(manifest, rows)
        # Declared order preserved even though scripted_non_yield's rate
        # is higher: no leaderboard ordering.
        self.assertEqual([c["control_id"] for c in report["controls"]],
                         ["stopped", "scripted_non_yield"])
        stopped = report["controls"][0]["strata"][0]
        scripted = report["controls"][1]["strata"][0]
        self.assertEqual(
            stopped["joint_completion_rate_recording_weighted"], 0.0)
        self.assertEqual(
            scripted["joint_completion_rate_recording_weighted"], 1.0)
        self.assertIn("not_computed", report["ranking"])

    def test_subgroups_derived_from_manifest_declaration(self):
        # The subgroup list is declared in the manifest and derived at
        # analysis: analysis offers no subgroup selection of its own.
        # The emitted label is timing-neutral -- it states declaration in
        # the manifest only, and timing_verified_by_tool is false, so
        # nothing presents declaration timing as tool-verified.
        rows = [encounter("r1", "e0", outcome(False), outcome(True))]
        declared = manifest_for([recording("r1")], [pair("r1")],
                                subgroups=["partition"])
        report = analyze(declared, rows)
        self.assertEqual([s["field"] for s in report["subgroups"]],
                         ["partition"])
        subgroup = report["subgroups"][0]
        self.assertEqual(subgroup["declaration"], "declared_in_manifest")
        self.assertIs(subgroup["timing_verified_by_tool"], False)
        self.assertNotIn("registration", subgroup)
        self.assertIn("operator obligation",
                      subgroup["declaration_timing"])
        self.assertIn("does not verify", subgroup["declaration_timing"])
        self.assertIn("operator-asserted only",
                      subgroup["declaration_timing"])
        self.assertNotIn("declared_in_frozen_manifest",
                         json.dumps(report))
        self.assertEqual(
            report["subgroups"][0]["groups"][0]["value"], "held_out")
        undeclared = manifest_for([recording("r1")], [pair("r1")])
        self.assertEqual(analyze(undeclared, rows)["subgroups"], [])


class Intervals(unittest.TestCase):
    def _cohort(self, n, participants=None):
        recordings, pairs, rows = [], [], []
        for i in range(n):
            rid = f"r{i}"
            recordings.append(recording(
                rid, participant=(participants[i] if participants else None)))
            pairs.append(pair(rid))
            # Alternate +1 / 0 differences for spread.
            rows.append(encounter(rid, "e0", outcome(False),
                                  outcome(i % 2 == 0)))
        return manifest_for(recordings, pairs), rows

    def test_small_pilot_descriptive_no_interval(self):
        manifest, rows = self._cohort(3)
        report = analyze(manifest, rows)
        estimate = report["strata"][0]["estimate"]
        self.assertIsNone(estimate["interval"])
        self.assertIn("descriptive_only_small_pilot",
                      estimate["interval_status"])
        self.assertEqual(len(report["strata"][0]["raw_pairs"]), 3)

    def test_cluster_bootstrap_interval_deterministic_fixed_seed(self):
        # Seed and resample count are frozen in the manifest, not chosen at
        # analysis time.
        recordings, pairs, rows = [], [], []
        for i in range(12):
            rid = f"r{i}"
            recordings.append(recording(rid))
            pairs.append(pair(rid))
            rows.append(encounter(rid, "e0", outcome(False),
                                  outcome(i % 2 == 0)))
        manifest = manifest_for(recordings, pairs, bootstrap_seed=777,
                                bootstrap_resamples=500)
        first = analyze(manifest, rows)
        second = analyze(manifest, rows)
        self.assertEqual(first["bootstrap_seed"], 777)
        self.assertEqual(first["bootstrap_resamples"], 500)
        interval = first["strata"][0]["estimate"]["interval"]
        self.assertEqual(interval,
                         second["strata"][0]["estimate"]["interval"])
        self.assertEqual(interval["seed"], 777)
        self.assertEqual(interval["n_clusters"], 12)
        self.assertLessEqual(interval["low"], 0.5)
        self.assertGreaterEqual(interval["high"], 0.5)
        self.assertIn("cluster", interval["resampled_unit"])

    def test_participant_clusters_resampled_not_recordings(self):
        # 12 recordings but only 6 participants: clusters = 6.
        participants = [f"p{i // 2}" for i in range(12)]
        manifest, rows = self._cohort(12, participants)
        report = analyze(manifest, rows)
        interval = report["strata"][0]["estimate"]["interval"]
        self.assertEqual(interval["n_clusters"], 6)


class RecomputeAndCli(unittest.TestCase):
    def test_second_operator_recompute(self):
        manifest = manifest_for([recording("r1"), recording("r2")],
                                [pair("r1"), pair("r2")])
        rows = [encounter("r1", "e0", outcome(False), outcome(True)),
                encounter("r2", "e0", outcome(True), None)]
        report = analyze(manifest, rows)
        retained_manifest = manifest["manifest_sha256"]
        retained_report = report["report_sha256"]
        self.assertTrue(verify(
            manifest, rows, report,
            expected_manifest_sha256=retained_manifest,
            expected_report_sha256=retained_report))
        tampered = copy.deepcopy(report)
        tampered["pairs_evaluable"] = 2
        with self.assertRaises(ValueError):
            verify(manifest, rows, tampered,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)
        changed_rows = copy.deepcopy(rows)
        changed_rows[0]["frame_count"] = 999
        with self.assertRaises(ValueError):
            verify(manifest, changed_rows, report,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)

    def test_report_is_json_serializable_and_scoped(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        report = analyze(
            manifest, [encounter("r1", "e0", outcome(True), outcome(True))])
        json.dumps(report, allow_nan=False)
        self.assertIn("no T03 protocol outcome run", report["scope"])
        self.assertEqual(report["manifest_sha256"],
                         manifest["manifest_sha256"])

    def test_cli_freeze_and_analyze(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "recordings.json").write_text(
                json.dumps([recording("r1")]))
            (tmp / "pairs.json").write_text(json.dumps([pair("r1")]))
            (tmp / "encounters.json").write_text(json.dumps(
                [encounter("r1", "e0", outcome(False), outcome(True))]))
            import io
            from contextlib import redirect_stdout
            out = io.StringIO()
            with redirect_stdout(out):
                cohort.main(["freeze", str(tmp / "recordings.json"),
                             str(tmp / "pairs.json")])
            (tmp / "manifest.json").write_text(out.getvalue())
            digest = json.loads(out.getvalue())["manifest_sha256"]
            out = io.StringIO()
            with redirect_stdout(out):
                cohort.main(["analyze", str(tmp / "manifest.json"),
                             str(tmp / "encounters.json"),
                             "--manifest-sha256", digest])
            report = json.loads(out.getvalue())
            self.assertEqual(report["pairs_evaluable"], 1)
            self.assertEqual(
                report["strata"][0]["estimate"]
                ["mean_difference_recording_weighted"], 1.0)


class FrozenDesignVerification(unittest.TestCase):
    """Sol T19 blocker 4: verification must establish the frozen design."""

    def test_rehashed_tamper_refused_by_independent_digest(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        tampered = copy.deepcopy(manifest)
        tampered["recordings"][0]["partition"] = "train"
        tampered["pairs"][0]["partition"] = "train"
        tampered["partitions"] = {"train": ["r1"], "tune": [],
                                  "held_out": []}
        tampered["recordings"][0]["tuning_eligible"] = True
        body = {k: v for k, v in tampered.items()
                if k != "manifest_sha256"}
        tampered["manifest_sha256"] = cohort._digest(body)
        # The tampered manifest is internally self-consistent, but it is
        # not the design the supplied expected digest was computed over.
        with self.assertRaises(ValueError):
            cohort.analyze_cohort(
                tampered, [],
                expected_manifest_sha256=manifest["manifest_sha256"])

    def test_analysis_requires_the_recorded_digest(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        with self.assertRaises(TypeError):
            cohort.analyze_cohort(manifest, [])
        with self.assertRaises(ValueError):
            cohort.analyze_cohort(manifest, [],
                                  expected_manifest_sha256="0" * 64)

    def test_freeze_allowlist_rejects_nested_outcome_payloads(self):
        bad = recording("r1")
        bad["notes"] = {"joint_completion": True}
        with self.assertRaises(ValueError):
            manifest_for([bad], [pair("r1")])
        bad_pair = pair("r1")
        bad_pair["extra"] = {"result": 1}
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [bad_pair])
        manifest = manifest_for([recording("r1")], [pair("r1")])
        smuggled = copy.deepcopy(manifest)
        smuggled["surprise"] = {"joint_completion": True}
        body = {k: v for k, v in smuggled.items()
                if k != "manifest_sha256"}
        smuggled["manifest_sha256"] = cohort._digest(body)
        with self.assertRaises(ValueError):
            cohort.analyze_cohort(
                smuggled, [],
                expected_manifest_sha256=smuggled["manifest_sha256"])

    def test_present_outcome_requires_frozen_arm_identity(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        row = encounter("r1", "e0", outcome(True), outcome(True))
        del row["baseline_id"]
        with self.assertRaises(ValueError):
            analyze(manifest, [row])
        # A missing arm needs no identity; it stays missing, never zero.
        row = encounter("r1", "e0", outcome(True), None)
        del row["candidate_id"]
        report = analyze(manifest, [row])
        self.assertEqual(report["pairs_missing"], 1)

    def test_bootstrap_settings_frozen_not_chosen_at_analysis(self):
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("r1")],
                         bootstrap_resamples=50)
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("r1")],
                         bootstrap_seed="777")
        manifest = manifest_for([recording("r1")], [pair("r1")],
                                bootstrap_seed=4242)
        report = analyze(
            manifest,
            [encounter("r1", "e0", outcome(False), outcome(True))])
        self.assertEqual(report["bootstrap_seed"], 4242)
        tampered = copy.deepcopy(manifest)
        tampered["bootstrap_seed"] = 1
        body = {k: v for k, v in tampered.items()
                if k != "manifest_sha256"}
        tampered["manifest_sha256"] = cohort._digest(body)
        with self.assertRaises(ValueError):
            cohort.analyze_cohort(
                tampered, [],
                expected_manifest_sha256=manifest["manifest_sha256"])

    def test_verify_report_is_type_sensitive(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        rows = [encounter("r1", "e0", outcome(False), outcome(True))]
        report = analyze(manifest, rows)
        retained_manifest = manifest["manifest_sha256"]
        retained_report = report["report_sha256"]
        self.assertTrue(verify(
            manifest, rows, report,
            expected_manifest_sha256=retained_manifest,
            expected_report_sha256=retained_report))
        # true -> 1 must fail: canonical-JSON comparison is type-sensitive.
        tampered = copy.deepcopy(report)
        tampered["strata"][0]["raw_pairs"][0][
            "candidate_joint_completion"] = 1
        with self.assertRaises(ValueError):
            verify(manifest, rows, tampered,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)
        tampered = copy.deepcopy(report)
        tampered["bootstrap_seed"] = 999
        with self.assertRaises(ValueError):
            verify(manifest, rows, tampered,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)


class StrataPoolingRegressions(unittest.TestCase):
    """Sol T19 blocker 1: no rate-bearing summary pools strata."""

    def test_partition_subgroup_never_pools_across_strata(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")],
            [pair("r1", role="car", backend="kinematic"),
             pair("r2", role="walker", counterpart="car-c",
                  backend="native")],
            subgroups=["partition"])
        rows = [
            encounter("r1", "e0", outcome(False), outcome(True)),
            encounter("r2", "e0",
                      outcome(True, contact_class="native_sensor"),
                      outcome(False, contact_class="native_sensor"),
                      role="walker", counterpart="car-c"),
        ]
        report = analyze(manifest, rows)
        groups = report["subgroups"][0]["groups"]
        # Same partition value, two full strata: +1 and -1 stay separate
        # instead of averaging into a pooled 0.
        self.assertEqual(len(groups), 2)
        self.assertEqual({g["value"] for g in groups}, {"held_out"})
        means = {g["mean_difference_recording_weighted"] for g in groups}
        self.assertEqual(means, {1.0, -1.0})
        roles = {g["stratum"]["changed_role"] for g in groups}
        self.assertEqual(roles, {"car", "walker"})

    def test_mixed_partitions_never_jointly_produce_interval(self):
        recordings, pairs, rows = [], [], []
        for i in range(5):
            for partition in ("train", "held_out"):
                rid = f"{partition}-{i}"
                recordings.append(recording(rid, partition))
                pairs.append(pair(rid))
                rows.append(encounter(rid, "e0", outcome(False),
                                      outcome(i % 2 == 0)))
        manifest = manifest_for(recordings, pairs)
        report = analyze(manifest, rows)
        self.assertEqual(len(report["strata"]), 2)
        for stratum in report["strata"]:
            self.assertEqual(stratum["n_recordings_evaluable"], 5)
            self.assertIsNone(stratum["estimate"]["interval"])
            self.assertIn("descriptive_only_small_pilot",
                          stratum["estimate"]["interval_status"])

    def test_controls_separate_strata_recording_weighted(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2"), recording("r3")],
            [pair("r1"), pair("r2"),
             pair("r3", role="walker", counterpart="car-c",
                  backend="native")],
            controls=["stopped"])
        rows = [encounter("r1", f"e{i}", outcome(True), outcome(True))
                for i in range(3)]
        rows.append(encounter("r2", "e0", outcome(False), outcome(True)))
        rows.append(encounter(
            "r3", "e0", outcome(False, contact_class="native_sensor"),
            outcome(True, contact_class="native_sensor"),
            role="walker", counterpart="car-c"))
        report = analyze(manifest, rows)
        strata = report["controls"][0]["strata"]
        self.assertEqual(len(strata), 2)
        by_role = {s["stratum"]["changed_role"]: s for s in strata}
        # r1's three encounters average within r1 first: (1 + 0) / 2 = 0.5,
        # not the encounter-weighted 0.75.
        self.assertEqual(
            by_role["car"]["joint_completion_rate_recording_weighted"], 0.5)
        self.assertEqual(
            by_role["walker"]["joint_completion_rate_recording_weighted"],
            0.0)


class DenominatorCoverage(unittest.TestCase):
    """Sol T19 blocker 2: rates keep their full frozen denominators."""

    def test_no_encounters_pair_visible_in_subgroup_and_control(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")], [pair("r1"), pair("r2")],
            controls=["stopped"], subgroups=["partition"])
        rows = [encounter("r2", "e0", outcome(False), outcome(True))]
        report = analyze(manifest, rows)
        group = report["subgroups"][0]["groups"][0]
        self.assertEqual(group["denominators"]["pairs_attempted"], 2)
        self.assertEqual(group["denominators"]["pairs_no_encounters"], 1)
        self.assertEqual(group["denominators"]["pairs_missing"], 1)
        control = report["controls"][0]["strata"][0]
        self.assertEqual(control["denominators"]["pairs_no_encounters"], 1)
        rates = {r["recording_id"]: r for r in control["recording_rates"]}
        self.assertEqual(rates["r1"]["n_encounters_attempted"], 0)
        self.assertIsNone(rates["r1"]["joint_completion_rate"])

    def test_per_recording_rates_carry_denominators(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")], [pair("r1"), pair("r2")])
        rows = [
            encounter("r1", "e0", outcome(True), None),
            encounter("r1", "e1", outcome(True, status="abstained"),
                      outcome(True)),
            encounter("r2", "e0", outcome(False), outcome(True)),
        ]
        report = analyze(manifest, rows)
        per_recording = {r["recording_id"]: r
                         for r in report["strata"][0]["recording_means"]}
        r1 = per_recording["r1"]
        self.assertEqual(r1["n_encounters_attempted"], 2)
        self.assertEqual(r1["n_evaluable_encounters"], 0)
        self.assertEqual(r1["missing_arm_candidate"], 1)
        self.assertEqual(r1["abstained_trials"], 1)
        self.assertIsNone(r1["mean_difference"])
        self.assertEqual(per_recording["r2"]["mean_difference"], 1.0)
        denoms = report["strata"][0]["denominators"]
        self.assertEqual(denoms["encounters_attempted"], 3)
        self.assertEqual(denoms["pairs_no_encounters"], 0)


class PerRecordingDenominatorsRound2(unittest.TestCase):
    """Sol round 2, blocker 2: per-recording rows carry pair denominators,
    and control rates never appear without evaluable encounters."""

    def test_per_recording_rows_carry_pair_denominators(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")], [pair("r1"), pair("r2")],
            controls=["stopped"], subgroups=["partition"])
        rows = [encounter("r2", "e0", outcome(False), outcome(True))]
        report = analyze(manifest, rows)
        paired = {r["recording_id"]: r
                  for r in report["strata"][0]["recording_means"]}
        r1 = paired["r1"]
        self.assertEqual(r1["denominators"]["pairs_attempted"], 1)
        self.assertEqual(r1["denominators"]["pairs_evaluable"], 0)
        self.assertEqual(r1["denominators"]["pairs_missing"], 1)
        self.assertEqual(r1["denominators"]["pairs_no_encounters"], 1)
        self.assertEqual(r1["denominators"]["encounters_attempted"], 0)
        self.assertEqual(r1["pairs_no_encounters"], 1)
        self.assertIsNone(r1["mean_difference"])
        r2 = paired["r2"]
        self.assertEqual(r2["denominators"]["pairs_evaluable"], 1)
        self.assertEqual(r2["denominators"]["pairs_no_encounters"], 0)
        self.assertEqual(r2["denominators"]["encounters_evaluable"], 1)
        control = {r["recording_id"]: r for r in
                   report["controls"][0]["strata"][0]["recording_rates"]}
        self.assertEqual(control["r1"]["denominators"]["pairs_attempted"], 1)
        self.assertEqual(control["r1"]["denominators"]["pairs_missing"], 1)
        self.assertEqual(
            control["r1"]["denominators"]["pairs_no_encounters"], 1)
        self.assertEqual(control["r1"]["pairs_no_encounters"], 1)
        self.assertIsNone(control["r1"]["joint_completion_rate"])
        self.assertEqual(control["r2"]["denominators"]["pairs_evaluable"], 1)
        self.assertEqual(control["r2"]["joint_completion_rate"], 0.0)

    def test_control_rate_null_when_zero_evaluable_encounters(self):
        # A measurable baseline beside a missing candidate is not an
        # evaluable encounter: the control rate must be null, not 1.0.
        manifest = manifest_for([recording("r1")], [pair("r1")],
                                controls=["stopped"])
        rows = [encounter("r1", "e0", outcome(True), None)]
        report = analyze(manifest, rows)
        control = report["controls"][0]["strata"][0]
        self.assertEqual(control["denominators"]["encounters_evaluable"], 0)
        self.assertEqual(control["baseline_trials_measurable"], 1)
        self.assertEqual(control["n_recordings_evaluable"], 0)
        self.assertIsNone(control["joint_completion_rate_recording_weighted"])
        rate = control["recording_rates"][0]
        self.assertIsNone(rate["joint_completion_rate"])
        self.assertEqual(rate["n_evaluable_encounters"], 0)
        self.assertEqual(rate["denominators"]["pairs_missing"], 1)
        self.assertIn("paired-evaluable", control["rate_basis"])

    def test_control_rate_uses_only_evaluable_recordings(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")], [pair("r1"), pair("r2")],
            controls=["stopped"])
        rows = [encounter("r1", "e0", outcome(True), None),
                encounter("r2", "e0", outcome(False), outcome(True))]
        report = analyze(manifest, rows)
        control = report["controls"][0]["strata"][0]
        # r1's baseline-only success contributes no rate; only r2's
        # evaluable 0.0 counts.
        self.assertEqual(
            control["joint_completion_rate_recording_weighted"], 0.0)
        rates = {r["recording_id"]: r["joint_completion_rate"]
                 for r in control["recording_rates"]}
        self.assertEqual(rates, {"r1": None, "r2": 0.0})


class NestedAllowlistRound2(unittest.TestCase):
    """Sol round 2, blocker 4: recursive allowlists, controls shape,
    unknown-contact semantics, honest digest provenance."""

    def setUp(self):
        self.manifest = manifest_for([recording("r1")], [pair("r1")])
        self.row = encounter("r1", "e0", outcome(False), outcome(True))

    def test_nested_outcome_fields_refused(self):
        def mutated(mutate):
            rows = copy.deepcopy([self.row])
            mutate(rows[0]["baseline"])
            return rows

        cases = [
            lambda o: o["roles"]["car"].update(
                {"undeclared": {"joint_completion": True}}),
            lambda o: o["roles"]["car"]["action_counts"].update(
                {"undeclared": {"joint_completion": True}}),
            lambda o: o["roles"]["car"].update(
                {"progress_fraction": "high"}),
            lambda o: o["roles"]["car"].pop("reached"),
            lambda o: o.update({"scope": {"joint_completion": True}}),
            lambda o: o["contact"].update({"episodes": "2"}),
            lambda o: o["contact"].update({"episodes": None}),
            lambda o: o.update({"timeout": 1}),
        ]
        for mutate in cases:
            with self.assertRaises(ValueError):
                analyze(self.manifest, mutated(mutate))

    def test_freeze_controls_and_subgroups_shape_validated(self):
        # A mapping must be refused, not silently reduced to its keys with
        # the nested outcome payload discarded.
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("r1")],
                         controls={"stopped": {"joint_completion": True}})
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("r1")],
                         subgroups={"partition": {"joint_completion": True}})
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("r1")],
                         controls="stopped")
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("r1")],
                         controls=[{"joint_completion": True}])
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [pair("r1")], subgroups=[123])
        manifest = manifest_for([recording("r1")], [pair("r1")],
                                controls=("stopped",))
        self.assertEqual(manifest["controls"], ["stopped"])
        # The same shape rule binds a re-hashed manifest at analysis time.
        tampered = copy.deepcopy(manifest)
        tampered["controls"] = {"stopped": {"joint_completion": True}}
        body = {k: v for k, v in tampered.items()
                if k != "manifest_sha256"}
        tampered["manifest_sha256"] = cohort._digest(body)
        with self.assertRaises(ValueError):
            cohort.analyze_cohort(
                tampered, [],
                expected_manifest_sha256=tampered["manifest_sha256"])

    def test_unknown_contact_class_forces_unavailable(self):
        # Sol's exact counterexample: evidence_class="unknown" with
        # available=true and episode counts in both arms. Unknown contact
        # must count as unknown and yield no numeric difference.
        row = copy.deepcopy(self.row)
        for arm, count in (("baseline", 0), ("candidate", 2)):
            row[arm]["contact"] = {"available": True,
                                   "evidence_class": "unknown",
                                   "episodes": count}
        pristine = copy.deepcopy(row)
        report = analyze(self.manifest, [row])
        self.assertEqual(report["denominators"]["unknown_contact_trials"], 2)
        raw = report["strata"][0]["raw_pairs"][0]
        self.assertIsNone(raw["contact_episodes_difference"])
        self.assertEqual(raw["baseline_contact_evidence_class"], "unknown")
        self.assertEqual(raw["candidate_contact_evidence_class"], "unknown")
        recording_row = report["strata"][0]["recording_means"][0]
        self.assertEqual(recording_row["unknown_contact_trials"], 2)
        # Inputs are not mutated by normalization, and a second operator
        # verifying from pristine inputs still reproduces the report.
        self.assertEqual(row, pristine)
        self.assertTrue(verify(
            self.manifest, [row], report,
            expected_manifest_sha256=self.manifest["manifest_sha256"],
            expected_report_sha256=report["report_sha256"]))
        self.assertTrue(verify(
            self.manifest, [pristine], report,
            expected_manifest_sha256=self.manifest["manifest_sha256"],
            expected_report_sha256=report["report_sha256"]))

    def test_known_same_class_contact_difference_still_numeric(self):
        row = encounter(
            "r1", "e0",
            outcome(True, contact_class="native_sensor", episodes=2),
            outcome(True, contact_class="native_sensor", episodes=5))
        report = analyze(self.manifest, [row])
        raw = report["strata"][0]["raw_pairs"][0]
        self.assertEqual(raw["contact_episodes_difference"], 3)
        self.assertEqual(report["denominators"]["unknown_contact_trials"], 0)

    def test_report_provenance_wording_is_honest(self):
        report = analyze(self.manifest, [self.row])
        anchor = report["manifest_digest_anchor"]
        self.assertIn("matched the manifest digest", anchor)
        self.assertIn("operator obligation", anchor)
        self.assertIn("cannot establish", anchor)
        self.assertNotIn("independently recorded pre-results digest "
                         "supplied", anchor)


class Round3Regressions(unittest.TestCase):
    """Sol round 3: hash integrity, provenance timing, control loss scope."""

    def setUp(self):
        self.manifest = manifest_for(
            [recording("r1")], [pair("r1")], controls=["stopped"],
            subgroups=["partition"])

    def _unknown_claiming_rows(self):
        row = encounter("r1", "e0", outcome(True), outcome(True))
        for arm, count in (("baseline", 0), ("candidate", 2)):
            row[arm]["contact"] = {"available": True,
                                   "evidence_class": "unknown",
                                   "episodes": count}
        return [row]

    def test_dict_subclass_cannot_diverge_from_hashed_json(self):
        # Sol's counterexample: a dict subclass returning
        # "kinematic_overlap" only on indexed reads of evidence_class,
        # while serializing as unknown/available=true. The snapshot must
        # make the subclass input produce the identical report and hash
        # as its plain JSON decoding, with cross-verification agreeing
        # both ways.
        class SplitContact(dict):
            def __getitem__(self, key):
                if key == "evidence_class":
                    return "kinematic_overlap"
                return super().__getitem__(key)

        plain = self._unknown_claiming_rows()
        split = copy.deepcopy(plain)
        for arm in ("baseline", "candidate"):
            split[0][arm]["contact"] = SplitContact(
                split[0][arm]["contact"])
        self.assertEqual(json.dumps(split, sort_keys=True),
                         json.dumps(plain, sort_keys=True))
        plain_report = analyze(self.manifest, plain)
        split_report = analyze(self.manifest, split)
        self.assertEqual(cohort._canonical(split_report),
                         cohort._canonical(plain_report))
        self.assertEqual(split_report["encounters_sha256"],
                         plain_report["encounters_sha256"])
        raw = split_report["strata"][0]["raw_pairs"][0]
        self.assertIsNone(raw["contact_episodes_difference"])
        self.assertEqual(
            split_report["denominators"]["unknown_contact_trials"], 2)
        # Cross-verification agrees both ways: each input form verifies
        # the other form's report.
        retained_manifest = self.manifest["manifest_sha256"]
        self.assertTrue(verify(
            self.manifest, split, plain_report,
            expected_manifest_sha256=retained_manifest,
            expected_report_sha256=plain_report["report_sha256"]))
        self.assertTrue(verify(
            self.manifest, plain, split_report,
            expected_manifest_sha256=retained_manifest,
            expected_report_sha256=split_report["report_sha256"]))
        self.assertTrue(verify(
            self.manifest, split, split_report,
            expected_manifest_sha256=retained_manifest,
            expected_report_sha256=split_report["report_sha256"]))

    def test_non_json_inputs_rejected_at_entry(self):
        rows = self._unknown_claiming_rows()
        rows[0]["frame_count"] = float("nan")
        with self.assertRaises(ValueError):
            analyze(self.manifest, rows)
        rows = self._unknown_claiming_rows()
        rows[0]["baseline"]["contact"]["episodes"] = {0, 2}
        with self.assertRaises(ValueError):
            analyze(self.manifest, rows)
        with self.assertRaises(ValueError):
            manifest_for([recording("r1", frames=float("inf"))],
                         [pair("r1")])
        report = analyze(self.manifest, self._unknown_claiming_rows())
        bad_report = copy.deepcopy(report)
        bad_report["bootstrap_seed"] = object()
        with self.assertRaises(ValueError):
            verify(self.manifest, self._unknown_claiming_rows(), bad_report,
                   expected_manifest_sha256=self.manifest["manifest_sha256"],
                   expected_report_sha256=report["report_sha256"])

    def test_manifest_subclass_cannot_diverge_from_hashed_json(self):
        class SplitManifest(dict):
            def __getitem__(self, key):
                if key == "bootstrap_seed":
                    return 999
                return super().__getitem__(key)

        rows = [encounter("r1", "e0", outcome(False), outcome(True))]
        plain_report = analyze(self.manifest, rows)
        split_report = analyze(SplitManifest(self.manifest), rows)
        self.assertEqual(cohort._canonical(split_report),
                         cohort._canonical(plain_report))
        self.assertEqual(split_report["bootstrap_seed"],
                         cohort.DEFAULT_BOOTSTRAP_SEED)

    def test_provenance_claims_only_what_code_can_support(self):
        # A freeze after outcomes exist must not claim pre-results timing.
        outcomes_already_exist = [encounter(
            "r1", "e0", outcome(True), outcome(True))]
        manifest = manifest_for([recording("r1")], [pair("r1")],
                                subgroups=["partition"])
        self.assertTrue(manifest["frozen_manifest_declared"])
        self.assertIs(manifest["timing_verified_by_tool"], False)
        self.assertNotIn("frozen_before_results", manifest)
        self.assertIn("operator obligation", manifest["freeze_timing"])
        self.assertIn("operator-asserted only", manifest["freeze_timing"])
        self.assertIn("does not verify timing", manifest["freeze_timing"])
        self.assertIn("cannot establish pre-results timing",
                      manifest["freeze_timing"])
        self.assertEqual(manifest["declared_subgroups"], ["partition"])
        self.assertNotIn("predeclared_subgroups", manifest)
        report = analyze(manifest, outcomes_already_exist)
        subgroup = report["subgroups"][0]
        self.assertEqual(subgroup["declaration"], "declared_in_manifest")
        self.assertIs(subgroup["timing_verified_by_tool"], False)
        self.assertIn("operator obligation",
                      subgroup["declaration_timing"])
        self.assertIn("does not verify", subgroup["declaration_timing"])
        self.assertIn("operator-asserted only",
                      subgroup["declaration_timing"])
        self.assertNotIn("declared_in_frozen_manifest",
                         json.dumps(report))
        self.assertNotIn("pre_registered", json.dumps(report))

    def test_control_loss_counts_scoped_to_baseline_arm(self):
        # Sol's case: measurable baseline + interrupted unknown-contact
        # candidate. Flat control fields count the baseline arm only and
        # must say so; the paired counts live in denominators.
        rows = [encounter(
            "r1", "e0", outcome(True),
            outcome(True, status="interrupted", contact_class="unknown"))]
        report = analyze(self.manifest, rows)
        control = report["controls"][0]["strata"][0]
        rate = control["recording_rates"][0]
        for holder in (rate, control):
            self.assertNotIn("interrupted_trials", holder)
            self.assertNotIn("unknown_contact_trials", holder)
            self.assertNotIn("abstained_trials", holder)
            self.assertEqual(holder["baseline_interrupted_trials"], 0)
            self.assertEqual(holder["baseline_unknown_contact_trials"], 0)
            self.assertEqual(holder["baseline_abstained_trials"], 0)
            self.assertEqual(holder["denominators"]["interrupted_trials"], 1)
            self.assertEqual(
                holder["denominators"]["unknown_contact_trials"], 1)
        self.assertIn("baseline arm only", control["loss_count_scope"])
        self.assertIsNone(control["joint_completion_rate_recording_weighted"])
        # The paired recording row keeps the unprefixed paired counts and
        # they agree with its denominators block.
        paired = report["strata"][0]["recording_means"][0]
        self.assertEqual(paired["interrupted_trials"],
                         paired["denominators"]["interrupted_trials"])
        self.assertEqual(paired["unknown_contact_trials"],
                         paired["denominators"]["unknown_contact_trials"])


class Round4Regressions(unittest.TestCase):
    """Sol round 4: CLI duplicate keys, snapshot-validated freeze, wording."""

    def setUp(self):
        self.manifest = manifest_for(
            [recording("r1")], [pair("r1")], controls=["stopped"],
            subgroups=["partition"])

    def _run_cli(self, argv):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            cohort.main(argv)
        return out.getvalue(), err.getvalue()

    def test_cli_duplicate_evidence_class_refused(self):
        # Sol's counterexample: candidate evidence_class supplied twice
        # (unknown, then kinematic_overlap). Default JSON decoding kept
        # the known class and emitted contact difference 2 under the
        # clean input's digest; a first-key-wins decode yielded null.
        # The CLI must refuse the file and emit nothing.
        rows = [encounter("r1", "e0", outcome(True),
                          outcome(True, episodes=2))]
        clean = json.dumps(rows, sort_keys=True)
        ambiguous = clean.replace(
            '"episodes": 2, "evidence_class": "kinematic_overlap"',
            '"episodes": 2, "evidence_class": "unknown", '
            '"evidence_class": "kinematic_overlap"')
        self.assertNotEqual(ambiguous, clean)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "manifest.json").write_text(json.dumps(self.manifest))
            (tmp / "encounters.json").write_text(ambiguous)
            import io
            from contextlib import redirect_stderr, redirect_stdout
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                with self.assertRaises(SystemExit) as caught:
                    cohort.main(
                        ["analyze", str(tmp / "manifest.json"),
                         str(tmp / "encounters.json"),
                         "--manifest-sha256",
                         self.manifest["manifest_sha256"]])
            self.assertNotEqual(caught.exception.code, 0)
            # No report, difference, or digest is emitted for the
            # ambiguous file.
            self.assertEqual(out.getvalue(), "")
            self.assertIn("duplicate JSON object key 'evidence_class'",
                          err.getvalue())
            # The loader itself refuses, and the clean file still works.
            with self.assertRaises(ValueError):
                cohort._load_json(tmp / "encounters.json")
            (tmp / "encounters.json").write_text(clean)
            stdout, _ = self._run_cli(
                ["analyze", str(tmp / "manifest.json"),
                 str(tmp / "encounters.json"), "--manifest-sha256",
                 self.manifest["manifest_sha256"]])
            report = json.loads(stdout)
            raw = report["strata"][0]["raw_pairs"][0]
            self.assertEqual(raw["contact_episodes_difference"], 2)

    def test_cli_freeze_duplicate_frame_count_refused(self):
        # Sol's counterexample: an outcome object hidden in a duplicate
        # frame_count was silently discarded by CLI freeze.
        recordings_text = json.dumps([recording("r1")])
        ambiguous = recordings_text.replace(
            '"frame_count": 100',
            '"frame_count": {"joint_completion": true}, '
            '"frame_count": 100')
        self.assertNotEqual(ambiguous, recordings_text)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "recordings.json").write_text(ambiguous)
            (tmp / "pairs.json").write_text(json.dumps([pair("r1")]))
            import io
            from contextlib import redirect_stderr, redirect_stdout
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                with self.assertRaises(SystemExit) as caught:
                    cohort.main(["freeze", str(tmp / "recordings.json"),
                                 str(tmp / "pairs.json")])
            self.assertNotEqual(caught.exception.code, 0)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("duplicate JSON object key 'frame_count'",
                          err.getvalue())

    def test_api_duplicate_items_keys_refused(self):
        # A dict subclass whose items() yields a key twice serializes
        # with duplicate keys; the snapshot parse refuses it outright.
        class DuplicateContact(dict):
            def items(self):
                return [*super().items(), ("evidence_class", "unknown")]

        row = encounter("r1", "e0", outcome(True), outcome(True))
        row["candidate"]["contact"] = DuplicateContact(
            row["candidate"]["contact"])
        with self.assertRaisesRegex(ValueError, "duplicate JSON object key"):
            analyze(self.manifest, [row])

    def test_freeze_validates_nonemptiness_on_snapshot(self):
        # Sol's counterexample: a nonempty list subclass whose __iter__
        # yields nothing passed the pre-snapshot check and froze a
        # hashed manifest with pairs: [], which analysis then rejected.
        class EmptyIteration(list):
            def __iter__(self):
                return iter(())

        self.assertTrue(EmptyIteration([pair("r1")]))
        with self.assertRaisesRegex(ValueError, "pairs must be a nonempty"):
            manifest_for([recording("r1")], EmptyIteration([pair("r1")]))
        with self.assertRaisesRegex(
                ValueError, "recordings must be a nonempty"):
            manifest_for(EmptyIteration([recording("r1")]), [pair("r1")])
        # Plain empty inputs stay refused, and a well-behaved subclass
        # freezes through its snapshot.
        with self.assertRaises(ValueError):
            manifest_for([recording("r1")], [])
        manifest = manifest_for([recording("r1")],
                                type("Pairs", (list,), {})([pair("r1")]))
        self.assertEqual(len(manifest["pairs"]), 1)
        self.assertEqual(analyze(manifest, [])["pairs_attempted"], 1)

    def test_no_timing_overclaim_wording_in_source(self):
        # The source, the doc, AND the emitted fields must not carry
        # timing/provenance claims the code cannot support (Sol r5: a
        # source+doc-only sweep missed the emitted subgroup label and
        # the doc heading claim, so this regression checks all three).
        source = Path(cohort.__file__).read_text()
        doc = (_REPO / "research" / "crosswalk"
               / "cohort-analysis.md").read_text()
        for text in (source, doc):
            self.assertNotIn("precedes results by construction", text)
            self.assertNotIn("Predeclared", text)
            self.assertNotIn("predeclared", text)
            self.assertNotIn("pre_registered", text)
            self.assertNotIn("frozen_before_results", text)
            self.assertNotIn("declared_in_frozen_manifest", text)
            self.assertNotIn("No post-hoc subgroups presented as declared",
                             text)
            self.assertNotIn("post-hoc subgroups are excluded", text)
            self.assertNotIn("registration", text)
        self.assertIn("Declared subgroup summaries", source)
        self.assertIn("operator obligation", source)
        self.assertIn("declared_in_manifest", source)
        self.assertIn("declared_in_manifest", doc)
        self.assertIn("timing_verified_by_tool", doc)
        self.assertIn("operator-asserted only", doc)
        self.assertIn("does not verify", doc)
        self.assertIn("manifest digest alone does not bind encounters",
                      doc)
        # Anchor provenance (Sol r6 item 3): the doc must state that
        # verification depends on an independently retained digest and
        # that copying the digest from the report under review lets a
        # recomputed replacement pass; the output attests consistency
        # with supplied anchors, not their provenance.
        self.assertIn("independently retained digest", doc)
        self.assertIn("copied\nfrom the report under review", doc)
        self.assertIn("operator-procedure failure", doc)
        self.assertIn("attests only consistency with the anchors", doc)
        self.assertNotIn("the supplied expected digests matched", doc)
        # Digest recording times are distinct (Sol r7): the manifest
        # digest is recorded before results (at freeze) and the report
        # digest at the original report's issuance; both are retained
        # outside the artifact under review. Neither text may conflate
        # the two times (both at issuance, or either before results).
        self.assertIn("manifest digest recorded independently\n"
                      "before results (at freeze", doc)
        self.assertIn("report\ndigest recorded independently at the "
                      "original report's issuance", doc)
        self.assertIn("Both\ndigests must be retained outside the "
                      "artifact under review", doc)
        self.assertIn("manifest digest's independent\n"
                      "    recording before results", source)
        self.assertIn("report digest's independent\n"
                      "    recording at the original report's issuance",
                      source)
        for text in (source, doc):
            self.assertNotIn("digests recorded independently when the",
                             text)
            self.assertNotIn("either expected digest was", text)
            self.assertNotIn("issuance digests", text)
        # Emitted fields: the subgroup label is the timing-neutral one
        # and no emitted field presents declaration timing as verified.
        report = analyze(self.manifest, [encounter(
            "r1", "e0", outcome(True), outcome(True))])
        subgroup = report["subgroups"][0]
        self.assertEqual(subgroup["declaration"], "declared_in_manifest")
        self.assertIs(subgroup["timing_verified_by_tool"], False)
        self.assertIs(self.manifest["timing_verified_by_tool"], False)
        emitted = json.dumps(report)
        self.assertNotIn("declared_in_frozen_manifest", emitted)
        self.assertNotIn("pre_registered", emitted)
        self.assertNotIn('"timing_verified_by_tool": true', emitted)
        self.assertIn("operator-asserted only", emitted)


class Round5Regressions(unittest.TestCase):
    """Sol round 5 item 3: timing-neutral declaration label and
    encounter-change detection tied to the original report."""

    def setUp(self):
        self.rows = [encounter("r1", "e0", outcome(True), outcome(True))]

    def test_posthoc_freeze_subgroup_label_is_timing_neutral(self):
        # Sol's probe: view an initial report first, then freeze a new
        # manifest declaring a subgroup. The new report must carry the
        # timing-neutral label with timing explicitly unverified -- it
        # must not present the post-hoc subgroup as timing-established.
        initial_manifest = manifest_for([recording("r1")], [pair("r1")])
        initial_report = analyze(initial_manifest, self.rows)
        self.assertEqual(initial_report["subgroups"], [])
        # The initial report has now been "viewed"; only then freeze.
        later_manifest = manifest_for(
            [recording("r1")], [pair("r1")], subgroups=["partition"])
        self.assertIs(later_manifest["timing_verified_by_tool"], False)
        report = analyze(later_manifest, self.rows)
        subgroup = report["subgroups"][0]
        self.assertEqual(subgroup["declaration"], "declared_in_manifest")
        self.assertIs(subgroup["timing_verified_by_tool"], False)
        self.assertIn("operator-asserted only",
                      subgroup["declaration_timing"])
        self.assertIn("does not verify", subgroup["declaration_timing"])
        emitted = json.dumps(report)
        self.assertNotIn("declared_in_frozen_manifest", emitted)
        self.assertNotIn('"timing_verified_by_tool": true', emitted)

    def test_encounter_change_detected_against_original_report(self):
        # Sol's probe: change one encounter, recompute its report, and
        # verification passed with the original manifest digest. The
        # manifest digest binds the design only; detection is tied to
        # the original report's bound digests.
        manifest = manifest_for([recording("r1")], [pair("r1")])
        original = analyze(manifest, self.rows)
        # The original report binds encounter content digests and its
        # own body digest.
        self.assertEqual(original["report_sha256"],
                         cohort._report_digest(original))
        self.assertEqual(len(original["encounter_digests"]), 1)
        self.assertEqual(original["encounter_digests"][0]["encounter_id"],
                         "e0")
        self.assertEqual(
            original["encounter_digests"][0]["encounter_sha256"],
            cohort._digest(self.rows[0]))
        retained_manifest = manifest["manifest_sha256"]
        retained_report = original["report_sha256"]
        # Unchanged encounters verify against the original report.
        self.assertTrue(verify(
            manifest, self.rows, original,
            expected_manifest_sha256=retained_manifest,
            expected_report_sha256=retained_report))
        # Change one encounter and recompute: the recomputed report is
        # internally consistent but carries different bound digests.
        changed = [encounter("r1", "e0", outcome(True), outcome(False))]
        recomputed = analyze(manifest, changed)
        self.assertNotEqual(recomputed["encounters_sha256"],
                            original["encounters_sha256"])
        self.assertNotEqual(recomputed["encounter_digests"],
                            original["encounter_digests"])
        self.assertNotEqual(recomputed["report_sha256"],
                            original["report_sha256"])
        # Verify against the original report must refuse, both when the
        # original report is checked over changed encounters and when
        # the recomputed report is checked against the original
        # report's recorded digest.
        with self.assertRaisesRegex(ValueError, "original report"):
            verify(manifest, changed, original,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)
        with self.assertRaisesRegex(ValueError, "original report"):
            verify(manifest, changed, recomputed,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)
        # Even a frame-count-only change (estimates unchanged) is
        # detected, because the bound digests cover encounter content.
        reframed = copy.deepcopy(self.rows)
        reframed[0]["frame_count"] = 999
        with self.assertRaisesRegex(ValueError, "original report"):
            verify(manifest, reframed, original,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)

    def test_tampered_report_body_fails_bound_digest(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        original = analyze(manifest, self.rows)
        # Alter the body without updating report_sha256.
        retained_manifest = manifest["manifest_sha256"]
        retained_report = original["report_sha256"]
        tampered = copy.deepcopy(original)
        tampered["pairs_evaluable"] = 99
        with self.assertRaisesRegex(ValueError, "bound report_sha256"):
            verify(manifest, self.rows, tampered,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)
        # Recompute report_sha256 over the tampered body: still refuses
        # against the original report's retained digest. Even anchored
        # to the tampered report's own recomputed digest it refuses,
        # because the tampered body is not what recomputation from the
        # encounters produces -- unlike a consistently recomputed
        # replacement report, which self-anchoring cannot catch (see
        # test_anchor_substitution_boundary).
        tampered["report_sha256"] = cohort._report_digest(tampered)
        with self.assertRaisesRegex(ValueError, "original report"):
            verify(manifest, self.rows, tampered,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)
        with self.assertRaises(ValueError):
            verify(manifest, self.rows, tampered,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=tampered["report_sha256"])

    def test_verify_requires_original_report_anchor(self):
        # Without the original report anchor, verification of a
        # recomputed report against itself is a tautology the manifest
        # digest cannot rescue; the anchor is a required argument.
        manifest = manifest_for([recording("r1")], [pair("r1")])
        report = analyze(manifest, self.rows)
        with self.assertRaises(TypeError):
            cohort.verify_report(
                manifest, self.rows, report,
                expected_manifest_sha256=manifest["manifest_sha256"])
        # The test helper likewise refuses to run without explicit
        # anchors; it never derives one from the report under test.
        with self.assertRaises(TypeError):
            verify(manifest, self.rows, report)

    def test_anchor_substitution_boundary(self):
        # Sol r6 item 3: pin the exact guarantee boundary. Verification
        # depends on an independently retained report digest from the
        # original report's issuance. Anchored to that retained digest, a
        # consistently recomputed replacement is refused; anchored to
        # a digest copied from the report under review, the same
        # replacement passes -- anchor substitution is an
        # operator-procedure failure the tool cannot detect, because
        # the verifier checks consistency with the supplied anchor,
        # not the anchor's provenance.
        manifest = manifest_for([recording("r1")], [pair("r1")])
        original = analyze(manifest, self.rows)
        # Anchors retained independently, outside any report under
        # review: the manifest digest from before results (at freeze)
        # and the report digest from the original report's issuance.
        retained_manifest = manifest["manifest_sha256"]
        retained_report = original["report_sha256"]
        changed = [encounter("r1", "e0", outcome(True), outcome(False))]
        replacement = analyze(manifest, changed)
        self.assertNotEqual(replacement["report_sha256"], retained_report)
        # (a) Independently retained original digest: refused.
        with self.assertRaisesRegex(ValueError, "original report"):
            verify(manifest, changed, replacement,
                   expected_manifest_sha256=retained_manifest,
                   expected_report_sha256=retained_report)
        # (b) Digest copied from the report under review: passes. This
        # outcome is asserted deliberately -- it documents the
        # operator-procedure boundary rather than claiming a detection
        # the tool cannot make.
        self.assertTrue(verify(
            manifest, changed, replacement,
            expected_manifest_sha256=retained_manifest,
            expected_report_sha256=replacement["report_sha256"]))


class BootstrapRegressions(unittest.TestCase):
    """Sol T19 blocker 3: bootstrap targets the recording-weighted mean."""

    def _cohort(self, specs):
        recordings, pairs, rows = [], [], []
        for rid, participant, diff in specs:
            recordings.append(recording(rid, participant=participant))
            pairs.append(pair(rid))
            rows.append(encounter(rid, "e0", outcome(False),
                                  outcome(diff == 1)))
        return manifest_for(recordings, pairs), rows

    def test_nine_recordings_descriptive_ten_interval(self):
        specs = [(f"r{i}", None, i % 2) for i in range(9)]
        manifest, rows = self._cohort(specs)
        estimate = analyze(manifest, rows)["strata"][0]["estimate"]
        self.assertIsNone(estimate["interval"])
        self.assertIn("descriptive_only_small_pilot",
                      estimate["interval_status"])
        specs.append(("r9", None, 1))
        manifest, rows = self._cohort(specs)
        interval = analyze(manifest, rows)["strata"][0]["estimate"][
            "interval"]
        self.assertIsNotNone(interval)
        self.assertEqual(interval["n_recordings"], 10)
        self.assertEqual(interval["n_clusters"], 10)

    def test_unequal_clusters_target_recording_weighted_mean(self):
        members = {"participant:a": [1.0] * 9, "participant:b": [0.0]}
        # A draw containing both participants must compute 0.9 (the
        # displayed recording-weighted estimate), not the 0.5 an
        # unweighted mean of cluster means would give.
        self.assertEqual(
            cohort._resampled_recording_mean(
                ["participant:a", "participant:b"], members), 0.9)
        self.assertEqual(
            cohort._resampled_recording_mean(
                ["participant:a", "participant:a"], members), 1.0)
        self.assertEqual(
            cohort._resampled_recording_mean(
                ["participant:b", "participant:b"], members), 0.0)

    def test_unequal_cluster_interval_centers_on_estimate(self):
        specs = [(f"a{i}", "pa", 1) for i in range(9)]
        specs.append(("b0", "pb", 0))
        manifest, rows = self._cohort(specs)
        estimate = analyze(manifest, rows)["strata"][0]["estimate"]
        self.assertEqual(
            estimate["mean_difference_recording_weighted"], 0.9)
        interval = estimate["interval"]
        self.assertEqual(interval["n_clusters"], 2)
        self.assertEqual(interval["n_recordings"], 10)
        # Recording-weighted draws {0, 0.9, 1} average 0.7; the old
        # cluster-mean weighting would average 0.5.
        self.assertGreater(interval["bootstrap_mean"], 0.6)
        self.assertLess(interval["bootstrap_mean"], 0.8)

    def test_cluster_id_namespaces_prevent_collision(self):
        specs = [("r1", "r2", 1), ("r2", None, 0)]
        specs += [(f"r{i}", "p", i % 2) for i in range(3, 11)]
        manifest, rows = self._cohort(specs)
        clusters = {r["recording_id"]: r["cluster_id"]
                    for r in manifest["recordings"]}
        self.assertEqual(clusters["r1"], "participant:r2")
        self.assertEqual(clusters["r2"], "recording:r2")
        interval = analyze(manifest, rows)["strata"][0]["estimate"][
            "interval"]
        self.assertEqual(interval["n_clusters"], 3)


if __name__ == "__main__":
    unittest.main()
