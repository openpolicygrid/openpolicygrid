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
              counterpart="walker-w", frames=100):
    return {"recording_id": rid, "encounter_id": eid, "changed_role": role,
            "counterpart_id": counterpart, "frame_count": frames,
            "baseline": baseline, "candidate": candidate}


def manifest_for(recordings, pairs, **kwargs):
    return cohort.freeze_manifest(recordings, pairs, **kwargs)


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
            cohort.analyze_cohort(tampered, [])

    def test_partitions_frozen_and_held_out_not_tuning_eligible(self):
        manifest = manifest_for(
            [recording("r1", "train"), recording("r2", "tune"),
             recording("r3", "held_out")],
            [pair("r1"), pair("r2"), pair("r3")])
        self.assertEqual(manifest["partitions"]["held_out"], ["r3"])
        self.assertTrue(cohort.check_tuning_allowed(manifest, ["r1", "r2"]))
        with self.assertRaises(ValueError):
            cohort.check_tuning_allowed(manifest, ["r3"])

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
        report = cohort.analyze_cohort(self.manifest, rows)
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
        est_a = cohort.analyze_cohort(self.manifest, rows_a)["strata"][0]
        est_b = cohort.analyze_cohort(self.manifest, rows_b)["strata"][0]
        self.assertEqual(est_a["estimate"], est_b["estimate"])
        self.assertEqual(est_a["recording_means"][0]["total_frames"], 10)
        self.assertEqual(est_b["recording_means"][0]["total_frames"], 100000)

    def test_raw_outcomes_and_differences_reported(self):
        rows = [encounter("r1", "e0", outcome(False), outcome(True))]
        report = cohort.analyze_cohort(self.manifest, rows)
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
        report = cohort.analyze_cohort(self.manifest, rows)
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
        report = cohort.analyze_cohort(self.manifest, rows)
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
        report = cohort.analyze_cohort(self.manifest, rows)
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
            cohort.analyze_cohort(
                self.manifest,
                [encounter("r1", "e0", outcome(True), outcome(True),
                           counterpart="other-w")])
        rows = [encounter("r1", "e0", outcome(True), outcome(True)),
                encounter("r1", "e0", outcome(True), outcome(True))]
        with self.assertRaises(ValueError):
            cohort.analyze_cohort(self.manifest, rows)

    def test_pairing_identity_mismatch_rejected(self):
        row = encounter("r1", "e0", outcome(True), outcome(True))
        row["candidate_id"] = "someone-else"
        with self.assertRaises(ValueError):
            cohort.analyze_cohort(self.manifest, [row])


class StrataAndScope(unittest.TestCase):
    def test_reversed_changed_role_separate_strata_never_pooled(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")],
            [pair("r1", role="car"), pair("r2", role="walker",
                                          counterpart="car-c")])
        rows = [encounter("r1", "e0", outcome(False), outcome(True)),
                encounter("r2", "e0", outcome(True), outcome(False),
                          role="walker", counterpart="car-c")]
        report = cohort.analyze_cohort(manifest, rows)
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
        report = cohort.analyze_cohort(manifest, rows)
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
        report = cohort.analyze_cohort(manifest, rows)
        raw = report["strata"][0]["raw_pairs"][0]
        self.assertIsNone(raw["contact_episodes_difference"])

    def test_controls_descriptive_in_declared_order_no_ranking(self):
        manifest = manifest_for(
            [recording("r1"), recording("r2")],
            [pair("r1", baseline="scripted_non_yield"),
             pair("r2", baseline="stopped")],
            controls=["stopped", "scripted_non_yield"])
        rows = [encounter("r1", "e0", outcome(True), outcome(True)),
                encounter("r2", "e0", outcome(False), outcome(True))]
        report = cohort.analyze_cohort(manifest, rows)
        # Declared order preserved even though scripted_non_yield's rate
        # is higher: no leaderboard ordering.
        self.assertEqual([c["control_id"] for c in report["controls"]],
                         ["stopped", "scripted_non_yield"])
        self.assertEqual(report["controls"][0]["joint_completion_rate"], 0.0)
        self.assertEqual(report["controls"][1]["joint_completion_rate"], 1.0)
        self.assertIn("not_computed", report["ranking"])

    def test_posthoc_subgroup_refused_predeclared_allowed(self):
        manifest = manifest_for([recording("r1")], [pair("r1")],
                                subgroups=["partition"])
        rows = [encounter("r1", "e0", outcome(False), outcome(True))]
        with self.assertRaises(ValueError):
            cohort.analyze_cohort(manifest, rows, subgroups=["changed_role"])
        report = cohort.analyze_cohort(manifest, rows,
                                       subgroups=["partition"])
        self.assertEqual(report["subgroups"][0]["registration"],
                         "pre_registered_in_frozen_manifest")
        self.assertEqual(
            report["subgroups"][0]["groups"][0]["value"], "held_out")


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
        report = cohort.analyze_cohort(manifest, rows)
        estimate = report["strata"][0]["estimate"]
        self.assertIsNone(estimate["interval"])
        self.assertIn("descriptive_only_small_pilot",
                      estimate["interval_status"])
        self.assertEqual(len(report["strata"][0]["raw_pairs"]), 3)

    def test_cluster_bootstrap_interval_deterministic_fixed_seed(self):
        manifest, rows = self._cohort(12)
        first = cohort.analyze_cohort(manifest, rows, bootstrap_seed=777)
        second = cohort.analyze_cohort(manifest, rows, bootstrap_seed=777)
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
        report = cohort.analyze_cohort(manifest, rows)
        interval = report["strata"][0]["estimate"]["interval"]
        self.assertEqual(interval["n_clusters"], 6)


class RecomputeAndCli(unittest.TestCase):
    def test_second_operator_recompute(self):
        manifest = manifest_for([recording("r1"), recording("r2")],
                                [pair("r1"), pair("r2")])
        rows = [encounter("r1", "e0", outcome(False), outcome(True)),
                encounter("r2", "e0", outcome(True), None)]
        report = cohort.analyze_cohort(manifest, rows)
        self.assertTrue(cohort.verify_report(manifest, rows, report))
        tampered = copy.deepcopy(report)
        tampered["pairs_evaluable"] = 2
        with self.assertRaises(ValueError):
            cohort.verify_report(manifest, rows, tampered)
        changed_rows = copy.deepcopy(rows)
        changed_rows[0]["frame_count"] = 999
        with self.assertRaises(ValueError):
            cohort.verify_report(manifest, changed_rows, report)

    def test_report_is_json_serializable_and_scoped(self):
        manifest = manifest_for([recording("r1")], [pair("r1")])
        report = cohort.analyze_cohort(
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
            out = io.StringIO()
            with redirect_stdout(out):
                cohort.main(["analyze", str(tmp / "manifest.json"),
                             str(tmp / "encounters.json")])
            report = json.loads(out.getvalue())
            self.assertEqual(report["pairs_evaluable"], 1)
            self.assertEqual(
                report["strata"][0]["estimate"]
                ["mean_difference_recording_weighted"], 1.0)


if __name__ == "__main__":
    unittest.main()
