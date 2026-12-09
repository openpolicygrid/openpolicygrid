"""Encounter-level cohort analysis: uncertainty across encounters, not frames (T19).

Local offline pre-registered pilot machinery over synthetic/offline data only.
The independent unit is the recording (clustered by participant when declared),
never the tick or frame: encounters are averaged within a recording first, and
recordings then carry equal weight, so long traces cannot dominate.

This module performs no T03 protocol outcome, screening, or stage run (the T03
rollout gate is binding: no protocol outcome runs until independent-authorship
evidence is accepted or independently authored replacements are re-frozen), no
human session, and no CARLA execution. It consumes T17 matched-pair identities
(one row per recording x changed role x counterpart) and T18 encounter outcomes
(``opg.encounter_outcomes.v1``), preserving abstained / interrupted /
unknown-contact denominators alongside every rate.

No unpaired leaderboard is computed, post-hoc subgroups are never presented as
pre-registered, and native and kinematic effects are never combined.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from opg.encounter_outcomes import (  # noqa: E402
    SCHEMA as OUTCOME_SCHEMA,
    TRIAL_STATUSES,
    compare_outcomes,
)

SCHEMA = "opg.crosswalk_cohort.v1"
MANIFEST_SCHEMA = "opg.crosswalk_cohort_manifest.v1"
PARTITIONS = ("train", "tune", "held_out")
CHANGED_ROLES = ("car", "walker")
BACKEND_CLASSES = ("kinematic", "native")
CONTROL_BASELINES = ("stopped", "simple_yielding", "scripted_non_yield")
SUBGROUP_FIELDS = ("changed_role", "counterpart_id", "backend_class", "partition")
# Below this many evaluable recordings the pilot stays descriptive: raw pairs
# and recording means only, no interval. Matches the protocol's >=10 gate.
MIN_RECORDINGS_FOR_INTERVAL = 10
DEFAULT_BOOTSTRAP_SEED = 20261208
DEFAULT_BOOTSTRAP_RESAMPLES = 2000
_MEASURABLE = ("completed", "timeout")
_OUTCOME_KEYS = ("outcome", "outcomes", "joint_completion", "result",
                 "results", "metrics", "difference", "differences")


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _is_count(value):
    return type(value) is int and value >= 0


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def _sha256(value, name):
    if (not isinstance(value, str) or len(value) != 64
            or any(ch not in "0123456789abcdef" for ch in value)):
        raise ValueError(f"{name} must be a lowercase SHA-256 hex digest")
    return value


def _reject_outcomes(record, where):
    for key in _OUTCOME_KEYS:
        if key in record:
            raise ValueError(
                f"{where} carries outcome field {key!r}: the pairing manifest "
                "and partitions must be frozen before viewing results")


# ---------------------------------------------------------------------------
# Frozen manifest: partitions + pairing, declared before any outcome is seen
# ---------------------------------------------------------------------------

def freeze_manifest(recordings, pairs, *, controls=(), subgroups=()):
    """Freeze recording partitions and the pairing manifest.

    ``recordings``: one descriptor per independent recording with
    ``recording_id``, ``trace_sha256``, ``partition`` (train/tune/held_out),
    ``frame_count``, and optional ``participant_id`` (bootstrap cluster).
    ``pairs``: one entry per recording x changed role x counterpart with
    ``baseline_id``, ``candidate_id``, and ``backend_class``. Outcome fields
    anywhere in the inputs are refused: the freeze precedes results.
    """
    if not isinstance(recordings, list) or not recordings:
        raise ValueError("recordings must be a nonempty list")
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("pairs must be a nonempty list")
    frozen_recordings = []
    seen_ids, seen_traces = set(), set()
    for raw in recordings:
        if not isinstance(raw, dict):
            raise ValueError("each recording must be an object")
        _reject_outcomes(raw, "recording")
        recording_id = _text(raw.get("recording_id"), "recording_id")
        trace = _sha256(raw.get("trace_sha256"), "trace_sha256")
        if recording_id in seen_ids:
            raise ValueError(f"duplicate recording_id {recording_id!r}")
        if trace in seen_traces:
            raise ValueError(
                "duplicate recording trace_sha256: re-sampling or copying a "
                "recording creates no new independent unit")
        seen_ids.add(recording_id)
        seen_traces.add(trace)
        partition = raw.get("partition")
        if partition not in PARTITIONS:
            raise ValueError(f"partition must be one of {PARTITIONS}")
        frame_count = raw.get("frame_count")
        if not _is_count(frame_count) or frame_count < 1:
            raise ValueError("frame_count must be a positive count")
        participant = raw.get("participant_id")
        if participant is not None:
            participant = _text(participant, "participant_id")
        frozen_recordings.append({
            "recording_id": recording_id,
            "trace_sha256": trace,
            "partition": partition,
            "frame_count": frame_count,
            "participant_id": participant,
            "cluster_id": participant or recording_id,
            "tuning_eligible": partition != "held_out",
        })
    by_id = {r["recording_id"]: r for r in frozen_recordings}

    frozen_pairs = []
    seen_pairs = set()
    for raw in pairs:
        if not isinstance(raw, dict):
            raise ValueError("each pair must be an object")
        _reject_outcomes(raw, "pair")
        recording_id = _text(raw.get("recording_id"), "pair recording_id")
        if recording_id not in by_id:
            raise ValueError(f"pair references unknown recording {recording_id!r}")
        changed_role = raw.get("changed_role")
        if changed_role not in CHANGED_ROLES:
            raise ValueError(f"changed_role must be one of {CHANGED_ROLES}")
        counterpart_id = _text(raw.get("counterpart_id"), "counterpart_id")
        baseline_id = _text(raw.get("baseline_id"), "baseline_id")
        candidate_id = _text(raw.get("candidate_id"), "candidate_id")
        if baseline_id == candidate_id:
            raise ValueError("baseline and candidate identities must differ")
        backend_class = raw.get("backend_class", "kinematic")
        if backend_class not in BACKEND_CLASSES:
            raise ValueError(f"backend_class must be one of {BACKEND_CLASSES}")
        key = (recording_id, changed_role, counterpart_id)
        if key in seen_pairs:
            raise ValueError(
                "duplicate pair for recording x changed_role x counterpart")
        seen_pairs.add(key)
        frozen_pairs.append({
            "recording_id": recording_id,
            "changed_role": changed_role,
            "counterpart_id": counterpart_id,
            "baseline_id": baseline_id,
            "candidate_id": candidate_id,
            "backend_class": backend_class,
            "partition": by_id[recording_id]["partition"],
        })

    declared_controls = list(controls)
    for control in declared_controls:
        if control not in CONTROL_BASELINES:
            raise ValueError(f"unknown descriptive control {control!r}")
    if len(set(declared_controls)) != len(declared_controls):
        raise ValueError("duplicate descriptive control")
    declared_subgroups = list(subgroups)
    for field in declared_subgroups:
        if field not in SUBGROUP_FIELDS:
            raise ValueError(f"subgroup field {field!r} is not pre-declarable")

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "frozen_before_results": True,
        "independent_unit": "recording (participant cluster when declared)",
        "recordings": sorted(frozen_recordings,
                             key=lambda r: r["recording_id"]),
        "pairs": sorted(frozen_pairs, key=lambda p: (
            p["recording_id"], p["changed_role"], p["counterpart_id"])),
        "controls": declared_controls,
        "predeclared_subgroups": declared_subgroups,
        "partitions": {
            name: sorted(r["recording_id"] for r in frozen_recordings
                         if r["partition"] == name)
            for name in PARTITIONS
        },
    }
    manifest["manifest_sha256"] = _digest(manifest)
    return manifest


def _validate_manifest(manifest):
    if not isinstance(manifest, dict) \
            or manifest.get("schema") != MANIFEST_SCHEMA:
        raise ValueError("manifest schema mismatch")
    recorded = manifest.get("manifest_sha256")
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    if recorded != _digest(body):
        raise ValueError(
            "manifest hash mismatch: partitions or pairings changed after "
            "the freeze")
    rebuilt = freeze_manifest(
        [{k: r[k] for k in ("recording_id", "trace_sha256", "partition",
                            "frame_count", "participant_id")}
         for r in manifest["recordings"]],
        [{k: p[k] for k in ("recording_id", "changed_role", "counterpart_id",
                            "baseline_id", "candidate_id", "backend_class")}
         for p in manifest["pairs"]],
        controls=manifest.get("controls", ()),
        subgroups=manifest.get("predeclared_subgroups", ()))
    if rebuilt != manifest:
        raise ValueError("manifest does not reproduce from its frozen inputs")
    return manifest


def check_tuning_allowed(manifest, recording_ids):
    """Refuse tuning/selection on held-out recordings."""
    _validate_manifest(manifest)
    by_id = {r["recording_id"]: r for r in manifest["recordings"]}
    for recording_id in recording_ids:
        if recording_id not in by_id:
            raise ValueError(f"unknown recording {recording_id!r}")
        if not by_id[recording_id]["tuning_eligible"]:
            raise ValueError(
                f"recording {recording_id!r} is held_out: tuning on held-out "
                "cases is refused")
    return True


# ---------------------------------------------------------------------------
# Encounter rows: T18 outcomes bound to frozen pairs
# ---------------------------------------------------------------------------

def _validate_outcome(outcome, arm):
    if outcome is None:
        return None
    if not isinstance(outcome, dict) or outcome.get("schema") != OUTCOME_SCHEMA:
        raise ValueError(f"{arm} outcome must be a {OUTCOME_SCHEMA} report")
    if outcome.get("status") not in TRIAL_STATUSES:
        raise ValueError(f"{arm} outcome status is unknown")
    if type(outcome.get("joint_completion")) is not bool:
        raise ValueError(f"{arm} outcome joint_completion must be boolean")
    contact = outcome.get("contact")
    if not isinstance(contact, dict) \
            or type(contact.get("available")) is not bool:
        raise ValueError(f"{arm} outcome contact evidence is malformed")
    return outcome


def _pair_key(row):
    return (row.get("recording_id"), row.get("changed_role"),
            row.get("counterpart_id"))


def _encounter_row(row, pair):
    frame_count = row.get("frame_count")
    if not _is_count(frame_count) or frame_count < 1:
        raise ValueError("encounter frame_count must be a positive count")
    for field in ("baseline_id", "candidate_id"):
        if field in row and row[field] != pair[field]:
            raise ValueError(
                f"encounter {field} does not match the frozen pairing")
    baseline = _validate_outcome(row.get("baseline"), "baseline")
    candidate = _validate_outcome(row.get("candidate"), "candidate")
    reasons = []
    if baseline is None:
        reasons.append("arm_missing:baseline")
    if candidate is None:
        reasons.append("arm_missing:candidate")
    for arm, outcome in (("baseline", baseline), ("candidate", candidate)):
        if outcome is not None and outcome["status"] not in _MEASURABLE:
            reasons.append(f"arm_not_measurable:{arm}:{outcome['status']}")
    evaluable = not reasons
    difference = None
    progress = None
    contact_difference = None
    if evaluable:
        difference = (int(candidate["joint_completion"])
                      - int(baseline["joint_completion"]))
        compared = compare_outcomes(baseline, candidate)
        progress = compared["candidate_minus_baseline"]
        contact_difference = compared["contact_episodes_difference"]
    return {
        "recording_id": pair["recording_id"],
        "encounter_id": _text(row.get("encounter_id"), "encounter_id"),
        "changed_role": pair["changed_role"],
        "counterpart_id": pair["counterpart_id"],
        "backend_class": pair["backend_class"],
        "partition": pair["partition"],
        "frame_count": frame_count,
        "evaluable": evaluable,
        "missing_reason": ";".join(reasons) if reasons else None,
        "baseline_joint_completion": (
            baseline["joint_completion"] if baseline else None),
        "candidate_joint_completion": (
            candidate["joint_completion"] if candidate else None),
        "difference": difference,
        "baseline_status": baseline["status"] if baseline else None,
        "candidate_status": candidate["status"] if candidate else None,
        "baseline_contact_evidence_class": (
            baseline["contact"]["evidence_class"] if baseline else None),
        "candidate_contact_evidence_class": (
            candidate["contact"]["evidence_class"] if candidate else None),
        "progress_fraction_difference": progress,
        "contact_episodes_difference": contact_difference,
        "_baseline": baseline,
        "_candidate": candidate,
    }


def _denominators(rows):
    def count(predicate):
        return sum(1 for row in rows if predicate(row))
    arms = [row[arm] for row in rows for arm in ("_baseline", "_candidate")
            if row[arm] is not None]
    return {
        "encounters_attempted": len(rows),
        "encounters_evaluable": count(lambda r: r["evaluable"]),
        "encounters_missing": count(lambda r: not r["evaluable"]),
        "missing_arm_baseline": count(
            lambda r: r["_baseline"] is None),
        "missing_arm_candidate": count(
            lambda r: r["_candidate"] is None),
        "abstained_trials": sum(o["status"] == "abstained" for o in arms),
        "interrupted_trials": sum(o["status"] == "interrupted" for o in arms),
        "unknown_contact_trials": sum(
            not o["contact"]["available"] for o in arms),
        "denominator_note": (
            "rates use evaluable encounters; abstained/interrupted/"
            "unknown-contact and missing-arm counts above travel with "
            "every rate and are never silently dropped"),
    }


def _mean(values):
    return sum(values) / len(values) if values else None


def _cluster_bootstrap(recording_means, clusters, seed, resamples):
    """Percentile interval resampling independent clusters, never ticks."""
    cluster_means = []
    for cluster_id in sorted(clusters):
        members = [recording_means[r] for r in clusters[cluster_id]
                   if r in recording_means]
        if members:
            cluster_means.append(_mean(members))
    if len(cluster_means) < 2:
        return None
    rng = random.Random(seed)
    stats = []
    for _ in range(resamples):
        draw = [cluster_means[rng.randrange(len(cluster_means))]
                for _ in cluster_means]
        stats.append(_mean(draw))
    stats.sort()
    low = stats[int(0.025 * (len(stats) - 1))]
    high = stats[int(0.975 * (len(stats) - 1))]
    return {
        "method": "cluster_bootstrap_percentile_95",
        "resampled_unit": "recording/participant cluster (never ticks)",
        "seed": seed,
        "resamples": resamples,
        "n_clusters": len(cluster_means),
        "low": low,
        "high": high,
    }


def _pair_missing_reason(rows):
    if not rows:
        return "no_encounters"
    if any(r["evaluable"] for r in rows):
        return None
    return ";".join(sorted({r["missing_reason"] for r in rows
                            if r["missing_reason"]})) or "no_encounters"


def _stratum_summary(stratum, pair_list, rows, recordings, seed, resamples):
    pair = stratum
    evaluable = [r for r in rows if r["evaluable"]]
    by_recording = {}
    for row in evaluable:
        by_recording.setdefault(row["recording_id"], []).append(row)
    recording_means = {}
    recording_rows = []
    for recording_id in sorted(by_recording):
        members = by_recording[recording_id]
        mean_difference = _mean([r["difference"] for r in members])
        recording_means[recording_id] = mean_difference
        recording_rows.append({
            "recording_id": recording_id,
            "cluster_id": recordings[recording_id]["cluster_id"],
            "partition": recordings[recording_id]["partition"],
            "n_evaluable_encounters": len(members),
            "total_frames": sum(r["frame_count"] for r in members),
            "mean_difference": mean_difference,
            "baseline_joint_rate": _mean(
                [int(r["baseline_joint_completion"]) for r in members]),
            "candidate_joint_rate": _mean(
                [int(r["candidate_joint_completion"]) for r in members]),
        })
    clusters = {}
    for recording_id in recording_means:
        clusters.setdefault(
            recordings[recording_id]["cluster_id"], []).append(recording_id)
    n_recordings = len(recording_means)
    interval = None
    if n_recordings >= MIN_RECORDINGS_FOR_INTERVAL:
        interval = _cluster_bootstrap(recording_means, clusters, seed,
                                      resamples)
        interval_status = ("cluster_bootstrap_interval" if interval
                           else "descriptive_only_insufficient_clusters")
    else:
        interval_status = (
            "descriptive_only_small_pilot: fewer than "
            f"{MIN_RECORDINGS_FOR_INTERVAL} evaluable recordings; raw pairs "
            "and recording means reported instead of a confident interval")
    raw_pairs = [{k: v for k, v in row.items() if not k.startswith("_")}
                 for row in sorted(rows, key=lambda r: (
                     r["recording_id"], r["encounter_id"]))]
    pairs_evaluable = sum(
        1 for p in pair_list
        if any(r["evaluable"] and r["recording_id"] == p["recording_id"]
               for r in rows))
    return {
        "changed_role": pair["changed_role"],
        "counterpart_id": pair["counterpart_id"],
        "backend_class": pair["backend_class"],
        "baseline_id": pair["baseline_id"],
        "candidate_id": pair["candidate_id"],
        "recording_ids": sorted(p["recording_id"] for p in pair_list),
        "n_recordings_attempted": len(pair_list),
        "n_recordings_evaluable": n_recordings,
        "pairs_attempted": len(pair_list),
        "pairs_evaluable": pairs_evaluable,
        "pairs_missing": len(pair_list) - pairs_evaluable,
        "denominators": _denominators(rows),
        "raw_pairs": raw_pairs,
        "recording_means": recording_rows,
        "estimate": {
            "mean_difference_recording_weighted": _mean(
                list(recording_means.values())),
            "baseline_joint_rate_recording_weighted": _mean(
                [r["baseline_joint_rate"] for r in recording_rows]),
            "candidate_joint_rate_recording_weighted": _mean(
                [r["candidate_joint_rate"] for r in recording_rows]),
            "weighting": ("encounters averaged within recording first; "
                          "recordings weighted equally; frame counts never "
                          "weight"),
            "interval": interval,
            "interval_status": interval_status,
        },
    }


def analyze_cohort(manifest, encounters, *, subgroups=(),
                   bootstrap_seed=DEFAULT_BOOTSTRAP_SEED,
                   bootstrap_resamples=DEFAULT_BOOTSTRAP_RESAMPLES):
    """Analyze frozen pairs at encounter level; descriptive pilot output."""
    _validate_manifest(manifest)
    if type(bootstrap_seed) is not int:
        raise ValueError("bootstrap_seed must be an integer (disclosed, fixed)")
    if not _is_count(bootstrap_resamples) or bootstrap_resamples < 100:
        raise ValueError("bootstrap_resamples must be at least 100")
    for field in subgroups:
        if field not in manifest["predeclared_subgroups"]:
            raise ValueError(
                f"subgroup {field!r} was not predeclared in the frozen "
                "manifest: post-hoc subgroup discovery is not presented as "
                "pre-registered")
    if not isinstance(encounters, list):
        raise ValueError("encounters must be a list")
    recordings = {r["recording_id"]: r for r in manifest["recordings"]}
    pairs = {_pair_key(p): p for p in manifest["pairs"]}

    rows_by_pair = {key: [] for key in pairs}
    seen_encounters = set()
    for raw in encounters:
        if not isinstance(raw, dict):
            raise ValueError("each encounter must be an object")
        key = _pair_key(raw)
        if key not in pairs:
            raise ValueError(
                "encounter does not match any frozen pairing "
                "(recording x changed_role x counterpart)")
        encounter_id = _text(raw.get("encounter_id"), "encounter_id")
        identity = (key, encounter_id)
        if identity in seen_encounters:
            raise ValueError(f"duplicate encounter {encounter_id!r} for pair")
        seen_encounters.add(identity)
        rows_by_pair[key].append(_encounter_row(raw, pairs[key]))

    # A stratum groups every recording sharing one pairing shape
    # (changed role x counterpart x baseline x candidate x backend class);
    # recordings are the independent units inside it.
    stratum_pairs = {}
    for key in sorted(pairs):
        p = pairs[key]
        skey = (p["changed_role"], p["counterpart_id"], p["baseline_id"],
                p["candidate_id"], p["backend_class"])
        stratum_pairs.setdefault(skey, []).append(p)
    strata = []
    all_rows = []
    for skey in sorted(stratum_pairs):
        pair_list = stratum_pairs[skey]
        rows = [row for p in pair_list
                for row in rows_by_pair[_pair_key(p)]]
        all_rows.extend(rows)
        stratum = {"changed_role": skey[0], "counterpart_id": skey[1],
                   "baseline_id": skey[2], "candidate_id": skey[3],
                   "backend_class": skey[4]}
        strata.append(_stratum_summary(stratum, pair_list, rows, recordings,
                                       bootstrap_seed, bootstrap_resamples))
    strata.sort(key=lambda s: (s["changed_role"], s["counterpart_id"],
                               s["backend_class"], s["baseline_id"],
                               s["candidate_id"]))

    # Descriptive controls: baseline-arm outcomes for control baselines, in
    # manifest-declared order. Never ranked, never a leaderboard.
    controls = []
    for control in manifest["controls"]:
        members = [r for r in all_rows
                   if pairs[_pair_key(r)]["baseline_id"] == control]
        present = [r for r in members if r["_baseline"] is not None]
        measurable = [r for r in present
                      if r["_baseline"]["status"] in _MEASURABLE]
        controls.append({
            "control_id": control,
            "role": "descriptive_control_baseline",
            "encounters_attempted": len(members),
            "baseline_trials_present": len(present),
            "baseline_trials_measurable": len(measurable),
            "joint_completion_rate": (
                _mean([int(r["_baseline"]["joint_completion"])
                       for r in measurable]) if measurable else None),
            "abstained_trials": sum(
                r["_baseline"]["status"] == "abstained" for r in present),
            "interrupted_trials": sum(
                r["_baseline"]["status"] == "interrupted" for r in present),
            "unknown_contact_trials": sum(
                not r["_baseline"]["contact"]["available"] for r in present),
        })

    subgroup_summaries = []
    for field in subgroups:
        groups = {}
        for row in all_rows:
            value = (recordings[row["recording_id"]]["partition"]
                     if field == "partition" else row[field])
            groups.setdefault(value, []).append(row)
        subgroup_summaries.append({
            "field": field,
            "registration": "pre_registered_in_frozen_manifest",
            "groups": [{
                "value": value,
                "denominators": _denominators(groups[value]),
                "mean_difference_recording_weighted": _mean([
                    _mean([r["difference"] for r in groups[value]
                           if r["evaluable"]
                           and r["recording_id"] == recording_id])
                    for recording_id in sorted(
                        {r["recording_id"] for r in groups[value]
                         if r["evaluable"]})]),
            } for value in sorted(groups)],
        })

    denominators = _denominators(all_rows)
    report = {
        "schema": SCHEMA,
        "scope": ("descriptive_synthetic_cohort_analysis_not_safety_evidence; "
                  "no T03 protocol outcome run; rollout gate binding"),
        "independent_unit": "recording (participant cluster when declared)",
        "manifest_sha256": manifest["manifest_sha256"],
        "encounters_sha256": _digest(encounters),
        "bootstrap_seed": bootstrap_seed,
        "bootstrap_resamples": bootstrap_resamples,
        "n_recordings": len(recordings),
        "recordings_by_partition": {
            name: len(manifest["partitions"][name]) for name in PARTITIONS},
        "pairs_attempted": len(pairs),
        "pairs_evaluable": sum(s["pairs_evaluable"] for s in strata),
        "pairs_missing": sum(s["pairs_missing"] for s in strata),
        "missing_pairs": [],
        "denominators": denominators,
        "strata": strata,
        "controls": controls,
        "subgroups": subgroup_summaries,
        "pooled_estimate": None,
        "pooled_reason": (
            "changed-role strata and native/kinematic backend classes are "
            "reported separately and never pooled into one number"),
        "ranking": "not_computed: unpaired leaderboard out of scope",
        "held_out_tuning": "refused: held_out recordings are not tuning-eligible",
    }
    report["missing_pairs"] = [{
        "recording_id": pairs[key]["recording_id"],
        "changed_role": pairs[key]["changed_role"],
        "counterpart_id": pairs[key]["counterpart_id"],
        "reason": _pair_missing_reason(rows_by_pair[key]),
    } for key in sorted(pairs)
        if not any(r["evaluable"] for r in rows_by_pair[key])]
    json.dumps(report, allow_nan=False)
    return report


def verify_report(manifest, encounters, report):
    """Second-operator recomputation: every denominator and contrast, re-derived
    from the hashed inputs, must reproduce the displayed report."""
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        raise ValueError("report schema mismatch")
    if report.get("manifest_sha256") != manifest.get("manifest_sha256"):
        raise ValueError("report was not computed from this manifest hash")
    if report.get("encounters_sha256") != _digest(encounters):
        raise ValueError("report was not computed from these encounter inputs")
    recomputed = analyze_cohort(
        manifest, encounters,
        subgroups=[s["field"] for s in report.get("subgroups", [])],
        bootstrap_seed=report.get("bootstrap_seed",
                                  DEFAULT_BOOTSTRAP_SEED),
        bootstrap_resamples=report.get("bootstrap_resamples",
                                       DEFAULT_BOOTSTRAP_RESAMPLES))
    if recomputed != report:
        raise ValueError(
            "recomputed denominators/contrasts do not match the report")
    return True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _load_json(path):
    with open(path, "rb") as handle:
        return json.load(handle)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    freeze = sub.add_parser("freeze", help="freeze partitions + pairing manifest")
    freeze.add_argument("recordings", type=Path)
    freeze.add_argument("pairs", type=Path)
    freeze.add_argument("--controls", nargs="*", default=[])
    freeze.add_argument("--subgroups", nargs="*", default=[])
    analyze = sub.add_parser("analyze", help="analyze encounters against a manifest")
    analyze.add_argument("manifest", type=Path)
    analyze.add_argument("encounters", type=Path)
    analyze.add_argument("--subgroups", nargs="*", default=[])
    analyze.add_argument("--bootstrap-seed", type=int,
                         default=DEFAULT_BOOTSTRAP_SEED)
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            result = freeze_manifest(_load_json(args.recordings),
                                     _load_json(args.pairs),
                                     controls=args.controls,
                                     subgroups=args.subgroups)
        else:
            result = analyze_cohort(_load_json(args.manifest),
                                    _load_json(args.encounters),
                                    subgroups=args.subgroups,
                                    bootstrap_seed=args.bootstrap_seed)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
