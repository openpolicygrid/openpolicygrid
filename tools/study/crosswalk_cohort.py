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
pre-registered, and native and kinematic effects are never combined. Every
rate-bearing summary (primary strata, subgroups, descriptive controls) stays
inside one full frozen stratum -- partition x changed role x counterpart x
baseline x candidate x backend class -- so no summary silently pools across
partitions, roles, or backend classes.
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
    CONTACT_CLASSES,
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

# Freeze inputs are allowlisted: any unrecognized key -- including a nested
# outcome payload smuggled under an innocent name -- refuses the freeze. The
# freeze precedes results by construction, not by promise.
_RECORDING_INPUT_KEYS = frozenset({
    "recording_id", "trace_sha256", "partition", "frame_count",
    "participant_id"})
_PAIR_INPUT_KEYS = frozenset({
    "recording_id", "changed_role", "counterpart_id", "baseline_id",
    "candidate_id", "backend_class"})
_MANIFEST_KEYS = frozenset({
    "schema", "frozen_before_results", "independent_unit", "recordings",
    "pairs", "controls", "predeclared_subgroups", "bootstrap_seed",
    "bootstrap_resamples", "partitions", "manifest_sha256"})
_FROZEN_RECORDING_KEYS = frozenset({
    "recording_id", "trace_sha256", "partition", "frame_count",
    "participant_id", "cluster_id", "tuning_eligible"})
_FROZEN_PAIR_KEYS = frozenset({
    "recording_id", "changed_role", "counterpart_id", "baseline_id",
    "candidate_id", "backend_class", "partition"})
_ENCOUNTER_KEYS = frozenset({
    "recording_id", "encounter_id", "changed_role", "counterpart_id",
    "frame_count", "baseline", "candidate", "baseline_id", "candidate_id"})
_OUTCOME_KEYS_ALLOWED = frozenset({
    "schema", "horizon", "status", "roles", "joint_completion", "timeout",
    "truncated", "contact", "scope"})
_CONTACT_KEYS = frozenset({"evidence_class", "available", "episodes"})


def _canonical(value):
    """Canonical JSON encoding: type-sensitive (true != 1, 1 != 1.0)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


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


def _allowlist(record, allowed, where):
    extra = sorted(set(record) - allowed)
    if extra:
        raise ValueError(
            f"{where} carries unrecognized field(s) {extra}: freeze inputs "
            "are allowlisted so no outcome payload can ride along under an "
            "unrecognized key")


def _cluster_id(recording_id, participant_id):
    """Namespaced cluster identity: a participant literally named like a
    recording id can never merge with that recording's fallback cluster."""
    if participant_id is not None:
        return f"participant:{participant_id}"
    return f"recording:{recording_id}"


# ---------------------------------------------------------------------------
# Frozen manifest: partitions + pairing + analysis settings, before results
# ---------------------------------------------------------------------------

def freeze_manifest(recordings, pairs, *, controls=(), subgroups=(),
                    bootstrap_seed=DEFAULT_BOOTSTRAP_SEED,
                    bootstrap_resamples=DEFAULT_BOOTSTRAP_RESAMPLES):
    """Freeze recording partitions, the pairing manifest, and analysis settings.

    ``recordings``: one descriptor per independent recording with
    ``recording_id``, ``trace_sha256``, ``partition`` (train/tune/held_out),
    ``frame_count``, and optional ``participant_id`` (bootstrap cluster).
    ``pairs``: one entry per recording x changed role x counterpart with
    ``baseline_id``, ``candidate_id``, and ``backend_class``. The bootstrap
    seed/resample count and the predeclared subgroup list are frozen here too,
    so none of them can be chosen after seeing results. Unrecognized fields
    anywhere in the inputs are refused (allowlist): the freeze precedes
    results.

    The returned ``manifest_sha256`` must be recorded independently (outside
    this manifest) before results exist; analysis refuses to run unless the
    operator supplies that recorded digest and it matches, so a re-hashed
    post-results edit cannot pass as the frozen design.
    """
    if not isinstance(recordings, list) or not recordings:
        raise ValueError("recordings must be a nonempty list")
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("pairs must be a nonempty list")
    if type(bootstrap_seed) is not int:
        raise ValueError("bootstrap_seed must be an integer (disclosed, fixed)")
    if not _is_count(bootstrap_resamples) or bootstrap_resamples < 100:
        raise ValueError("bootstrap_resamples must be at least 100")
    frozen_recordings = []
    seen_ids, seen_traces = set(), set()
    for raw in recordings:
        if not isinstance(raw, dict):
            raise ValueError("each recording must be an object")
        _allowlist(raw, _RECORDING_INPUT_KEYS, "recording")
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
            "cluster_id": _cluster_id(recording_id, participant),
            "tuning_eligible": partition != "held_out",
        })
    by_id = {r["recording_id"]: r for r in frozen_recordings}

    frozen_pairs = []
    seen_pairs = set()
    for raw in pairs:
        if not isinstance(raw, dict):
            raise ValueError("each pair must be an object")
        _allowlist(raw, _PAIR_INPUT_KEYS, "pair")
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
    if len(set(declared_subgroups)) != len(declared_subgroups):
        raise ValueError("duplicate predeclared subgroup")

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
        "bootstrap_seed": bootstrap_seed,
        "bootstrap_resamples": bootstrap_resamples,
        "partitions": {
            name: sorted(r["recording_id"] for r in frozen_recordings
                         if r["partition"] == name)
            for name in PARTITIONS
        },
    }
    manifest["manifest_sha256"] = _digest(manifest)
    return manifest


def _validate_manifest(manifest, expected_manifest_sha256):
    """Validate a manifest against the independently recorded pre-results
    digest. A self-consistent re-hash of an edited design fails here: only
    the digest recorded before results were seen establishes the freeze."""
    if not isinstance(manifest, dict) \
            or manifest.get("schema") != MANIFEST_SCHEMA:
        raise ValueError("manifest schema mismatch")
    _allowlist(manifest, _MANIFEST_KEYS, "manifest")
    expected = _sha256(expected_manifest_sha256,
                       "expected_manifest_sha256")
    recorded = _sha256(manifest.get("manifest_sha256"), "manifest_sha256")
    if recorded != expected:
        raise ValueError(
            "manifest digest does not match the independently recorded "
            "pre-results digest: this is not the frozen design")
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    if recorded != _digest(body):
        raise ValueError(
            "manifest hash mismatch: partitions or pairings changed after "
            "the freeze")
    recordings = manifest.get("recordings")
    pairs = manifest.get("pairs")
    partitions = manifest.get("partitions")
    if not isinstance(recordings, list) or not isinstance(pairs, list):
        raise ValueError("manifest recordings/pairs must be lists")
    if not isinstance(partitions, dict) \
            or set(partitions) != set(PARTITIONS):
        raise ValueError("manifest partitions must cover train/tune/held_out")
    for entry in recordings:
        if not isinstance(entry, dict) \
                or set(entry) != _FROZEN_RECORDING_KEYS:
            raise ValueError("manifest recording fields do not match the "
                             "frozen schema")
    for entry in pairs:
        if not isinstance(entry, dict) or set(entry) != _FROZEN_PAIR_KEYS:
            raise ValueError("manifest pair fields do not match the frozen "
                             "schema")
    rebuilt = freeze_manifest(
        [{k: r[k] for k in ("recording_id", "trace_sha256", "partition",
                            "frame_count", "participant_id")}
         for r in recordings],
        [{k: p[k] for k in ("recording_id", "changed_role", "counterpart_id",
                            "baseline_id", "candidate_id", "backend_class")}
         for p in pairs],
        controls=manifest.get("controls", ()),
        subgroups=manifest.get("predeclared_subgroups", ()),
        bootstrap_seed=manifest.get("bootstrap_seed"),
        bootstrap_resamples=manifest.get("bootstrap_resamples"))
    if _canonical(rebuilt) != _canonical(manifest):
        raise ValueError("manifest does not reproduce from its frozen inputs")
    return manifest


def check_tuning_allowed(manifest, recording_ids, *,
                         expected_manifest_sha256):
    """Refuse tuning/selection on held-out recordings."""
    _validate_manifest(manifest, expected_manifest_sha256)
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
    _allowlist(outcome, _OUTCOME_KEYS_ALLOWED, f"{arm} outcome")
    if outcome.get("status") not in TRIAL_STATUSES:
        raise ValueError(f"{arm} outcome status is unknown")
    if type(outcome.get("joint_completion")) is not bool:
        raise ValueError(f"{arm} outcome joint_completion must be boolean")
    horizon = outcome.get("horizon")
    if type(horizon) is not int or horizon < 1:
        raise ValueError(f"{arm} outcome horizon must be a positive count")
    if not isinstance(outcome.get("roles"), dict) \
            or len(outcome["roles"]) != 2:
        raise ValueError(f"{arm} outcome must carry exactly two roles")
    contact = outcome.get("contact")
    if not isinstance(contact, dict):
        raise ValueError(f"{arm} outcome contact evidence is malformed")
    _allowlist(contact, _CONTACT_KEYS, f"{arm} outcome contact")
    if type(contact.get("available")) is not bool:
        raise ValueError(f"{arm} outcome contact evidence is malformed")
    if contact.get("evidence_class") not in CONTACT_CLASSES:
        raise ValueError(f"{arm} outcome contact evidence class is unknown")
    return outcome


def _pair_key(row):
    return (row.get("recording_id"), row.get("changed_role"),
            row.get("counterpart_id"))


def _encounter_row(row, pair):
    _allowlist(row, _ENCOUNTER_KEYS, "encounter")
    frame_count = row.get("frame_count")
    if not _is_count(frame_count) or frame_count < 1:
        raise ValueError("encounter frame_count must be a positive count")
    baseline = _validate_outcome(row.get("baseline"), "baseline")
    candidate = _validate_outcome(row.get("candidate"), "candidate")
    # Arm identities are part of the frozen pairing: a present outcome must
    # carry the matching frozen arm id, and a declared id that disagrees
    # with the pairing is refused even when the arm itself is missing.
    for field, outcome in (("baseline_id", baseline),
                           ("candidate_id", candidate)):
        if outcome is not None and row.get(field) != pair[field]:
            raise ValueError(
                f"encounter with a present {field[:-3]} outcome must carry "
                f"the frozen {field} {pair[field]!r}")
        if field in row and row[field] != pair[field]:
            raise ValueError(
                f"encounter {field} does not match the frozen pairing")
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
        "baseline_id": pair["baseline_id"],
        "candidate_id": pair["candidate_id"],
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


# ---------------------------------------------------------------------------
# Denominators: every rate travels with its full frozen population
# ---------------------------------------------------------------------------

def _population_denominators(pair_list, rows):
    """Denominators for one frozen population (a set of frozen pairs plus
    their observed encounter rows). Frozen pairs with no encounter rows stay
    visible as ``pairs_no_encounters`` instead of vanishing, and missing-arm
    / abstention / interruption / unknown-contact counts attach to the same
    population every rate over it uses."""
    def count(predicate):
        return sum(1 for row in rows if predicate(row))
    arms = [row[arm] for row in rows for arm in ("_baseline", "_candidate")
            if row[arm] is not None]
    rows_by_pair = {}
    for row in rows:
        rows_by_pair.setdefault(_pair_key(row), []).append(row)
    pairs_evaluable = sum(
        1 for p in pair_list
        if any(r["evaluable"] for r in rows_by_pair.get(_pair_key(p), ())))
    pairs_no_encounters = sum(
        1 for p in pair_list if not rows_by_pair.get(_pair_key(p)))
    return {
        "pairs_attempted": len(pair_list),
        "pairs_evaluable": pairs_evaluable,
        "pairs_missing": len(pair_list) - pairs_evaluable,
        "pairs_no_encounters": pairs_no_encounters,
        "pairs_with_encounters": len(pair_list) - pairs_no_encounters,
        "encounters_attempted": len(rows),
        "encounters_evaluable": count(lambda r: r["evaluable"]),
        "encounters_missing": count(lambda r: not r["evaluable"]),
        "missing_arm_baseline": count(lambda r: r["_baseline"] is None),
        "missing_arm_candidate": count(lambda r: r["_candidate"] is None),
        "abstained_trials": sum(o["status"] == "abstained" for o in arms),
        "interrupted_trials": sum(o["status"] == "interrupted" for o in arms),
        "unknown_contact_trials": sum(
            not o["contact"]["available"] for o in arms),
        "denominator_note": (
            "rates use evaluable encounters; pairs with no encounters, "
            "missing-arm, abstained, interrupted, and unknown-contact "
            "counts above travel with every rate and are never silently "
            "dropped"),
    }


def _mean(values):
    return sum(values) / len(values) if values else None


# ---------------------------------------------------------------------------
# Strata: the full frozen stratum includes partition
# ---------------------------------------------------------------------------

def _stratum_key(pair):
    return (pair["partition"], pair["changed_role"], pair["counterpart_id"],
            pair["baseline_id"], pair["candidate_id"], pair["backend_class"])


def _stratum_dict(key):
    return {"partition": key[0], "changed_role": key[1],
            "counterpart_id": key[2], "baseline_id": key[3],
            "candidate_id": key[4], "backend_class": key[5]}


def _recording_summaries(pair_list, rows, recordings):
    """Per-recording summaries for every attempted recording in a population.

    Recordings with no evaluable encounters stay listed with null rates and
    their full denominator counts (attempted/missing encounters, missing
    arms, abstentions, interruptions, unknown contact) instead of vanishing
    behind an evaluable-only count. Returns (recording_rows,
    recording_means) where recording_means holds evaluable recordings only.
    """
    rows_by_recording = {}
    for row in rows:
        rows_by_recording.setdefault(row["recording_id"], []).append(row)
    recording_rows = []
    recording_means = {}
    for recording_id in sorted({p["recording_id"] for p in pair_list}):
        members = rows_by_recording.get(recording_id, [])
        evaluable = [r for r in members if r["evaluable"]]
        arms = [r[arm] for r in members for arm in ("_baseline", "_candidate")
                if r[arm] is not None]
        mean_difference = _mean([r["difference"] for r in evaluable])
        if evaluable:
            recording_means[recording_id] = mean_difference
        recording_rows.append({
            "recording_id": recording_id,
            "cluster_id": recordings[recording_id]["cluster_id"],
            "partition": recordings[recording_id]["partition"],
            "n_encounters_attempted": len(members),
            "n_evaluable_encounters": len(evaluable),
            "n_missing_encounters": len(members) - len(evaluable),
            "missing_arm_baseline": sum(
                1 for r in members if r["_baseline"] is None),
            "missing_arm_candidate": sum(
                1 for r in members if r["_candidate"] is None),
            "abstained_trials": sum(o["status"] == "abstained" for o in arms),
            "interrupted_trials": sum(
                o["status"] == "interrupted" for o in arms),
            "unknown_contact_trials": sum(
                not o["contact"]["available"] for o in arms),
            "total_frames": sum(r["frame_count"] for r in members),
            "mean_difference": mean_difference,
            "baseline_joint_rate": _mean(
                [int(r["baseline_joint_completion"]) for r in evaluable]),
            "candidate_joint_rate": _mean(
                [int(r["candidate_joint_completion"]) for r in evaluable]),
        })
    return recording_rows, recording_means


def _resampled_recording_mean(sampled_cluster_ids, cluster_members):
    """One bootstrap statistic: whole clusters are resampled, and the draw's
    sum of recording means is divided by its sampled recording count
    (repeats included), so the bootstrap targets the same
    recording-weighted mean the report displays even when participant
    clusters differ in size."""
    total = 0.0
    count = 0
    for cluster_id in sampled_cluster_ids:
        members = cluster_members[cluster_id]
        total += sum(members)
        count += len(members)
    return total / count if count else None


def _cluster_bootstrap(recording_means, clusters, seed, resamples):
    """Percentile interval resampling independent clusters, never ticks."""
    cluster_members = {}
    for cluster_id in sorted(clusters):
        members = [recording_means[r] for r in sorted(clusters[cluster_id])
                   if r in recording_means]
        if members:
            cluster_members[cluster_id] = members
    if len(cluster_members) < 2:
        return None
    cluster_ids = sorted(cluster_members)
    rng = random.Random(seed)
    stats = []
    for _ in range(resamples):
        draw = [cluster_ids[rng.randrange(len(cluster_ids))]
                for _ in cluster_ids]
        stats.append(_resampled_recording_mean(draw, cluster_members))
    stats.sort()
    low = stats[int(0.025 * (len(stats) - 1))]
    high = stats[int(0.975 * (len(stats) - 1))]
    return {
        "method": "cluster_bootstrap_percentile_95",
        "resampled_unit": "recording/participant cluster (never ticks)",
        "target": ("recording-weighted mean difference: each draw divides "
                   "the sum of sampled recording means by the sampled "
                   "recording count, repeats included"),
        "seed": seed,
        "resamples": resamples,
        "n_clusters": len(cluster_members),
        "n_recordings": sum(len(v) for v in cluster_members.values()),
        "bootstrap_mean": _mean(stats),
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


def _stratum_summary(key, pair_list, rows, recordings, seed, resamples):
    recording_rows, recording_means = _recording_summaries(
        pair_list, rows, recordings)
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
    denominators = _population_denominators(pair_list, rows)
    evaluable_rows = [r for r in recording_rows
                      if r["n_evaluable_encounters"] > 0]
    summary = _stratum_dict(key)
    summary.update({
        "recording_ids": sorted(p["recording_id"] for p in pair_list),
        "n_recordings_attempted": len(pair_list),
        "n_recordings_evaluable": n_recordings,
        "pairs_attempted": denominators["pairs_attempted"],
        "pairs_evaluable": denominators["pairs_evaluable"],
        "pairs_missing": denominators["pairs_missing"],
        "denominators": denominators,
        "raw_pairs": raw_pairs,
        "recording_means": recording_rows,
        "estimate": {
            "mean_difference_recording_weighted": _mean(
                list(recording_means.values())),
            "baseline_joint_rate_recording_weighted": _mean(
                [r["baseline_joint_rate"] for r in evaluable_rows]),
            "candidate_joint_rate_recording_weighted": _mean(
                [r["candidate_joint_rate"] for r in evaluable_rows]),
            "weighting": ("encounters averaged within recording first; "
                          "recordings weighted equally; frame counts never "
                          "weight"),
            "interval": interval,
            "interval_status": interval_status,
        },
    })
    return summary


def _subgroup_summaries(manifest, pairs, rows_by_pair, recordings):
    """Predeclared subgroup summaries, each rate confined to one full frozen
    stratum (partition included). A subgroup field never averages across
    strata: the same field value in two strata yields two groups, so a
    partition subgroup cannot blend a car/kinematic contrast with a
    walker/native one. Groups are built from frozen pairs, so a pair with
    no encounter rows keeps its place in the denominators."""
    summaries = []
    for field in manifest["predeclared_subgroups"]:
        grouped = {}
        for key in sorted(pairs):
            pair = pairs[key]
            grouped.setdefault((pair[field], _stratum_key(pair)),
                               []).append(pair)
        groups = []
        for (value, skey) in sorted(grouped):
            pair_list = grouped[(value, skey)]
            rows = [row for p in pair_list
                    for row in rows_by_pair[_pair_key(p)]]
            recording_rows, recording_means = _recording_summaries(
                pair_list, rows, recordings)
            evaluable_rows = [r for r in recording_rows
                              if r["n_evaluable_encounters"] > 0]
            groups.append({
                "value": value,
                "stratum": _stratum_dict(skey),
                "denominators": _population_denominators(pair_list, rows),
                "n_recordings_attempted": len(pair_list),
                "n_recordings_evaluable": len(recording_means),
                "mean_difference_recording_weighted": _mean(
                    list(recording_means.values())),
                "baseline_joint_rate_recording_weighted": _mean(
                    [r["baseline_joint_rate"] for r in evaluable_rows]),
                "candidate_joint_rate_recording_weighted": _mean(
                    [r["candidate_joint_rate"] for r in evaluable_rows]),
            })
        summaries.append({
            "field": field,
            "registration": "pre_registered_in_frozen_manifest",
            "pooling": ("each group is confined to one full frozen stratum "
                        "(partition x changed role x counterpart x baseline "
                        "x candidate x backend class); groups never average "
                        "across strata"),
            "groups": groups,
        })
    return summaries


def _control_summaries(manifest, pairs, rows_by_pair):
    """Descriptive control baselines, in manifest-declared order. Rates are
    confined to one full frozen stratum and averaged within each recording
    first, then across recordings, so encounters and strata never weight a
    control rate directly. Built from frozen pairs: a control pair with no
    encounter rows stays in the denominators. Never ranked."""
    controls = []
    for control in manifest["controls"]:
        grouped = {}
        for key in sorted(pairs):
            pair = pairs[key]
            if pair["baseline_id"] == control:
                grouped.setdefault(_stratum_key(pair), []).append(pair)
        strata = []
        for skey in sorted(grouped):
            pair_list = grouped[skey]
            rows = [row for p in pair_list
                    for row in rows_by_pair[_pair_key(p)]]
            rows_by_recording = {}
            for row in rows:
                rows_by_recording.setdefault(row["recording_id"],
                                             []).append(row)
            recording_rates = []
            for recording_id in sorted(
                    {p["recording_id"] for p in pair_list}):
                members = rows_by_recording.get(recording_id, [])
                present = [r for r in members if r["_baseline"] is not None]
                measurable = [r for r in present
                              if r["_baseline"]["status"] in _MEASURABLE]
                recording_rates.append({
                    "recording_id": recording_id,
                    "n_encounters_attempted": len(members),
                    "baseline_trials_present": len(present),
                    "baseline_trials_measurable": len(measurable),
                    "missing_arm_baseline": len(members) - len(present),
                    "abstained_trials": sum(
                        r["_baseline"]["status"] == "abstained"
                        for r in present),
                    "interrupted_trials": sum(
                        r["_baseline"]["status"] == "interrupted"
                        for r in present),
                    "unknown_contact_trials": sum(
                        not r["_baseline"]["contact"]["available"]
                        for r in present),
                    "joint_completion_rate": _mean(
                        [int(r["_baseline"]["joint_completion"])
                         for r in measurable]),
                })
            present = [r for r in rows if r["_baseline"] is not None]
            measurable = [r for r in present
                          if r["_baseline"]["status"] in _MEASURABLE]
            strata.append({
                "stratum": _stratum_dict(skey),
                "denominators": _population_denominators(pair_list, rows),
                "n_recordings_attempted": len(pair_list),
                "n_recordings_with_measurable_baseline": sum(
                    1 for r in recording_rates
                    if r["baseline_trials_measurable"] > 0),
                "baseline_trials_present": len(present),
                "baseline_trials_measurable": len(measurable),
                "missing_arm_baseline": len(rows) - len(present),
                "abstained_trials": sum(
                    r["_baseline"]["status"] == "abstained" for r in present),
                "interrupted_trials": sum(
                    r["_baseline"]["status"] == "interrupted" for r in present),
                "unknown_contact_trials": sum(
                    not r["_baseline"]["contact"]["available"]
                    for r in present),
                "joint_completion_rate_recording_weighted": _mean(
                    [r["joint_completion_rate"] for r in recording_rates
                     if r["joint_completion_rate"] is not None]),
                "weighting": ("baseline encounters averaged within recording "
                              "first; recordings weighted equally; strata "
                              "never pooled"),
                "recording_rates": recording_rates,
            })
        controls.append({
            "control_id": control,
            "role": "descriptive_control_baseline",
            "strata": strata,
        })
    return controls


def analyze_cohort(manifest, encounters, *, expected_manifest_sha256):
    """Analyze frozen pairs at encounter level; descriptive pilot output.

    ``expected_manifest_sha256`` is the manifest digest recorded
    independently before results existed; analysis refuses unless it matches
    the supplied manifest. Bootstrap settings and the subgroup list are
    derived from the frozen manifest, never chosen at analysis time.
    """
    _validate_manifest(manifest, expected_manifest_sha256)
    bootstrap_seed = manifest["bootstrap_seed"]
    bootstrap_resamples = manifest["bootstrap_resamples"]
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

    # A stratum is the full frozen pairing shape including partition
    # (partition x changed role x counterpart x baseline x candidate x
    # backend class); recordings are the independent units inside it.
    # Train/tune/held_out recordings never jointly produce an estimate or
    # an interval.
    stratum_pairs = {}
    for key in sorted(pairs):
        p = pairs[key]
        stratum_pairs.setdefault(_stratum_key(p), []).append(p)
    strata = []
    all_rows = []
    for skey in sorted(stratum_pairs):
        pair_list = stratum_pairs[skey]
        rows = [row for p in pair_list
                for row in rows_by_pair[_pair_key(p)]]
        all_rows.extend(rows)
        strata.append(_stratum_summary(skey, pair_list, rows, recordings,
                                       bootstrap_seed, bootstrap_resamples))

    controls = _control_summaries(manifest, pairs, rows_by_pair)
    subgroup_summaries = _subgroup_summaries(manifest, pairs, rows_by_pair,
                                             recordings)

    denominators = _population_denominators(
        [pairs[key] for key in sorted(pairs)], all_rows)
    report = {
        "schema": SCHEMA,
        "scope": ("descriptive_synthetic_cohort_analysis_not_safety_evidence; "
                  "no T03 protocol outcome run; rollout gate binding"),
        "independent_unit": "recording (participant cluster when declared)",
        "manifest_sha256": manifest["manifest_sha256"],
        "manifest_digest_anchor": (
            "independently recorded pre-results digest supplied at analysis "
            "and matched to the manifest"),
        "encounters_sha256": _digest(encounters),
        "bootstrap_seed": bootstrap_seed,
        "bootstrap_resamples": bootstrap_resamples,
        "bootstrap_source": "frozen manifest (not chosen at analysis time)",
        "n_recordings": len(recordings),
        "recordings_by_partition": {
            name: len(manifest["partitions"][name]) for name in PARTITIONS},
        "pairs_attempted": denominators["pairs_attempted"],
        "pairs_evaluable": denominators["pairs_evaluable"],
        "pairs_missing": denominators["pairs_missing"],
        "missing_pairs": [],
        "denominators": denominators,
        "strata": strata,
        "controls": controls,
        "subgroups": subgroup_summaries,
        "pooled_estimate": None,
        "pooled_reason": (
            "partitions, changed-role strata, and native/kinematic backend "
            "classes are reported separately and never pooled into one "
            "number; subgroup and control rates are likewise confined to "
            "one full frozen stratum each"),
        "ranking": "not_computed: unpaired leaderboard out of scope",
        "held_out_tuning": "refused: held_out recordings are not tuning-eligible",
    }
    report["missing_pairs"] = [{
        "recording_id": pairs[key]["recording_id"],
        "changed_role": pairs[key]["changed_role"],
        "counterpart_id": pairs[key]["counterpart_id"],
        "partition": pairs[key]["partition"],
        "reason": _pair_missing_reason(rows_by_pair[key]),
    } for key in sorted(pairs)
        if not any(r["evaluable"] for r in rows_by_pair[key])]
    json.dumps(report, allow_nan=False)
    return report


def verify_report(manifest, encounters, report, *,
                  expected_manifest_sha256):
    """Second-operator recomputation: every denominator and contrast, re-derived
    from the hashed inputs under the independently recorded manifest digest,
    must reproduce the displayed report. Comparison is canonical-JSON and
    type-sensitive, so a report ``true`` replaced by ``1`` fails."""
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        raise ValueError("report schema mismatch")
    expected = _sha256(expected_manifest_sha256,
                       "expected_manifest_sha256")
    if report.get("manifest_sha256") != expected:
        raise ValueError(
            "report was not computed from the independently recorded "
            "manifest digest")
    if report.get("encounters_sha256") != _digest(encounters):
        raise ValueError("report was not computed from these encounter inputs")
    recomputed = analyze_cohort(
        manifest, encounters, expected_manifest_sha256=expected)
    if _canonical(recomputed) != _canonical(report):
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
    freeze = sub.add_parser(
        "freeze", help="freeze partitions + pairing + analysis settings; "
                       "record the printed manifest_sha256 independently "
                       "before viewing results")
    freeze.add_argument("recordings", type=Path)
    freeze.add_argument("pairs", type=Path)
    freeze.add_argument("--controls", nargs="*", default=[])
    freeze.add_argument("--subgroups", nargs="*", default=[])
    freeze.add_argument("--bootstrap-seed", type=int,
                        default=DEFAULT_BOOTSTRAP_SEED)
    freeze.add_argument("--bootstrap-resamples", type=int,
                        default=DEFAULT_BOOTSTRAP_RESAMPLES)
    analyze = sub.add_parser("analyze", help="analyze encounters against a manifest")
    analyze.add_argument("manifest", type=Path)
    analyze.add_argument("encounters", type=Path)
    analyze.add_argument("--manifest-sha256", required=True,
                         help="manifest digest recorded independently at "
                              "freeze time, before results")
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            result = freeze_manifest(
                _load_json(args.recordings), _load_json(args.pairs),
                controls=args.controls, subgroups=args.subgroups,
                bootstrap_seed=args.bootstrap_seed,
                bootstrap_resamples=args.bootstrap_resamples)
        else:
            result = analyze_cohort(
                _load_json(args.manifest), _load_json(args.encounters),
                expected_manifest_sha256=args.manifest_sha256)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
