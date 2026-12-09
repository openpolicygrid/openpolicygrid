"""Fit a deterministic decision stump from declared training recordings only."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import stat

from .client import CAR_ACTION, WALKER_ACTION, _action_payload
from .decision_export import MAX_ROWS, _bad_constant, _unique_keys
from .decision_split import MAX_EXPORTS, SCHEMA as SPLIT_SCHEMA, _SHA, _checked_export, _load_export
from .issued_decision_export import PROVENANCE, validate_issued_row
from .policy_input import VECTOR_ORDER, observation_vector
from .policy_wire import MAX_WIRE_INT, SCHEMA as WIRE_SCHEMA
from .scenario import BACKEND, ROLES, STEP_SECONDS

SCHEMA = "opg.decision-stump-fit.v1"
FEATURE_SCHEMA = "opg.policy-input.v1"
MAX_TRAIN_ROWS = 20_000
_MAX_METADATA_BYTES = 64 * 1024
_SCOPE = "disjoint_declared_exact_trace_digests_not_independence_or_authenticity"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _sha(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


def _read(path):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        state = os.fstat(stream.fileno())
        if not stat.S_ISREG(state.st_mode) or state.st_size > _MAX_METADATA_BYTES:
            raise ValueError("Expected bounded regular metadata file")
        raw = stream.read(_MAX_METADATA_BYTES + 1)
    if len(raw) > _MAX_METADATA_BYTES:
        raise ValueError("Metadata exceeds input limit")
    return json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_bad_constant)


def validate_split(split):
    if (type(split) is not dict or set(split) != {"schema", "profile", "partitions", "scope"}
            or split["schema"] != SPLIT_SCHEMA or split["scope"] != _SCOPE):
        raise ValueError("Expected a versioned issued-decision split")
    profile = split["profile"]
    if (type(profile) is not dict
            or set(profile) != {"role", "backend", "step_seconds", "observation_provenance"}
            or profile["role"] not in ROLES or profile["backend"] != BACKEND
            or profile["step_seconds"] != STEP_SECONDS
            or profile["observation_provenance"] != PROVENANCE):
        raise ValueError("Unsupported issued-decision split profile")
    parts = split["partitions"]
    if type(parts) is not dict or set(parts) != {"train", "holdout"}:
        raise ValueError("Expected train and holdout partitions")
    seen = set()
    for items in parts.values():
        if type(items) is not list or not 1 <= len(items) < MAX_EXPORTS:
            raise ValueError("Each split partition needs a bounded recording list")
        previous = ""
        for item in items:
            if (type(item) is not dict or set(item) != {"trace_sha256", "export_sha256", "row_count"}
                    or not _sha(item["trace_sha256"]) or not _sha(item["export_sha256"])
                    or type(item["row_count"]) is not int or not 1 <= item["row_count"] <= MAX_ROWS
                    or item["trace_sha256"] <= previous or item["trace_sha256"] in seen):
                raise ValueError("Malformed, unsorted, or repeated split entry")
            previous = item["trace_sha256"]
            seen.add(previous)
    if len(seen) > MAX_EXPORTS:
        raise ValueError("Too many split recordings")
    return split


def load_split(path):
    return validate_split(_read(path))


def split_digest(split):
    return _digest(validate_split(split))


def load_partition(split, paths, partition):
    """Check exactly the explicitly supplied partition, never open the other one."""
    validate_split(split)
    if partition not in ("train", "holdout"):
        raise ValueError("Choose train or holdout")
    entries = split["partitions"][partition]
    if len(paths) != len(entries):
        raise ValueError("Provide every declared partition export exactly once")
    if sum(item["row_count"] for item in entries) > MAX_TRAIN_ROWS:
        raise ValueError("Partition exceeds the bounded row budget")
    wanted = {item["trace_sha256"]: item for item in entries}
    exports = {}
    for path in paths:
        export = _load_export(path)
        role, entry = _checked_export(export)
        key = entry["trace_sha256"]
        if (role != split["profile"]["role"] or wanted.get(key) != entry or key in exports):
            raise ValueError("Supplied exports do not match declared partition hashes and counts")
        exports[key] = export
    return [exports[item["trace_sha256"]] for item in entries]


def feature_for_issued_row(row):
    validate_issued_row(row)
    return observation_vector({"schema": WIRE_SCHEMA, "type": "observation",
                               "request_id": 1, "role": row["role"], **row["observation"]})


def _number(value):
    return type(value) in (int, float) and -MAX_WIRE_INT <= value <= MAX_WIRE_INT


def validate_fit(fit):
    if (type(fit) is not dict or set(fit) != {"schema", "role", "split_sha256", "feature_schema",
                                            "training_counts", "constant_action", "stump"}
            or fit["schema"] != SCHEMA or fit["role"] not in ROLES
            or fit["feature_schema"] != FEATURE_SCHEMA or not _sha(fit["split_sha256"])):
        raise ValueError("Expected a supported decision stump artifact")
    counts, stump = fit["training_counts"], fit["stump"]
    if (type(counts) is not dict or set(counts) != {"recordings", "rows"}
            or type(counts["recordings"]) is not int or type(counts["rows"]) is not int
            or not 1 <= counts["recordings"] < MAX_EXPORTS
            or not counts["recordings"] <= counts["rows"] <= MAX_TRAIN_ROWS
            or type(stump) is not dict or set(stump) != {"feature_index", "threshold", "le_action", "gt_action"}
            or type(stump["feature_index"]) is not int
            or not 0 <= stump["feature_index"] < len(VECTOR_ORDER) or not _number(stump["threshold"])):
        raise ValueError("Invalid decision stump parameters")
    for action in (fit["constant_action"], stump["le_action"], stump["gt_action"]):
        _action_payload(fit["role"], action)
    return fit


def load_fit(path):
    return validate_fit(_read(path))


def select_action(fit, vector, arm):
    validate_fit(fit)
    if (not isinstance(vector, (tuple, list)) or len(vector) != len(VECTOR_ORDER)
            or not all(map(_number, vector)) or vector[-1] not in (0, 1)):
        raise ValueError("Expected a supported observation vector")
    if arm == "constant":
        return dict(fit["constant_action"])
    if arm == "stump":
        stump = fit["stump"]
        return dict(stump["le_action"] if vector[stump["feature_index"]] <= stump["threshold"]
                    else stump["gt_action"])
    raise ValueError("Choose stump or constant")


def fit_decisions(split, train_paths, *, feature_name=None):
    """Fit using all features or one exact feature declared by the caller."""
    if feature_name is None:
        candidates = range(len(VECTOR_ORDER))
    elif isinstance(feature_name, str) and feature_name in VECTOR_ORDER:
        candidates = (VECTOR_ORDER.index(feature_name),)
    else:
        raise ValueError("Unknown decision feature; choose a name from VECTOR_ORDER")
    recordings = load_partition(split, train_paths, "train")
    role = split["profile"]["role"]
    bounds = CAR_ACTION if role == "car" else WALKER_ACTION
    keys = tuple(bounds)
    records = []
    for export in recordings:
        weight = 1.0 / len(export["rows"])
        records.extend((feature_for_issued_row(row), tuple(row["action"][k] for k in keys), weight)
                       for row in export["rows"])
    total_weight = len(recordings)
    sums = tuple(math.fsum(action[i] * w for _, action, w in records) for i in range(len(keys)))

    def means(values, weight):
        return {key: min(hi, max(lo, value / weight))
                for (key, (lo, hi)), value in zip(bounds.items(), values, strict=True)}

    constant = means(sums, total_weight)
    stump = {"feature_index": candidates[0], "threshold": 0,
             "le_action": constant.copy(), "gt_action": constant.copy()}
    best = sum(total * total / total_weight for total in sums)
    # Weighted squared error = constant sum of y^2 minus this score.
    # Stable feature order, then ascending thresholds, break equal scores.
    for i in candidates:
        ordered = sorted(records, key=lambda record: record[0][i])
        left_sums, left_weight = [0.0] * len(keys), 0.0
        for j, (vector, action, weight) in enumerate(ordered[:-1]):
            left_weight += weight
            for a, v in enumerate(action):
                left_sums[a] += weight * v
            if vector[i] == ordered[j + 1][0][i]:
                continue
            right_weight = total_weight - left_weight
            right_sums = tuple(total - left for total, left in zip(sums, left_sums, strict=True))
            score = sum(left**2 / left_weight + right**2 / right_weight
                        for left, right in zip(left_sums, right_sums, strict=True))
            if score > best + 1e-12:
                best = score
                stump = {"feature_index": i, "threshold": vector[i],
                         "le_action": means(left_sums, left_weight),
                         "gt_action": means(right_sums, right_weight)}
    return validate_fit({"schema": SCHEMA, "role": role, "split_sha256": split_digest(split),
                         "feature_schema": FEATURE_SCHEMA,
                         "training_counts": {"recordings": total_weight, "rows": len(records)},
                         "constant_action": constant, "stump": stump})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", type=Path)
    parser.add_argument("--train", action="append", required=True, type=Path)
    parser.add_argument("--feature", choices=VECTOR_ORDER,
                        help="predeclare the only input feature considered for splits")
    args = parser.parse_args(argv)
    try:
        result = fit_decisions(load_split(args.split), args.train, feature_name=args.feature)
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError, OverflowError):
        parser.error("Invalid split or declared local training exports")
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
