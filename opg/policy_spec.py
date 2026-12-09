"""Compile bounded JSON decision tables into fresh deterministic local policies."""
from __future__ import annotations

import hashlib
import json
import math
import operator

from .evaluate import LocalPolicy
from .server import validate

SPEC_VERSION = "opg.rules.v1"
MAX_SPEC_BYTES = 32768
MAX_RULES = 16
MAX_PREDICATES = 4
_ROLES = ("car", "walker")
_FIELDS = {
    **{f"{role}.{field}": (role, field) for role in _ROLES
       for field in ("x", "y", "yaw", "speed")},
    **{field: (field,) for field in ("tick", "car_goal_x", "walker_goal_y")},
}
_OPS = {"lt": operator.lt, "le": operator.le, "eq": operator.eq,
        "ge": operator.ge, "gt": operator.gt}


def _keys(value, keys, label):
    if type(value) is not dict or set(value) != keys:
        raise ValueError(f"Wrong fields in {label}")


def _number(value):
    if type(value) not in (float, int):
        raise ValueError("Expected a finite JSON number")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError("Expected a finite JSON number") from None
    if not math.isfinite(number):
        raise ValueError("Expected a finite JSON number")
    return number if number else 0.0


def _action(role, action):
    # Validate bounds using the live/evaluation contract. Preserve bounded raw
    # values; the evaluator performs its normal action normalization once.
    validate(role, action)
    return {key: _number(value) for key, value in action.items()}


def normalize_spec(spec, expected_role=None):
    """Validate and copy a spec into its canonical JSON data representation."""
    _keys(spec, {"schema", "role", "rules", "fallback"}, "policy spec")
    role = spec["role"]
    if spec["schema"] != SPEC_VERSION or role not in _ROLES:
        raise ValueError("Unsupported policy spec schema or role")
    if expected_role is not None and role != expected_role:
        raise ValueError("Policy spec role does not match")
    rules = spec["rules"]
    if type(rules) is not list or len(rules) > MAX_RULES:
        raise ValueError(f"Policy must have at most {MAX_RULES} ordered rules")
    normalized = []
    for rule in rules:
        _keys(rule, {"when", "action"}, "policy rule")
        predicates = rule["when"]
        if type(predicates) is not list or not 1 <= len(predicates) <= MAX_PREDICATES:
            raise ValueError(f"Each rule needs 1..{MAX_PREDICATES} predicates")
        terms = []
        for term in predicates:
            _keys(term, {"field", "op", "value"}, "policy predicate")
            field, op = term["field"], term["op"]
            if type(field) is not str or field not in _FIELDS or type(op) is not str or op not in _OPS:
                raise ValueError("Unknown policy field or operator")
            terms.append({"field": field, "op": op, "value": _number(term["value"])})
        normalized.append({"when": terms, "action": _action(role, rule["action"])})
    return {"schema": SPEC_VERSION, "role": role, "rules": normalized,
            "fallback": _action(role, spec["fallback"])}


def _digest(normalized):
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def spec_digest(spec):
    """Canonical spec hash: ignores JSON formatting, key order, and int/float spelling."""
    return _digest(normalize_spec(spec))


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in policy spec")
        result[key] = value
    return result


def _invalid_constant(_text):
    raise ValueError("Nonstandard JSON number in policy spec")


def load_spec(stream):
    """Read one bounded binary JSON stream and return a validated normalized spec."""
    raw = stream.read(MAX_SPEC_BYTES + 1)
    if len(raw) > MAX_SPEC_BYTES:
        raise ValueError("Policy spec exceeds 32 KiB")
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys,
                         parse_constant=_invalid_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Policy spec must be a UTF-8 JSON object") from exc
    return normalize_spec(obj)


def _read(obs, path):
    if len(path) == 1:
        return getattr(obs, path[0])
    return getattr(getattr(obs, path[0]), path[1])


def _compile_rule_table(normalized):
    """Build a reader-independent decision function and its field dependencies."""
    rules = tuple(
        (tuple((_FIELDS[term["field"]], _OPS[term["op"]], term["value"])
               for term in rule["when"]), tuple(rule["action"].items()))
        for rule in normalized["rules"]
    )
    fallback = tuple(normalized["fallback"].items())
    fields = frozenset(path for tests, _ in rules for path, _, _ in tests)

    def decide(read):
        for tests, action in rules:
            if all(compare(read(path), value) for path, compare, value in tests):
                return dict(action)
        return dict(fallback)
    return decide, fields


def compile_spec(spec, expected_role):
    """Build a content-addressed LocalPolicy without executing supplied code."""
    if expected_role not in _ROLES:
        raise ValueError("Expected role must be car or walker")
    normalized = normalize_spec(spec, expected_role)
    decide, _fields = _compile_rule_table(normalized)

    def factory(ctx):
        if ctx.role != expected_role:
            raise ValueError("Policy factory used for the wrong role")

        def act(obs):
            return decide(lambda path: _read(obs, path))

        return act

    return LocalPolicy("rules-v1:" + _digest(normalized), factory)
