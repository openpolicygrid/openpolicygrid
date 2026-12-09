"""Describe where frozen stump rollouts depart from declared training support."""
import argparse
import json
import os
from pathlib import Path
import re
import stat

from .client import _action_payload
from .decision_export import _bad_constant, _unique_keys
from .decision_fit import (_digest, feature_for_issued_row, load_fit, load_partition,
                           load_split, split_digest, validate_fit)
from .decision_probes import MAX_PROBE_TICKS, SCHEMA as PROBE_SCHEMA
from .evaluate import CAR_POLICIES, WALKER_POLICIES
from .policy_input import VECTOR_ORDER
from .policy_wire import MAX_WIRE_INT

SCHEMA = "opg.decision-support.v1"
MAX_PROBE_BYTES = 8 * 1024 * 1024
_VARIANTS = ("original", "extended_horizon", "peer_variant")
_PROBE_SCOPE = "diagnostic_fresh_kinematic_rollouts_not_physical_validation"
STALL_SPEED = 0.05  # metres per second for both reported role speeds
_SHA = re.compile(r"[0-9a-f]{64}")
_TOP_KEYS = {"schema", "role", "fit_sha256", "feature_schema", "stump_feature_index",
             "scope", "variants"}
_CASE_KEYS = {"name", "scenario_sha256", "horizon_ticks", "fixed_opposite_policy",
              "metrics", "stump_decisions"}
_ROW_KEYS = {"tick", "feature_value", "peer_visible", "leaf", "action", "ego_speed", "peer_speed"}


def _read_probe(path):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PROBE_BYTES:
            raise ValueError("Expected a bounded regular probe report")
        raw = stream.read(MAX_PROBE_BYTES + 1)
    if len(raw) > MAX_PROBE_BYTES:
        raise ValueError("Probe report exceeds input budget")
    return json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_bad_constant)


def _finite(value):
    return type(value) in (int, float) and -MAX_WIRE_INT <= value <= MAX_WIRE_INT


def _leaf(value, stump):
    return "le" if value <= stump["threshold"] else "gt"


def _cell(mask, leaf):
    return ("visible" if mask else "absent") + "_" + leaf


def _bins():
    return {f"{mask}_{leaf}": 0 for mask in ("absent", "visible") for leaf in ("le", "gt")}


def _checked_cases(report, fit):
    if (type(report) is not dict or set(report) != _TOP_KEYS
            or report["schema"] != PROBE_SCHEMA
            or report["role"] != fit["role"] or report["fit_sha256"] != _digest(fit)
            or report["feature_schema"] != fit["feature_schema"]
            or type(report["stump_feature_index"]) is not int
            or report["stump_feature_index"] != fit["stump"]["feature_index"]
            or report["scope"] != _PROBE_SCOPE
            or type(report["variants"]) is not list or not 1 <= len(report["variants"]) <= len(_VARIANTS)):
        raise ValueError("Probe report does not match the frozen fit")
    seen = []
    allowed = WALKER_POLICIES if fit["role"] == "car" else CAR_POLICIES
    for case in report["variants"]:
        if (type(case) is not dict or set(case) != _CASE_KEYS
                or case["name"] not in _VARIANTS
                or case["name"] in seen
                or type(case["scenario_sha256"]) is not str or not _SHA.fullmatch(case["scenario_sha256"])
                or case["fixed_opposite_policy"] not in allowed
                or type(case["horizon_ticks"]) is not int
                or not 1 <= case["horizon_ticks"] <= MAX_PROBE_TICKS
                or type(case["stump_decisions"]) is not list
                or len(case["stump_decisions"]) != case["horizon_ticks"]
                or type(case["metrics"]) is not dict):
            raise ValueError("Malformed or incomplete probe case")
        seen.append(case["name"])
        feature = VECTOR_ORDER[fit["stump"]["feature_index"]]
        for tick, row in enumerate(case["stump_decisions"]):
            if (type(row) is not dict or set(row) != _ROW_KEYS
                    or type(row["tick"]) is not int or row["tick"] != tick
                    or not _finite(row["feature_value"]) or type(row["peer_visible"]) is not bool
                    or not _finite(row["ego_speed"]) or row["ego_speed"] < 0
                    or (row["peer_speed"] is not None and
                        (not _finite(row["peer_speed"]) or row["peer_speed"] < 0))
                    or row["peer_visible"] != (row["peer_speed"] is not None)
                    or (feature == "peer.visible" and row["feature_value"] != int(row["peer_visible"]))
                    or (feature.startswith("peer.") and not row["peer_visible"] and row["feature_value"] != 0)
                    or (feature == "ego.speed" and row["feature_value"] != row["ego_speed"])
                    or (feature == "peer.speed" and row["peer_visible"] and row["feature_value"] != row["peer_speed"])
                    or row["leaf"] != _leaf(row["feature_value"], fit["stump"])):
                raise ValueError("Malformed or unmatched probe decision")
            if _action_payload(fit["role"], row["action"]) != fit["stump"][row["leaf"] + "_action"]:
                raise ValueError("Probe action does not match the frozen leaf")
    if seen[0] != "original" or seen != sorted(seen, key=_VARIANTS.index):
        raise ValueError("Unexpected probe case ordering")
    return report["variants"]


def _train_support(exports, feature_index, stump):
    recordings = []
    union = _bins()
    for export in exports:
        cells = _bins()
        values = []
        for row in export["rows"]:
            vector = feature_for_issued_row(row)
            value = vector[feature_index]
            values.append(value)
            cells[_cell(vector[-1], _leaf(value, stump))] += 1
        for label, count in cells.items():
            union[label] += count
        recordings.append({"trace_sha256": export["trace_sha256"], "decision_count": len(values),
                           "feature_min": min(values), "feature_max": max(values),
                           "visibility_leaf_counts": cells})
    return {"recordings": recordings, "feature_min": min(x["feature_min"] for x in recordings),
            "feature_max": max(x["feature_max"] for x in recordings),
            "visibility_leaf_counts": union}


def _summarize(case, support):
    cells = _bins()
    excursion_count = unseen_count = known = stalled = periods = streak = longest = 0
    first_excursion = first_unseen = first_stall = None
    lo, hi = support["feature_min"], support["feature_max"]
    for row in case["stump_decisions"]:
        tick, value = row["tick"], row["feature_value"]
        cell = _cell(row["peer_visible"], row["leaf"])
        cells[cell] += 1
        if not lo <= value <= hi:
            excursion_count += 1
            if first_excursion is None:
                first_excursion = tick
        if not support["visibility_leaf_counts"][cell]:
            unseen_count += 1
            if first_unseen is None:
                first_unseen = tick
        if row["peer_speed"] is not None:
            known += 1
        if row["peer_speed"] is not None and max(row["peer_speed"], row["ego_speed"]) <= STALL_SPEED:
            stalled += 1
            if not streak:
                periods += 1
            streak += 1
            longest = max(longest, streak)
            if first_stall is None:
                first_stall = tick
        else:
            streak = 0
    return {"name": case["name"], "scenario_sha256": case["scenario_sha256"],
            "decision_count": len(case["stump_decisions"]), "visibility_leaf_counts": cells,
            "outside_training_feature_range_count": excursion_count,
            "first_outside_training_feature_range_tick": first_excursion,
            "unseen_training_visibility_leaf_count": unseen_count,
            "first_unseen_training_visibility_leaf_tick": first_unseen,
            "mutual_low_speed": {"both_speeds_reported_count": known,
                                  "decision_count": stalled, "period_count": periods,
                                  "longest_period_ticks": longest, "first_tick": first_stall}}


def diagnose_support(split, fit, probe_report, train_paths):
    """Join exact declared training exports with a saved, fit-matched probe report."""
    validate_fit(fit)
    manifest_hash = split_digest(split)
    entries = split["partitions"]["train"]
    if (fit["role"] != split["profile"]["role"] or fit["split_sha256"] != manifest_hash
            or fit["training_counts"] != {"recordings": len(entries),
                                         "rows": sum(entry["row_count"] for entry in entries)}):
        raise ValueError("Fit does not match the declared training partition")
    cases = _checked_cases(probe_report, fit)
    exports = load_partition(split, train_paths, "train")
    index = fit["stump"]["feature_index"]
    support = _train_support(exports, index, fit["stump"])
    return {"schema": SCHEMA, "role": fit["role"], "split_sha256": manifest_hash,
            "fit_sha256": _digest(fit), "probe_sha256": _digest(probe_report),
            "feature_schema": fit["feature_schema"], "stump_feature_index": index,
            "stump_feature_name": VECTOR_ORDER[index], "stump_threshold": fit["stump"]["threshold"],
            "mutual_low_speed_threshold_mps": STALL_SPEED, "training_support": support,
            "cases": [_summarize(case, support) for case in cases],
            "scope": "descriptive_training_support_not_causality_safety_or_generalization"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("probe_report", type=Path)
    parser.add_argument("--train", type=Path, action="append", required=True)
    args = parser.parse_args(argv)
    try:
        result = diagnose_support(load_split(args.split), load_fit(args.fit),
                                  _read_probe(args.probe_report), args.train)
        rendered = json.dumps(result, sort_keys=True, indent=2, allow_nan=False)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        parser.error("Invalid or unmatched split, fit, probe report, or declared training exports")
    print(rendered)


if __name__ == "__main__":
    main()
