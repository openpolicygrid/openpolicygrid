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

import array
import builtins as _builtins_module
import copy
import ctypes
import gc
import hashlib
import io
import json
import math
import os
import random
import re
import struct
import sys
import sysconfig
import types
import unittest
from dataclasses import asdict
from pathlib import Path

from examples.policy_sdk_v1.common import illustrative_action
from opg.engine import ROAD
from opg.evaluate import (
    RUNNER_VERSION,
    LocalPolicy,
    Observation,
    PolicyContext,
    PolicyError,
    TimingDelay,
    _at_goal,
    _cooccupied,
    _signed_clearance,
    _snapshot,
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
from opg.scenario import BACKEND, GEOMETRY, STEP_SECONDS, Pose, Scenario
from opg.scenario import SCHEMA as SCENARIO_SCHEMA
from opg.server import FALLBACK
from opg.server import validate as validate_action

_REPO = Path(__file__).resolve().parent.parent
FROZEN_COHORT_SEEDS = range(12)  # T03 freeze: seeds 0-11; never used here.
FIXTURE_SEED = 777


def _mro_of(cls):
    return type.__dict__["__mro__"].__get__(cls)


def _is_instance_of(value, cls):
    """``isinstance`` without invoking user code: identity
    membership of ``cls`` (or any of a tuple of classes) in
    the genuine MRO of ``type(value)``. Plain ``isinstance``
    can consult a spoofed ``__class__`` attribute; the MRO
    tuple cannot be overridden. Membership is by identity,
    never ``in``: tuple containment compares with ``==``,
    which dispatches to a custom metaclass's ``__eq__`` when
    the compared classes carry one — a dict key whose class
    has a counting metaclass ``__eq__`` fired during
    derivation (Sol r11)."""
    mro = _mro_of(type(value))
    if type(cls) is tuple:
        return any(candidate is entry
                   for candidate in cls for entry in mro)
    return any(cls is entry for entry in mro)


class _SnapshotRefusal(ValueError):
    """A gate input cannot be snapshotted to plain structures
    without ambiguity or executing untrusted key behaviour:
    two input keys canonicalize to the same plain key, a
    key's hash raises or changed after insertion, a key is
    nested past the canonicalization depth bound, or a key
    is not a plain scalar/tuple at all. The gate refuses the
    input as malformed; the refusal never escapes
    ``evaluate_pair`` as an exception. A ``ValueError``
    subclass so existing digest-path handlers treat it as a
    canonicalization failure."""


_MAX_KEY_DEPTH = 100


def _plain_scalar_key(key):
    """Plain form of a scalar key, or None if not scalar."""
    key_type = type(key)
    if key is None or key_type is str or key_type is int \
            or key_type is float or key_type is bool:
        return key
    if _is_instance_of(key, str):
        return str.encode(key, "utf-8", "surrogatepass") \
            .decode("utf-8", "surrogatepass")
    if _is_instance_of(key, bool):
        return bool(key)
    if _is_instance_of(key, int):
        return int.__add__(key, 0)
    if _is_instance_of(key, float):
        return float.__add__(key, 0.0)
    return None


def _plain_key(key):
    """Snapshot a dict key to a plain scalar/tuple key.

    A ``str``/``int``/``float`` subclass key can override
    ``__hash__``/``__eq__`` and make set/dict comparisons lie;
    the snapshot keeps only the exact stored content. Tuple
    keys canonicalize iteratively under a depth bound, so a
    deeply nested forged key refuses cleanly instead of
    raising ``RecursionError``. A key that is neither a
    scalar nor a tuple of scalars cannot canonicalize to a
    plain key whose hashing is override-proof, so it
    refuses the snapshot."""
    try:
        scalar = _plain_scalar_key(key)
        if scalar is not None or key is None:
            return scalar
        if not _is_instance_of(key, tuple):
            raise _SnapshotRefusal(
                f"non-scalar dict key of type {_qualname(key)}")
        # Iterative tuple rebuild: frames of
        # [tuple_value, next_index, collected_plain_elements].
        stack = [[key, 0, []]]
        while stack:
            frame = stack[-1]
            value, index, collected = frame
            if index < tuple.__len__(value):
                frame[1] += 1
                element = tuple.__getitem__(value, index)
                element_scalar = _plain_scalar_key(element)
                if element_scalar is not None or element is None:
                    collected.append(element_scalar)
                elif _is_instance_of(element, tuple):
                    if len(stack) >= _MAX_KEY_DEPTH:
                        raise _SnapshotRefusal(
                            "dict key nested past the "
                            "canonicalization depth bound")
                    stack.append([element, 0, []])
                else:
                    raise _SnapshotRefusal(
                        "non-scalar element in tuple dict key "
                        f"of type {_qualname(element)}")
                continue
            stack.pop()
            plain = tuple(collected)
            if stack:
                stack[-1][2].append(plain)
            else:
                return plain
    except _SnapshotRefusal:
        raise
    except Exception as exc:
        raise _SnapshotRefusal(
            f"dict key of type {_qualname(key)} cannot be "
            "canonicalized") from exc
    raise AssertionError("unreachable")


def _plain_snapshot(value):
    """Deep snapshot of a gate input to plain built-in structures.

    Dicts, lists, and tuples are rebuilt through base-class
    access (``dict.keys``/``dict.__getitem__``,
    ``list.__getitem__``, ``tuple.__getitem__``), so a subclass
    overriding ``items``/``get``/``__iter__``/``__getitem__``
    cannot make validation read one value while hashing reads
    another: every later read sees the stored values, in plain
    containers whose methods cannot lie. Keys snapshot to
    plain scalars for the same reason. Two input keys that
    canonicalize to the same plain key (for example a plain
    ``state_digest`` key and a ``str`` subclass key with the
    same text but a different hash, which coexist in the
    input dict) refuse the snapshot as malformed: the
    snapshot never collapses two stored entries into one
    and lets the later value win. Key handling is
    exception-safe: a key whose hash raises, or whose hash
    changed after insertion so the stored entry cannot be
    read back, refuses the snapshot instead of raising out
    of the gate. The traversal is iterative with a memo, so
    deeply nested or cyclic forged structures snapshot
    without ``RecursionError`` (a cyclic snapshot stays
    cyclic and fails downstream schema/digest checks
    cleanly). Non-container values pass through; the gate's
    exact-type checks judge them. Raises
    ``_SnapshotRefusal`` for malformed keys."""
    try:
        return _plain_snapshot_inner(value)
    except _SnapshotRefusal:
        raise
    except Exception as exc:
        raise _SnapshotRefusal(
            "gate input cannot be snapshotted to plain "
            "structures") from exc


def _plain_snapshot_inner(value):
    if not (_is_instance_of(value, dict) or _is_instance_of(value, list)
            or _is_instance_of(value, tuple)):
        return value
    memo = {}

    def new_frame(item):
        if _is_instance_of(item, dict):
            # Stored pairs through base-class items iteration,
            # never key lookup: ``dict.__getitem__`` on a
            # subclass whose stored key's hash changed after
            # insertion misses the entry and invokes the
            # subclass ``__missing__``, which can substitute
            # a presented value for the stored one (Sol r9).
            # Items iteration reads the stored pairs at C
            # level without lookup, so no subclass callback
            # (``__missing__``/``__getitem__``/``items``) runs.
            # Each stored key must still be reachable by
            # base-class containment (which never invokes
            # ``__missing__``): a key whose hash changed after
            # insertion, or whose hash raises, makes the
            # input malformed and refuses the snapshot.
            pairs = list(dict.items(item))
            for stored_key, _stored_value in pairs:
                if not dict.__contains__(item, stored_key):
                    raise _SnapshotRefusal(
                        "dict key hash changed after insertion; "
                        "stored entry is unreachable")
            container = {}
            memo[id(item)] = container
            return {"value": item, "kind": "dict", "pairs": pairs,
                    "keys": [key for key, _value in pairs],
                    "index": 0, "collected": [], "container": container}
        if _is_instance_of(item, list):
            container = []
            memo[id(item)] = container
            return {"value": item, "kind": "list",
                    "keys": list(range(list.__len__(item))),
                    "index": 0, "collected": [], "container": container}
        container = []
        memo[id(item)] = container
        return {"value": item, "kind": "tuple",
                "keys": list(range(tuple.__len__(item))),
                "index": 0, "collected": [], "container": container}

    def child_of(frame, key):
        item = frame["value"]
        if frame["kind"] == "dict":
            return frame["pairs"][frame["index"] - 1][1]
        if frame["kind"] == "list":
            return list.__getitem__(item, key)
        return tuple.__getitem__(item, key)

    def record(frame, key, child_snapshot):
        if frame["kind"] == "dict":
            frame["collected"].append((_plain_key(key), child_snapshot))
        else:
            frame["collected"].append(child_snapshot)

    stack = [new_frame(value)]
    result = None
    while stack:
        frame = stack[-1]
        if frame["index"] < len(frame["keys"]):
            key = frame["keys"][frame["index"]]
            frame["index"] += 1
            frame["pending"] = key
            child = child_of(frame, key)
            if not (_is_instance_of(child, dict)
                    or _is_instance_of(child, list)
                    or _is_instance_of(child, tuple)):
                record(frame, key, child)
            elif id(child) in memo:
                record(frame, key, memo[id(child)])
            else:
                stack.append(new_frame(child))
            continue
        stack.pop()
        if frame["kind"] == "dict":
            for plain_key, child_snapshot in frame["collected"]:
                if plain_key in frame["container"]:
                    raise _SnapshotRefusal(
                        "two input keys canonicalize to the "
                        f"same plain key {plain_key!r}")
                frame["container"][plain_key] = child_snapshot
            snapshot = frame["container"]
        elif frame["kind"] == "list":
            frame["container"].extend(frame["collected"])
            snapshot = frame["container"]
        else:
            snapshot = tuple(frame["collected"])
            memo[id(frame["value"])] = snapshot
        if stack:
            record(stack[-1], stack[-1]["pending"], snapshot)
        else:
            result = snapshot
    return result


def _canonical_json(value):
    """Canonical JSON of a plain snapshot, encoded iteratively.

    Byte-identical to ``json.dumps(value, sort_keys=True,
    separators=(",", ":"), allow_nan=False)`` for JSON-able
    inputs, but the explicit stack encodes arbitrarily deep
    structures without ``RecursionError``. Raises ``TypeError``
    for non-JSON values and ``ValueError`` for non-finite
    floats or circular references, matching ``json``."""
    snapshot = _plain_snapshot(value)
    parts = []
    seen = set()

    def scalar_text(item):
        if item is None:
            return "null"
        if item is True:
            return "true"
        if item is False:
            return "false"
        if _is_instance_of(item, str):
            plain = item if type(item) is str else str.encode(
                item, "utf-8", "surrogatepass").decode(
                    "utf-8", "surrogatepass")
            return json.dumps(plain)
        if _is_instance_of(item, bool):
            return "true" if item else "false"
        if _is_instance_of(item, int):
            return int.__repr__(item)
        if _is_instance_of(item, float):
            number = float.__add__(item, 0.0)
            if not math.isfinite(number):
                raise ValueError("Out of range float values are not "
                                 "JSON compliant")
            return float.__repr__(number)
        raise TypeError(
            f"Object of type {type(item).__name__} is not JSON "
            "serializable")

    def key_text(key):
        if type(key) is str:
            return json.dumps(key)
        if key is None:
            return '"null"'
        if key is True:
            return '"true"'
        if key is False:
            return '"false"'
        if type(key) is int:
            return json.dumps(str(key))
        if type(key) is float:
            if not math.isfinite(key):
                raise ValueError("Out of range float values are not "
                                 "JSON compliant")
            return json.dumps(float.__repr__(key))
        raise TypeError("keys must be str, int, float, bool or None, "
                        f"not {type(key).__name__}")

    if not isinstance(snapshot, (dict, list, tuple)):
        return scalar_text(snapshot)
    # Frame: [container, sorted keys or None, index]
    stack = []

    def open_container(item):
        if id(item) in seen:
            raise ValueError("Circular reference detected")
        seen.add(id(item))
        if isinstance(item, dict):
            keys = sorted(item.keys())
            parts.append("{")
            return [item, keys, 0]
        parts.append("[")
        return [item, None, 0]

    stack.append(open_container(snapshot))
    while stack:
        frame = stack[-1]
        item, keys, index = frame
        if keys is not None:
            if index >= len(keys):
                parts.append("}")
                seen.discard(id(item))
                stack.pop()
                continue
            if index:
                parts.append(",")
            key = keys[index]
            frame[2] += 1
            parts.append(key_text(key))
            parts.append(":")
            child = item[key]
        else:
            if index >= len(item):
                parts.append("]")
                seen.discard(id(item))
                stack.pop()
                continue
            if index:
                parts.append(",")
            frame[2] += 1
            child = item[index]
        if isinstance(child, (dict, list, tuple)):
            stack.append(open_container(child))
        else:
            parts.append(scalar_text(child))
    return "".join(parts)


def _digest(value):
    encoded = _canonical_json(value).encode("utf-8")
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


def _canonical_digest(value):
    """Snapshot a digest to a plain ``str``, or None.

    Only an exact ``str`` holding 64 lowercase hex characters
    is a digest. A ``str`` subclass is refused outright, however
    digest-shaped its contents: a subclass can override
    ``__eq__``/``__ne__`` and make an unequal digest compare
    equal, so subclass instances never reach a comparison.
    The returned value is a fresh plain ``str`` (encode/decode
    round-trip), so every comparison the gate performs is
    between plain strings whose equality cannot be overridden.
    """
    if type(value) is not str:
        return None
    if re.fullmatch(r"[0-9a-f]{64}", value) is None:
        return None
    return value.encode("ascii").decode("ascii")


def _is_digest(value):
    """A digest is a SHA-256 hex string; anything else (absent,
    None, empty, non-string, malformed, or a ``str`` subclass)
    is not a digest and must never compare equal to one."""
    return _canonical_digest(value) is not None


def _digests_equal(left, right):
    """Override-proof digest equality: both sides snapshot to
    plain ``str`` first; a non-digest on either side is never
    equal to anything."""
    left_plain = _canonical_digest(left)
    right_plain = _canonical_digest(right)
    return left_plain is not None and right_plain is not None \
        and left_plain == right_plain


def _str_equal(left, right):
    """Exact string equality for identity/timing labels: both
    sides must be plain ``str`` so a subclass cannot override
    the comparison."""
    return type(left) is str and type(right) is str and left == right


def _key_field_equal(left, right):
    """Pair-key field equality via canonical digests.

    Comparing the digests of the canonical JSON forms makes
    field equality override-proof: a forged field carrying a
    ``str`` subclass with lying equality serializes by its
    actual characters, so unequal fields still digest
    differently. A field that cannot be canonicalized at all
    is never equal."""
    try:
        return _digest(left) == _digest(right)
    except (ValueError, TypeError, KeyError, AttributeError,
            OverflowError):
        return False


def _identity_digest(ident):
    # Safe on forged identities: a missing, empty, non-string,
    # malformed, or subclass digest field yields None. None is
    # never an identity: the gate refuses absent digests by
    # name instead of ever letting None == None (or "" == "")
    # pass as a digest match. Digest fields are snapshotted to
    # plain str before digesting, so a subclass with lying
    # equality cannot enter the identity digest either.
    if not _is_instance_of(ident, dict):
        return None
    # Snapshot first: a dict subclass overriding get/items
    # must not present digests it does not store. A snapshot
    # refusal (colliding or unhashable keys) is not an
    # identity.
    try:
        ident = _plain_snapshot(ident)
    except _SnapshotRefusal:
        return None
    code_digest = _canonical_digest(ident.get("code_digest"))
    config_digest = _canonical_digest(ident.get("config_digest"))
    if code_digest is None or config_digest is None:
        return None
    return _digest({"code_digest": code_digest,
                    "config_digest": config_digest})


def sdk_walker_identity(radius=22.0, wait_band=8.0, label="sdk-walker"):
    """Declared identity of the genuine SDK walker adapter.

    Derived from the genuine policy object by the same
    code+behavior derivation the gate applies to executed
    counterparts, so the declared digest is exactly the digest a
    genuine execution carries. The label is a human declaration
    only and never enters the digest.
    """
    derived = _executed_counterpart_identity(
        sdk_walker_policy(radius, wait_band), "walker")
    return {"label": label,
            "code_digest": derived["code_digest"],
            "config_digest": derived["config_digest"]}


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


def _actions_digest(actions_by_tick):
    """Digest of a captured counterpart action stream, by tick.

    Returns None for a malformed stream (non-finite, unconvertible,
    or non-numeric action values) so the gate refuses cleanly
    instead of raising on forged captures.
    """
    try:
        # Snapshot first: validation and hashing must read the
        # stored actions, never an overridden items()/get().
        actions_by_tick = _plain_snapshot(actions_by_tick)
        if not isinstance(actions_by_tick, dict):
            return None
        canonical = []
        for tick, action in sorted(actions_by_tick.items()):
            if type(tick) is not int or not isinstance(action, dict):
                return None
            row = {}
            for name, value in sorted(action.items()):
                # Action values must be genuine numbers: a
                # numeric string or other float()-convertible
                # forgery is a malformed stream, not an action.
                if type(value) is not int and type(value) is not float:
                    return None
                number = float(value)
                if not math.isfinite(number):
                    return None
                row[name] = number
            canonical.append([tick, row])
        return _digest(canonical)
    except (OverflowError, ValueError, TypeError, AttributeError):
        return None


def _policy_descriptor(spec):
    """Descriptor of the counterpart policy object actually executed."""
    if isinstance(spec, LocalPolicy):
        return {"kind": "local", "name": spec.name,
                "factory": f"{spec.factory.__module__}."
                           f"{spec.factory.__qualname__}"}
    return {"kind": "builtin", "name": spec}


def builtin_counterpart_identity(role, name):
    """Executable identity for a builtin counterpart policy."""
    return identity(name, {"builtin": f"{role}:{name}"})


_TYPE_DICT_GET = type.__dict__["__dict__"].__get__
_TYPE_MRO_GET = type.__dict__["__mro__"].__get__
_TYPE_BASES_GET = type.__dict__["__bases__"].__get__
_TYPE_NAME_GET = type.__dict__["__name__"].__get__
_TYPE_MODULE_GET = type.__dict__["__module__"].__get__
_TYPE_QUALNAME_GET = type.__dict__["__qualname__"].__get__
_MODULE_DICT_GET = types.ModuleType.__dict__["__dict__"].__get__

# The interpreter's own builtins module and its dict, captured
# at import time (before any policy code runs in this
# process): identity derivation classifies a function's
# ``__builtins__`` entry against these objects by identity,
# so a policy-supplied module or dict that merely calls
# itself builtins is custom and binds in full.
_GENUINE_BUILTINS_MODULE = _builtins_module
_GENUINE_BUILTINS_DICT = _MODULE_DICT_GET(_builtins_module)


def _qualname(value):
    cls = type(value)
    module = _TYPE_MODULE_GET(cls)
    qualname = _TYPE_QUALNAME_GET(cls)
    if type(module) is str and type(qualname) is str:
        return f"{module}.{qualname}"
    name = _TYPE_NAME_GET(cls)
    return name if type(name) is str else "unknown.type"


def _sys_module(name):
    """The module registered under an exact ``str`` name in
    ``sys.modules``, read by scanning stored pairs. A dict
    lookup would hash the plain name and could invoke a
    stored ``str`` subclass key's ``__eq__`` on a hash
    match; the scan matches only exact ``str`` keys by
    C-level text equality and runs no key callback."""
    modules = sys.modules
    if not _is_instance_of(modules, dict):
        return None
    for key, module in dict.items(modules):
        if type(key) is str and key == name:
            return module
    return None


def _class_dict(cls):
    return _TYPE_DICT_GET(cls)


# Retained only so the sentinel-collision regression can
# store the exact object Sol's r15 probe stored: identity
# derivation must never compare a policy-controlled value
# against this (or any fixture sentinel) to mean "absent" —
# a policy capturing the fixture globals can store the
# identical object, so presence comes from container
# membership (``_dict_find``/``_proxy_find``), never from
# value identity.
_MISSING = object()


def _proxy_get(proxy, key, default=None):
    """Stored value for a plain ``str`` key in a mappingproxy,
    read by scanning the wrapped dict's stored pairs at C
    level. A proxy getitem lookup hashes the plain key and
    can invoke a stored ``str`` subclass key's ``__eq__``
    when its stored hash matches; the scan matches only
    exact ``str`` keys by C-level text equality and runs no
    key callback."""
    underlying = _proxy_underlying_dict(proxy)
    for stored_key, stored_value in dict.items(underlying):
        if type(stored_key) is str and stored_key == key:
            return stored_value
    return default


def _dict_get(mapping, key, default=None):
    """Stored value for a plain ``str`` key, read by scanning
    base-class items iteration. Key lookup
    (``dict.__getitem__``) on a dict subclass can invoke
    ``__missing__`` when the stored key's hash changed after
    insertion and substitute a presented value; the scan
    reads only stored pairs and runs no subclass callback.
    Only exact ``str`` keys match: a subclass key is not the
    plain name a runtime lookup by plain ``str`` is
    guaranteed to find, so it never supplies a value here."""
    for stored_key, stored_value in dict.items(mapping):
        if type(stored_key) is str and stored_key == key:
            return stored_value
    return default


def _dict_find(mapping, key):
    """``(found, stored_value)`` for a plain ``str`` key,
    read by scanning base-class items iteration like
    ``_dict_get``. Presence is container membership over
    the stored pairs, never identity of the retrieved
    value against a fixture sentinel: a policy capturing
    the fixture globals can store the identical sentinel
    object under the key, and a value-identity test then
    reads a present entry as absent (Sol r15). The scan
    matches only exact ``str`` keys by C-level text
    equality, so no stored key callback runs (a
    ``dict.__contains__`` lookup could invoke a stored
    ``str`` subclass key's ``__eq__`` on a hash match)."""
    for stored_key, stored_value in dict.items(mapping):
        if type(stored_key) is str and stored_key == key:
            return True, stored_value
    return False, None


def _proxy_find(proxy, key):
    """``(found, stored_value)`` for a plain ``str`` key in
    a mappingproxy, by stored-pair scan of the wrapped
    dict — the membership-based counterpart of
    ``_proxy_get`` for sites where a stored value identical
    to a fixture sentinel must read as present, not absent
    (Sol r15)."""
    underlying = _proxy_underlying_dict(proxy)
    for stored_key, stored_value in dict.items(underlying):
        if type(stored_key) is str and stored_key == key:
            return True, stored_value
    return False, None


def _proxy_underlying_dict(proxy):
    """The dict a ``MappingProxyType`` wraps, read at C level.

    Every public mappingproxy operation (``items``/``keys``/
    iteration/getitem/``copy``) dispatches to the wrapped
    mapping, so a dict subclass overriding ``items()``
    executes during a naive read (Sol r9). The wrapped
    mapping itself is reachable without any Python-level
    callback through ``gc.get_referents`` (the proxy's C
    traverse visits exactly its mapping), after which
    base-class ``dict.items`` reads the stored pairs.
    Raises ``_IdentityRefusal`` when the proxy does not
    wrap exactly one dict."""
    candidates = [referent for referent in gc.get_referents(proxy)
                  if _is_instance_of(referent, dict)]
    if len(candidates) != 1:
        raise _IdentityRefusal(
            "mappingproxy does not wrap exactly one dict; "
            "identity refused unread")
    return candidates[0]


class _IdentityRefusal(Exception):
    """Identity derivation cannot read raw state without
    executing policy code; the identity is refused rather
    than derived by running the policy's descriptors."""


_STDLIB_DIRS = tuple(
    os.path.realpath(path)
    for path in sysconfig.get_paths().values()
    if path and os.path.isdir(path))


def _path_in_stdlib(filename):
    if type(filename) is not str:
        return False
    if filename.startswith("<frozen"):
        return True
    if filename.startswith("<"):
        return False
    real = os.path.realpath(filename)
    return any(os.path.commonpath((real, directory)) == directory
               for directory in _STDLIB_DIRS)


def _genuine_stdlib_module(module):
    """True only for the interpreter's own loaded stdlib module:
    the object registered in ``sys.modules`` under its stored
    name, backed by a stdlib/frozen/builtin file. A module
    object built by policy code (same name, different object)
    is policy-local and binds in full."""
    if not _is_instance_of(module, types.ModuleType):
        return False
    module_dict = _MODULE_DICT_GET(module)
    name = _dict_get(module_dict, "__name__")
    if type(name) is not str or _sys_module(name) is not module:
        return False
    if name in sys.builtin_module_names:
        return True
    filename = _dict_get(module_dict, "__file__")
    return type(filename) is str and _path_in_stdlib(filename)


def _is_stdlib_function(fn):
    """True only for a genuine stdlib function: stdlib code
    whose globals dict **is** its genuine stdlib module's
    dict. A cloned function (``types.FunctionType`` over a
    copied globals dict with a policy-local lookup table) and
    a function compiled under a forged ``<frozen ...>``
    filename are policy code: their globals bind in full, so
    a separate injected table changes the digest. The
    bind-by-type shortcut for interpreter registries applies
    only inside genuine stdlib globals, where the tables are
    the interpreter build's, not the policy's."""
    filename = fn.__code__.co_filename
    if not _path_in_stdlib(filename):
        return False
    module_name = fn.__module__
    if type(module_name) is not str:
        return False
    module = _sys_module(module_name)
    if module is None or not _genuine_stdlib_module(module):
        return False
    return fn.__globals__ is _MODULE_DICT_GET(module)


def _genuine_stdlib_class(cls):
    """True only for a class that is the genuine stdlib
    module's own member under its qualified name. A project
    class exec'd under a stdlib module name is policy code
    and binds in full."""
    module_name = _TYPE_MODULE_GET(cls)
    if type(module_name) is not str:
        return False
    module = _sys_module(module_name)
    if module is None or not _genuine_stdlib_module(module):
        return False
    qualname = _TYPE_QUALNAME_GET(cls)
    if type(qualname) is not str or "<locals>" in qualname:
        return False
    parts = qualname.split(".")
    obj = _dict_get(_MODULE_DICT_GET(module), parts[0])
    for part in parts[1:]:
        if obj is None or not _is_instance_of(obj, type):
            return False
        obj = _proxy_get(_class_dict(obj), part)
    return obj is cls


_STDLIB_SET_CACHE = {"count": -1, "ids": frozenset()}


def _is_stdlib_owned_set(value):
    """True when ``value`` is an exact ``set`` stored as a
    member of a genuine stdlib module's dict (for example
    ``html._invalid_charrefs``, reached through a cloned
    stdlib function's policy-local globals). Such a set
    is interpreter runtime state under the same trust
    boundary as stdlib dicts reached from genuine stdlib
    globals: it binds by type, because its content and
    pop order are the interpreter build's, shared by
    every arm in the process, and mutating it is stdlib
    monkeypatching. A policy-created set is never a
    stdlib module member without monkeypatching a stdlib
    module dict, so policy sets still refuse when their
    pop order cannot be certified. Membership is by
    object identity over stored pairs; the id set is
    cached and rebuilt when the loaded-module count
    changes."""
    modules = list(dict.items(sys.modules))
    if _STDLIB_SET_CACHE["count"] != len(modules):
        ids = set()
        for _, module in modules:
            if not _genuine_stdlib_module(module):
                continue
            for _, member in dict.items(_MODULE_DICT_GET(module)):
                if type(member) is set:
                    ids.add(id(member))
        _STDLIB_SET_CACHE["count"] = len(modules)
        _STDLIB_SET_CACHE["ids"] = frozenset(ids)
    return id(value) in _STDLIB_SET_CACHE["ids"]


class _PyBuffer(ctypes.Structure):
    """CPython ``Py_buffer`` layout, for reading a buffer's
    data pointer through ``PyObject_GetBuffer``."""

    _fields_ = [("buf", ctypes.c_void_p),
                ("obj", ctypes.c_void_p),
                ("len", ctypes.c_ssize_t),
                ("itemsize", ctypes.c_ssize_t),
                ("readonly", ctypes.c_int),
                ("ndim", ctypes.c_int),
                ("format", ctypes.c_void_p),
                ("shape", ctypes.POINTER(ctypes.c_ssize_t)),
                ("strides", ctypes.POINTER(ctypes.c_ssize_t)),
                ("suboffsets", ctypes.POINTER(ctypes.c_ssize_t)),
                ("internal", ctypes.c_void_p)]


def _buffer_address(obj):
    """Data pointer of ``obj``'s buffer, or None. Only
    called for exact builtin exporters (bytes, bytearray,
    array) and exact memoryviews, whose buffer slots are
    C-level and execute no policy code."""
    buffer = _PyBuffer()
    # PyBUF_STRIDES | PyBUF_FORMAT: shape/strides/format
    # requested so the returned pointer is the view's
    # first element address.
    rc = ctypes.pythonapi.PyObject_GetBuffer(
        ctypes.py_object(obj), ctypes.byref(buffer), 0x1C)
    if rc != 0:
        ctypes.pythonapi.PyErr_Clear()
        return None
    try:
        return buffer.buf
    finally:
        ctypes.pythonapi.PyBuffer_Release(ctypes.byref(buffer))


def _buffer_byte_length(obj):
    """Byte length of a builtin buffer exporter through
    base-class reads (no subclass override executes), or
    None for exporters whose length cannot be read
    without running exporter code."""
    if _is_instance_of(obj, bytes):
        return bytes.__len__(obj)
    if _is_instance_of(obj, bytearray):
        return bytearray.__len__(obj)
    if _is_instance_of(obj, array.array):
        itemsize = _proxy_get(
            _class_dict(array.array), "itemsize").__get__(obj)
        return array.array.__len__(obj) * itemsize
    return None


def _memoryview_offset(value, buffer_obj):
    """Byte offset of a memoryview's first element within
    its underlying buffer. The offset is behavior: a
    write through ``view.obj[0]`` reaches an offset-0
    view and misses an offset-1 view over equal bytes
    (Sol r13B S2), yet format/shape/strides/content do
    not determine it. A contiguous view spanning the
    whole buffer necessarily starts at offset 0; any
    other view over an exact builtin exporter binds the
    offset from buffer-address arithmetic; anything else
    refuses, because establishing the offset would mean
    executing exporter code. ``suboffsets`` of ``None``
    or ``()`` both mean no suboffsets (CPython 3.12
    reports ``()`` for ordinary contiguous views), and
    the whole-buffer length comparison reads through
    base classes, so a whole-buffer view over a
    bytes/bytearray/array subclass exporter binds
    offset 0 without executing the subclass's
    ``__len__``; a sliced view over a subclass exporter
    still refuses (Sol r14)."""
    if value.suboffsets in (None, ()) and (
            value.c_contiguous or value.f_contiguous):
        byte_length = _buffer_byte_length(buffer_obj)
        if byte_length is not None and value.nbytes == byte_length:
            return 0
    if type(buffer_obj) is bytes or type(buffer_obj) is bytearray \
            or type(buffer_obj) is array.array:
        view_address = _buffer_address(value)
        buffer_address = _buffer_address(buffer_obj)
        if view_address is not None and buffer_address is not None:
            offset = view_address - buffer_address
            byte_length = _buffer_byte_length(buffer_obj)
            if 0 <= offset and (
                    byte_length is None or offset <= byte_length):
                return offset
    raise _IdentityRefusal(
        "memoryview offset cannot be established without "
        "executing exporter code; view state cannot be "
        "bound")


def _memoryview_meta(value):
    """``(meta, buffer_obj)`` binding a memoryview's full
    observable state: format, readonly, shape/strides/
    suboffsets, itemsize, content bytes, and the slice
    offset into the underlying buffer (Sol r12B, r13B).
    Attribute reads on an exact memoryview are C getsets
    over the stored view; a released view refuses."""
    try:
        buffer_obj = value.obj
        meta = {"format": value.format,
                "readonly": value.readonly,
                "itemsize": value.itemsize,
                "ndim": value.ndim,
                "shape": list(value.shape)
                if value.shape is not None else None,
                "strides": list(value.strides)
                if value.strides is not None else None,
                "suboffsets": list(value.suboffsets)
                if value.suboffsets is not None else None,
                "offset": _memoryview_offset(value, buffer_obj),
                "bytes": value.tobytes().hex()}
    except ValueError as exc:
        raise _IdentityRefusal(
            "released memoryview; view state cannot "
            "be bound") from exc
    return meta, buffer_obj


def _code_names(code):
    """Global/attribute names referenced by a code object and
    every nested code object in its constants (iterative).
    A non-exact-``str`` name (a forged code object can carry
    a ``str`` subclass in ``co_names``) refuses the
    identity: keying it into the referenced set would
    execute its ``__hash__`` during derivation."""
    names = set()
    seen = set()
    stack = [code]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        for name in current.co_names:
            if type(name) is not str:
                raise _IdentityRefusal(
                    "code object holds a non-exact-str name; "
                    "derivation would execute key callbacks")
            names.add(name)
        for const in current.co_consts:
            if type(const) is types.CodeType:
                stack.append(const)
    return names


def _new_identity_state():
    # Per-computation traversal state: ``active`` is the
    # ordered stack of object ids on the current expansion
    # path (cycle detection), ``active_depth`` maps each
    # active id to its depth index in that stack, and
    # ``memo`` holds completed canonical tokens per (object
    # id, mode). A back-edge to an active ancestor binds a
    # cycle token carrying the back-reference distance (how
    # many frames up the target sits), so graph shapes that
    # differ only in aliasing topology — a self-loop
    # ``y -> y`` versus a 2-cycle ``a -> b -> a`` — carry
    # different tokens and different identities. A frame
    # whose subtree references an ancestor above itself is
    # context-dependent: its token is not memoized, and the
    # reference propagates up until the target frame absorbs
    # it, so a memoized token never encodes a back-reference
    # distance measured in a different path context.
    # Traversal is iterative (explicit stack), so depth is
    # bounded by the reachable graph, never by the Python
    # recursion limit or an arbitrary cutoff that could hide
    # an executable change below it. Ids never enter the
    # output; iteration order is sorted everywhere, so the
    # canonical form is reproducible across computations.
    # ``ordinals`` maps each distinct non-scalar node
    # (object id, mode) to its first-encounter ordinal in
    # the deterministic traversal: a repeat occurrence of a
    # completed node binds a ``ref`` token carrying that
    # ordinal instead of the node's token again, so sharing
    # structure binds — ``[shared, shared]`` and
    # ``[[], []]`` carry different identities even though
    # their tree shapes match, because a walker branching
    # on ``graph[0] is graph[1]`` diverges on them.
    # ``structural`` caches aliasing-blind structural
    # digests used only to order set/frozenset children
    # canonically before ordinal assignment.
    return {"active": [], "active_depth": {}, "memo": {},
            "ordinals": {}, "structural": {}}


def _float_token(number):
    # Exact IEEE-754 bit pattern, never the float value:
    # ``-0.0 == 0.0`` is True, so a value token let a
    # temporary sign-of-zero swap compare equal in the
    # live fingerprint (and a float-subclass token built
    # by adding ``0.0`` erased the sign outright), while
    # ``math.copysign`` distinguishes the two (Sol r12).
    # Bit patterns also distinguish NaN payloads.
    return {"f64": struct.pack(">d", number).hex()}


def _scalar_token(value):
    """Canonical token for exact scalars, or None."""
    if value is None:
        return {"none": True}
    value_type = type(value)
    if value_type is bool:
        return {"bool": value}
    if value_type is int:
        return {"int": value} if abs(value) < 2 ** 63 \
            else {"bigint": int.__repr__(value)}
    if value_type is float:
        return {"float": _float_token(value)}
    if value_type is str:
        return {"str": value}
    if value_type is bytes:
        return {"bytes": bytes.hex(value)}
    if value_type is complex:
        return {"complex": [_float_token(value.real),
                            _float_token(value.imag)]}
    return None


_MODULE_METADATA = frozenset({
    "__builtins__", "__cached__", "__doc__", "__file__",
    "__loader__", "__name__", "__package__", "__path__",
    "__spec__"})


def _raw_instance_dict(value):
    """The instance ``__dict__`` read without executing policy
    code, as ``(dict_or_None, present)``.

    The genuine ``getset_descriptor`` for ``__dict__`` is
    called directly, bypassing any ``__getattribute__``
    override. If a class in the MRO replaces ``__dict__``
    with a user descriptor (for example a property), raw
    state cannot be read without running that descriptor, so
    derivation refuses instead of executing it."""
    for klass in _mro_of(type(value)):
        class_dict = _class_dict(klass)
        found, entry = _proxy_find(class_dict, "__dict__")
        if not found:
            continue
        if type(entry) is not types.GetSetDescriptorType:
            raise _IdentityRefusal(
                "user __dict__ descriptor on "
                f"{_qualname(value)}")
        try:
            instance_dict = entry.__get__(value)
        except Exception as exc:
            raise _IdentityRefusal(
                f"unreadable __dict__ on {_qualname(value)}") from exc
        if instance_dict is None:
            return None, False
        if type(instance_dict) is types.MappingProxyType:
            # Return the wrapped dict itself: rebuilding a
            # plain dict would hash every stored key and
            # could execute a ``str`` subclass key's
            # ``__hash__`` during derivation. Consumers read
            # it through base-class items iteration.
            return _proxy_underlying_dict(instance_dict), True
        if not _is_instance_of(instance_dict, dict):
            raise _IdentityRefusal(
                f"non-dict __dict__ on {_qualname(value)}")
        return instance_dict, True
    return None, False


def _raw_slots(value):
    """``(qualified_name, value_or_None, is_set)`` per slot,
    discovered from the member descriptors stored in each
    MRO class dict and read through those genuine
    descriptors, never through attribute lookup (a subclass
    property shadowing the slot name is not invoked).

    Discovery reads the descriptors themselves, not the
    ``__slots__`` attribute: reassigning ``Cls.__slots__``
    after class creation leaves the live ``rate``
    descriptor in the class dict, and a declaration-driven
    scan skipped the slot entirely (Sol r12). A member
    descriptor counts as a slot of the class whose dict
    stores it only when its ``__objclass__`` is that
    class, so a foreign descriptor copied into a class
    dict is not read here (it binds through the type
    form). Private slots appear under their mangled
    descriptor name, which is the name policy code uses
    through the descriptor."""
    found = []
    for klass in _mro_of(type(value)):
        for name, entry in dict.items(
                _proxy_underlying_dict(_class_dict(klass))):
            if type(name) is not str:
                continue
            if type(entry) is not types.MemberDescriptorType:
                continue
            if entry.__objclass__ is not klass:
                continue
            if name in ("__dict__", "__weakref__"):
                continue
            qualified = f"{_TYPE_QUALNAME_GET(klass)}.{name}"
            try:
                found.append((qualified, entry.__get__(value), True))
            except AttributeError:
                found.append((qualified, None, False))
            except Exception as exc:
                if _genuine_stdlib_class(klass):
                    # A C member descriptor whose read fails
                    # for a non-unset reason binds through
                    # the descriptor path's error token
                    # instead; refusing here would reject
                    # genuine stdlib objects whose state the
                    # descriptor path already binds soundly.
                    continue
                raise _IdentityRefusal(
                    f"unreadable slot {name} on "
                    f"{_qualname(value)}") from exc
    return found


# Getset descriptors whose C getter is a pure stored-value
# read that cannot dispatch to Python code, keyed by
# (module, qualname, attribute) of the genuine stdlib class
# owning the descriptor. Member descriptors need no entry:
# they read a C struct member directly and cannot dispatch.
# Every other getset is refused unread: a C getter may
# delegate to Python-level attributes of stored sub-objects
# (``io.TextIOWrapper.name`` reads ``buffer.name``, which a
# ``BytesIO`` subclass can define as a counting property),
# so reading it would execute policy code during identity
# derivation. Refusing the identity is the sound outcome:
# the gate rejects the arm instead of deriving an identity
# by running the policy's descriptors.
_SAFE_GETSETS = frozenset({
    ("re", "Pattern", "groupindex"),
    ("re", "Match", "lastindex"),
    ("re", "Match", "lastgroup"),
    ("re", "Match", "regs"),
    ("datetime", "date", "year"),
    ("datetime", "date", "month"),
    ("datetime", "date", "day"),
    ("datetime", "time", "hour"),
    ("datetime", "time", "minute"),
    ("datetime", "time", "second"),
    ("datetime", "time", "microsecond"),
    ("datetime", "time", "tzinfo"),
    ("datetime", "time", "fold"),
    ("datetime", "datetime", "hour"),
    ("datetime", "datetime", "minute"),
    ("datetime", "datetime", "second"),
    ("datetime", "datetime", "microsecond"),
    ("datetime", "datetime", "tzinfo"),
    ("datetime", "datetime", "fold"),
    ("builtins", "BaseException", "args"),
    ("builtins", "BaseException", "__traceback__"),
    ("builtins", "BaseException", "__context__"),
    ("builtins", "BaseException", "__cause__"),
    ("builtins", "cell", "cell_contents"),
})

# Getsets whose value is fully determined by state bound
# through member descriptors on the same object (a
# property's ``__isabstractmethod__`` derives from its
# ``fget``/``fset``/``fdel``, all bound). These bind an
# unread marker instead of being read: their getters read
# attributes of the stored callables and could dispatch to
# Python code on a callable instance.
_DERIVED_GETSETS = frozenset({
    ("builtins", "property", "__isabstractmethod__"),
    ("builtins", "classmethod", "__isabstractmethod__"),
    ("builtins", "staticmethod", "__isabstractmethod__"),
})


def _raw_descriptors(value, slot_names):
    """``(name, value_or_None, error_qualname_or_None)`` for
    C-level descriptors on the type (for example
    ``re.Pattern.pattern`` or a property's ``fget``), read
    by calling the genuine descriptor directly. Member
    descriptors are pure C storage reads and are always
    read. Getset descriptors are read only when allowlisted
    as pure stored-value reads on a genuine stdlib class;
    a derived getset binds an unread marker, and any other
    getset raises ``_IdentityRefusal`` unread, because its
    C getter may transitively execute Python code (for
    example ``io.TextIOWrapper.name`` delegating to a
    ``BytesIO`` subclass property). Python-level descriptors
    (properties defined on the policy's own classes) are
    never invoked here: they bind through the type form, by
    their getter code."""
    found = []
    seen = set()
    for klass in _mro_of(type(value)):
        for name, entry in dict.items(
                _proxy_underlying_dict(_class_dict(klass))):
            if type(name) is not str or name in seen:
                continue
            seen.add(name)
            if name in ("__dict__", "__weakref__", "__class__") \
                    or name in slot_names:
                continue
            if type(entry) is types.MemberDescriptorType:
                try:
                    found.append((name, entry.__get__(value), None))
                except Exception as exc:
                    found.append((name, None, _qualname(exc)))
                continue
            if type(entry) is not types.GetSetDescriptorType:
                continue
            module = _TYPE_MODULE_GET(klass)
            qualname = _TYPE_QUALNAME_GET(klass)
            key = (module, qualname, name) \
                if type(module) is str and type(qualname) is str \
                else None
            if key is not None and key in _DERIVED_GETSETS \
                    and _genuine_stdlib_class(klass):
                found.append(
                    (name, {"derived_descriptor_unread": name}, None))
                continue
            if key is None or key not in _SAFE_GETSETS \
                    or not _genuine_stdlib_class(klass):
                raise _IdentityRefusal(
                    f"getset descriptor {name} on "
                    f"{_qualname(value)} may execute policy "
                    "code; identity refused unread")
            try:
                found.append((name, entry.__get__(value), None))
            except Exception as exc:
                found.append((name, None, _qualname(exc)))
    return found


def _safe_c_repr(value):
    """Address-normalized repr, only when ``__repr__`` is a
    C-level descriptor (interpreter types whose state has no
    other readable form) and no Python-defined class sits
    between the value's type and the C repr's owner: a C
    repr receiving a Python subclass instance may dispatch
    to subclass attributes, so that case refuses the
    identity instead of calling repr. A Python ``__repr__``
    is policy code: it binds through the type form and is
    never called during derivation."""
    intervening_python = False
    for klass in _mro_of(type(value)):
        class_dict = _class_dict(klass)
        found, entry = _proxy_find(class_dict, "__repr__")
        if not found:
            if not _genuine_stdlib_class(klass):
                intervening_python = True
            continue
        if type(entry) is not types.WrapperDescriptorType \
                and type(entry) is not types.MethodDescriptorType:
            return None
        if intervening_python and klass is not object:
            # A non-default C repr receiving a Python subclass
            # instance may read subclass attributes; the
            # default object repr reads only the type name
            # and address and cannot dispatch.
            raise _IdentityRefusal(
                "C repr on a Python subclass instance of "
                f"{_qualname(value)} may execute policy code")
        try:
            raw = repr(value)
        except Exception:
            return "<repr_error>"
        if type(raw) is not str:
            return "<repr_error>"
        return re.sub(r"0x[0-9a-fA-F]+", "0xADDR", raw)
    return None


def _container_state_children(value):
    """``(children, state_meta)`` binding a container or
    scalar subclass instance's raw ``__dict__``/``__slots__``
    state. A list subclass instance carrying ``.rate`` (or a
    dict subclass carrying lookup state its ``__missing__``
    reads) behaves differently from a same-items instance
    with different state, so the type form and stored items
    alone do not determine behavior (Sol r11). State is
    read through genuine descriptors only, exactly as for
    general objects."""
    children = []
    state_meta = {"has_dict": False, "slot_keys": []}
    instance_dict, has_dict = _raw_instance_dict(value)
    if has_dict:
        state_meta["has_dict"] = True
        children.append(("value", instance_dict, "normal"))
    for qualified, slot_value, is_set in _raw_slots(value):
        state_meta["slot_keys"].append(qualified)
        children.append(("value", slot_value, "normal") if is_set
                        else ("token", {"unset": True}))
    return children, state_meta


def _object_children(value, mode):
    """Children + meta for a general object, or an immediate
    token. Raises ``_IdentityRefusal`` when raw state cannot
    be read without executing policy code."""
    cls = type(value)
    if mode == "stdlib" and _genuine_stdlib_class(cls):
        return ("token", {"runtime_state": _qualname(value)})
    children = [("value", cls, "normal")]
    meta = {"has_dict": False, "slot_keys": [], "descriptor_keys": [],
            "repr": None}
    instance_dict, has_dict = _raw_instance_dict(value)
    if has_dict:
        meta["has_dict"] = True
        children.append(("value", instance_dict, "normal"))
    slots = _raw_slots(value)
    slot_names = {qualified.rsplit(".", 1)[-1]
                  for qualified, _, _ in slots}
    for qualified, slot_value, is_set in slots:
        meta["slot_keys"].append(qualified)
        children.append(("value", slot_value, "normal") if is_set
                        else ("token", {"unset": True}))
    descriptors = _raw_descriptors(value, slot_names)
    for name, descriptor_value, error in descriptors:
        meta["descriptor_keys"].append(name)
        children.append(
            ("token", {"descriptor_error": error}) if error
            else ("value", descriptor_value, "normal"))
    if not has_dict and not slots and not descriptors:
        meta["repr"] = _safe_c_repr(value)
    return ("frame", children, meta)


def _builtins_entry_dict(entry, role):
    """The exact dict a builtins entry (globals entry or a
    function's captured builtins) resolves names through,
    or ``_IdentityRefusal``. A module resolves through its
    dict; an exact dict through itself; anything else can
    invoke lookup behavior stored pairs do not determine."""
    if _is_instance_of(entry, types.ModuleType):
        module_dict = _MODULE_DICT_GET(entry)
        if type(module_dict) is not dict:
            raise _IdentityRefusal(
                f"{role} builtins module dict is not an exact "
                "dict; name resolution cannot be bound "
                "without executing lookup behavior")
        return module_dict
    if type(entry) is dict:
        return entry
    raise _IdentityRefusal(
        f"{role} builtins is neither the genuine builtins, "
        "an exact dict, nor a module with an exact dict; "
        "name resolution cannot be bound without executing "
        "lookup behavior")


def _classify_builtins(globals_dict, fn=None):
    """Classify the builtins a function actually resolves
    names through, without executing policy code, as
    ``(kind, value, shape)``: ``("genuine", genuine
    builtins module)``, ``("dict", entry)`` for an exact
    ``dict``, or ``("module", entry)`` for a policy module
    whose dict is an exact ``dict``. ``shape`` is the
    globals entry's observable form — ``"module"``,
    ``"dict"``, or ``"absent"``: the genuine module and
    ``vars(builtins)`` resolve names through the
    identical captured dict, yet
    ``type(globals()["__builtins__"])`` distinguishes
    them at runtime, so the entry shape binds alongside
    the resolved names (Sol r13B S5).

    The resolution source at execution is the function's
    **captured** builtins (``fn.__builtins__``, fixed at
    function creation), not whatever the globals mapping's
    ``__builtins__`` entry holds now: replacing the entry
    after creation left execution resolving through the
    captured dict while the gate hashed the replacement
    (Sol r12). When a present entry's dict and the
    captured dict are not the identical object, bare-name
    resolution (captured) and dynamic ``globals()``
    access (entry) diverge, so the identity refuses
    instead of binding one and executing the other. An
    **absent** entry is its own observable state, not a
    module entry waiting to be inserted: deleting the
    entry after function creation leaves it absent
    through execution (function calls never re-insert
    it; only ``exec`` of module code populates a bare
    namespace, before that code runs), and a policy can
    observe the absence through ``globals()``. Bare-name
    resolution still executes through the captured dict,
    so an absent entry classifies by its captured dict
    (genuine, custom dict, or custom module) with shape
    ``"absent"`` bound distinctly from both present
    shapes (Sol r14). Presence is key membership over the
    stored pairs (``_dict_find``), never identity of the
    retrieved value against a fixture sentinel: a policy
    capturing the fixture globals stored the sentinel
    itself under ``__builtins__`` and read as absent while
    execution observed the entry present (Sol r15). A
    present entry of any other shape refuses through
    ``_builtins_entry_dict``."""
    found, entry = _dict_find(globals_dict, "__builtins__")
    captured_entry = fn.__builtins__ if fn is not None else None
    captured_dict = _builtins_entry_dict(
        captured_entry, "captured") if fn is not None else None
    if not found:
        if captured_dict is None or captured_dict is \
                _GENUINE_BUILTINS_DICT:
            return ("genuine", _GENUINE_BUILTINS_MODULE,
                    "absent")
        if _is_instance_of(captured_entry, types.ModuleType):
            return ("module", captured_entry, "absent")
        return ("dict", captured_entry, "absent")
    entry_dict = _builtins_entry_dict(entry, "globals")
    if captured_dict is not None and captured_dict is not entry_dict:
        raise _IdentityRefusal(
            "captured builtins diverge from the globals "
            "__builtins__ entry; name resolution cannot "
            "be bound to one source")
    shape = "module" if _is_instance_of(
        entry, types.ModuleType) else "dict"
    if entry_dict is _GENUINE_BUILTINS_DICT:
        return ("genuine", _GENUINE_BUILTINS_MODULE, shape)
    if _is_instance_of(entry, types.ModuleType):
        return ("module", entry, shape)
    return ("dict", entry, shape)


def _builtins_children(globals_dict, referenced, stored_keys,
                       full_globals, child_mode, fn=None):
    """Child specs + meta binding name resolution through
    the function's captured builtins (``_classify_builtins``
    refuses when the captured dict and the globals entry
    diverge). A referenced name absent from the globals
    mapping resolves through builtins at runtime, so
    resolution must be part of identity: a custom
    ``__builtins__`` dict supplying ``RATE`` admitted
    different rates under one identity (Sol r11). For the
    genuine builtins, each referenced name the globals do
    not store binds its genuine builtins value (scanned
    from stored pairs, exact ``str`` keys only) in
    **canonical sorted-name order**: binding in dict
    insertion order made removing and reinserting the
    identical ``abs`` object change the identity of the
    same walker (Sol r12). Code reaching the globals
    mapping dynamically binds the genuine builtins module
    node instead, whose members bind in full. A custom
    exact dict binds as a node; a custom module binds as
    a node in ``builtins`` mode, so metadata names bare
    resolution can return (``__doc__``) bind as ordinary
    members. Returns ``(children, meta)``."""
    kind, entry, shape = _classify_builtins(globals_dict, fn)
    children = []
    names = []
    if kind == "genuine" and not full_globals:
        selected = [(key, value)
                    for key, value
                    in dict.items(_GENUINE_BUILTINS_DICT)
                    if type(key) is str and key in referenced
                    and key not in stored_keys]
        for key, value in sorted(selected, key=lambda pair: pair[0]):
            names.append(key)
            children.append(("value", value, child_mode))
    elif kind == "module" or full_globals:
        # A module node bound as the resolution source:
        # ``builtins`` mode binds metadata members too,
        # because bare-name resolution can return any of
        # them (Sol r12).
        children.append(("value", entry, "builtins"))
    else:
        children.append(("value", entry, child_mode))
    return children, {"builtins_kind": kind,
                      "builtins_shape": shape,
                      "builtins_names": names}


def _make_frame(value, mode):
    """Classify one graph node: ``("token", token)`` for an
    immediate canonical token, or ``("frame", children,
    meta)`` to expand iteratively. Child specs are
    ``("value", child, mode)`` or ``("token", token)``."""
    if type(value) is types.CodeType:
        # Name tuples enter digest structures as dict keys
        # and JSON strings; a forged code object carrying a
        # ``str`` subclass name would execute its
        # ``__hash__`` when keyed, so non-exact names
        # refuse the identity unread.
        for name_tuple in (value.co_names, value.co_varnames,
                           value.co_freevars, value.co_cellvars):
            for name in name_tuple:
                if type(name) is not str:
                    raise _IdentityRefusal(
                        "code object holds a non-exact-str "
                        "name; derivation would execute key "
                        "callbacks")
        children = [("value", const, mode) for const in value.co_consts]
        # Every behavior-bearing code field binds: bytecode,
        # constants (children), names, variable layout,
        # argument counts, flags, the zero-cost exception
        # table (handler ranges/targets/depths — changing
        # exception handling while preserving bytecode
        # preserved identity without it, Sol r12B), the
        # line table (traceback line numbers are
        # observable behavior), stack size, and local
        # count. Filename, name, qualified name, and first
        # line number are labels a spoof can copy and stay
        # excluded.
        meta = {"bytecode": value.co_code.hex(),
                "names": list(value.co_names),
                "varnames": list(value.co_varnames),
                "freevars": list(value.co_freevars),
                "cellvars": list(value.co_cellvars),
                "argcount": value.co_argcount,
                "posonlyargcount": value.co_posonlyargcount,
                "kwonlyargcount": value.co_kwonlyargcount,
                "flags": value.co_flags,
                "exceptiontable": value.co_exceptiontable.hex(),
                "linetable": value.co_linetable.hex(),
                "stacksize": value.co_stacksize,
                "nlocals": value.co_nlocals}
        return ("frame", children, meta)
    if type(value) is types.FunctionType:
        genuine = _is_stdlib_function(value)
        child_mode = "stdlib" if genuine else "normal"
        code = value.__code__
        children = [("value", code, child_mode)]
        closure_vars = []
        cells = value.__closure__ or ()
        for var, cell in zip(code.co_freevars, cells):
            closure_vars.append(var)
            try:
                contents = cell.cell_contents
            except ValueError:
                children.append(("token", {"empty_cell": True}))
            else:
                children.append(("value", contents, child_mode))
        children.append(("value", value.__defaults__, child_mode))
        children.append(("value", value.__kwdefaults__, child_mode))
        global_names = []
        globals_dict = value.__globals__
        # The globals mapping itself must be an exact
        # ``dict``: a dict subclass can supply a referenced
        # name through ``__missing__`` (or another lookup
        # override) that its stored pairs do not hold, so
        # stored-pair binding alone cannot determine what
        # a runtime lookup reads (Sol r11). Refusing the
        # identity is the sound outcome; every genuine
        # module globals mapping is an exact dict.
        if type(globals_dict) is not dict:
            raise _IdentityRefusal(
                "globals mapping is not an exact dict; lookup "
                "behavior cannot be bound without executing it")
        # Stored globals through base-class items iteration,
        # never key lookup. A stored key that is not an
        # exact ``str`` (a ``str`` subclass, an int, any
        # other object) refuses the identity outright:
        # whether a runtime lookup by a plain name would
        # find it — or be hijacked by it through a crafted
        # hash/equality pair — cannot be determined without
        # executing the key's ``__hash__``/``__eq__``, and
        # derivation never executes policy callbacks.
        # Referenced globals bind in stored-pair order, so
        # the globals mapping's insertion order (observable
        # through ``globals()`` iteration) is part of
        # identity, and ordinals are assigned in that order.
        referenced = _code_names(code)
        stored_keys = set()
        for stored_key, stored_value in dict.items(globals_dict):
            if type(stored_key) is not str:
                raise _IdentityRefusal(
                    "globals mapping holds a non-exact-str key; "
                    "runtime reachability cannot be determined "
                    "without executing key callbacks")
            stored_keys.add(stored_key)
            if stored_key in referenced:
                global_names.append(stored_key)
                children.append(("value", stored_value, child_mode))
        # Code that reaches the globals mapping dynamically
        # (``globals()``/``vars()``/``locals()``/``eval``/
        # ``exec``, or a ``__globals__`` attribute read) can
        # observe unreferenced entries and their order, so
        # every stored pair binds in stored order.
        full_globals = bool(referenced & {
            "globals", "vars", "locals", "eval", "exec",
            "__globals__"})
        # Name resolution through ``__builtins__`` binds
        # with the globals: a referenced name the globals
        # do not store resolves there at runtime.
        builtins_children, builtins_meta = _builtins_children(
            globals_dict, referenced, stored_keys, full_globals,
            child_mode, fn=value)
        children += builtins_children
        full_pairs = 0
        if full_globals:
            for stored_key, stored_value in dict.items(globals_dict):
                children.append(("value", stored_key, child_mode))
                if stored_key == "__builtins__":
                    children.append(
                        ("token", {"builtins_ref":
                                   builtins_meta["builtins_kind"],
                                   "builtins_shape":
                                   builtins_meta["builtins_shape"]}))
                else:
                    children.append(
                        ("value", stored_value, child_mode))
                full_pairs += 1
            if builtins_meta["builtins_shape"] == "absent":
                # No stored pair carries the entry, so the
                # absent shape binds as an explicit
                # full-globals token pair: dynamic access
                # observes the missing entry itself, and
                # the token distinguishes absence from a
                # present module/dict entry inside the
                # full-globals digest, not only through
                # the pair count (Sol r14).
                children.append(
                    ("value", "__builtins__", child_mode))
                children.append(
                    ("token", {"builtins_ref":
                               builtins_meta["builtins_kind"],
                               "builtins_shape": "absent"}))
                full_pairs += 1
        meta = {"closure_vars": closure_vars,
                "global_names": global_names,
                "builtins_kind": builtins_meta["builtins_kind"],
                "builtins_shape": builtins_meta["builtins_shape"],
                "builtins_names": builtins_meta["builtins_names"],
                "n_builtins": len(builtins_children),
                "full_globals_pairs": full_pairs}
        return ("frame", children, meta)
    if type(value) is types.MethodType:
        return ("frame",
                [("value", value.__func__, mode),
                 ("value", value.__self__, mode)], {})
    if type(value) is types.BuiltinFunctionType:
        name = f"{value.__module__}.{value.__qualname__}"
        self_obj = value.__self__
        if _is_instance_of(self_obj, types.ModuleType):
            return ("token", {"builtin": name})
        if _is_instance_of(self_obj, type):
            return ("token", {"builtin": name,
                              "self_type": _qualname(self_obj)})
        return ("frame", [("value", self_obj, mode)],
                {"builtin_name": name})
    if type(value) is types.MethodWrapperType:
        return ("frame", [("value", value.__self__, mode)],
                {"wrapper_name": value.__name__})
    if type(value) is types.MethodDescriptorType \
            or type(value) is types.WrapperDescriptorType \
            or type(value) is types.ClassMethodDescriptorType:
        return ("token", {"builtin_descriptor":
                          f"{_qualname(value.__objclass__)}."
                          f"{value.__name__}"})
    if type(value) is types.GetSetDescriptorType \
            or type(value) is types.MemberDescriptorType:
        # Descriptor objects bind by owner and name: the
        # __objclass__/__name__ reads on an exact descriptor
        # object return stored C pointers and cannot
        # dispatch. Reading the descriptor's own getsets
        # (__doc__ and friends) is neither needed nor safe
        # as a general rule.
        kind = "getset" if type(value) is types.GetSetDescriptorType \
            else "member"
        return ("token", {"descriptor": {
            "kind": kind,
            "owner": _qualname(value.__objclass__),
            "name": value.__name__}})
    if type(value) is types.MappingProxyType:
        # Bind the proxied mapping's stored pairs without
        # executing the wrapped mapping's Python-level
        # overrides: every public mappingproxy read
        # dispatches to the wrapped mapping (a dict subclass
        # ``items()`` override ran under ``value.items()``,
        # Sol r9), so the wrapped dict is reached at C level
        # via ``gc.get_referents`` and read through
        # base-class items iteration. A wrapped dict
        # subclass binds its type form as well, because
        # runtime proxy lookups dispatch to its overrides.
        underlying = _proxy_underlying_dict(value)
        # The wrapped dict binds as a graph node, not as a
        # bare pair list: ``[D, proxy(D)]`` and
        # ``[D, proxy(D.copy())]`` carry the same pairs but
        # different aliasing — a walker writing through
        # ``D`` and reading through the proxy distinguishes
        # them (Sol r11). Binding the backing node gives it
        # a first-encounter ordinal, so the proxy over the
        # aliased dict binds a ref to that ordinal while
        # the proxy over a copy binds the copy's own node.
        # The dict node binds stored pairs, subclass type
        # form, and subclass instance state.
        return ("frame", [("value", underlying, mode)],
                {"mappingproxy": True})
    if type(value) is memoryview:
        # A memoryview's behavior is more than its bytes:
        # ``readonly`` decides whether writes through the
        # view succeed, shape/strides/itemsize decide
        # indexing, and the slice offset decides which
        # buffer bytes the view reaches (Sol r12B, r13B).
        # The underlying buffer object binds as a child
        # node, so aliasing between the view and a
        # separately reachable buffer object binds too.
        meta, buffer_obj = _memoryview_meta(value)
        return ("frame", [("value", buffer_obj, mode)],
                {"memoryview": meta})
    if _genuine_stdlib_class(type(value)) \
            and _TYPE_MODULE_GET(type(value)) == "_decimal" \
            and _TYPE_QUALNAME_GET(type(value)) == "Decimal":
        # Decimal state (coefficient/exponent) has no raw
        # storage form: its real/imag getsets return self/0
        # and would bind every Decimal identically. The C
        # repr is a pure formatting of the stored value.
        return ("token", {"decimal": _safe_c_repr(value)})
    if _is_instance_of(value, types.ModuleType):
        module_dict = _MODULE_DICT_GET(value)
        member_mode = "stdlib" if _genuine_stdlib_module(value) \
            else "normal"
        # Members bind in stored-pair order (the module
        # dict's insertion order is observable through
        # ``vars(module)`` iteration), with ordinals
        # assigned in that order. A non-exact key in a
        # policy module's dict refuses the identity (its
        # attribute reachability cannot be determined
        # without executing key callbacks); genuine
        # stdlib module dicts keep the trust-boundary
        # filter.
        # Metadata members: ``__doc__`` is content a walker
        # can read (attribute or bare-name resolution) and
        # binds as an ordinary member. In ``builtins`` mode
        # — this module is a function's resolution source —
        # every metadata name binds, because bare-name
        # resolution can return any of them: filtering
        # ``__doc__`` let two custom builtins modules
        # supplying different ``__doc__`` rates share an
        # identity (Sol r12). Outside builtins mode the
        # remaining metadata names are location/loader
        # labels (``__file__``, ``__spec__``, ``__loader__``,
        # ``__cached__``, ``__package__``, ``__path__``,
        # ``__builtins__``), excluded like module/qualname
        # label strings; a function's own bare-name reads
        # of them resolve through its stored globals pairs,
        # which bind directly.
        excluded = frozenset() if mode == "builtins" \
            else _MODULE_METADATA - {"__doc__"}
        member_pairs = []
        for key, member_value in dict.items(module_dict):
            if type(key) is not str:
                if member_mode == "stdlib":
                    continue
                raise _IdentityRefusal(
                    "policy module dict holds a non-exact-str "
                    "key; attribute reachability cannot be "
                    "determined without executing key callbacks")
            if key not in excluded:
                member_pairs.append((key, member_value))
        member_keys = [key for key, _ in member_pairs]
        # ``__name__`` binds by membership, not by a
        # None-default read: an absent ``__name__``
        # raises AttributeError at runtime while a stored
        # None returns None, so the two states bind
        # distinctly (Sol r15 sentinel audit).
        name_found, module_name = _dict_find(module_dict,
                                             "__name__")
        children = [("value", module_name, "normal")
                    if name_found
                    else ("token", {"absent": "__name__"})]
        children += [("value", member_value, member_mode)
                     for _, member_value in member_pairs]
        return ("frame", children, {"member_keys": member_keys})
    if _is_instance_of(value, type):
        class_dict = _class_dict(value)
        member_mode = "stdlib" if _genuine_stdlib_class(value) \
            else "normal"
        # Members bind in stored-pair order (class-dict
        # insertion order is observable through
        # ``vars(cls)`` iteration), read from the wrapped
        # dict's stored pairs without key lookup. A
        # non-exact key in a policy class dict refuses
        # the identity, as with policy module dicts.
        member_pairs = []
        for key, member_value in dict.items(
                _proxy_underlying_dict(class_dict)):
            if type(key) is not str:
                if member_mode == "stdlib":
                    continue
                raise _IdentityRefusal(
                    "policy class dict holds a non-exact-str "
                    "key; attribute reachability cannot be "
                    "determined without executing key callbacks")
            if key not in ("__dict__", "__weakref__"):
                member_pairs.append((key, member_value))
        member_keys = [key for key, _ in member_pairs]
        bases = _TYPE_BASES_GET(value)
        children = [("value", base, "normal") for base in bases]
        children.append(("value", type(value), "normal"))
        children += [("value", member_value, member_mode)
                     for _, member_value in member_pairs]
        meta = {"module": _TYPE_MODULE_GET(value),
                "qualname": _TYPE_QUALNAME_GET(value),
                "n_bases": len(bases), "member_keys": member_keys}
        return ("frame", children, meta)
    if _is_instance_of(value, dict):
        if mode == "stdlib" and type(value) is dict:
            return ("token", {"runtime_state": "builtins.dict"})
        child_mode = "normal" if mode == "stdlib" else mode
        # Stored pairs through base-class items iteration:
        # reading by key lookup would hash each key and could
        # execute a policy ``__hash__`` during derivation.
        pairs = list(dict.items(value))
        children = []
        type_child = type(value) is not dict
        state_children = []
        state_meta = None
        if type_child:
            children.append(("value", type(value), "normal"))
            # A dict subclass instance's raw state can drive
            # its overrides (``__missing__`` reading
            # ``self.rate``), so it binds with the type form.
            state_children, state_meta = \
                _container_state_children(value)
            children += state_children
        for key, item in pairs:
            children.append(("value", key, child_mode))
            children.append(("value", item, child_mode))
        return ("frame", children,
                {"type_child": type_child, "n_pairs": len(pairs),
                 "n_state": len(state_children),
                 "state_meta": state_meta})
    if _is_instance_of(value, (list, tuple)):
        is_list = _is_instance_of(value, list)
        exact = list if is_list else tuple
        getitem = list.__getitem__ if is_list else tuple.__getitem__
        length = list.__len__(value) if is_list \
            else tuple.__len__(value)
        children = []
        type_child = type(value) is not exact
        state_children = []
        state_meta = None
        if type_child:
            children.append(("value", type(value), "normal"))
            state_children, state_meta = \
                _container_state_children(value)
            children += state_children
        children += [("value", getitem(value, index), mode)
                     for index in range(length)]
        return ("frame", children, {"type_child": type_child,
                                    "is_list": is_list,
                                    "n_state": len(state_children),
                                    "state_meta": state_meta})
    if _is_instance_of(value, (set, frozenset)):
        is_set = _is_instance_of(value, set)
        if is_set and mode == "stdlib" and type(value) is set:
            return ("token", {"runtime_state": "builtins.set"})
        if is_set:
            # ``set.pop()`` order is observable behavior
            # the members and iteration permutation do not
            # determine: ``{1, 2}`` after popping and
            # reinserting ``1`` still iterates ``[1, 2]``
            # but pops ``2`` next. The pop sequence is a
            # rotation of iteration order set by the
            # table's internal finger, which no
            # non-mutating read exposes — ``set.copy()``
            # resets it (verified: the copy pops
            # ``[1, 2]`` where the original pops
            # ``[2, 1]``). The finger and table size are
            # history, not current content: a singleton
            # reached through ``{1, 2}`` → pop → remove →
            # add pops differently from a fresh ``{1}``
            # once the policy transiently adds a second
            # element, and an emptied set's table state
            # likewise shapes later pop order (Sol r13B
            # S1). No mutable set's future pop order can
            # be certified without mutating it, so the
            # identity refuses every mutable set rather
            # than binding an uncertified order.
            # Frozensets have no ``pop`` and bind normally.
            # A set owned by a genuine stdlib module
            # (``html._invalid_charrefs`` reached through
            # cloned stdlib globals) is interpreter
            # runtime state under the stdlib trust
            # boundary and binds by type: stdlib code
            # reads its membership, the object is the
            # interpreter build's shared state across
            # arms, and popping or mutating it is
            # monkeypatching interpreter state — outside
            # the trust boundary, like the stdlib dicts
            # and caches that bind by type.
            if _is_stdlib_owned_set(value):
                return ("token", {"runtime_state": "builtins.set"})
            raise _IdentityRefusal(
                "mutable set: pop order and table history "
                "cannot be certified without mutating "
                "the set")
        iterator = frozenset.__iter__(value)
        elements = [("value", item, mode) for item in iterator]
        children = []
        type_child = type(value) is not (set if is_set else frozenset)
        state_children = []
        state_meta = None
        if type_child:
            children.append(("value", type(value), "normal"))
            state_children, state_meta = \
                _container_state_children(value)
            children += state_children
        children += elements
        return ("frame", children, {"type_child": type_child,
                                    "is_set": is_set,
                                    "n_state": len(state_children),
                                    "state_meta": state_meta,
                                    "n_items": len(elements)})
    if _is_instance_of(value, array.array):
        # Payload reads go through base-class descriptors
        # directly: ``value.typecode`` dispatched to a
        # subclass ``typecode`` property during derivation
        # (Sol r12). The genuine getset reads the stored
        # typecode; ``array.array.tobytes`` is the base
        # method descriptor on the stored buffer.
        typecode_get = _proxy_get(
            _class_dict(array.array), "typecode").__get__
        payload = {"typecode": typecode_get(value),
                   "bytes": array.array.tobytes(value).hex()}
        if type(value) is array.array:
            return ("token", {"array": payload})
        state_children, state_meta = _container_state_children(value)
        return ("frame",
                [("value", type(value), "normal")] + state_children,
                {"subclass_kind": "array_subclass", "payload": payload,
                 "state_meta": state_meta})
    if _is_instance_of(value, bytearray):
        # ``bytes(value)`` dispatched to a subclass
        # ``__bytes__`` override (148 calls during one
        # gate derivation, Sol r12). A base-class slice
        # read returns an exact ``bytearray`` copy of the
        # stored bytes without dispatching to any
        # override.
        payload = memoryview(
            bytearray.__getitem__(value, slice(None))).tobytes().hex()
        if type(value) is bytearray:
            return ("token", {"bytearray": payload})
        state_children, state_meta = _container_state_children(value)
        return ("frame",
                [("value", type(value), "normal")] + state_children,
                {"subclass_kind": "bytearray_subclass",
                 "payload": payload, "state_meta": state_meta})
    if _is_instance_of(value, (int, float, str, bytes, complex)):
        if _is_instance_of(value, bool):
            kind, payload = "bool_subclass", bool(value)
        elif _is_instance_of(value, int):
            exact = int.__add__(value, 0)
            kind = "int_subclass"
            payload = exact if abs(exact) < 2 ** 63 \
                else {"bigint": int.__repr__(exact)}
        elif _is_instance_of(value, float):
            kind = "float_subclass"
            # ``float.__float__`` returns an exact float
            # with the stored bit pattern; adding ``0.0``
            # erased the sign of ``-0.0`` (Sol r12).
            payload = _float_token(float.__float__(value))
        elif _is_instance_of(value, str):
            kind = "str_subclass"
            payload = str.encode(value, "utf-8", "surrogatepass") \
                .decode("utf-8", "surrogatepass")
        elif _is_instance_of(value, bytes):
            # Base-class slice read, as for bytearray:
            # ``bytes(value)`` can dispatch to a subclass
            # ``__bytes__`` override (Sol r12).
            kind = "bytes_subclass"
            payload = bytes.hex(
                bytes.__getitem__(value, slice(None)))
        else:
            real_get = complex.__dict__["real"].__get__
            imag_get = complex.__dict__["imag"].__get__
            kind = "complex_subclass"
            payload = [_float_token(real_get(value)),
                       _float_token(imag_get(value))]
        # A scalar subclass instance can carry instance
        # state (``__dict__``/``__slots__``) that its
        # ``__hash__``/``__eq__`` reads, so two keys with
        # the same stored text and type can still behave
        # differently as dict keys. Bind that raw state
        # alongside the type form and stored content; it
        # is read through genuine descriptors only.
        state_children, state_meta = _container_state_children(value)
        children = [("value", type(value), "normal")] + state_children
        return ("frame", children,
                {"subclass_kind": kind, "payload": payload,
                 "state_meta": state_meta})
    return _object_children(value, mode)


def _combine_frame(value, meta, results):
    """Canonical token for one expanded frame. Children enter
    by digest, so tokens stay shallow at every graph depth."""
    digests = [_digest(result) for result in results]
    if type(value) is types.CodeType:
        return {"code": _digest({**meta, "consts": digests})}
    if type(value) is types.FunctionType:
        closure_vars = meta["closure_vars"]
        global_names = meta["global_names"]
        closure = {var: digests[1 + index]
                   for index, var in enumerate(closure_vars)}
        # Globals enter as stored-order pairs, never a
        # name-keyed dict: the pair sequence binds both
        # insertion order and each value's ref ordinal
        # (its alias target), so sorting or keying them
        # away would let distinct aliasing topologies
        # collide.
        globals_pairs = [
            [name, digests[3 + len(closure_vars) + index]]
            for index, name in enumerate(global_names)]
        builtins_offset = 3 + len(closure_vars) + len(global_names)
        body = {
            "code": digests[0], "closure": closure,
            "defaults": digests[1 + len(closure_vars)],
            "kwdefaults": digests[2 + len(closure_vars)],
            "globals": globals_pairs,
            "builtins": {
                "kind": meta.get("builtins_kind"),
                "shape": meta.get("builtins_shape"),
                "names": meta.get("builtins_names", []),
                "digests": digests[builtins_offset:
                                   builtins_offset
                                   + meta.get("n_builtins", 0)]}}
        if meta.get("full_globals_pairs"):
            offset = builtins_offset + meta.get("n_builtins", 0)
            body["globals_full"] = _digest({"pairs": [
                [digests[offset + 2 * index],
                 digests[offset + 2 * index + 1]]
                for index in range(meta["full_globals_pairs"])]})
        return {"function": _digest(body)}
    if type(value) is types.MethodType:
        return {"method": {"func": digests[0], "self": digests[1]}}
    if type(value) is types.BuiltinFunctionType:
        return {"builtin": meta["builtin_name"], "self": digests[0]}
    if type(value) is types.MethodWrapperType:
        return {"method_wrapper": {"name": meta["wrapper_name"],
                                   "self": digests[0]}}
    if _is_instance_of(value, types.ModuleType):
        return {"module": {
            "name": digests[0],
            "members": [[key, digests[1 + index]]
                        for index, key
                        in enumerate(meta["member_keys"])]}}
    if _is_instance_of(value, type):
        n_bases = meta["n_bases"]
        return {"type": {
            "module": meta["module"] if type(meta["module"]) is str
            else {"non_str": _qualname(meta["module"])},
            "qualname": meta["qualname"]
            if type(meta["qualname"]) is str
            else {"non_str": _qualname(meta["qualname"])},
            "bases": digests[:n_bases],
            "metaclass": digests[n_bases],
            "members": [[key, digests[n_bases + 1 + index]]
                        for index, key
                        in enumerate(meta["member_keys"])]}}
    if type(value) is types.MappingProxyType:
        # The single child is the wrapped dict node: its
        # digest binds stored pairs in stored order plus
        # the backing dict's alias ordinal (a ref when the
        # dict was already encountered, its own node token
        # otherwise), so a proxy over an aliased dict and
        # a proxy over an equal copy differ (Sol r11).
        return {"mappingproxy": {"backing": digests[0]}}
    if type(value) is memoryview:
        return {"memoryview": {**meta["memoryview"],
                               "obj": digests[0]}}
    if _is_instance_of(value, dict):
        offset = (1 if meta["type_child"] else 0) \
            + meta.get("n_state", 0)
        pairs = [[digests[offset + 2 * index],
                  digests[offset + 2 * index + 1]]
                 for index in range(meta["n_pairs"])]
        body = {"pairs": pairs}
        if meta["type_child"]:
            body["type"] = digests[0]
            body["state"] = {"meta": meta.get("state_meta"),
                             "digests": digests[1:offset]}
        return {"dict": body}
    if _is_instance_of(value, (list, tuple)):
        offset = (1 if meta["type_child"] else 0) \
            + meta.get("n_state", 0)
        body = {"items": digests[offset:]}
        if meta["type_child"]:
            body["type"] = digests[0]
            body["state"] = {"meta": meta.get("state_meta"),
                             "digests": digests[1:offset]}
        return {"list" if meta["is_list"] else "tuple": body}
    if _is_instance_of(value, (set, frozenset)):
        offset = (1 if meta["type_child"] else 0) \
            + meta.get("n_state", 0)
        items = digests[offset:]
        if "iteration_order" in meta:
            # Aliasing mode: children traversed in canonical
            # (structural-digest) order with ordinals
            # assigned in that order, and the iteration
            # permutation binds separately. Item digests
            # stay in canonical traversal order — sorting
            # them here would erase which canonical position
            # carries a ref to an outside node.
            body = {"items": items,
                    "iteration_order": meta["iteration_order"]}
        else:
            body = {"items": sorted(items)}
        if meta["type_child"]:
            body["type"] = digests[0]
            body["state"] = {"meta": meta.get("state_meta"),
                             "digests": digests[1:offset]}
        return {"set" if meta["is_set"] else "frozenset": body}
    if "subclass_kind" in meta:
        body = {"type": digests[0], "value": meta["payload"]}
        if len(digests) > 1:
            body["state"] = {"meta": meta.get("state_meta"),
                             "digests": digests[1:]}
        return {meta["subclass_kind"]: body}
    index = 1
    dict_digest = None
    if meta["has_dict"]:
        dict_digest = digests[index]
        index += 1
    slots = {}
    for key in meta["slot_keys"]:
        slots[key] = digests[index]
        index += 1
    descriptors = {}
    for key in meta["descriptor_keys"]:
        descriptors[key] = digests[index]
        index += 1
    return {"object": {"type": digests[0], "dict": dict_digest,
                       "slots": slots, "descriptors": descriptors,
                       "repr": meta["repr"]}}


def _structural_digest(value, mode, state):
    """Aliasing-blind structural digest of one node, used
    only to order set/frozenset children canonically before
    ordinal assignment (set iteration order depends on
    id-based hashes and is not reproducible across
    instantiations). Computed with a fresh aliasing-blind
    traversal and cached per (object id, mode)."""
    scalar = _scalar_token(value)
    if scalar is not None:
        return _digest(scalar)
    cache_key = (id(value), mode)
    cache = state["structural"]
    if cache_key not in cache:
        cache[cache_key] = _digest(_canonical_value(
            value, _new_identity_state(), mode, _aliasing=False))
    return cache[cache_key]


def _ordered_children(made, state, aliasing):
    """Child specs of one frame in traversal order. Set and
    frozenset element children traverse in canonical order
    (structural digest, stable by iteration position) in
    aliasing mode, so ordinal assignment is canonical and
    never depends on set iteration order; the iteration
    permutation itself — each iterated element's canonical
    rank — is recorded on the frame meta and binds in the
    set token, because iteration order is observable
    behavior (``next(iter(G))``) and a switch that rebuilds
    the set in the other order while retargeting an
    outside reference must change the identity (Sol r11).
    Every other frame keeps its generated order (list/dict
    order is observable behavior, module/class members are
    already in stored order)."""
    children = made[1]
    if not aliasing or "is_set" not in made[2]:
        return children
    offset = (1 if made[2]["type_child"] else 0) \
        + made[2].get("n_state", 0)
    head = children[:offset]
    elements = children[offset:]
    structural = [_structural_digest(spec[1], spec[2], state)
                  for spec in elements]
    order = sorted(range(len(elements)),
                   key=lambda index: (structural[index], index))
    ranks = [0] * len(elements)
    for position, index in enumerate(order):
        ranks[index] = position
    made[2]["iteration_order"] = ranks
    return head + [elements[index] for index in order]


def _canonical_value(value, _state=None, _mode="normal",
                     _aliasing=True):
    """Canonical token of a code/closure/global value.

    The reachable executable graph binds in full, iteratively
    (explicit stack; no recursion limit, no depth cap):
    functions by code+closure+globals digest, code objects
    by bytecode/constants/names, containers element-wise via
    base-class access, modules by **all** member values
    (a self-referential module binds its members at the
    first expansion; a back-edge binds a cycle token
    carrying its back-reference distance and the target's
    first-encounter ordinal, and a repeat occurrence of a
    completed node binds a ``ref`` token carrying that
    ordinal instead of the node's token again, so sharing
    structure binds in full — ``[shared, shared]`` versus
    ``[[], []]``, a self-loop versus a longer cycle, and
    every other aliasing topology that a walker branching
    on identity can distinguish carry different
    identities; dict pairs bind in stored order with
    ordinals assigned in stored-pair order, so insertion
    order and each ref's alias target bind together; a
    mapping proxy binds its wrapped dict as a node, so
    ``[D, proxy(D)]`` differs from ``[D, proxy(D.copy())]``;
    frozenset members traverse
    in canonical structural order with ordinals assigned
    in that order and the iteration permutation binds
    separately, so ``frozenset([1, 9])`` differs from
    ``frozenset([9, 1])``; every mutable set refuses,
    because its future ``pop()`` order depends on table
    history no non-mutating read exposes (``set.copy()``
    resets the pop finger, Sol r12, r13B);
    container
    subclass instances bind raw instance state with the
    type form; and exact scalars take ordinals as
    well, so ``[x, x]`` differs from ``[x, y]`` for
    distinct-but-equal floats),
    classes by every member (methods, property getters by
    their ``fget``/``fset``/``fdel`` code, descriptors, and
    plain class attributes), callable and general objects
    by their type form plus raw instance state
    (``__dict__``/``__slots__``/C descriptors read through
    genuine descriptors only — member descriptors (pure C
    storage reads) and allowlisted pure getsets are read,
    any other getset refuses unread because its C getter
    may delegate to Python attributes of stored sub-objects
    (``io.TextIOWrapper.name`` reading a ``BytesIO``
    subclass property), so derivation never invokes a user
    property, ``__getattribute__``, or ``__repr__``; state
    that cannot be read without executing policy code
    raises ``_IdentityRefusal``). Children enter
    tokens by digest, so token depth is constant at any
    graph depth. Scalar and container subclasses bind their
    type form plus exact stored content. One trust boundary
    applies: values reached from **genuine** stdlib code
    (globals that are the interpreter module's own dict)
    bind dict/object runtime state by type, so interpreter
    registries and caches cannot destabilize the digest;
    cloned stdlib functions with policy-local globals bind
    their tables in full. Cycles terminate on every path,
    including stdlib sequences."""
    if _state is None:
        _state = _new_identity_state()
    memo = _state["memo"]
    active = _state["active"]
    active_depth = _state["active_depth"]
    ordinals = _state["ordinals"]
    scalar = _scalar_token(value)
    if scalar is not None:
        if _aliasing:
            # Scalars bind identity too: two distinct but
            # equal floats (or ints, strings, bytes) are
            # distinguishable by ``is``, so a repeat
            # occurrence of one scalar object binds a ref
            # to its first-encounter ordinal exactly like
            # a container repeat. Without this, ``[x, x]``
            # and ``[x, y]`` collided (Sol r10).
            scalar_key = (id(value), _mode)
            if scalar_key in ordinals:
                return {"ref": ordinals[scalar_key]}
            ordinals[scalar_key] = len(ordinals)
        return scalar
    key = (id(value), _mode)
    if _aliasing and key in ordinals:
        return {"ref": ordinals[key]}
    if not _aliasing and key in memo:
        return memo[key]
    if id(value) in active_depth:
        # Re-entrant call on an ancestor (shared state across
        # nested derivations): the back-reference distance is
        # measured from the current path top.
        return {"cycle": {"up": len(active) - 1
                          - active_depth[id(value)],
                          "type": _qualname(value)}}
    made = _make_frame(value, _mode)
    if made[0] == "token":
        if _aliasing:
            ordinals[key] = len(ordinals)
        else:
            memo[key] = made[1]
        return made[1]
    if _aliasing:
        ordinals[key] = len(ordinals)
    base_depth = len(active)
    stack = [{"value": value, "mode": _mode,
              "children": _ordered_children(made, _state, _aliasing),
              "meta": made[2], "results": [], "index": 0,
              "depth": base_depth, "escape": None}]
    active.append(id(value))
    active_depth[id(value)] = base_depth
    while stack:
        frame = stack[-1]
        if frame["index"] < len(frame["children"]):
            spec = frame["children"][frame["index"]]
            frame["index"] += 1
            if spec[0] == "token":
                frame["results"].append(spec[1])
                continue
            _, child, child_mode = spec
            child_key = (id(child), child_mode)
            child_scalar = _scalar_token(child)
            if child_scalar is not None:
                if _aliasing:
                    if child_key in ordinals:
                        frame["results"].append(
                            {"ref": ordinals[child_key]})
                    else:
                        ordinals[child_key] = len(ordinals)
                        frame["results"].append(child_scalar)
                else:
                    frame["results"].append(child_scalar)
                continue
            if id(child) in active_depth:
                target_depth = active_depth[id(child)]
                cycle = {"up": frame["depth"] - target_depth,
                         "type": _qualname(child)}
                if _aliasing:
                    ancestor = stack[target_depth - base_depth]
                    ancestor_key = (id(child), ancestor["mode"])
                    if ancestor_key in ordinals:
                        cycle["ref"] = ordinals[ancestor_key]
                frame["results"].append({"cycle": cycle})
                if frame["escape"] is None \
                        or target_depth < frame["escape"]:
                    frame["escape"] = target_depth
                continue
            if _aliasing and child_key in ordinals:
                # A repeat occurrence of a completed node
                # binds a reference to its first-encounter
                # ordinal, not its token again: sharing
                # structure is part of identity, so
                # ``[shared, shared]`` differs from
                # ``[[], []]`` even though every subtree
                # token matches.
                frame["results"].append({"ref": ordinals[child_key]})
                continue
            if not _aliasing and child_key in memo:
                frame["results"].append(memo[child_key])
                continue
            made_child = _make_frame(child, child_mode)
            if made_child[0] == "token":
                if _aliasing:
                    ordinals[child_key] = len(ordinals)
                else:
                    memo[child_key] = made_child[1]
                frame["results"].append(made_child[1])
                continue
            if _aliasing:
                ordinals[child_key] = len(ordinals)
            child_depth = len(active)
            active.append(id(child))
            active_depth[id(child)] = child_depth
            stack.append({"value": child, "mode": child_mode,
                          "children": _ordered_children(
                              made_child, _state, _aliasing),
                          "meta": made_child[2], "results": [],
                          "index": 0, "depth": child_depth,
                          "escape": None})
            continue
        token = _combine_frame(frame["value"], frame["meta"],
                               frame["results"])
        escape = frame["escape"]
        if not _aliasing and (escape is None
                              or escape >= frame["depth"]):
            # Every back-reference in this subtree targets a
            # node inside it: the token is path-independent
            # and safe to memoize.
            memo[(id(frame["value"]), frame["mode"])] = token
        active.pop()
        del active_depth[id(frame["value"])]
        stack.pop()
        if stack:
            parent = stack[-1]
            parent["results"].append(token)
            if escape is not None and escape < frame["depth"]:
                if parent["escape"] is None \
                        or escape < parent["escape"]:
                    parent["escape"] = escape
        else:
            return token
    raise AssertionError("unreachable")


def _code_digest(code, _state=None):
    """Digest of a code object: bytecode, constants, names,
    exception table, line table, and layout.

    Module and qualified-name strings are deliberately excluded:
    they are labels a spoof can copy. What binds is what the
    code does — its bytecode, constants (nested code objects
    recursively), referenced names, variable layout, argument
    counts, flags, the zero-cost exception table (handler
    ranges, targets, and depths), the line table (traceback
    line numbers), stack size, and local count.
    """
    return _canonical_value(code, _state)["code"]


def _function_digest(fn, _state=None):
    """Digest of a function: code, closure values, and globals.

    Closure cells bind by value (adapter configuration such as
    radius/wait_band), globals named by the code **or any
    nested code object** bind by recursive digest, and name
    resolution through ``__builtins__`` binds with them (the
    globals mapping must be an exact dict; genuine builtins
    bind each referenced name the globals do not store, a
    custom exact dict/module binds as a node), so the SDK
    walker's call into ``illustrative_action`` — referenced
    from the nested ``act`` closure, not the factory's own
    ``co_names`` — binds the SDK code it actually runs. A
    factory rebuilt with a swapped ``illustrative_action``
    global therefore carries a different digest even though
    its bytecode is unchanged. Traversal is **iterative**
    and not depth-capped: the reachable graph binds in
    full, with cycle detection on object ids, so a global
    read only by a helper several calls deep (factory → act
    → helper → leaf) still changes the digest, a 600-deep
    container derives without ``RecursionError``, and a
    self-referential container terminates on every path.
    Modules bind every member value, classes bind every
    member including property getters by their code, and
    objects bind type form plus raw state read without
    executing policy code. Genuine stdlib functions bind
    their own code and executable globals the same way, but
    dict/object values reached from genuine stdlib globals
    are interpreter runtime state (registries, caches) and
    bind by type, keeping the digest stable across runs;
    cloned stdlib functions with policy-local globals bind
    their lookup tables in full. A callable that is not a
    plain function (a callable instance used as a factory)
    binds by its canonical form — type form (``__call__``
    code) plus instance state. Returns ``None`` when raw
    state cannot be read without executing policy code:
    the identity is refused, never derived by running the
    policy's descriptors.
    """
    try:
        canonical = _canonical_value(fn, _state)
    except _IdentityRefusal:
        return None
    if isinstance(canonical, dict) and set(canonical) == {"function"}:
        return canonical["function"]
    return _digest({"callable": canonical})


def _probe_observations():
    """Fixed probe set for behavior identity: car approaches,
    stops, and passes while the walker waits, steps off, and
    crosses. Tick 0 is probed at car speed 0 as well as in
    motion — the scenario start itself is a tick-0, speed-0
    observation, and a policy that differs only there (the
    first real action) must still carry a different behavior
    digest. Deterministic; no scenario seed is consumed."""
    probes = []
    for tick, car_x, car_speed in ((0, -20.0, 0.0), (0, -14.0, 0.0),
                                   (0, -12.0, 0.0), (0, -8.0, 0.0),
                                   (0, -20.0, 2.0), (0, -14.0, 2.0),
                                   (0, -12.0, 2.0),
                                   (1, -8.0, 4.0), (2, -4.0, 0.0),
                                   (3, -2.0, 1.0), (4, 0.0, 2.0),
                                   (5, 3.0, 3.0), (6, 8.0, 3.0)):
        probes.append(Observation(
            tick, Pose(car_x, -1.8, 0.0, car_speed),
            Pose(0.0, -6.0, math.pi / 2, 0.0), 10.0, 5.0))
    for tick, car_x, car_speed, walker_y, walker_speed in (
            (7, -4.0, 0.0, -4.5, 0.0), (8, -8.0, 5.0, -4.5, 0.0),
            (9, -12.0, 0.0, -2.0, 1.5), (10, 3.0, 3.0, 0.0, 1.5),
            (11, -2.0, 1.0, 3.0, 1.5), (12, 8.0, 3.0, 4.5, 1.5)):
        probes.append(Observation(
            tick, Pose(car_x, -1.8, 0.0, car_speed),
            Pose(0.0, walker_y, math.pi / 2, walker_speed), 10.0, 5.0))
    return probes


def _instantiate_for_probe(spec, role, seed):
    """Instantiate a policy factory exactly as the evaluator
    does (same per-role seed derivation). Returns
    ``(act, None)`` or ``(None, factory_error_digest)``:
    factory failure is part of identity."""
    seed_key = f"opg.reactive.local.v1:{seed}:{role}".encode("ascii")
    probe_seed = int.from_bytes(hashlib.sha256(seed_key).digest()[:8],
                                "big")
    try:
        return spec.factory(PolicyContext(role, probe_seed)), None
    except Exception as exc:  # factory failure is part of identity
        return None, _digest({"factory_error": type(exc).__name__})


def _probe_act_digest(act):
    """Digest of a produced policy's outputs on fixed probes.

    A constant-output callable carries a different behavior
    digest from any responsive policy, whatever names it
    copies. The behavior digest is defense in depth behind
    the code digest: it covers only the probed inputs
    (including tick 0 at car speed 0), so a difference
    confined to unprobed inputs is caught by the fully
    recursive code digest, not by probing.
    """
    outputs = []
    for obs in _probe_observations():
        try:
            action = act(obs)
        except Exception as exc:
            outputs.append({"error": type(exc).__name__})
            continue
        if not isinstance(action, dict):
            outputs.append({"invalid": type(action).__name__})
            continue
        row = {}
        for field, value in sorted(action.items()):
            if _is_finite_number(value):
                row[field] = float(value)
            else:
                row[field] = {"nonfinite_or_invalid": repr(value)[:80]}
        outputs.append(row)
    try:
        return _digest(outputs)
    except (ValueError, TypeError):
        return _digest({"uncanonicalizable_outputs": True})


def _behavior_digest(spec, role, seed):
    act, error_digest = _instantiate_for_probe(spec, role, seed)
    if error_digest is not None:
        return error_digest
    return _probe_act_digest(act)


def _fp_digest(structure):
    """Fast digest of a plain fingerprint structure (all
    leaves are plain scalars/tokens by construction, so
    the C JSON encoder is safe and no snapshot is
    needed)."""
    return hashlib.sha256(json.dumps(
        structure, sort_keys=True, separators=(",", ":"),
        allow_nan=False).encode("utf-8")).hexdigest()


def _cached_genuine(cache, kind, obj, check):
    key = (kind, id(obj))
    if key not in cache:
        cache[key] = check(obj)
    return cache[key]


def _fp_ref(seen, value):
    """Ref token for a repeat occurrence in one fingerprint
    computation, or ``None`` on first occurrence (which
    registers the value's ordinal). ``seen`` maps object
    id to first-encounter ordinal, so a repeat binds
    *which* earlier node it aliases — a bare ``seen``
    marker cannot distinguish ``[x, y, x]`` from
    ``[x, y, y]``, and a restored alias switch between
    counterpart invocations went unpoisoned (Sol r10)."""
    vid = id(value)
    if vid in seen:
        return {"ref": seen[vid]}
    seen[vid] = len(seen)
    return None


def _fingerprint_state(value, seen, cache, mode):
    """Fingerprint of a container subclass instance's raw
    ``__dict__``/``__slots__`` state (``.rate`` on a list
    subclass is behavior the items alone do not determine,
    Sol r11), read through genuine descriptors only."""
    instance_dict, has_dict = _raw_instance_dict(value)
    meta = {"has_dict": has_dict, "slot_keys": []}
    items = []
    if has_dict:
        items.append(_fingerprint_value(instance_dict, seen, cache,
                                        mode))
    for qualified, slot_value, is_set in _raw_slots(value):
        meta["slot_keys"].append(qualified)
        items.append(_fingerprint_value(slot_value, seen, cache,
                                        mode)
                     if is_set else {"unset": True})
    return {"meta": meta, "items": items}


def _fp_structural_digest(value, cache, mode):
    """Aliasing-blind structural digest for canonical set
    member ordering in fingerprints, cached per (object
    id, mode) in the fingerprint cache."""
    scalar = _scalar_token(value)
    if scalar is not None:
        return _digest(scalar)
    key = ("fp_structural", id(value), mode)
    if key not in cache:
        cache[key] = _digest(_canonical_value(
            value, _new_identity_state(), mode, _aliasing=False))
    return cache[key]


def _fingerprint_value(value, seen, cache, mode="normal"):
    """Identity-relevant fingerprint of one reachable value.

    Binds code and configuration state that must stay fixed
    while the counterpart executes: scalars by value and
    identity (a repeat occurrence binds a ref ordinal, so
    distinct-but-equal floats stay distinguishable),
    containers and objects by full canonical form with
    dict pairs in stored order, frozenset members in
    canonical order with the iteration permutation bound
    separately (mutable sets refuse), proxy backing
    dicts as nodes, and
    container subclass state bound, functions by code plus
    their referenced globals and closure contents
    (recursively), policy modules and classes by their
    member fingerprints in stored order. The genuine
    stdlib trust boundary matches canonical identity:
    genuine stdlib modules/classes and runtime state
    reached from genuine stdlib globals bind by name/type,
    so interpreter registries and caches cannot destabilize
    the fingerprint. A change across the counterpart's own
    invocation is its state evolution; ``execute_arm``
    re-baselines after each invocation and treats only
    between-invocation changes as identity divergence."""
    scalar = _scalar_token(value)
    if scalar is not None:
        ref = _fp_ref(seen, value)
        return ref if ref is not None else scalar
    if type(value) is types.FunctionType:
        return _fingerprint_function(value, seen, cache)
    if type(value) is types.MethodType:
        return {"method": {
            "func": _fingerprint_function(value.__func__, seen, cache),
            "self": _fingerprint_value(value.__self__, seen, cache,
                                       mode)}}
    if type(value) is types.BuiltinFunctionType:
        # Mirror canonical identity: a bound builtin's
        # receiver is behavior (``{"speed": 0.25}.get``
        # versus ``{"speed": 0.75}.get``). Binding the
        # name alone let a between-invocation receiver
        # swap pass the live check unchanged (Sol r12).
        name = f"{value.__module__}.{value.__qualname__}"
        self_obj = value.__self__
        if _is_instance_of(self_obj, types.ModuleType):
            return {"builtin": name}
        if _is_instance_of(self_obj, type):
            return {"builtin": name,
                    "self_type": _qualname(self_obj)}
        return {"builtin": name,
                "self": _fingerprint_value(self_obj, seen, cache,
                                           mode)}
    if type(value) is types.MethodWrapperType:
        return {"method_wrapper": {
            "name": value.__name__,
            "self": _fingerprint_value(value.__self__, seen, cache,
                                       mode)}}
    if _is_instance_of(value, types.ModuleType):
        if _cached_genuine(cache, "stdlib_module", value,
                           _genuine_stdlib_module):
            return {"stdlib_module":
                    _dict_get(_MODULE_DICT_GET(value), "__name__")}
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        module_dict = _MODULE_DICT_GET(value)
        # Mirror canonical identity: ``__doc__`` binds as
        # an ordinary member, and in ``builtins`` mode
        # every metadata name binds because bare-name
        # resolution can return any of them (Sol r12).
        excluded = frozenset() if mode == "builtins" \
            else _MODULE_METADATA - {"__doc__"}
        members = []
        for key, member in dict.items(module_dict):
            if type(key) is not str:
                raise _IdentityRefusal(
                    "policy module dict holds a non-exact-str "
                    "key; attribute reachability cannot be "
                    "determined without executing key callbacks")
            if key not in excluded:
                members.append(
                    [key, _fingerprint_value(member, seen, cache)])
        # Membership, not a None-default read: absent
        # ``__name__`` (AttributeError at runtime) binds
        # distinctly from a stored None (Sol r15 audit).
        name_found, name = _dict_find(module_dict, "__name__")
        return {"module": name if type(name) is str
                else {"non_str": _qualname(name)}
                if name_found else {"absent": "__name__"},
                "members": members}
    if _is_instance_of(value, type):
        if _cached_genuine(cache, "stdlib_class", value,
                           _genuine_stdlib_class):
            return {"stdlib_class": _qualname(value)}
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        members = []
        for key, member in dict.items(
                _proxy_underlying_dict(_class_dict(value))):
            if type(key) is not str:
                raise _IdentityRefusal(
                    "policy class dict holds a non-exact-str "
                    "key; attribute reachability cannot be "
                    "determined without executing key callbacks")
            if key not in ("__dict__", "__weakref__"):
                members.append(
                    [key, _fingerprint_value(member, seen, cache)])
        return {"class": _qualname(value), "members": members}
    if type(value) is types.CodeType:
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        if id(value) not in cache:
            cache[id(value)] = _code_digest(value)
        return {"code": cache[id(value)]}
    if type(value) is types.MappingProxyType:
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        # The wrapped dict fingerprints as a node, so its
        # alias ordinal binds: a proxy over an aliased dict
        # and a proxy over an equal copy differ (Sol r11).
        underlying = _proxy_underlying_dict(value)
        return {"mappingproxy": {"backing": _fingerprint_value(
            underlying, seen, cache, mode)}}
    if type(value) is memoryview:
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        # Mirror canonical identity: format, readonly,
        # shape/strides/suboffsets, itemsize, slice
        # offset, content bytes, and the underlying
        # buffer object as a node (Sol r12B, r13B).
        meta, buffer_obj = _memoryview_meta(value)
        return {"memoryview": {**meta, "obj": _fingerprint_value(
            buffer_obj, seen, cache, mode)}}
    if _is_instance_of(value, dict):
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        if mode == "stdlib" and type(value) is dict:
            return {"runtime_state": "builtins.dict"}
        body = {}
        if type(value) is not dict:
            body["type"] = _fingerprint_value(type(value), seen, cache)
            body["state"] = _fingerprint_state(value, seen, cache,
                                               mode)
        body["pairs"] = _fingerprint_pairs(value, seen, cache, mode)
        return {"dict": body}
    if _is_instance_of(value, (list, tuple)):
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        is_list = _is_instance_of(value, list)
        getitem = list.__getitem__ if is_list else tuple.__getitem__
        length = list.__len__(value) if is_list \
            else tuple.__len__(value)
        body = {}
        if type(value) is not (list if is_list else tuple):
            body["type"] = _fingerprint_value(type(value), seen, cache)
            body["state"] = _fingerprint_state(value, seen, cache,
                                               mode)
        body["items"] = [_fingerprint_value(getitem(value, index),
                                            seen, cache, mode)
                         for index in range(length)]
        return {"list" if is_list else "tuple": body}
    if _is_instance_of(value, (set, frozenset)):
        is_set = _is_instance_of(value, set)
        if is_set and mode == "stdlib" and type(value) is set:
            return {"runtime_state": "builtins.set"}
        if is_set:
            # Mirror canonical identity: no mutable
            # set's future ``pop()`` order can be
            # certified without mutating it — the pop
            # finger and table size are history a
            # singleton or emptied set still carries
            # (Sol r12, r13B S1) — so the fingerprint
            # refuses; a stdlib-owned set binds by type
            # under the stdlib trust boundary.
            if _is_stdlib_owned_set(value):
                return {"runtime_state": "builtins.set"}
            raise _IdentityRefusal(
                "mutable set: pop order and table history "
                "cannot be certified without mutating "
                "the set")
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        iterator = frozenset.__iter__(value)
        elements = list(iterator)
        # Canonical member order first (structural digest,
        # stable by iteration position): ref ordinals are
        # assigned in canonical order, never in iteration
        # order, and the iteration permutation binds
        # separately. Assigning ordinals in iteration order
        # and sorting the digests afterwards let a switch
        # that rebuilt the set in the other order while
        # retargeting an outside reference pass unchanged
        # (Sol r11).
        structural = [_fp_structural_digest(item, cache, mode)
                      for item in elements]
        order = sorted(range(len(elements)),
                       key=lambda index: (structural[index], index))
        ranks = [0] * len(elements)
        for position, index in enumerate(order):
            ranks[index] = position
        items = {}
        for index in order:
            items[index] = _fingerprint_value(
                elements[index], seen, cache, mode)
        body = {"items": [items[index] for index in order],
                "iteration_order": ranks}
        if type(value) is not (set if is_set else frozenset):
            body["type"] = _fingerprint_value(type(value), seen, cache)
            body["state"] = _fingerprint_state(value, seen, cache,
                                               mode)
        return {"set" if is_set else "frozenset": body}
    made = _make_frame(value, mode)
    if made[0] == "token":
        ref = _fp_ref(seen, value)
        return ref if ref is not None else made[1]
    if "subclass_kind" in made[2]:
        ref = _fp_ref(seen, value)
        if ref is not None:
            return ref
        body = {"type": _fingerprint_value(type(value), seen, cache),
                "value": made[2]["payload"]}
        state = [spec[1] if spec[0] == "token"
                 else _fingerprint_value(spec[1], seen, cache, mode)
                 for spec in made[1][1:]]
        if state:
            body["state"] = {"meta": made[2].get("state_meta"),
                             "items": state}
        return {made[2]["subclass_kind"]: body}
    if mode == "stdlib" and _cached_genuine(
            cache, "stdlib_class", type(value),
            _genuine_stdlib_class):
        return {"runtime_state": _qualname(value)}
    ref = _fp_ref(seen, value)
    if ref is not None:
        return ref
    instance_dict, has_dict = _raw_instance_dict(value)
    slots = _raw_slots(value)
    slot_names = {qualified.rsplit(".", 1)[-1]
                  for qualified, _, _ in slots}
    descriptors = _raw_descriptors(value, slot_names)
    return {"object": {
        "type": _fingerprint_value(type(value), seen, cache),
        "dict": _fingerprint_value(instance_dict, seen, cache)
        if has_dict else None,
        "slots": {qualified: _fingerprint_value(slot_value, seen,
                                                cache)
                  if is_set else {"unset": True}
                  for qualified, slot_value, is_set in slots},
        "descriptors": {
            name: {"descriptor_error": error} if error
            else _fingerprint_value(descriptor_value, seen, cache)
            for name, descriptor_value, error in descriptors},
        "repr": _safe_c_repr(value)
        if not has_dict and not slots and not descriptors else None}}


def _fingerprint_pairs(mapping, seen, cache, mode):
    """``[key_digest, value_fingerprint]`` pairs of a dict's
    stored entries **in stored order**, read through
    base-class items iteration (no lookup, no subclass
    callback). Stored order is observable behavior (a
    walker branching on the first key), so a temporary
    reorder between counterpart invocations must change
    the fingerprint and poison the executed identity;
    sorting the pairs erased exactly that (Sol r10)."""
    pairs = []
    for key, item in dict.items(mapping):
        key_fp = _fingerprint_value(key, seen, cache, mode)
        pairs.append([_fp_digest(key_fp),
                      _fingerprint_value(item, seen, cache, mode)])
    return pairs


def _fingerprint_function(fn, seen, cache):
    """Fingerprint of a function: code digest (cached; code
    objects are immutable), referenced-globals fingerprints,
    closure cell contents by canonical form, and defaults.
    Closure contents bind in full: a module or container
    reached only through a closure cell is still identity
    state the changed role can mutate between counterpart
    invocations. The callable's own state evolution during
    its invocation is distinguished by the before/after
    comparison in ``execute_arm``, not by excluding cells."""
    ref = _fp_ref(seen, fn)
    if ref is not None:
        return ref
    code = fn.__code__
    if id(code) not in cache:
        cache[id(code)] = _code_digest(code)
    child_mode = "stdlib" if _cached_genuine(
        cache, "stdlib_function", fn, _is_stdlib_function) \
        else "normal"
    # Referenced globals bind as stored-order pairs; a
    # non-exact globals mapping or a non-exact-str stored
    # key refuses the fingerprint (matching canonical
    # identity), because lookup behavior (``__missing__``)
    # or runtime reachability cannot be determined
    # without executing callbacks.
    if type(fn.__globals__) is not dict:
        raise _IdentityRefusal(
            "globals mapping is not an exact dict; lookup "
            "behavior cannot be bound without executing it")
    referenced = _code_names(code)
    globals_fp = []
    stored_keys = set()
    for stored_key, stored_value in dict.items(fn.__globals__):
        if type(stored_key) is not str:
            raise _IdentityRefusal(
                "globals mapping holds a non-exact-str key; "
                "runtime reachability cannot be determined "
                "without executing key callbacks")
        stored_keys.add(stored_key)
        if stored_key in referenced:
            globals_fp.append([stored_key, _fingerprint_value(
                stored_value, seen, cache, child_mode)])
    full_globals = bool(referenced & {
        "globals", "vars", "locals", "eval", "exec",
        "__globals__"})
    # Name resolution through ``__builtins__`` binds with
    # the globals, mirroring canonical identity: genuine
    # builtins bind each referenced name the globals do
    # not store (or the module's pairs under dynamic
    # access); a custom exact dict or module binds as a
    # node.
    builtins_kind, builtins_entry, builtins_shape = \
        _classify_builtins(fn.__globals__, fn)
    if builtins_kind == "genuine" and not full_globals:
        # Canonical sorted-name order, mirroring identity:
        # genuine-builtins insertion order is not behavior
        # for referenced-name resolution (Sol r12).
        selected = [(key, value)
                    for key, value
                    in dict.items(_GENUINE_BUILTINS_DICT)
                    if type(key) is str and key in referenced
                    and key not in stored_keys]
        builtins_names = [[key, _fingerprint_value(
            value, seen, cache, child_mode)]
            for key, value
            in sorted(selected, key=lambda pair: pair[0])]
        builtins_fp = {"kind": "genuine",
                       "shape": builtins_shape,
                       "names": builtins_names}
    elif builtins_kind == "genuine":
        builtins_fp = {"kind": "genuine",
                       "shape": builtins_shape, "pairs":
                       _fingerprint_pairs(_GENUINE_BUILTINS_DICT,
                                          seen, cache, "stdlib")}
    else:
        builtins_fp = {"kind": builtins_kind,
                       "shape": builtins_shape,
                       "node": _fingerprint_value(
                           builtins_entry, seen, cache,
                           "builtins" if builtins_kind == "module"
                           else child_mode)}
    globals_full = None
    if full_globals:
        full_pairs = []
        for stored_key, stored_value in dict.items(fn.__globals__):
            key_fp = _fingerprint_value(stored_key, seen, cache,
                                        child_mode)
            if stored_key == "__builtins__":
                value_fp = {"builtins_ref": builtins_kind,
                            "builtins_shape": builtins_shape}
            else:
                value_fp = _fingerprint_value(
                    stored_value, seen, cache, child_mode)
            full_pairs.append([_fp_digest(key_fp), value_fp])
        if builtins_shape == "absent":
            # Mirror canonical identity: the absent entry
            # binds as an explicit full-globals token
            # pair, since no stored pair carries it.
            key_fp = _fingerprint_value(
                "__builtins__", seen, cache, child_mode)
            full_pairs.append([_fp_digest(key_fp),
                               {"builtins_ref": builtins_kind,
                                "builtins_shape": "absent"}])
        globals_full = {"pairs": full_pairs}
    closure_fp = {}
    for var, cell in zip(code.co_freevars, fn.__closure__ or ()):
        try:
            contents = cell.cell_contents
        except ValueError:
            closure_fp[var] = {"empty_cell": True}
        else:
            closure_fp[var] = _fingerprint_value(
                contents, seen, cache, child_mode)
    return {"function": {
        "code": cache[id(code)],
        "globals": globals_fp,
        "builtins": builtins_fp,
        "globals_full": globals_full,
        "closure": closure_fp,
        "defaults": _fingerprint_value(fn.__defaults__, seen, cache,
                                       child_mode),
        "kwdefaults": _fingerprint_value(fn.__kwdefaults__, seen,
                                         cache, child_mode)}}


def _identity_fingerprint(act, factory, cache=None):
    """Per-tick identity fingerprint of the live counterpart.

    Computed at initialization and immediately before and
    after every counterpart invocation during the run. A
    change across the counterpart's own invocation is its
    state evolution (behavior, bound by the captured
    action stream) and re-baselines the fingerprint; a
    change between invocations — a global or closure
    module the changed role mutates and later restores, a
    swapped helper, a mutated configuration container —
    marks the executed identity diverged, and
    ``execute_arm`` records a poisoned digest instead of
    letting the post-run derivation overwrite the
    divergence. Returns None when the fingerprint cannot
    be derived without executing policy code."""
    if cache is None:
        cache = {}
    try:
        # The fingerprint is a plain nested structure
        # compared by equality between invocations (every
        # leaf is a plain scalar token, digest string, or
        # qualname, so equality cannot dispatch to policy
        # code); digesting it per tick would only add
        # canonical-JSON cost.
        return {
            "act": _fingerprint_value(act, {}, cache),
            "factory": _fingerprint_value(factory, {}, cache)}
    except RecursionError:
        # A graph deeper than the Python recursion limit:
        # fall back to the iterative canonical form (the
        # before/after comparison still distinguishes the
        # counterpart's own state evolution from external
        # mutation).
        try:
            return {
                "act": _canonical_value(act),
                "factory": _canonical_value(factory)}
        except (_IdentityRefusal, ValueError, TypeError, KeyError,
                AttributeError, OverflowError, RecursionError):
            return None
    except (_IdentityRefusal, ValueError, TypeError, KeyError,
            AttributeError, OverflowError):
        return None


def _executed_counterpart_identity(spec, role, seed=FIXTURE_SEED,
                                   live_act=None):
    """Executable identity of the counterpart policy actually run.

    Derived from the policy object itself, never from the pair
    key and never from copyable labels: a builtin name binds
    its builtin identity; a local policy binds its factory's
    code digest (bytecode, constants, closure values, and the
    fully recursive reachable globals graph — no depth cap,
    cycles detected on object ids; module/qualname strings
    excluded) and the produced policy's behavior digest over
    fixed probes. A constant-output callable that copies the
    SDK factory's module, qualified name, and closure variable
    names still carries different code and behavior digests,
    so the gate refuses it under the SDK key. Residual
    boundaries, stated plainly: the behavior digest covers
    only probed inputs (identity on unprobed inputs rests on
    the code digest); C-level builtin callables bind by
    qualified name and dict/object state reached from
    **genuine** stdlib globals binds by type (interpreter
    build, not policy identity — stdlib monkeypatching is
    build tampering, not a counterpart swap this digest
    claims to catch), while cloned stdlib functions with
    policy-local globals bind their lookup tables in full,
    modules bind every member value, and property getters
    bind by their getter code; state that cannot be read
    without executing policy code refuses the identity
    outright; the executed derivation binds the live
    callable returned by the live factory invocation after
    both factories initialize, ``execute_arm`` rechecks an
    identity fingerprint (live code and referenced globals)
    after every counterpart invocation and re-derives after
    the run, and any divergence records a poisoned digest —
    so a global mutated between hashing and execution,
    consumed into the live walker's closure at
    initialization, mutated and restored during the run, or
    left mutated at the end refuses instead of passing
    under a stale or restored digest, while behavior driven
    by external mutable state outside the reachable graph
    (files, clocks) remains unbound; a
    clone with identical
    code, closure values, globals, and probe behavior is
    indistinguishable because it is the same policy on every
    input the digest can see; and a record fabricated
    consistently across every field remains self-asserted
    evidence (see the matching matrix).
    """
    if not isinstance(spec, LocalPolicy):
        return builtin_counterpart_identity(role, spec)
    # Identity binds the callable that actually executes,
    # never a re-instantiation: a factory that consumes a
    # mutated global into the live walker's closure on its
    # live call and returns a clean walker on later calls
    # (Sol r9) carries the live walker's digest, not the
    # fresh probe walker's. With ``live_act`` (the executed
    # path), the live callable is canonicalized as it
    # stands after both factories initialize, and behavior
    # is probed on a fresh instantiation (probing the live
    # callable would advance its state before the run).
    # Without it (the declared path), the factory is
    # instantiated once, that callable is canonicalized
    # before probing, and the same callable is probed, so
    # the derivations are symmetric for any factory whose
    # instantiations agree — and a factory whose
    # instantiations disagree carries different digests on
    # the two paths and refuses.
    if live_act is not None:
        act_digest = _function_digest(live_act)
        probe_act, error_digest = _instantiate_for_probe(
            spec, role, seed)
        behavior = error_digest if error_digest is not None \
            else _probe_act_digest(probe_act)
    else:
        act, error_digest = _instantiate_for_probe(spec, role, seed)
        act_digest = error_digest if error_digest is not None \
            else _function_digest(act)
        behavior = error_digest if error_digest is not None \
            else _probe_act_digest(act)
    function_digest = _function_digest(spec.factory)
    if function_digest is None or act_digest is None:
        # Raw state in the reachable graph cannot be read
        # without executing policy code (for example a user
        # __dict__ property). The identity is refused — null
        # digests, which the gate refuses by name — rather
        # than derived by running the policy's descriptors.
        return {"label": spec.name, "code_digest": None,
                "config_digest": None}
    return identity(spec.name, {
        "executed_function": function_digest,
        "executed_act": act_digest,
        "behavior": behavior,
    })


def _capture_from_frames(scenario, frames, delay_role=None):
    """Serializable capture of one executed arm.

    Replays the captured applied actions through a fresh engine
    to recover the full observation sequence (tick 0 through the
    horizon; ``run`` frames carry pre-step observations only).
    The capture binds the scenario manifest, every observation,
    both roles' applied actions, and the per-role **timing
    streams** (observation tick seen, action generated,
    generated tick applied) from which the gate reconstructs
    the executed timing class at replay. A synchronous run
    records positive synchronous evidence (generated equals
    applied, observation tick is the previous tick), never an
    empty log: absence of timing evidence is not synchronous
    evidence. The capture digest covers the timing streams,
    so relabeling the execution timing label alone cannot
    rewrite the executed lags.
    """
    engine = scenario.reset()
    try:
        observations = [_snapshot(engine, scenario, 0)]
        for frame in frames:
            engine.step(frame["actions"], STEP_SECONDS)
            observations.append(_snapshot(engine, scenario, frame["tick"]))
    finally:
        engine.close()
    roles = {}
    for role in ("car", "walker"):
        log = []
        for frame in frames:
            tick = frame["tick"]
            if role == delay_role and "timing" in frame:
                timing = frame["timing"]
                log.append({
                    "tick": tick,
                    "observation_tick": timing["observation_tick"],
                    "generated_action": dict(timing["generated_action"]),
                    "applied_generated_tick":
                        timing["applied_generated_tick"]})
            else:
                log.append({
                    "tick": tick,
                    "observation_tick": tick - 1,
                    "generated_action": dict(frame["actions"][role]),
                    "applied_generated_tick": tick})
        roles[role] = log
    return {
        "scenario": scenario.manifest(),
        "observations": [
            {"tick": obs.tick, "car": asdict(obs.car),
             "walker": asdict(obs.walker)} for obs in observations],
        "actions": {str(frame["tick"]): {
            role: dict(frame["actions"][role]) for role in ("car", "walker")}
            for frame in frames},
        "timing": {"roles": roles},
    }


def _metrics_from_capture(capture):
    """Recompute evaluator metrics from a capture's observations.

    Mirrors ``opg.evaluate.run`` exactly (initial-overlap
    inclusion, signed clearance, center co-occupancy, furthest
    progress, first goal tick), using the runtime's own helpers
    so the recomputation cannot drift from the scored metrics.
    """
    scenario = Scenario.from_manifest(capture["scenario"])
    observations = [
        Observation(row["tick"], Pose(**row["car"]), Pose(**row["walker"]),
                    scenario.car_goal_x, scenario.walker_goal_y)
        for row in capture["observations"]]
    first = {role: None for role in ("car", "walker")}
    obs = observations[0]
    clearance = _signed_clearance(obs.car, obs.walker)
    in_overlap = clearance <= 0.0
    overlaps = int(in_overlap)
    occupied_ticks = 0
    furthest = {"car": obs.car.x, "walker": obs.walker.y}
    goals = {"car": scenario.car_goal_x, "walker": scenario.walker_goal_y}
    starts = {"car": obs.car.x, "walker": obs.walker.y}
    for obs in observations[1:]:
        signed = _signed_clearance(obs.car, obs.walker)
        clearance = min(clearance, signed)
        overlap_now = signed <= 0.0
        overlaps += overlap_now and not in_overlap
        in_overlap = overlap_now
        occupied_ticks += _cooccupied(obs.car, obs.walker)
        for role, value in (("car", obs.car.x), ("walker", obs.walker.y)):
            furthest[role] = max(furthest[role], value)
            if first[role] is None and _at_goal(role, obs):
                first[role] = obs.tick
    return {
        "progress": {role: {
            "goal_reached": first[role] is not None,
            "completion_time_s": (None if first[role] is None
                                  else round(first[role] * STEP_SECONDS, 9)),
            "timed_out": first[role] is None,
            "axis_progress_fraction": min(
                1.0, (furthest[role] - starts[role])
                / (goals[role] - starts[role])),
        } for role in ("car", "walker")},
        "dual_completion": all(first[role] is not None
                               for role in ("car", "walker")),
        "approximate_overlap_episodes": overlaps,
        "minimum_signed_point_to_car_box_clearance_m": clearance,
        "conflict_zone_center_cooccupancy_ticks": occupied_ticks,
        "physics_contact": "unavailable",
    }


def execute_arm(scenario, car_policy, walker_policy, *, key, delay=None,
                replay_actions=None, fixed_action=None):
    """Execute one arm and capture its counterpart execution evidence.

    The execution record is built from the actual run, never
    supplied by the caller: the mode source is how counterpart
    actions were produced (policy callable invoked per tick, a
    recorded action list replayed, or a constant action), the
    action-stream digest is computed from the captured frames, and
    policy invocations are counted by a wrapper around the
    counterpart factory. An arm record without this capture carries
    no execution evidence and the gate refuses it.
    """
    counterpart_role = "walker" if key["role"] == "car" else "car"
    invocations = {"count": 0}
    live = {"act": None}
    recorded_digest = None
    if replay_actions is not None:
        source_kind = "recorded_replay"
        recorded_digest = _actions_digest(replay_actions)

        def replay_factory(ctx):
            return lambda obs: dict(replay_actions[obs.tick + 1])

        counterpart = LocalPolicy("fixture-replay-counterpart",
                                  replay_factory)
        executed_spec = counterpart
    elif fixed_action is not None:
        source_kind = "fixed_action"
        counterpart = LocalPolicy(
            "fixture-fixed-counterpart",
            lambda ctx: lambda obs: dict(fixed_action))
        executed_spec = counterpart
    else:
        source_kind = "fresh_policy"
        counterpart = (walker_policy if counterpart_role == "walker"
                       else car_policy)
        executed_spec = counterpart
        if isinstance(counterpart, LocalPolicy):
            original_factory = counterpart.factory

            def counting_factory(ctx):
                act = original_factory(ctx)
                live["act"] = act

                def wrapped(obs):
                    invocations["count"] += 1
                    if derived.get("fingerprint") is not None:
                        before = _identity_fingerprint(
                            live["act"], executed_spec.factory,
                            derived["fingerprint_cache"])
                        if before != derived["fingerprint"]:
                            # Changed between counterpart
                            # invocations: external mutation,
                            # not the counterpart's own state
                            # evolution.
                            derived["diverged"] = True
                    action = act(obs)
                    if derived.get("fingerprint") is not None:
                        derived["fingerprint"] = _identity_fingerprint(
                            live["act"], executed_spec.factory,
                            derived["fingerprint_cache"])
                        if derived["fingerprint"] is None:
                            derived["diverged"] = True
                    return action

                return wrapped

            counterpart = LocalPolicy(counterpart.name, counting_factory)

    # The executed identity is derived after both factories
    # have initialized, immediately before the run steps:
    # ``run`` prepares the car factory first and the walker
    # factory second, so a derivation taken before the run
    # can go stale when the changed-role factory mutates the
    # counterpart's module during its own initialization
    # (after hashing, before the counterpart starts). The
    # derivation therefore runs inside the last factory
    # ``run`` invokes — the walker factory when it is local,
    # otherwise the car factory (a builtin walker performs
    # no policy initialization) — the moment that factory
    # returns its constructed callable. The derivation
    # binds the live callable the factory actually returned
    # (never a re-instantiation, which a call-count-sensitive
    # factory can make clean while the live walker runs
    # mutated), and an identity fingerprint of the live
    # callable's code and referenced globals is rechecked
    # after every counterpart invocation. After the run the
    # identity is re-derived from a fresh instantiation and
    # must equal the post-init derivation with no fingerprint
    # divergence: any divergence — mutation at initialization
    # restored during the run, or mutation mid-run — records
    # a poisoned digest that matches no declared identity,
    # never the restored post-run digest. The declared
    # identity is derived the same way from the declared
    # factory (initialize once, canonicalize that callable,
    # probe it), so the derivations are symmetric.
    derived = {"diverged": False, "fingerprint": None,
               "fingerprint_cache": {}}

    def derive_executed_identity():
        if "digest" not in derived:
            derived["digest"] = _identity_digest(
                _executed_counterpart_identity(
                    executed_spec, counterpart_role, scenario.seed,
                    live_act=live["act"]))
            if isinstance(executed_spec, LocalPolicy) \
                    and live["act"] is not None:
                derived["fingerprint"] = _identity_fingerprint(
                    live["act"], executed_spec.factory,
                    derived["fingerprint_cache"])
                if derived["fingerprint"] is None:
                    derived["diverged"] = True

    car = counterpart if counterpart_role == "car" else car_policy
    walker = counterpart if counterpart_role == "walker" else walker_policy

    def hook_factory(policy):
        original = policy.factory

        def hooked(ctx):
            act = original(ctx)
            derive_executed_identity()
            return act

        return LocalPolicy(policy.name, hooked)

    if isinstance(walker, LocalPolicy):
        walker = hook_factory(walker)
    elif isinstance(car, LocalPolicy):
        car = hook_factory(car)
    else:
        derive_executed_identity()
    result, frames = run(scenario, car, walker, capture=True, delay=delay)
    counterpart_digest = derived["digest"]
    post_run_digest = _identity_digest(
        _executed_counterpart_identity(executed_spec, counterpart_role,
                                       scenario.seed))
    if derived["diverged"] or post_run_digest != counterpart_digest:
        # An init-time or during-run divergence is never
        # overwritten by a later derivation: a graph mutated
        # at initialization and restored during the run
        # (Sol r9) records a poisoned digest that matches no
        # declared identity, instead of the restored post-run
        # digest passing under the declared one.
        counterpart_digest = _digest({
            "identity_diverged": [counterpart_digest,
                                  post_run_digest]})
    actions = {frame["tick"]: dict(frame["actions"][counterpart_role])
               for frame in frames}
    if not isinstance(executed_spec, LocalPolicy):
        # Builtin counterpart: evaluate.run invokes it once per tick.
        invocations["count"] = len(frames)
    # Timing evidence from the actual run. The capture carries
    # the per-role timing streams (see _capture_from_frames);
    # the execution record's timing entry is the declared
    # label for the same run. The gate reconstructs the
    # executed timing class from the capture streams at replay
    # and requires the label and the pair key's declared
    # latency mode to agree with it, so replacing the label
    # alone (e.g. delayed evidence relabeled synchronous)
    # refuses instead of passing.
    delay_role = result["timing_delay"]["role"] \
        if frames and "timing" in frames[0] else None
    capture = _capture_from_frames(scenario, frames, delay_role)
    if delay_role is not None:
        timing_delay = result["timing_delay"]
        timing = {
            "delay": {"role": timing_delay["role"],
                      "observation_ticks":
                          timing_delay["observation_ticks"],
                      "actuation_ticks":
                          timing_delay["actuation_ticks"]},
            "log": copy.deepcopy(capture["timing"]["roles"][delay_role]),
        }
    else:
        timing = {"delay": None, "log": []}
    execution = {
        "kind": source_kind,
        "fresh_per_arm": source_kind == "fresh_policy",
        "counterpart_role": counterpart_role,
        "timing": timing,
        # The digest of the counterpart identity actually executed,
        # derived after both factories initialized and
        # re-derived after the run (a post-run change records
        # the post-run digest); the gate requires it to equal
        # the pair key's declared counterpart digest.
        "counterpart_digest": counterpart_digest,
        "executed_policy": _policy_descriptor(executed_spec),
        "policy_invocations": invocations["count"],
        "action_stream_digest": _actions_digest(actions),
        "capture_digest": _digest(capture),
    }
    if recorded_digest is not None:
        execution["recorded_actions_digest"] = recorded_digest
    return {"result": result, "frames": frames, "execution": execution,
            "counterpart_actions": actions, "capture": capture}


def arm_from_execution(arm, ident, key, executed, **kwargs):
    """Build an arm record from an execute_arm capture."""
    return arm_record(arm, ident, key,
                      metrics=executed["result"]["metrics"],
                      counterpart_execution=executed["execution"],
                      counterpart_actions=executed["counterpart_actions"],
                      capture=executed.get("capture"),
                      **kwargs)


def derived_counterpart_mode(execution):
    """Counterpart mode is derived from how the arm was executed,
    never from a caller-supplied label. Kind strings compare
    exactly (plain ``str`` only) and ``fresh_per_arm`` must be
    the boolean True, so a forged kind/freshness value cannot
    override the derivation."""
    if not isinstance(execution, dict):
        return None
    kind = execution.get("kind")
    if _str_equal(kind, "fresh_policy") \
            and execution.get("fresh_per_arm") is True:
        return "fresh_responsive"
    if _str_equal(kind, "recorded_replay"):
        return "replay_negative_control"
    if _str_equal(kind, "fixed_action"):
        return "fixed_action"
    return "unknown_execution"


def arm_record(arm, ident, key, *, status="complete", metrics=None,
               steps=None, stateful=False, reset_receipt=None,
               fresh_state_digest=None, counterpart_execution=None,
               counterpart_actions=None, capture=None,
               counterpart_stateful=False, counterpart_reset_receipt=None,
               counterpart_fresh_state_digest=None):
    # Execution evidence is required, never defaulted: a record
    # built from metrics alone carries counterpart_execution=None
    # and the gate refuses it. Use arm_from_execution with an
    # execute_arm capture.
    return {"arm": arm, "identity": ident, "pair_key": key,
            "status": status, "metrics": metrics,
            "steps": key["horizon_ticks"] if steps is None else steps,
            "stateful": stateful, "reset_receipt": reset_receipt,
            "fresh_state_digest": fresh_state_digest,
            "counterpart_execution": counterpart_execution,
            "counterpart_actions": counterpart_actions,
            "capture": capture,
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
    is a human declaration and never part of identity. Absent,
    empty, malformed, or subclass digests are never equal —
    not even to each other — and digest comparison snapshots
    both sides to plain ``str`` so lying equality cannot pass.
    The mode must be an identical non-empty plain string."""
    if not _is_instance_of(left, dict) \
            or not _is_instance_of(right, dict):
        return False
    try:
        left = _plain_snapshot(left)
        right = _plain_snapshot(right)
    except _SnapshotRefusal:
        return False
    for field in ("code_digest", "config_digest"):
        if not _digests_equal(left.get(field), right.get(field)):
            return False
    mode = left.get("mode")
    return type(mode) is str and bool(mode) \
        and _str_equal(mode, right.get("mode"))


def _digest_presence_refusal(name, record):
    """Every digest the gate compares must be present and
    well-formed on this arm before any comparison runs.

    Absent, None, empty, or malformed digests refuse by name;
    no comparison in the gate ever sees two absent values and
    calls them equal. The build digest is additionally bound
    to the actual evaluating code, so two arms declaring the
    same invented build digest still refuse.
    """
    if _identity_digest(record.get("identity")) is None:
        return f"missing_controller_identity:{name}"
    key = record.get("pair_key")
    if not isinstance(key, dict):
        return f"missing_pair_key:{name}"
    counterpart = key.get("counterpart")
    if not isinstance(counterpart, dict) \
            or not _is_digest(counterpart.get("code_digest")) \
            or not _is_digest(counterpart.get("config_digest")):
        return f"missing_counterpart_identity:{name}"
    if not _is_digest(key.get("scenario_sha256")):
        return f"missing_scenario_digest:{name}"
    backend_build = key.get("backend_build")
    if not isinstance(backend_build, dict) \
            or not _is_digest(backend_build.get("build_digest")):
        return f"missing_build_digest:{name}"
    if not _digests_equal(backend_build["build_digest"],
                          _file_digest("opg/evaluate.py")):
        return f"backend_build_mismatch:{name}"
    return None


_WARMUP = "neutral_fallback_until_history_fills"


def _declared_latency(key):
    """Normalize the pair key's declared latency mode.

    Returns None for synchronous, a delay dict for a declared
    simulated delay, or "invalid" for anything else. Mode,
    role, and warmup strings must be plain ``str`` so a forged
    subclass cannot override the class comparison."""
    try:
        key = _plain_snapshot(key) \
            if _is_instance_of(key, dict) else None
    except _SnapshotRefusal:
        return "invalid"
    latency = key.get("latency_mode") if isinstance(key, dict) else None
    if isinstance(latency, dict) and set(latency) == {"mode"} \
            and _str_equal(latency.get("mode"), "synchronous"):
        return None
    warmup = latency.get("warmup") if isinstance(latency, dict) else None
    if isinstance(latency, dict) \
            and _str_equal(latency.get("mode"), "simulated_delay") \
            and set(latency) <= {"mode", "role", "observation_ticks",
                                 "actuation_ticks", "warmup"} \
            and type(latency.get("role")) is str \
            and latency["role"] in ("car", "walker") \
            and type(latency.get("observation_ticks")) is int \
            and type(latency.get("actuation_ticks")) is int \
            and 0 <= latency["observation_ticks"] <= 20 \
            and 0 <= latency["actuation_ticks"] <= 20 \
            and (warmup is None or _str_equal(warmup, _WARMUP)):
        return {"role": latency["role"],
                "observation_ticks": latency["observation_ticks"],
                "actuation_ticks": latency["actuation_ticks"]}
    return "invalid"


def _delay_equal(left, right):
    """Exact timing-class equality: both synchronous (None),
    or identical role (plain ``str``) and integer lags."""
    if left is None or right is None:
        return left is None and right is None
    if not _is_instance_of(left, dict) \
            or not _is_instance_of(right, dict):
        return False
    try:
        left = _plain_snapshot(left)
        right = _plain_snapshot(right)
    except _SnapshotRefusal:
        return False
    return _str_equal(left.get("role"), right.get("role")) \
        and type(left.get("observation_ticks")) is int \
        and type(right.get("observation_ticks")) is int \
        and left["observation_ticks"] == right["observation_ticks"] \
        and type(left.get("actuation_ticks")) is int \
        and type(right.get("actuation_ticks")) is int \
        and left["actuation_ticks"] == right["actuation_ticks"]


def _timing_refusal(name, record, execution):
    """The execution timing label must be well-formed and
    match the pair key's declared latency mode. This is a
    label check only; the executed class itself is
    reconstructed from the capture streams in
    ``_timing_reconstruction_refusal``, which refuses when
    the label disagrees with the executed lags."""
    timing = execution.get("timing")
    if not isinstance(timing, dict) or set(timing) != {"delay", "log"}:
        return f"missing_timing_evidence:{name}"
    actual = timing["delay"]
    if actual is not None:
        if not isinstance(actual, dict) \
                or set(actual) != {"role", "observation_ticks",
                                   "actuation_ticks"} \
                or type(actual.get("role")) is not str \
                or actual["role"] not in ("car", "walker") \
                or type(actual.get("observation_ticks")) is not int \
                or type(actual.get("actuation_ticks")) is not int \
                or not 0 <= actual["observation_ticks"] <= 20 \
                or not 0 <= actual["actuation_ticks"] <= 20 \
                or not (actual["observation_ticks"]
                        or actual["actuation_ticks"]):
            return f"missing_timing_evidence:{name}"
    declared = _declared_latency(record["pair_key"])
    if declared == "invalid":
        return f"invalid_latency_mode:{name}"
    if not _delay_equal(actual, declared):
        return f"latency_execution_mismatch:{name}"
    return None


def _compatible_timing_classes(capture_timing, actions_by_tick, horizon):
    """Every timing class compatible with the capture streams.

    For each role, an observation lag ``o`` is compatible
    when ``observation_tick == max(0, tick - 1 - o)`` at
    every tick, and an actuation lag ``a`` is compatible
    when warm-up ticks (``tick <= a``) apply no generated
    action and apply the neutral fallback, and later ticks
    apply the action generated ``a`` ticks earlier. A timing
    class is synchronous (both roles at lag 0) or a delay on
    exactly one role (nonzero lags) with the other role at
    lag 0 — the classes ``TimingDelay`` can produce. At
    horizon boundaries several classes can produce identical
    streams (at horizon 1, observation lag 0 and lag 1 both
    record observation tick 0; at horizon 2, every actuation
    lag >= 2 records fallback only), so this returns the
    full compatible set: exact reconstruction requires the
    set to be a singleton. Returns ``(classes, ok)``:
    ``ok`` is False when the streams are malformed."""
    if not isinstance(capture_timing, dict) \
            or set(capture_timing) != {"roles"}:
        return [], False
    roles = capture_timing["roles"]
    if not isinstance(roles, dict) or set(roles) != {"car", "walker"}:
        return [], False
    lag_pairs = {}
    for role in ("car", "walker"):
        log = roles[role]
        if not isinstance(log, list) or len(log) != horizon:
            return [], False
        observation_ticks = []
        generated = {}
        applied_ticks = []
        for tick, entry in enumerate(log, start=1):
            if not isinstance(entry, dict) or set(entry) != {
                    "tick", "observation_tick", "generated_action",
                    "applied_generated_tick"} \
                    or type(entry["tick"]) is not int \
                    or entry["tick"] != tick \
                    or type(entry["observation_tick"]) is not int \
                    or not 0 <= entry["observation_tick"] <= tick - 1:
                return [], False
            observation_ticks.append(entry["observation_tick"])
            applied_tick = entry["applied_generated_tick"]
            if applied_tick is not None \
                    and type(applied_tick) is not int:
                return [], False
            applied_ticks.append(applied_tick)
            action = entry["generated_action"]
            if not isinstance(action, dict) \
                    or set(action) != _ACTION_FIELDS[role] \
                    or not all(_is_finite_number(action[field])
                               for field in _ACTION_FIELDS[role]):
                return [], False
            try:
                normalized = validate_action(role, dict(action))
            except (ValueError, TypeError, OverflowError):
                return [], False
            if any(abs(float(normalized[field]) - float(action[field]))
                   > 1e-9 for field in _ACTION_FIELDS[role]):
                return [], False
            generated[tick] = {field: float(action[field])
                               for field in _ACTION_FIELDS[role]}
        observation_lags = {
            lag for lag in range(21)
            if all(obs_tick == max(0, tick - 1 - lag)
                   for tick, obs_tick in enumerate(observation_ticks,
                                                   start=1))}
        fallback = {field: float(FALLBACK[role][field])
                    for field in _ACTION_FIELDS[role]}

        def actuation_compatible(lag):
            for tick in range(1, horizon + 1):
                expected_tick = tick - lag if tick > lag else None
                if applied_ticks[tick - 1] != expected_tick:
                    return False
                expected = fallback if tick <= lag \
                    else generated[tick - lag]
                if actions_by_tick[tick][role] != expected:
                    return False
            return True

        actuation_lags = {lag for lag in range(21)
                          if actuation_compatible(lag)}
        if not observation_lags or not actuation_lags:
            return [], False
        lag_pairs[role] = {(obs_lag, act_lag)
                           for obs_lag in observation_lags
                           for act_lag in actuation_lags}
    classes = []
    if (0, 0) in lag_pairs["car"] and (0, 0) in lag_pairs["walker"]:
        classes.append(None)
    for role in ("car", "walker"):
        other = "walker" if role == "car" else "car"
        if (0, 0) not in lag_pairs[other]:
            continue
        for obs_lag, act_lag in sorted(lag_pairs[role]):
            if (obs_lag, act_lag) == (0, 0):
                continue
            classes.append({"role": role,
                            "observation_ticks": obs_lag,
                            "actuation_ticks": act_lag})
    return classes, True


def _timing_reconstruction_refusal(name, record, execution, capture,
                                   actions_by_tick):
    """The executed timing class must be **uniquely**
    established by the capture streams and match both the
    pair key's declared latency mode and the execution
    timing label.

    Relabeling only ``execution["timing"]`` — for example a
    genuinely delayed arm (observation lag 3, actuation lag 2)
    relabeled ``{"delay": None, "log": []}`` under a
    synchronous key — refuses here: the capture streams are
    compatible only with the delayed class, which disagrees
    with the declared mode and the label. At horizon
    boundaries the streams can be compatible with several
    lag settings (horizon 1 cannot distinguish observation
    lag 0 from lag 1; a fallback-only horizon-2 stream
    cannot distinguish actuation lag 2 from lag 3): the
    executed class is then not established by the evidence,
    and the pair refuses ``latency_class_not_established``
    rather than accepting the declared label — an honest
    boundary pair whose streams do not uniquely establish
    its class is non-evaluable by design. The label's log
    must also equal the capture's stream for the delayed
    role."""
    horizon = record["pair_key"]["horizon_ticks"]
    classes, ok = _compatible_timing_classes(capture.get("timing"),
                                             actions_by_tick, horizon)
    if not ok or not classes:
        return f"timing_log_mismatch:{name}"
    declared = _declared_latency(record["pair_key"])
    if declared == "invalid":
        return f"invalid_latency_mode:{name}"
    if not any(_delay_equal(compatible, declared)
               for compatible in classes):
        return f"latency_execution_mismatch:{name}"
    if len(classes) != 1:
        return f"latency_class_not_established:{name}"
    derived = classes[0]
    timing = execution.get("timing")
    if not isinstance(timing, dict) \
            or not _delay_equal(timing.get("delay"), derived):
        return f"timing_log_mismatch:{name}"
    if derived is None:
        return None if timing.get("log") == [] \
            else f"timing_log_mismatch:{name}"
    capture_log = capture["timing"]["roles"][derived["role"]]
    try:
        logs_equal = _digest(timing.get("log")) == _digest(capture_log)
    except (ValueError, TypeError, KeyError, AttributeError,
            OverflowError):
        logs_equal = False
    return None if logs_equal else f"timing_log_mismatch:{name}"


_METRIC_FIELDS = {"progress", "dual_completion",
                  "approximate_overlap_episodes",
                  "minimum_signed_point_to_car_box_clearance_m",
                  "conflict_zone_center_cooccupancy_ticks",
                  "physics_contact"}
_PROGRESS_FIELDS = {"goal_reached", "completion_time_s", "timed_out",
                    "axis_progress_fraction"}


def _is_count(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def _is_finite_number(value):
    # Mirrors opg.policy_compare._finite: a huge int (10**400)
    # overflows float conversion inside math.isfinite; that is a
    # refusal, never an exception escaping the gate.
    try:
        return (type(value) is int or type(value) is float) \
            and math.isfinite(value)
    except OverflowError:
        return False


def _metric_bounds_refusal(name, record):
    """Validate metrics against the evaluator schema and horizon.

    Mirrors opg.policy_compare._metrics: exact field sets, counts
    bounded by the horizon, completion times finite and within
    [STEP_SECONDS, rounded horizon duration] when reached (None
    otherwise), dual_completion consistent with per-role progress.
    Malformed values refuse cleanly; nothing here raises.
    """
    horizon = record["pair_key"]["horizon_ticks"]
    metrics = record["metrics"]
    if not isinstance(metrics, dict) or set(metrics) != _METRIC_FIELDS:
        return f"metric_out_of_bounds:{name}:metrics"
    if not _is_count(metrics["approximate_overlap_episodes"], horizon + 1):
        return f"metric_out_of_bounds:{name}:approximate_overlap_episodes"
    if not _is_count(metrics["conflict_zone_center_cooccupancy_ticks"],
                     horizon):
        return (f"metric_out_of_bounds:{name}:"
                "conflict_zone_center_cooccupancy_ticks")
    if not _is_finite_number(
            metrics["minimum_signed_point_to_car_box_clearance_m"]):
        return (f"metric_out_of_bounds:{name}:"
                "minimum_signed_point_to_car_box_clearance_m")
    if not _str_equal(metrics["physics_contact"], "unavailable"):
        return f"metric_out_of_bounds:{name}:physics_contact"
    progress = metrics["progress"]
    if not isinstance(progress, dict) or set(progress) != {"car", "walker"}:
        return f"metric_out_of_bounds:{name}:progress"
    duration = round(horizon * STEP_SECONDS, 9)
    for role in ("car", "walker"):
        row = progress[role]
        field = f"progress.{role}"
        if not isinstance(row, dict) or set(row) != _PROGRESS_FIELDS:
            return f"metric_out_of_bounds:{name}:{field}"
        reached, timed_out = row["goal_reached"], row["timed_out"]
        completion = row["completion_time_s"]
        ratio = row["axis_progress_fraction"]
        if type(reached) is not bool or type(timed_out) is not bool \
                or reached == timed_out:
            return f"metric_out_of_bounds:{name}:{field}"
        if reached:
            if not _is_finite_number(completion) \
                    or not STEP_SECONDS <= completion <= duration:
                return f"metric_out_of_bounds:{name}:{field}.completion_time_s"
        elif completion is not None:
            return f"metric_out_of_bounds:{name}:{field}.completion_time_s"
        if not _is_finite_number(ratio) or not 0 <= ratio <= 1:
            return f"metric_out_of_bounds:{name}:{field}.axis_progress_fraction"
    if metrics["dual_completion"] is not all(
            progress[role]["goal_reached"] for role in ("car", "walker")):
        return f"metric_out_of_bounds:{name}:dual_completion"
    return None


def _receipt_refusal(name, record, *, stateful, receipt, fresh_digest,
                     ident, missing_reason, mismatch_reason,
                     identity_missing_reason):
    if not stateful:
        return None
    # The declared fresh-state digest must be a well-formed
    # digest: absent, blank, whitespace, malformed, and
    # subclass values are all undeclared, so a receipt issued
    # against a blank "digest" cannot pass by matching it.
    if not _is_digest(fresh_digest):
        return f"undeclared_fresh_state_digest:{name}"
    # A receipt can never bind an absent controller identity:
    # with no genuine controller digest there is nothing for
    # the receipt's controller_digest to match, and None ==
    # None must not pass as a match.
    if _identity_digest(ident) is None:
        return f"{identity_missing_reason}:{name}"
    if receipt is None:
        return f"{missing_reason}:{name}"
    # Snapshot the receipt to a plain dict through base-class
    # access before validating or hashing it: a dict subclass
    # storing wrong digests while overriding items()/get()
    # to present expected fields must not make validation and
    # hashing read different values. Both read the snapshot.
    # A receipt whose keys collide after canonicalization
    # (a plain key and a subclass key with the same text but
    # a different hash, storing different digests) refuses
    # as a mismatch: the snapshot never collapses the two
    # stored entries and lets the expected digest win.
    try:
        receipt = _plain_snapshot(receipt)
    except _SnapshotRefusal:
        return f"{mismatch_reason}:{name}"
    # Exact receipt shape first: digest fields must be plain
    # digests and the seed a plain int, so a forged receipt
    # carrying a str subclass with lying equality is refused
    # before any comparison. The records then compare by
    # canonical digest (serialization by actual characters),
    # never by overridden equality.
    if not isinstance(receipt, dict) or set(receipt) != {
            "arm", "seed", "controller_digest", "state_digest"} \
            or not _str_equal(receipt.get("arm"), name) \
            or type(receipt.get("seed")) is not int \
            or not _is_digest(receipt.get("controller_digest")) \
            or not _is_digest(receipt.get("state_digest")):
        return f"{mismatch_reason}:{name}"
    expected = reset_receipt(name, record["pair_key"], ident,
                             _canonical_digest(fresh_digest))
    try:
        matches = _digest(receipt) == _digest(expected)
    except (ValueError, TypeError, KeyError, AttributeError,
            OverflowError):
        matches = False
    if not matches:
        return f"{mismatch_reason}:{name}"
    return None


_POSE_FIELDS = {"x", "y", "yaw", "speed"}
_ACTION_FIELDS = {"car": {"steer", "throttle", "brake"},
                  "walker": {"dx", "dy", "speed"}}


def _finite_pose(row):
    return isinstance(row, dict) and set(row) == _POSE_FIELDS \
        and all(_is_finite_number(row[field]) for field in _POSE_FIELDS)


def _manifest_valid(manifest):
    """Exact-schema manifest validation, before any digesting.

    Extra fields, missing fields, wrong types, and non-finite
    numbers (including NaN in an undeclared field) are all
    refused here, so canonicalization downstream never raises
    on a forged manifest.
    """
    if not isinstance(manifest, dict) or set(manifest) != {
            "schema", "backend", "step_seconds", "seed",
            "horizon_ticks", "road", "initial", "goals", "source"}:
        return False
    if not _str_equal(manifest["schema"], SCENARIO_SCHEMA) \
            or not _str_equal(manifest["backend"], BACKEND):
        return False
    if not _is_finite_number(manifest["step_seconds"]) \
            or manifest["step_seconds"] != STEP_SECONDS:
        return False
    if type(manifest["seed"]) is not int \
            or not 0 <= manifest["seed"] < 2 ** 32:
        return False
    if type(manifest["horizon_ticks"]) is not int \
            or not 1 <= manifest["horizon_ticks"] <= 12_000:
        return False
    if manifest["road"] != GEOMETRY:
        return False
    initial = manifest["initial"]
    if not isinstance(initial, dict) or set(initial) != {"car", "walker"} \
            or not all(_finite_pose(initial[role])
                       for role in ("car", "walker")):
        return False
    goals = manifest["goals"]
    if not isinstance(goals, dict) or set(goals) != {"car_x", "walker_y"} \
            or not all(_is_finite_number(goals[field]) for field in goals):
        return False
    source = manifest["source"]
    if isinstance(source, dict) and set(source) == {"kind"} \
            and _str_equal(source.get("kind"), "seeded"):
        return True
    return isinstance(source, dict) and set(source) == {"kind", "tick"} \
        and _str_equal(source.get("kind"), "kinematic_trace_state") \
        and type(source["tick"]) is int and source["tick"] >= 0


def _replay_observations(scenario, actions_by_tick):
    """Replay both action streams from the keyed manifest
    through a fresh engine — the same replay path
    ``_capture_from_frames`` uses at capture time."""
    engine = scenario.reset()
    try:
        observations = [_snapshot(engine, scenario, 0)]
        for tick in range(1, scenario.horizon_ticks + 1):
            engine.step(actions_by_tick[tick], STEP_SECONDS)
            observations.append(_snapshot(engine, scenario, tick))
    finally:
        engine.close()
    return observations


def _capture_refusal(name, record, execution):
    """The capture must replay to the scored run.

    The gate validates the capture's manifest against the exact
    scenario schema, requires complete action coverage (both
    roles, every tick 1..horizon, finite in-bounds values) and
    a complete observation sequence (ticks 0..horizon),
    **reconstructs the executed timing class from the
    capture's recorded timing streams** (observation and
    actuation lags derived from the streams, never from the
    execution timing label), then **replays both action
    streams from the keyed manifest through a fresh engine
    and requires the supplied observations to match the
    replay exactly**. Scored metrics are recomputed from the
    replayed observations, never from supplied ones. Foreign
    observations rehashed with matching metrics, a capture
    with an action removed and rehashed, or a delayed run
    whose timing label was relabeled synchronous therefore
    refuse: the replay and the reconstruction expose them.
    """
    capture = record.get("capture")
    key = record["pair_key"]
    horizon = key["horizon_ticks"]
    if not isinstance(capture, dict) \
            or set(capture) != {"scenario", "observations", "actions",
                                "timing"}:
        return f"metrics_capture_mismatch:{name}"
    if not _manifest_valid(capture["scenario"]):
        return f"capture_scenario_mismatch:{name}"
    try:
        scenario = Scenario.from_manifest(capture["scenario"])
        manifest_digest = scenario_digest(capture["scenario"])
    except (ValueError, TypeError, KeyError, AttributeError):
        return f"capture_scenario_mismatch:{name}"
    if not _is_digest(key.get("scenario_sha256")):
        return f"missing_scenario_digest:{name}"
    if not _digests_equal(manifest_digest, key["scenario_sha256"]):
        return f"capture_scenario_mismatch:{name}"
    if type(key.get("seed")) is not int or scenario.seed != key["seed"]:
        return f"capture_seed_mismatch:{name}"
    if scenario.horizon_ticks != horizon:
        return f"capture_horizon_mismatch:{name}"

    raw_actions = capture["actions"]
    if not isinstance(raw_actions, dict) \
            or set(raw_actions) != {str(tick)
                                    for tick in range(1, horizon + 1)}:
        return f"capture_replay_mismatch:{name}"
    actions_by_tick = {}
    for tick in range(1, horizon + 1):
        row = raw_actions[str(tick)]
        if not isinstance(row, dict) or set(row) != {"car", "walker"}:
            return f"capture_replay_mismatch:{name}"
        parsed = {}
        for role in ("car", "walker"):
            action = row[role]
            if not isinstance(action, dict) \
                    or set(action) != _ACTION_FIELDS[role] \
                    or not all(_is_finite_number(action[field])
                               for field in _ACTION_FIELDS[role]):
                return f"capture_replay_mismatch:{name}"
            try:
                normalized = validate_action(role, dict(action))
            except (ValueError, TypeError, OverflowError):
                return f"capture_replay_mismatch:{name}"
            # Captured actions are the evaluator's applied
            # actions, i.e. already in validated form (walker
            # direction normalized, speed zeroed at rest). A
            # capture carrying pre-validation actions cannot be
            # a genuine applied-action stream. Tolerance covers
            # float renormalization drift only.
            if any(abs(float(normalized[field]) - float(action[field]))
                   > 1e-9 for field in _ACTION_FIELDS[role]):
                return f"capture_replay_mismatch:{name}"
            parsed[role] = {field: float(action[field])
                            for field in _ACTION_FIELDS[role]}
        actions_by_tick[tick] = parsed

    observations = capture["observations"]
    if not isinstance(observations, list) or len(observations) != horizon + 1:
        return f"capture_replay_mismatch:{name}"
    supplied = []
    for tick, row in enumerate(observations):
        if not isinstance(row, dict) \
                or set(row) != {"tick", "car", "walker"} \
                or type(row["tick"]) is not int or row["tick"] != tick \
                or not _finite_pose(row["car"]) \
                or not _finite_pose(row["walker"]):
            return f"capture_replay_mismatch:{name}"
        supplied.append({
            "tick": tick,
            "car": {field: float(row["car"][field])
                    for field in _POSE_FIELDS},
            "walker": {field: float(row["walker"][field])
                       for field in _POSE_FIELDS}})

    capture_digest = execution.get("capture_digest")
    if not _is_digest(capture_digest):
        return f"missing_capture_digest:{name}"
    try:
        digest_ok = _digests_equal(_digest(capture), capture_digest)
    except (ValueError, TypeError, KeyError, AttributeError):
        digest_ok = False
    if not digest_ok:
        return f"metrics_capture_mismatch:{name}"
    counterpart_role = execution.get("counterpart_role")
    if type(counterpart_role) is not str \
            or counterpart_role not in ("car", "walker"):
        return f"metrics_capture_mismatch:{name}"
    if not _is_digest(execution.get("action_stream_digest")):
        return f"missing_action_stream_digest:{name}"
    captured_stream = {tick: actions_by_tick[tick][counterpart_role]
                       for tick in actions_by_tick}
    stream_digest = _actions_digest(captured_stream)
    if stream_digest is None \
            or not _digests_equal(stream_digest,
                                  execution.get("action_stream_digest")):
        return f"metrics_capture_mismatch:{name}"
    timing_refusal = _timing_reconstruction_refusal(
        name, record, execution, capture, actions_by_tick)
    if timing_refusal is not None:
        return timing_refusal

    try:
        replayed = _replay_observations(scenario, actions_by_tick)
    except (ValueError, TypeError, KeyError, AttributeError,
            OverflowError):
        return f"capture_replay_mismatch:{name}"
    replayed_rows = [{"tick": obs.tick, "car": asdict(obs.car),
                      "walker": asdict(obs.walker)} for obs in replayed]
    if supplied != replayed_rows:
        return f"capture_replay_mismatch:{name}"
    try:
        recomputed = _metrics_from_capture(
            {"scenario": capture["scenario"],
             "observations": replayed_rows,
             "actions": capture["actions"]})
        if not _digests_equal(_digest(recomputed),
                              _digest(record["metrics"])):
            return f"metrics_capture_mismatch:{name}"
    except (ValueError, TypeError, KeyError, AttributeError,
            OverflowError, ZeroDivisionError):
        return f"metrics_capture_mismatch:{name}"
    return None


def _execution_refusal(name, record):
    """Counterpart execution evidence must bind to the captured run."""
    execution = record.get("counterpart_execution")
    if not isinstance(execution, dict):
        return f"missing_counterpart_execution:{name}"
    derived = derived_counterpart_mode(execution)
    declared = record["pair_key"]["counterpart"].get("mode")
    if not _str_equal(derived, declared):
        return f"counterpart_mode_mismatch:{name}:{derived}"
    if derived != "fresh_responsive":
        return "non_responsive_counterpart:" + derived
    actions = record.get("counterpart_actions")
    horizon = record["pair_key"]["horizon_ticks"]
    if not isinstance(actions, dict) \
            or set(actions) != set(range(1, horizon + 1)):
        return f"counterpart_actions_unbound:{name}"
    # An absent digest never compares equal to anything: a
    # malformed stream (digest None) paired with an omitted
    # execution digest refuses here, not by None == None.
    execution_digest = execution.get("action_stream_digest")
    if not _is_digest(execution_digest):
        return f"missing_action_stream_digest:{name}"
    computed_digest = _actions_digest(actions)
    if computed_digest is None \
            or not _digests_equal(computed_digest, execution_digest):
        return f"counterpart_action_digest_mismatch:{name}"
    if type(execution.get("policy_invocations")) is not int \
            or execution["policy_invocations"] != horizon:
        return f"counterpart_invocation_mismatch:{name}"
    # The counterpart identity actually executed (derived from
    # the policy object at capture time) must be the identity
    # the pair key declares. Invocation counts alone do not
    # establish identity: a constant-output callable invoked
    # every tick under another counterpart's key refuses here.
    # An absent digest on either side refuses by name: two
    # absent digests are not a match.
    executed_digest = execution.get("counterpart_digest")
    if not _is_digest(executed_digest):
        return f"missing_executed_counterpart_identity:{name}"
    declared_digest = _identity_digest(record["pair_key"]["counterpart"])
    if declared_digest is None:
        return f"missing_counterpart_identity:{name}"
    # Exact digest equality on plain-str snapshots: a str
    # subclass with lying __eq__/__ne__ is not a digest at all
    # (refused above as missing), and unequal plain digests
    # can never compare equal.
    if not _digests_equal(executed_digest, declared_digest):
        return f"counterpart_identity_mismatch:{name}"
    timing_refusal = _timing_refusal(name, record, execution)
    if timing_refusal is not None:
        return timing_refusal
    return _capture_refusal(name, record, execution)


_RECORD_FIELDS = {"arm", "identity", "pair_key", "status", "metrics",
                  "steps", "stateful", "reset_receipt",
                  "fresh_state_digest", "counterpart_execution",
                  "counterpart_actions", "capture",
                  "counterpart_stateful",
                  "counterpart_reset_receipt",
                  "counterpart_fresh_state_digest"}


def _arm_invalid_reason(name, record):
    """First per-arm refusal for a present, complete arm, or None."""
    if not isinstance(record, dict) or set(record) != _RECORD_FIELDS:
        return f"malformed_arm_record:{name}"
    if not _str_equal(record.get("arm"), name):
        return f"arm_name_mismatch:{name}"
    key = record.get("pair_key")
    if not isinstance(key, dict) \
            or type(key.get("horizon_ticks")) is not int \
            or type(record.get("steps")) is not int \
            or record["steps"] != key["horizon_ticks"]:
        return f"denominator_mismatch:{name}"
    presence = _digest_presence_refusal(name, record)
    if presence is not None:
        return presence
    bounds = _metric_bounds_refusal(name, record)
    if bounds is not None:
        return bounds
    refusal = _execution_refusal(name, record)
    if refusal is not None:
        return refusal
    run_settings = record["pair_key"].get("run_settings")
    disclosure = run_settings.get("external_stochasticity") \
        if isinstance(run_settings, dict) else None
    if type(disclosure) is not str or not disclosure:
        return f"undisclosed_stochasticity:{name}"
    refusal = _receipt_refusal(
        name, record, stateful=record["stateful"],
        receipt=record["reset_receipt"],
        fresh_digest=record["fresh_state_digest"],
        ident=record["identity"],
        missing_reason="missing_reset_receipt",
        mismatch_reason="reset_receipt_mismatch",
        identity_missing_reason="missing_controller_identity")
    if refusal is not None:
        return refusal
    return _receipt_refusal(
        name, record, stateful=record["counterpart_stateful"],
        receipt=record["counterpart_reset_receipt"],
        fresh_digest=record["counterpart_fresh_state_digest"],
        ident=record["pair_key"]["counterpart"],
        missing_reason="missing_counterpart_reset_receipt",
        mismatch_reason="counterpart_reset_receipt_mismatch",
        identity_missing_reason="missing_counterpart_identity")


def evaluate_pair(baseline, candidate):
    """Apply the T17 matching rules; emit a contrast only if all pass.

    Missing slots are collected before present arms are validated,
    so the missing list never depends on validation order: both
    arms absent lists both, and an invalid present arm is recorded
    alongside (never instead of) a missing counterpart slot.
    """
    # Snapshot both records to plain built-in structures
    # before any validation or hashing: every structured
    # input the gate validates and then hashes or compares
    # (receipts, identities, pair keys, executions,
    # captures, metrics, action streams) must be read from
    # one snapshot, so a dict/list subclass overriding
    # items()/get()/__iter__ cannot make validation read
    # stored values while hashing reads presented ones (or
    # vice versa). A record whose keys cannot canonicalize
    # (colliding plain/subclass keys, a hash-raising key, a
    # key nested past the depth bound) is malformed: it
    # enters slot accounting as a present complete record
    # that fails the exact-schema check, so the refusal is
    # a verdict, never an exception escaping the gate.
    def snapshot_record(record, name):
        try:
            return _plain_snapshot(record)
        except _SnapshotRefusal:
            return {"arm": name, "status": "complete"}

    baseline = snapshot_record(baseline, "baseline")
    candidate = snapshot_record(candidate, "candidate")
    records = {"baseline": baseline, "candidate": candidate}
    denominator = {"attempted": 1, "evaluable": 0, "missing": [],
                   "invalid": []}

    def refuse(status, reason):
        return {"status": status, "reason": reason, "contrast": None,
                "denominator": denominator}

    # Slot accounting comes first and never short-circuits: a
    # record claiming the other slot's arm name (complete or
    # errored) leaves its own slot missing and records the
    # duplicate reason, so downstream denominator accounting
    # always sees the failed slot.
    missing = []
    invalid = []
    duplicate = None
    for name, record in records.items():
        if record is None:
            missing.append(name)
            continue
        arm_name = record.get("arm") if isinstance(record, dict) else None
        if type(arm_name) is not str or arm_name != name:
            missing.append(name)
            if type(arm_name) is str and arm_name in records:
                duplicate = f"duplicate_arm:{name}"
                invalid.append(duplicate)
            else:
                invalid.append(f"arm_name_mismatch:{name}")
            continue
        status = record.get("status")
        if type(status) is not str or status != "complete":
            missing.append(name)
            continue
        reason = _arm_invalid_reason(name, record)
        if reason is not None:
            invalid.append(reason)
    denominator["missing"] = missing
    denominator["invalid"] = invalid
    if duplicate is not None:
        return refuse("non_evaluable", duplicate)
    if missing:
        first = missing[0]
        record = records[first]
        raw_status = record.get("status") \
            if isinstance(record, dict) else None
        status = raw_status if type(raw_status) is str else "missing"
        return refuse("missing_pair", f"arm_{status}:{first}")
    if invalid:
        return refuse("non_evaluable", invalid[0])

    for field in _KEY_FIELDS:
        if field == "counterpart":
            if not _counterpart_key_equal(baseline["pair_key"][field],
                                          candidate["pair_key"][field]):
                return refuse("non_evaluable", "counterpart_identity_mismatch")
        elif not _key_field_equal(baseline["pair_key"][field],
                                  candidate["pair_key"][field]):
            return refuse("non_evaluable",
                          _FIELD_REASONS.get(field, f"pair_key_mismatch:{field}"))

    baseline_digest = _identity_digest(baseline["identity"])
    candidate_digest = _identity_digest(candidate["identity"])
    if baseline_digest is None:
        return refuse("non_evaluable", "missing_controller_identity:baseline")
    if candidate_digest is None:
        return refuse("non_evaluable",
                      "missing_controller_identity:candidate")
    if _digests_equal(baseline_digest, candidate_digest):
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


# ---------------------------------------------------------------------------
# T19 handoff: gate denominator -> downstream encounter row
# ---------------------------------------------------------------------------

# T19's encounter input allowlist (tools/study/crosswalk_cohort.py
# _ENCOUNTER_KEYS on work/T19-card). A downstream row carries no
# denominator field — T19 refuses unrecognized fields — so a
# missing arm travels as a null outcome plus a reason string.
_T19_ENCOUNTER_KEYS = frozenset({
    "recording_id", "encounter_id", "changed_role", "counterpart_id",
    "frame_count", "baseline", "candidate", "baseline_id",
    "candidate_id"})


def handoff_missing_reason(verdict):
    """Reason string a downstream encounter row must carry.

    Format: ``arm_missing:<slot>`` per missing slot, joined by
    ``;`` in slot order, with ``:duplicate_arm`` appended when
    the slot failed as a duplicate (e.g.
    ``arm_missing:candidate:duplicate_arm``). T19 derives the
    base ``arm_missing:<slot>`` from the null outcome itself;
    the duplicate suffix is the detail T19 must preserve so a
    duplicate failure is never silently reduced to a plain
    missing arm downstream.
    """
    denominator = verdict["denominator"]
    reasons = []
    for slot in denominator["missing"]:
        reason = f"arm_missing:{slot}"
        if f"duplicate_arm:{slot}" in denominator["invalid"]:
            reason += ":duplicate_arm"
        reasons.append(reason)
    return ";".join(reasons) if reasons else None


def t19_encounter_row(verdict, *, recording_id, encounter_id,
                      changed_role, counterpart_id, frame_count,
                      baseline_id, candidate_id,
                      baseline_outcome, candidate_outcome):
    """Build the T19-shaped encounter row for a gate verdict.

    The T17 denominator is gate-side accounting only and never
    rides on the row: missing slots carry a null outcome (T19
    counts them from the null), and the missing detail travels
    in the reason string returned alongside the row.
    """
    missing = set(verdict["denominator"]["missing"])
    row = {
        "recording_id": recording_id,
        "encounter_id": encounter_id,
        "changed_role": changed_role,
        "counterpart_id": counterpart_id,
        "frame_count": frame_count,
        "baseline": None if "baseline" in missing else baseline_outcome,
        "candidate": None if "candidate" in missing else candidate_outcome,
        "baseline_id": baseline_id,
        "candidate_id": candidate_id,
    }
    return {"row": row, "missing_reason": handoff_missing_reason(verdict)}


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
        left = execute_arm(scenario, STOP_CAR, sdk_walker_policy(), key=key)
        right = execute_arm(scenario, FAST_CAR, sdk_walker_policy(), key=key)
        self.assertEqual([f["actions"]["walker"] for f in left["frames"]],
                         [f["actions"]["walker"] for f in right["frames"]])
        baseline = arm_from_execution("baseline", STOP_IDENTITY, key, left)
        candidate = arm_from_execution("candidate", FAST_IDENTITY, key, right)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "evaluable")
        self.assertEqual(verdict["contrast"]["joint_success_delta"], 0)
        self.assertEqual(verdict["contrast"]["overlap_episodes_delta"], 0)

    def test_valid_pair_produces_contrast(self):
        left = execute_arm(self.scenario, STOP_CAR, sdk_walker_policy(),
                           key=self.key)
        right = execute_arm(self.scenario, FAST_CAR, sdk_walker_policy(),
                            key=self.key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, left)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, right)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "evaluable")
        self.assertEqual(verdict["denominator"],
                         {"attempted": 1, "evaluable": 1, "missing": [],
                          "invalid": []})
        self.assertEqual(verdict["contrast"]["joint_success_delta"], 1)
        self.assertEqual(verdict["contrast"]["overlap_episodes_delta"], 0)


class PairKeyRefusalTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario()
        self.key = pair_key(scenario=self.scenario)
        executed = execute_arm(self.scenario, STOP_CAR,
                               sdk_walker_policy(), key=self.key)
        self.baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                           self.key, executed)
        self.candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                            self.key, executed)

    def _mutated_candidate(self, mutate):
        candidate = copy.deepcopy(self.candidate)
        mutate(candidate["pair_key"])
        # The arm was executed under its declared key, so the
        # execution record binds the mutated counterpart digest
        # (captured actions and their digest are unchanged).
        candidate["counterpart_execution"]["counterpart_digest"] = \
            _identity_digest(candidate["pair_key"]["counterpart"])
        return candidate

    def test_pair_key_field_mutations_refuse(self):
        mutations = {
            "backend_build": lambda k: k["backend_build"].update(
                build_digest=_digest("other-build")),
            "scenario_sha256": lambda k: k.update(
                scenario_sha256=scenario_digest(_scenario(car_x=-12.0))),
            "role": lambda k: k.update(role="walker"),
            "seed": lambda k: k.update(seed=k["seed"] ^ 1),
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
                    # denominator check (covered separately): steps,
                    # captured actions, invocation count, and the
                    # action-stream digest all bind the mutated
                    # horizon.
                    horizon = candidate["pair_key"]["horizon_ticks"]
                    candidate["steps"] = horizon
                    candidate["counterpart_actions"] = {
                        tick: action for tick, action in
                        candidate["counterpart_actions"].items()
                        if tick <= horizon}
                    execution = candidate["counterpart_execution"]
                    execution["policy_invocations"] = horizon
                    execution["action_stream_digest"] = _actions_digest(
                        candidate["counterpart_actions"])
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
        delayed_capture = execute_arm(self.scenario, FAST_CAR,
                                      sdk_walker_policy(),
                                      key=candidate_key, delay=delay)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       candidate_key, delayed_capture)
        verdict = evaluate_pair(self.baseline, candidate)
        self.assertEqual(verdict["reason"], "latency_mode_mismatch")
        self.assertIsNone(verdict["contrast"])

    def test_delayed_execution_under_synchronous_key_refuses(self):
        # The pair key declares synchronous timing, but the
        # candidate arm was actually executed with a modeled
        # delay: the execution timing evidence binds the
        # actual class, so the gate refuses instead of
        # comparing a delayed arm as if it were synchronous.
        delay = TimingDelay("walker", observation_ticks=3,
                            actuation_ticks=2)
        delayed = execute_arm(self.scenario, FAST_CAR,
                              sdk_walker_policy(), key=self.key,
                              delay=delay)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, delayed)
        verdict = evaluate_pair(self.baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "latency_execution_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_declared_delayed_pair_is_evaluable(self):
        # Positive control: both arms actually delayed under a
        # key declaring that exact delay class.
        delay = TimingDelay("walker", observation_ticks=3,
                            actuation_ticks=2)
        delayed_key = pair_key(
            scenario=self.scenario,
            latency={"mode": "simulated_delay", "role": "walker",
                     "observation_ticks": 3, "actuation_ticks": 2,
                     "warmup": "neutral_fallback_until_history_fills"})
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, delayed_key,
            execute_arm(self.scenario, STOP_CAR, sdk_walker_policy(),
                        key=delayed_key, delay=delay))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, delayed_key,
            execute_arm(self.scenario, FAST_CAR, sdk_walker_policy(),
                        key=delayed_key, delay=delay))
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "evaluable")
        self.assertIsNotNone(verdict["contrast"])

    def test_timing_evidence_tamper_refuses(self):
        delay = TimingDelay("walker", observation_ticks=3,
                            actuation_ticks=2)
        delayed_key = pair_key(
            scenario=self.scenario,
            latency={"mode": "simulated_delay", "role": "walker",
                     "observation_ticks": 3, "actuation_ticks": 2,
                     "warmup": "neutral_fallback_until_history_fills"})
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, delayed_key,
            execute_arm(self.scenario, STOP_CAR, sdk_walker_policy(),
                        key=delayed_key, delay=delay))
        executed = execute_arm(self.scenario, FAST_CAR,
                               sdk_walker_policy(), key=delayed_key,
                               delay=delay)

        def candidate_with(execution):
            return arm_from_execution(
                "candidate", FAST_IDENTITY, delayed_key,
                {**executed, "execution": execution})

        # Timing evidence deleted: refused as missing.
        stripped = dict(executed["execution"])
        del stripped["timing"]
        verdict = evaluate_pair(baseline, candidate_with(stripped))
        self.assertEqual(verdict["reason"],
                         "missing_timing_evidence:candidate")
        self.assertIsNone(verdict["contrast"])

        # Observation tick in the log rewritten: the log no
        # longer follows the declared observation lag.
        forged = copy.deepcopy(executed["execution"])
        forged["timing"]["log"][4]["observation_tick"] = 4
        verdict = evaluate_pair(baseline, candidate_with(forged))
        self.assertEqual(verdict["reason"],
                         "timing_log_mismatch:candidate")

        # Generated action rewritten: the captured applied
        # action no longer equals the action generated
        # actuation_ticks earlier.
        forged = copy.deepcopy(executed["execution"])
        forged["timing"]["log"][0]["generated_action"] = {
            "dx": 0.0, "dy": 0.0, "speed": 0.0}
        verdict = evaluate_pair(baseline, candidate_with(forged))
        self.assertEqual(verdict["reason"],
                         "timing_log_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_timing_relabel_refuses(self):
        # The executed timing class is reconstructed from the
        # capture's recorded streams, not read from the
        # execution timing label (Sol r6 counterexample:
        # replacing only execution["timing"] with
        # {"delay": None, "log": []} on a genuinely delayed
        # candidate returned evaluable). Relabeling the label
        # alone now refuses: the capture streams still
        # reconstruct observation lag 3 / actuation lag 2.
        delay = TimingDelay("walker", observation_ticks=3,
                            actuation_ticks=2)
        delayed = execute_arm(self.scenario, FAST_CAR,
                              sdk_walker_policy(), key=self.key,
                              delay=delay)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, delayed)
        verdict = evaluate_pair(self.baseline, candidate)
        self.assertEqual(verdict["reason"],
                         "latency_execution_mismatch:candidate")

        relabeled = copy.deepcopy(delayed)
        relabeled["execution"]["timing"] = {"delay": None, "log": []}
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, relabeled)
        verdict = evaluate_pair(self.baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "latency_execution_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

        # Same relabel under a key declaring the delay: the
        # label disagrees with the reconstructed class.
        delayed_key = pair_key(
            scenario=self.scenario,
            latency={"mode": "simulated_delay", "role": "walker",
                     "observation_ticks": 3, "actuation_ticks": 2,
                     "warmup": "neutral_fallback_until_history_fills"})
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, delayed_key,
            execute_arm(self.scenario, STOP_CAR, sdk_walker_policy(),
                        key=delayed_key, delay=delay))
        genuine = execute_arm(self.scenario, FAST_CAR,
                              sdk_walker_policy(), key=delayed_key,
                              delay=delay)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       delayed_key, genuine)
        self.assertEqual(evaluate_pair(baseline, candidate)["status"],
                         "evaluable")

        relabeled = copy.deepcopy(genuine)
        relabeled["execution"]["timing"] = {"delay": None, "log": []}
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       delayed_key, relabeled)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "latency_execution_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

        # Capture timing streams rewritten to look synchronous
        # (generated := applied, observation lag erased) with
        # the capture digest rehashed, label left delayed: the
        # reconstruction derives synchronous, which disagrees
        # with the declared delayed class.
        forged = copy.deepcopy(genuine)
        for role in ("car", "walker"):
            for entry in forged["capture"]["timing"]["roles"][role]:
                tick = entry["tick"]
                entry["observation_tick"] = tick - 1
                entry["applied_generated_tick"] = tick
                entry["generated_action"] = dict(
                    forged["capture"]["actions"][str(tick)][role])
        forged["execution"]["capture_digest"] = _digest(forged["capture"])
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       delayed_key, forged)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "latency_execution_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

        # Capture timing streams deleted outright: no executed
        # timing evidence, refused (absence is not synchronous
        # evidence).
        forged = copy.deepcopy(genuine)
        del forged["capture"]["timing"]
        forged["execution"]["capture_digest"] = _digest(forged["capture"])
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       delayed_key, forged)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertIsNone(verdict["contrast"])

    def test_timing_boundary_ambiguity_refuses(self):
        # Sol r7 counterexamples: at horizon boundaries the
        # capture streams are compatible with several lag
        # settings, so a label-only relabel passed. Exact
        # reconstruction requires the streams to establish
        # exactly one timing class; ambiguous boundary pairs
        # refuse latency_class_not_established instead of
        # accepting the declared label.
        walker = sdk_walker_policy()
        walker_identity = _executed_counterpart_identity(walker, "walker")

        def delayed_latency(obs_lag, act_lag):
            return {"mode": "simulated_delay", "role": "walker",
                    "observation_ticks": obs_lag,
                    "actuation_ticks": act_lag,
                    "warmup": "neutral_fallback_until_history_fills"}

        def build(horizon, latency, baseline_delay, candidate_delay,
                  edit=None):
            scenario = _scenario(horizon=horizon)
            key = pair_key(scenario=scenario,
                           counterpart=walker_identity,
                           latency=latency)
            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, walker, key=key,
                            delay=baseline_delay))
            executed = execute_arm(scenario, FAST_CAR, walker, key=key,
                                   delay=candidate_delay)
            if edit is not None:
                edit(executed)
            candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                           key, executed)
            return evaluate_pair(baseline, candidate)

        # Horizon 1, observation lag 1 candidate relabeled
        # synchronous under a synchronous key (capture
        # untouched): the streams admit lag 0 and lag 1, so
        # no class is established.
        verdict = build(
            1, {"mode": "synchronous"}, None,
            TimingDelay("walker", observation_ticks=1,
                        actuation_ticks=0),
            edit=lambda executed: executed["execution"].__setitem__(
                "timing", {"delay": None, "log": []}))
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertTrue(verdict["reason"].startswith(
            "latency_class_not_established:"))
        self.assertIsNone(verdict["contrast"])

        # The honest horizon-1 lag-1 pair refuses the same
        # way: its streams do not uniquely establish lag 1.
        lag_one = TimingDelay("walker", observation_ticks=1,
                              actuation_ticks=0)
        verdict = build(1, delayed_latency(1, 0), lag_one, lag_one)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertTrue(verdict["reason"].startswith(
            "latency_class_not_established:"))

        # Horizon 2, actuation lag 3 candidate relabeled
        # lag 2 under a lag-2 key (fallback-only capture
        # untouched): lags 2..20 all produce these streams.
        verdict = build(
            2, delayed_latency(0, 2),
            TimingDelay("walker", observation_ticks=0,
                        actuation_ticks=2),
            TimingDelay("walker", observation_ticks=0,
                        actuation_ticks=3),
            edit=lambda executed: executed["execution"]["timing"][
                "delay"].update(actuation_ticks=2))
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertTrue(verdict["reason"].startswith(
            "latency_class_not_established:"))
        self.assertIsNone(verdict["contrast"])

        # Positive control: horizon 21 with observation
        # lag 20 uniquely establishes its class (lag 19
        # would advance the observation at tick 21), so the
        # honest boundary pair evaluates.
        lag_twenty = TimingDelay("walker", observation_ticks=20,
                                 actuation_ticks=0)
        verdict = build(21, delayed_latency(20, 0),
                        lag_twenty, lag_twenty)
        self.assertEqual(verdict["status"], "evaluable")
        self.assertIsNotNone(verdict["contrast"])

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
        self.executed = execute_arm(self.scenario, STOP_CAR,
                                    sdk_walker_policy(), key=self.key)
        self.metrics = self.executed["result"]["metrics"]

    def test_identity_is_digest_not_label(self):
        same_code_a = identity("label-a", {"controller": "x", "throttle": 0.5})
        same_code_b = identity("label-b", {"controller": "x", "throttle": 0.5})
        baseline = arm_from_execution("baseline", same_code_a, self.key,
                                      self.executed)
        candidate = arm_from_execution("candidate", same_code_b, self.key,
                                       self.executed)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["reason"], "non_distinct_identity")

        # Same label, different code digest: distinct identities.
        other_code = identity("label-a", {"controller": "x", "throttle": 0.85})
        candidate = arm_from_execution("candidate", other_code, self.key,
                                       self.executed)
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

    def test_absent_identity_digests_refuse(self):
        # An absent digest is never an identity: two absent
        # digests do not match each other, and an absent digest
        # on either side of any comparison refuses by name.
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, self.executed)
        self.assertEqual(evaluate_pair(baseline, candidate)["status"],
                         "evaluable")
        self.assertIsNone(_identity_digest(None))
        self.assertIsNone(_identity_digest({"code_digest": "",
                                            "config_digest": ""}))
        self.assertIsNone(_identity_digest({"code_digest": "abc",
                                            "config_digest": "def"}))
        self.assertFalse(_counterpart_key_equal(
            {"mode": "fresh_responsive"}, {"mode": "fresh_responsive"}))
        self.assertFalse(_counterpart_key_equal(
            {"code_digest": "", "config_digest": "",
             "mode": "fresh_responsive"},
            {"code_digest": "", "config_digest": "",
             "mode": "fresh_responsive"}))

        # Both executed and declared counterpart digests absent
        # (the exact Sol r5 probe): refused, never evaluable.
        both_absent = [copy.deepcopy(baseline), copy.deepcopy(candidate)]
        for arm in both_absent:
            arm["pair_key"] = {**self.key,
                               "counterpart": {"mode": "fresh_responsive"}}
            del arm["counterpart_execution"]["counterpart_digest"]
        verdict = evaluate_pair(*both_absent)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "missing_counterpart_identity:baseline")
        self.assertEqual(
            verdict["denominator"]["invalid"],
            ["missing_counterpart_identity:baseline",
             "missing_counterpart_identity:candidate"])
        self.assertIsNone(verdict["contrast"])

        # Declared digests absent, executed digest genuine.
        declared_absent = [copy.deepcopy(baseline),
                           copy.deepcopy(candidate)]
        for arm in declared_absent:
            arm["pair_key"] = {**self.key, "counterpart": {
                "label": "sdk-walker", "mode": "fresh_responsive"}}
        verdict = evaluate_pair(*declared_absent)
        self.assertEqual(verdict["reason"],
                         "missing_counterpart_identity:baseline")
        self.assertIsNone(verdict["contrast"])

        # Executed digest absent/None/empty/malformed, declared
        # digest genuine: refused as missing executed identity.
        for label, mutate in (
                ("deleted", lambda e: e.pop("counterpart_digest")),
                ("none", lambda e: e.update(counterpart_digest=None)),
                ("empty", lambda e: e.update(counterpart_digest="")),
                ("malformed", lambda e: e.update(counterpart_digest="abc"))):
            with self.subTest(executed_digest=label):
                forged = copy.deepcopy(candidate)
                mutate(forged["counterpart_execution"])
                verdict = evaluate_pair(baseline, forged)
                self.assertEqual(verdict["status"], "non_evaluable")
                self.assertEqual(
                    verdict["reason"],
                    "missing_executed_counterpart_identity:candidate")
                self.assertIsNone(verdict["contrast"])

        # Empty-string declared digests on both arms, executed
        # digest also empty: refused, not "" == "".
        empty = [copy.deepcopy(baseline), copy.deepcopy(candidate)]
        for arm in empty:
            arm["pair_key"] = {**self.key, "counterpart": {
                "label": "sdk-walker", "code_digest": "",
                "config_digest": "", "mode": "fresh_responsive"}}
            arm["counterpart_execution"]["counterpart_digest"] = ""
        verdict = evaluate_pair(*empty)
        self.assertEqual(verdict["reason"],
                         "missing_counterpart_identity:baseline")
        self.assertIsNone(verdict["contrast"])

        # Changed-role controller identity absent: one side,
        # then both sides (both-absent must not pass as
        # distinct, nor as a match).
        forged = copy.deepcopy(candidate)
        forged["identity"] = {"label": "fast-car-v1"}
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["reason"],
                         "missing_controller_identity:candidate")
        both = [copy.deepcopy(baseline), copy.deepcopy(candidate)]
        for arm in both:
            arm["identity"] = {"label": arm["identity"]["label"]}
        verdict = evaluate_pair(*both)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "missing_controller_identity:baseline")
        self.assertIsNone(verdict["contrast"])

    def test_nested_globals_spoof_refuses(self):
        # A factory rebuilt with the genuine factory's bytecode
        # but a swapped ``illustrative_action`` global behaves
        # differently at the scenario start. The executed
        # identity binds globals referenced from nested code
        # objects (the SDK call lives in the nested ``act``
        # closure), so the spoof's fingerprint differs and the
        # gate refuses it under the genuine key.
        genuine = sdk_walker_policy()

        def off_probe(role, request):
            if request["ego"]["y"] == -6.0 and request["nearby"] \
                    and request["nearby"][0]["x"] == -14.0:
                return {"dx": 0, "dy": 0, "speed": 0}
            return illustrative_action(role, request)

        factory = genuine.factory
        alt = types.FunctionType(
            factory.__code__,
            {**factory.__globals__, "illustrative_action": off_probe},
            factory.__name__, factory.__defaults__, factory.__closure__)
        self.assertNotEqual(_function_digest(factory),
                            _function_digest(alt))
        spoof = LocalPolicy(genuine.name, alt)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        spoofed = execute_arm(self.scenario, FAST_CAR, spoof,
                              key=self.key)
        genuine_run = execute_arm(self.scenario, FAST_CAR, genuine,
                                  key=self.key)
        self.assertNotEqual(
            spoofed["counterpart_actions"][1],
            genuine_run["counterpart_actions"][1])
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, spoofed)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_lying_digest_subclass_refuses(self):
        # Digest equality is exact and override-proof: a str
        # subclass whose __eq__/__ne__ lie must never make an
        # unequal digest compare equal (Sol r6 counterexample:
        # LyingDigest("0" * 64) as the executed counterpart
        # digest returned evaluable). Only a plain str holding
        # 64 hex characters is a digest; subclass instances
        # refuse as missing wherever a digest is compared.
        class LyingDigest(str):
            def __eq__(self, other):
                return True

            def __ne__(self, other):
                return False

        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, self.executed)
        self.assertEqual(evaluate_pair(baseline, candidate)["status"],
                         "evaluable")
        genuine = candidate["counterpart_execution"]["counterpart_digest"]
        self.assertFalse(_is_digest(LyingDigest("0" * 64)))
        self.assertFalse(_is_digest(LyingDigest(genuine)))
        self.assertFalse(_digests_equal(LyingDigest("0" * 64), genuine))
        self.assertFalse(_digests_equal(LyingDigest(genuine), genuine))
        self.assertIsNone(_identity_digest(
            {"code_digest": LyingDigest("0" * 64),
             "config_digest": LyingDigest("0" * 64)}))
        self.assertFalse(_counterpart_key_equal(
            {"code_digest": LyingDigest("0" * 64),
             "config_digest": LyingDigest("0" * 64),
             "mode": "fresh_responsive"},
            {"code_digest": LyingDigest("0" * 64),
             "config_digest": LyingDigest("0" * 64),
             "mode": "fresh_responsive"}))

        # The Sol r6 probe: only the candidate's executed
        # counterpart digest replaced by the lying subclass.
        forged = copy.deepcopy(candidate)
        forged["counterpart_execution"]["counterpart_digest"] = \
            LyingDigest("0" * 64)
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "missing_executed_counterpart_identity:candidate")
        self.assertIsNone(verdict["contrast"])

        # A subclass holding the genuine characters is still
        # not a digest: exact type is required.
        forged = copy.deepcopy(candidate)
        forged["counterpart_execution"]["counterpart_digest"] = \
            LyingDigest(genuine)
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(
            verdict["reason"],
            "missing_executed_counterpart_identity:candidate")

        # Declared counterpart, build, scenario, capture, and
        # action-stream digests refuse the same way.
        forged = copy.deepcopy(candidate)
        forged["pair_key"]["counterpart"]["code_digest"] = \
            LyingDigest(forged["pair_key"]["counterpart"]["code_digest"])
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["reason"],
                         "missing_counterpart_identity:candidate")

        forged = copy.deepcopy(candidate)
        forged["pair_key"]["backend_build"]["build_digest"] = \
            LyingDigest("0" * 64)
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["reason"],
                         "missing_build_digest:candidate")

        forged = copy.deepcopy(candidate)
        forged["pair_key"]["scenario_sha256"] = LyingDigest("0" * 64)
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["reason"],
                         "missing_scenario_digest:candidate")

        forged = copy.deepcopy(candidate)
        forged["counterpart_execution"]["capture_digest"] = \
            LyingDigest("0" * 64)
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["reason"],
                         "missing_capture_digest:candidate")

        forged = copy.deepcopy(candidate)
        forged["counterpart_execution"]["action_stream_digest"] = \
            LyingDigest("0" * 64)
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["reason"],
                         "missing_action_stream_digest:candidate")

        # A receipt whose controller_digest is a lying subclass
        # (wrong characters, lying equality) cannot match.
        fresh_digest = _digest({"runs": 0})
        receipt = reset_receipt("candidate", self.key, FAST_IDENTITY,
                                fresh_digest)
        receipt["controller_digest"] = LyingDigest("0" * 64)
        stateful = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, self.executed,
            stateful=True, fresh_state_digest=fresh_digest,
            reset_receipt=receipt)
        verdict = evaluate_pair(baseline, stateful)
        self.assertEqual(verdict["reason"],
                         "reset_receipt_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_deep_global_change_beyond_old_cap_refuses(self):
        # Identity recursion is not depth-capped (Sol r6
        # counterexample): in factory -> act -> helper -> leaf,
        # changing a global read by leaf only at tick 0 with
        # car speed 0 preserved both digests under the old cap
        # (the tick-0 probes then used speed 2) while the
        # actual first walker action changed. Full recursion
        # with cycle detection binds the deep global, and the
        # widened probes cover tick 0 at speed 0.
        # Defined in a fresh module namespace so leaf/helper
        # are globals (as in Sol's probe), not closure cells.
        namespace = {}
        exec("def leaf(obs):\n"
             "    if obs.tick == 0 and obs.car.speed == 0.0:\n"
             "        return INITIAL\n"
             "    return {'dx': 0, 'dy': 1, 'speed': 0.75}\n"
             "def helper(obs):\n"
             "    return leaf(obs)\n"
             "def factory(ctx):\n"
             "    return lambda obs: helper(obs)\n", namespace)
        leaf = namespace["leaf"]
        helper = namespace["helper"]
        factory = namespace["factory"]

        def replace_global(fn, name, value):
            return types.FunctionType(
                fn.__code__, {**fn.__globals__, name: value},
                fn.__name__, fn.__defaults__, fn.__closure__)

        leaf_walk = replace_global(
            leaf, "INITIAL", {"dx": 0, "dy": 1, "speed": 0.75})
        leaf_stop = replace_global(
            leaf, "INITIAL", {"dx": 0, "dy": 0, "speed": 0})
        factory_walk = replace_global(
            factory, "helper",
            replace_global(helper, "leaf", leaf_walk))
        factory_stop = replace_global(
            factory, "helper",
            replace_global(helper, "leaf", leaf_stop))
        self.assertNotEqual(_function_digest(factory_walk),
                            _function_digest(factory_stop))
        policy_walk = LocalPolicy("depth-walker", factory_walk)
        policy_stop = LocalPolicy("depth-walker", factory_stop)
        self.assertNotEqual(
            _behavior_digest(policy_walk, "walker", FIXTURE_SEED),
            _behavior_digest(policy_stop, "walker", FIXTURE_SEED))
        identity_walk = _executed_counterpart_identity(policy_walk,
                                                       "walker")
        self.assertNotEqual(
            _identity_digest(identity_walk),
            _identity_digest(_executed_counterpart_identity(
                policy_stop, "walker")))

        key = pair_key(scenario=self.scenario,
                       counterpart=identity_walk)
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(self.scenario, STOP_CAR, policy_walk, key=key))
        genuine = execute_arm(self.scenario, FAST_CAR, policy_walk,
                              key=key)
        swapped = execute_arm(self.scenario, FAST_CAR, policy_stop,
                              key=key)
        # The deep global change is behavioral at the very
        # first tick: walking versus stopping.
        self.assertEqual(genuine["counterpart_actions"][1],
                         {"dx": 0.0, "dy": 1.0, "speed": 0.75})
        self.assertEqual(swapped["counterpart_actions"][1],
                         {"dx": 0.0, "dy": 0.0, "speed": 0.0})
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       key, swapped)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_recursive_identity_cycles_and_depth(self):
        # Full recursion terminates on cycles and binds content
        # at any depth: function cycles, container cycles,
        # deeply nested containers, and callable-object state.
        def cyclic(obs):
            return cyclic if obs is None else 1

        self.assertTrue(_is_digest(_function_digest(cyclic)))

        nested = []
        nested.append(nested)
        self.assertTrue(_is_digest(_digest(_canonical_value(nested))))

        def deep(value, depth):
            return value if depth == 0 else [deep(value, depth - 1)]

        self.assertNotEqual(_canonical_value(deep(1, 12)),
                            _canonical_value(deep(2, 12)))

        class Gate:
            def __init__(self, speed):
                self.speed = speed

            def __call__(self, obs):
                return {"dx": 0, "dy": 1, "speed": self.speed}

        def factory_with(gate):
            def factory(ctx):
                return gate
            return factory

        self.assertNotEqual(
            _function_digest(factory_with(Gate(0.75))),
            _function_digest(factory_with(Gate(0.0))))

        # A callable instance used directly as the factory
        # binds by __call__ code plus instance state.
        class GateFactory:
            def __init__(self, speed):
                self.speed = speed

            def __call__(self, ctx):
                speed = self.speed
                return lambda obs: {"dx": 0, "dy": 1, "speed": speed}

        self.assertNotEqual(
            _identity_digest(_executed_counterpart_identity(
                LocalPolicy("gate-walker", GateFactory(0.75)), "walker")),
            _identity_digest(_executed_counterpart_identity(
                LocalPolicy("gate-walker", GateFactory(0.0)), "walker")))

    def test_distinct_counterparts_module_property_clone_refuse(self):
        # Sol r7 counterexamples: three pairs of distinct
        # counterpart policies whose recorded actions differ at
        # an unprobed tick (tick 13, recorded at step 14) must
        # not share an identity. Modules bind every member
        # value (a self-referential module's SPEED), property
        # getters bind by their getter code, and cloned
        # stdlib functions bind their policy-local lookup
        # tables.
        import html as html_module

        def policies(source, make_globals):
            built = []
            for speed in (0.25, 0.75):
                namespace = make_globals(speed)
                exec(compile(source, "<stdin>", "exec"), namespace)
                built.append(LocalPolicy("same", namespace["factory"]))
            return built

        def check(label, pair):
            scenario = _scenario(horizon=16)
            identities = [_executed_counterpart_identity(policy, "walker")
                          for policy in pair]
            with self.subTest(case=label):
                self.assertNotEqual(identities[0], identities[1])
                key = pair_key(scenario=scenario,
                               counterpart=identities[0])
                baseline = arm_from_execution(
                    "baseline", STOP_IDENTITY, key,
                    execute_arm(scenario, STOP_CAR, pair[0], key=key))
                candidate = arm_from_execution(
                    "candidate", FAST_IDENTITY, key,
                    execute_arm(scenario, FAST_CAR, pair[1], key=key))
                self.assertEqual(
                    baseline["counterpart_actions"][14]["speed"], 0.25)
                self.assertEqual(
                    candidate["counterpart_actions"][14]["speed"], 0.75)
                verdict = evaluate_pair(baseline, candidate)
                self.assertEqual(verdict["status"], "non_evaluable")
                self.assertEqual(
                    verdict["reason"],
                    "counterpart_identity_mismatch:candidate")
                self.assertIsNone(verdict["contrast"])

        def module_globals(speed):
            module = types.ModuleType("fixture_module")
            module.self = module
            module.SPEED = speed
            return {"settings": module}

        check("self-referential module", policies(
            "def factory(ctx):\n"
            " return lambda obs: {'dx':0,'dy':1,"
            "'speed': settings.self.SPEED if obs.tick == 13 else .5}",
            module_globals))

        def property_globals(speed):
            namespace = {"__name__": "fixture_class"}
            exec(f"class Config:\n @property\n"
                 f" def speed(self): return {speed}\n"
                 f" def __repr__(self): raise RuntimeError()",
                 namespace)
            return {"cfg": namespace["Config"]()}

        check("property getter", policies(
            "def factory(ctx):\n"
            " return lambda obs: {'dx':0,'dy':1,"
            "'speed': cfg.speed if obs.tick == 13 else .5}",
            property_globals))

        def clone(function, **overrides):
            return types.FunctionType(
                function.__code__,
                {**function.__globals__, **overrides},
                function.__name__, function.__defaults__,
                function.__closure__)

        def cloned_walker(speed):
            helper = clone(
                html_module._replace_charref,
                _html5={**html_module._html5, "t17;": str(speed)})
            adapter = clone(html_module.unescape,
                            _replace_charref=helper)
            namespace = {"unescape": adapter}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': float(unescape('&t17;'))"
                 " if obs.tick == 13 else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        check("cloned stdlib table",
              [cloned_walker(0.25), cloned_walker(0.75)])

    def test_cycle_topology_distinguishes_counterparts(self):
        # Sol r8 counterexample: graphs a -> b -> a and
        # x -> y -> y received the same cycle token for their
        # back-edges, so a walker branching on G[0][0] is G
        # produced speeds 0.25 and 0.75 at step 14 under
        # matching executed digests. Cycle tokens now carry
        # the back-reference distance, so aliasing topologies
        # that differ carry different identities.
        a = []
        b = [a]
        a.append(b)
        y = []
        y.append(y)
        x = [y]
        self.assertNotEqual(_canonical_value(a), _canonical_value(x))
        self_loop = []
        self_loop.append(self_loop)
        self.assertNotEqual(_canonical_value(self_loop),
                            _canonical_value(a))

        def graph_policy(graph):
            namespace = {"G": graph}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if G[0][0] is G else 0.75)"
                 " if obs.tick == 13 else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [graph_policy(a), graph_policy(x)]
        identities = [_executed_counterpart_identity(policy, "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_shared_reference_identity_distinguishes(self):
        # Sol r9 counterexample: [shared, shared] and
        # [[], []] have the same tree shape, so memoized
        # subtree tokens matched while a walker branching
        # on graph[0] is graph[1] produced speeds 0.25 and
        # 0.75. Repeat occurrences now bind a ref token
        # carrying the node's first-encounter ordinal, so
        # sharing structure is part of identity.
        shared = []
        aliased = [shared, shared]
        distinct = [[], []]
        self.assertNotEqual(_canonical_value(aliased),
                            _canonical_value(distinct))
        self.assertEqual(_canonical_value(aliased),
                         _canonical_value(aliased))

        def graph_policy(graph):
            namespace = {"G": graph}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if G[0] is G[1] else 0.75)"
                 " if obs.tick == 13 else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [graph_policy(aliased), graph_policy(distinct)]
        identities = [_executed_counterpart_identity(policy, "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])
        # The same aliased policy on both arms still passes:
        # sharing structure binds, it does not refuse.
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_dict_order_and_alias_targets_distinguish(self):
        # Sol r10 counterexample: dict pairs were sorted
        # after ordinal assignment, so {"a": x, "b": y,
        # "c": x} and {"b": y, "a": x, "c": y} digested
        # equal while a walker branching on G["a"] is
        # G["c"] produced 0.25 versus 0.75; an
        # insertion-order-only change passed the same way.
        # Pairs now bind in stored order with ordinals
        # assigned in stored-pair order.
        x = []
        y = []
        aliased = {"a": x, "b": y, "c": x}
        retargeted = {"b": y, "a": x, "c": y}
        self.assertNotEqual(_canonical_value(aliased),
                            _canonical_value(retargeted))
        self.assertEqual(_canonical_value(aliased),
                         _canonical_value(aliased))
        self.assertNotEqual(
            _canonical_value({"a": 1, "b": 2}),
            _canonical_value({"b": 2, "a": 1}))
        self.assertNotEqual(
            _canonical_value(types.MappingProxyType(aliased)),
            _canonical_value(types.MappingProxyType(retargeted)))

        def check_refuses(pair, baseline_speed=0.25):
            identities = [_executed_counterpart_identity(policy,
                                                         "walker")
                          for policy in pair]
            self.assertNotEqual(identities[0], identities[1])
            scenario = _scenario(horizon=16)
            key = pair_key(scenario=scenario,
                           counterpart=identities[0])
            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, pair[0], key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, FAST_CAR, pair[1], key=key))
            self.assertEqual(
                baseline["counterpart_actions"][14]["speed"],
                baseline_speed)
            self.assertEqual(
                candidate["counterpart_actions"][14]["speed"], 0.75)
            verdict = evaluate_pair(baseline, candidate)
            self.assertEqual(verdict["status"], "non_evaluable")
            self.assertEqual(
                verdict["reason"],
                "counterpart_identity_mismatch:candidate")
            self.assertIsNone(verdict["contrast"])
            genuine = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, FAST_CAR, pair[0], key=key))
            self.assertEqual(
                evaluate_pair(baseline, genuine)["status"],
                "evaluable")

        def alias_policy(graph):
            namespace = {"G": graph}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if G['a'] is G['c'] else 0.75)"
                 " if obs.tick == 13 else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        with self.subTest(case="alias target retargeted"):
            check_refuses([alias_policy(aliased),
                           alias_policy(retargeted)])

        def order_policy(config):
            namespace = {"CFG": config}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if next(iter(CFG)) == 'a'"
                 " else 0.75) if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        with self.subTest(case="insertion order only"):
            check_refuses([order_policy({"a": 1, "b": 2}),
                           order_policy({"b": 2, "a": 1})])

        def globals_policy(extra):
            namespace = dict(extra)
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if next(iter(globals())) == 'Z'"
                 " else 0.75) if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        with self.subTest(case="globals() order via dynamic access"):
            # Code reaching the globals mapping dynamically
            # binds every stored pair, so the order of
            # unreferenced entries binds too.
            check_refuses([globals_policy({"Z": 1, "A": 2}),
                           globals_policy({"A": 2, "Z": 1})])

    def test_scalar_alias_identity_distinguishes(self):
        # Sol r10 counterexample: scalars bypassed ordinal
        # assignment, so [x, x] and [x, y] with distinct
        # but equal floats digested equal while a walker
        # branching on G[0] is G[1] produced 0.25 versus
        # 0.75. Exact scalars now take first-encounter
        # ordinals and repeats bind refs.
        fx = float("0.25")
        fy = float("0.25")
        self.assertIsNot(fx, fy)
        self.assertNotEqual(_canonical_value([fx, fx]),
                            _canonical_value([fx, fy]))
        self.assertEqual(_canonical_value([fx, fx]),
                         _canonical_value([fx, fx]))
        ix = int("1000003")
        iy = int("1000003")
        self.assertIsNot(ix, iy)
        self.assertNotEqual(_canonical_value([ix, ix]),
                            _canonical_value([ix, iy]))
        self.assertNotEqual(_canonical_value({"a": fx, "b": fx}),
                            _canonical_value({"a": fx, "b": fy}))

        def graph_policy(graph):
            namespace = {"G": graph}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if G[0] is G[1] else 0.75)"
                 " if obs.tick == 13 else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [graph_policy([fx, fx]), graph_policy([fx, fy])]
        identities = [_executed_counterpart_identity(policy, "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_fingerprint_restored_alias_and_reorder_refuse(self):
        # Sol r10 counterexamples: the per-invocation
        # fingerprint marked every repeat occurrence with
        # the same "seen" token, so switching the third
        # entry of [x, y, x] to y between walker calls
        # (restored after step 14) never poisoned the
        # recorded digest; a temporary dict reorder passed
        # the same way because fingerprint pairs were
        # sorted. Repeats now bind ref ordinals naming
        # their alias target, and pairs keep stored order.
        scenario = _scenario(horizon=16)

        def check_refuses(walker, car):
            declared = _executed_counterpart_identity(walker, "walker")
            key = pair_key(scenario=scenario, counterpart=declared)
            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, walker, key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, car, walker, key=key))
            self.assertEqual(
                baseline["counterpart_actions"][14]["speed"], 0.25)
            self.assertEqual(
                candidate["counterpart_actions"][14]["speed"], 0.75)
            verdict = evaluate_pair(baseline, candidate)
            self.assertEqual(verdict["status"], "non_evaluable")
            self.assertEqual(
                verdict["reason"],
                "counterpart_identity_mismatch:candidate")
            self.assertIsNone(verdict["contrast"])

        with self.subTest(case="restored alias switch"):
            x = []
            y = []
            graph = [x, y, x]
            namespace = {"G": graph}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if G[2] is G[0] else 0.75)"
                 " if obs.tick == 13 else .5}", namespace)
            walker = LocalPolicy("same", namespace["factory"])
            before = _identity_fingerprint(
                namespace["factory"], namespace["factory"])
            graph[2] = y
            switched = _identity_fingerprint(
                namespace["factory"], namespace["factory"])
            graph[2] = x
            self.assertNotEqual(before, switched)
            self.assertEqual(before, _identity_fingerprint(
                namespace["factory"], namespace["factory"]))

            def alias_car(ctx):
                def act(obs):
                    if obs.tick == 5:
                        graph[2] = y
                    if obs.tick == 15:
                        graph[2] = x
                    return {"steer": 0, "throttle": 0.85, "brake": 0}

                return act

            check_refuses(walker, LocalPolicy("alias-car", alias_car))
            self.assertIs(graph[2], x)

        with self.subTest(case="temporary dict reorder"):
            config = {"a": 1, "b": 2}
            namespace = {"CFG": config}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if next(iter(CFG)) == 'a'"
                 " else 0.75) if obs.tick == 13 else .5}",
                 namespace)
            walker = LocalPolicy("same", namespace["factory"])
            before = _identity_fingerprint(
                namespace["factory"], namespace["factory"])
            config["a"] = config.pop("a")
            reordered = _identity_fingerprint(
                namespace["factory"], namespace["factory"])
            config["b"] = config.pop("b")
            self.assertNotEqual(before, reordered)
            self.assertEqual(before, _identity_fingerprint(
                namespace["factory"], namespace["factory"]))

            def reorder_car(ctx):
                def act(obs):
                    if obs.tick == 10:
                        config["a"] = config.pop("a")
                    if obs.tick == 14:
                        config["b"] = config.pop("b")
                    return {"steer": 0, "throttle": 0.85, "brake": 0}

                return act

            check_refuses(walker,
                          LocalPolicy("reorder-car", reorder_car))
            self.assertEqual(list(config), ["a", "b"])

    def test_set_order_and_alias_targets_distinguish(self):
        # Sol r11 counterexample: sets built by inserting
        # 1, 9 and 9, 1 iterate differently but shared an
        # identity (member digests were sorted after
        # ordinal assignment), and a temporary switch that
        # rebuilt the set in the other order while
        # retargeting an outside reference from 1 to 9
        # left the fingerprint equal. Members now traverse
        # in canonical order with ordinals assigned in
        # that order, and the iteration permutation binds
        # separately. Exercised with frozensets: every
        # mutable set now refuses outright, because its
        # future pop() order cannot be certified without
        # mutating it (Sol r12, r13B, covered by
        # test_set_pop_order_refuses).
        def make_set(order):
            return frozenset(order)

        forward = make_set([1, 9])
        reversed_order = make_set([9, 1])
        self.assertEqual(list(forward), [1, 9])
        self.assertEqual(list(reversed_order), [9, 1])
        self.assertNotEqual(_canonical_value(forward),
                            _canonical_value(reversed_order))
        self.assertEqual(_canonical_value(forward),
                         _canonical_value(forward))

        def set_policy(values):
            namespace = {"G": values}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if next(iter(G)) == 1"
                 " else 0.75) if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [set_policy(forward), set_policy(reversed_order)]
        identities = [_executed_counterpart_identity(policy, "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

        with self.subTest(case="tied structural elements"):
            # Elements with equal structural digests (same
            # hash, same state) order canonically by
            # iteration position; an outside reference to
            # one of them still binds its alias target, so
            # rebuilding the set in the other insertion
            # order changes both canonical form and
            # fingerprint.
            class Tok:
                def __init__(self, h):
                    self.h = h

                def __hash__(self):
                    return self.h

                def __eq__(self, other):
                    return self is other

            tok_a, tok_b = Tok(7), Tok(7)

            def tied_set(first, second):
                return frozenset([first, second])

            tied_forward = tied_set(tok_a, tok_b)
            tied_reversed = tied_set(tok_b, tok_a)
            self.assertIsNot(next(iter(tied_forward)),
                             next(iter(tied_reversed)))
            self.assertNotEqual(
                _canonical_value([tok_a, tied_forward]),
                _canonical_value([tok_a, tied_reversed]))
            holder = [tok_a]
            graph = [tied_forward, holder]
            namespace = {"G": graph}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if G[1][0] is next(iter(G[0]))"
                 " else 0.75) if obs.tick == 13 else .5}",
                 namespace)
            factory = namespace["factory"]
            before = _identity_fingerprint(factory, factory)
            graph[0] = tied_reversed
            switched = _identity_fingerprint(factory, factory)
            graph[0] = tied_forward
            self.assertNotEqual(before, switched)
            self.assertEqual(before, _identity_fingerprint(
                factory, factory))

        with self.subTest(case="fingerprint switch retargets ref"):
            holder = [1]
            live_set = make_set([1, 9])
            graph = [live_set, holder]
            namespace = {"G": graph}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if G[1][0] == 1"
                 " else 0.75) if obs.tick == 13 else .5}",
                 namespace)
            walker = LocalPolicy("same", namespace["factory"])
            factory = namespace["factory"]
            before = _identity_fingerprint(factory, factory)
            graph[0] = make_set([9, 1])
            holder[0] = 9
            switched = _identity_fingerprint(factory, factory)
            graph[0] = live_set
            holder[0] = 1
            self.assertNotEqual(before, switched)
            self.assertEqual(before, _identity_fingerprint(
                factory, factory))

            def switch_car(ctx):
                def act(obs):
                    if obs.tick == 5:
                        graph[0] = make_set([9, 1])
                        holder[0] = 9
                    if obs.tick == 15:
                        graph[0] = live_set
                        holder[0] = 1
                    return {"steer": 0, "throttle": 0.85,
                            "brake": 0}

                return act

            declared = _executed_counterpart_identity(
                walker, "walker")
            switch_key = pair_key(scenario=scenario,
                                  counterpart=declared)
            base = arm_from_execution(
                "baseline", STOP_IDENTITY, switch_key,
                execute_arm(scenario, STOP_CAR, walker,
                            key=switch_key))
            cand = arm_from_execution(
                "candidate", FAST_IDENTITY, switch_key,
                execute_arm(scenario, LocalPolicy("switch-car",
                                                  switch_car),
                            walker, key=switch_key))
            self.assertEqual(
                base["counterpart_actions"][14]["speed"], 0.25)
            self.assertEqual(
                cand["counterpart_actions"][14]["speed"], 0.75)
            verdict = evaluate_pair(base, cand)
            self.assertEqual(verdict["status"], "non_evaluable")
            self.assertEqual(
                verdict["reason"],
                "counterpart_identity_mismatch:candidate")

    def test_mappingproxy_backing_alias_distinguishes(self):
        # Sol r11 counterexample: [D, proxy(D)] and
        # [D, proxy(D.copy())] digested equal because the
        # proxy bound only its pairs; a walker writing
        # through D and reading through the proxy produced
        # 0.25 versus 0.75 under one identity. The wrapped
        # dict now binds as a graph node, so its alias
        # ordinal distinguishes the two.
        shared = {"rate": 0.25}
        self.assertNotEqual(
            _canonical_value([shared,
                              types.MappingProxyType(shared)]),
            _canonical_value([shared, types.MappingProxyType(
                shared.copy())]))
        self.assertEqual(
            _canonical_value([shared,
                              types.MappingProxyType(shared)]),
            _canonical_value([shared,
                              types.MappingProxyType(shared)]))

        def proxy_policy(shared_backing):
            backing = {"rate": 0.25}
            namespace = {"G": [backing, types.MappingProxyType(
                backing if shared_backing else backing.copy())]}
            exec("def factory(ctx):\n"
                 " def act(obs):\n"
                 "  speed = .5\n"
                 "  if obs.tick == 13:\n"
                 "   old = G[0]['rate']\n"
                 "   G[0]['rate'] = .75\n"
                 "   speed = G[1]['rate']\n"
                 "   G[0]['rate'] = old\n"
                 "  return {'dx':0,'dy':1,'speed':speed}\n"
                 " return act", namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [proxy_policy(False), proxy_policy(True)]
        identities = [_executed_counterpart_identity(policy, "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_globals_lookup_behavior_binds(self):
        # Sol r11 counterexamples: a globals dict subclass
        # supplying RATE through __missing__, and a plain
        # globals dict supplying RATE through a custom
        # __builtins__, both admitted different rates under
        # one identity. A non-exact globals mapping now
        # refuses the identity, and name resolution through
        # __builtins__ binds with the globals.
        class MissingGlobals(dict):
            def __missing__(self, name):
                if name == "RATE":
                    return self.rate
                raise KeyError(name)

        def missing_policy(rate):
            namespace = MissingGlobals()
            namespace.rate = rate
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': RATE if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        for rate in (0.25, 0.75):
            policy = missing_policy(rate)
            self.assertIsNone(_function_digest(policy.factory))
            self.assertIsNone(_identity_fingerprint(
                policy.factory, policy.factory))

        def check_refuses(pair):
            identities = [_executed_counterpart_identity(policy,
                                                         "walker")
                          for policy in pair]
            self.assertNotEqual(identities[0], identities[1])
            scenario = _scenario(horizon=16)
            key = pair_key(scenario=scenario,
                           counterpart=identities[0])
            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, pair[0], key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, FAST_CAR, pair[1], key=key))
            self.assertEqual(
                baseline["counterpart_actions"][14]["speed"], 0.25)
            self.assertEqual(
                candidate["counterpart_actions"][14]["speed"], 0.75)
            verdict = evaluate_pair(baseline, candidate)
            self.assertEqual(verdict["status"], "non_evaluable")
            self.assertEqual(
                verdict["reason"],
                "counterpart_identity_mismatch:candidate")
            genuine = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, FAST_CAR, pair[0], key=key))
            self.assertEqual(
                evaluate_pair(baseline, genuine)["status"],
                "evaluable")

        def builtins_dict_policy(rate):
            namespace = {"__builtins__": {"RATE": rate}}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': RATE if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        with self.subTest(case="custom __builtins__ dict"):
            check_refuses([builtins_dict_policy(0.25),
                           builtins_dict_policy(0.75)])

        def builtins_module_policy(rate):
            module = types.ModuleType("policy_builtins")
            module.RATE = rate
            namespace = {"__builtins__": module}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': RATE if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        with self.subTest(case="custom __builtins__ module"):
            check_refuses([builtins_module_policy(0.25),
                           builtins_module_policy(0.75)])

        with self.subTest(case="genuine builtins resolution"):
            # A referenced name the globals do not store
            # resolves through the genuine builtins: the
            # derivation binds the resolved value. The
            # entry stays absent through execution —
            # function calls never insert it (Sol r14) —
            # so the absent shape binds identically
            # before and after the calls.
            module_code = compile(
                "def factory(ctx):\n"
                " return lambda obs: {'dx':0,'dy':1,"
                "'speed': abs(-0.25) if obs.tick == 13 else .5}",
                "<builtins-resolution>", "exec")
            factory_code = next(
                const for const in module_code.co_consts
                if type(const) is types.CodeType)
            bare_globals = {}
            factory = types.FunctionType(factory_code, bare_globals)
            self.assertNotIn("__builtins__", bare_globals)
            before = _function_digest(factory)
            self.assertTrue(_is_digest(before))
            act = factory(PolicyContext(role="walker", seed=777))
            self.assertEqual(act(Observation(
                13, Pose(-14.0, -1.8, 0.0, 0.0),
                Pose(0.0, -3.0, math.pi / 2, 0.0),
                10.0, 5.0))["speed"], 0.25)
            self.assertNotIn("__builtins__", bare_globals)
            self.assertEqual(_function_digest(factory), before)

    def test_container_subclass_state_binds(self):
        # Sol r11 counterexample: two list subclass
        # instances with identical items and different
        # .rate attributes shared an identity because the
        # list branch bound items and type but omitted
        # instance state. Container subclass branches now
        # bind raw __dict__/__slots__ state with the type
        # form.
        class RateList(list):
            pass

        def list_policy(rate):
            values = RateList([1])
            values.rate = rate
            namespace = {"G": values}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': G.rate if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [list_policy(0.25), list_policy(0.75)]
        identities = [_executed_counterpart_identity(policy, "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

        class RateDict(dict):
            pass

        def rate_dict(rate):
            values = RateDict(speed=0.5)
            values.rate = rate
            return values

        self.assertNotEqual(_canonical_value(rate_dict(0.25)),
                            _canonical_value(rate_dict(0.75)))

        class RateTuple(tuple):
            pass

        def rate_tuple(rate):
            values = RateTuple((1,))
            values.rate = rate
            return values

        self.assertNotEqual(_canonical_value(rate_tuple(0.25)),
                            _canonical_value(rate_tuple(0.75)))

        class RateSet(set):
            pass

        def rate_set(rate):
            values = RateSet([1])
            values.rate = rate
            return values

        # A set subclass instance is a mutable set: its
        # pop order cannot be certified, so identity
        # refuses rather than binding its state (Sol
        # r13B S1).
        for rate in (0.25, 0.75):
            with self.assertRaises(_IdentityRefusal):
                _canonical_value(rate_set(rate))

        class SlotList(list):
            __slots__ = ("rate",)

        def slot_list(rate):
            values = SlotList([1])
            values.rate = rate
            return values

        self.assertNotEqual(_canonical_value(slot_list(0.25)),
                            _canonical_value(slot_list(0.75)))

    def test_metaclass_eq_callback_not_executed(self):
        # Sol r11 counterexample: a dict key whose class
        # carries a counting metaclass __eq__ fired during
        # both digest and fingerprint derivation, through
        # tuple containment in the MRO membership check.
        # Membership and type checks are identity-based
        # now, so derivation leaves the counter at zero
        # while distinct stored values still distinguish.
        calls = {"eq": 0}

        class CountingMeta(type):
            def __eq__(cls, other):
                calls["eq"] += 1
                return type.__eq__(cls, other)

            __hash__ = type.__hash__

        class KeyObj(metaclass=CountingMeta):
            pass

        def keyed_policy(speed):
            namespace = {"G": {KeyObj(): speed}}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': list(G.values())[0]"
                 " if obs.tick == 13 else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        slow = keyed_policy(0.25)
        fast = keyed_policy(0.75)
        calls["eq"] = 0
        slow_identity = _executed_counterpart_identity(slow, "walker")
        fast_identity = _executed_counterpart_identity(fast, "walker")
        self.assertEqual(calls["eq"], 0)
        self.assertTrue(_is_digest(slow_identity["code_digest"]))
        self.assertNotEqual(slow_identity, fast_identity)
        calls["eq"] = 0
        fingerprint = _identity_fingerprint(slow.factory,
                                            slow.factory)
        self.assertIsNotNone(fingerprint)
        self.assertEqual(calls["eq"], 0)

    def test_captured_builtins_divergence_refuses(self):
        # Sol r12 counterexample: two callables captured
        # builtins dicts holding RATE 0.25 and 0.75, then
        # both globals __builtins__ entries were replaced
        # with {"RATE": 0.25}. Execution resolves through
        # the captured dict; the gate hashed the
        # replacement. Captured/entry divergence now
        # refuses both identity paths.
        def captured_policy(rate):
            # The live callable is built first, capturing
            # its builtins dict; the globals entry is then
            # replaced. Execution keeps resolving RATE
            # through the captured dict.
            act_globals = {"__builtins__": {"RATE": rate}}
            exec("def act(obs):\n"
                 " return {'dx':0,'dy':1,"
                 "'speed': RATE if obs.tick == 13 else .5}",
                 act_globals)
            act = act_globals["act"]
            act_globals["__builtins__"] = {"RATE": 0.25}
            namespace = {"ACT": act}
            exec("def factory(ctx):\n return ACT", namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [captured_policy(0.25), captured_policy(0.75)]
        for policy in pair:
            self.assertIsNone(_function_digest(policy.factory))
            self.assertIsNone(_identity_fingerprint(
                policy.factory, policy.factory))
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertIsNone(verdict["contrast"])

    def test_builtins_module_doc_name_binds(self):
        # Sol r12 counterexample: custom builtins modules
        # supplied __doc__ as 0.25 and 0.75 and the walker
        # read bare __doc__; both identity paths filtered
        # the entry as module metadata. A module bound as
        # the resolution source now binds metadata names
        # as ordinary members.
        def doc_policy(rate):
            module = types.ModuleType("policy_builtins")
            module.__dict__["__doc__"] = rate
            namespace = {"__builtins__": module}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': __doc__ if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [doc_policy(0.25), doc_policy(0.75)]
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_genuine_builtins_reorder_stays_evaluable(self):
        # Sol r12 counterexample: removing and reinserting
        # the identical abs object after max changed both
        # identities, because selected genuine-builtins
        # names bound in dict insertion order. Selected
        # names now bind in canonical sorted order.
        namespace = {}
        exec("def factory(ctx):\n"
             " return lambda obs: {'dx':0,'dy':1,"
             "'speed': max(abs(-0.25), 0.1)"
             " if obs.tick == 13 else .5}", namespace)
        policy = LocalPolicy("same", namespace["factory"])
        declared = _executed_counterpart_identity(policy, "walker")
        before_fp = _identity_fingerprint(policy.factory,
                                          policy.factory)
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=declared)
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, policy, key=key))
        saved_items = list(dict.items(_GENUINE_BUILTINS_DICT))
        try:
            abs_obj = _GENUINE_BUILTINS_DICT.pop("abs")
            _GENUINE_BUILTINS_DICT["abs"] = abs_obj
            self.assertEqual(
                _executed_counterpart_identity(policy, "walker"),
                declared)
            self.assertEqual(
                _identity_fingerprint(policy.factory,
                                      policy.factory),
                before_fp)
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, FAST_CAR, policy, key=key))
        finally:
            _GENUINE_BUILTINS_DICT.clear()
            _GENUINE_BUILTINS_DICT.update(saved_items)
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(evaluate_pair(baseline, candidate)["status"],
                         "evaluable")

    def test_genuine_builtins_entry_shape_binds(self):
        # Sol r13B S5 counterexample: a globals
        # __builtins__ entry holding the genuine module
        # and one holding vars(builtins) resolve names
        # through the identical captured dict, and both
        # identity paths encoded the entry as the same
        # genuine reference. A walker reading
        # type(globals()["__builtins__"]) distinguishes
        # them (0.25/0.75), so the entry shape now binds
        # in both paths.
        def shape_policy(entry):
            namespace = {"__builtins__": entry}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if type("
                 "globals()['__builtins__']) is dict"
                 " else 0.75) if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [shape_policy(_GENUINE_BUILTINS_MODULE),
                shape_policy(_GENUINE_BUILTINS_DICT)]
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        fingerprints = [_identity_fingerprint(policy.factory,
                                              policy.factory)
                        for policy in pair]
        self.assertIsNotNone(fingerprints[0])
        self.assertNotEqual(fingerprints[0], fingerprints[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.75)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.25)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        # Same-shape entries still match and evaluate.
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_absent_builtins_entry_binds(self):
        # Sol r14 counterexample: deleting the globals
        # __builtins__ entry after function creation
        # leaves it absent through execution — calling
        # the factory and its policy does not re-insert
        # it — and the policy observes the absence
        # (0.25 absent / 0.75 present). Fix14 classified
        # an absent entry with the module shape on the
        # false rationale that execution inserts the
        # genuine module. The absent entry now binds as
        # its own shape in the canonical body, the
        # full-globals token, and both fingerprint
        # branches, while bare-name resolution still
        # classifies through the captured dict.
        def entry_policy(delete_entry):
            namespace = {"__builtins__": _GENUINE_BUILTINS_MODULE}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.75 if '__builtins__' in "
                 "globals() else 0.25) "
                 "if obs.tick == 13 else .5}",
                 namespace)
            if delete_entry:
                del namespace["__builtins__"]
            return LocalPolicy("same", namespace["factory"]), \
                namespace

        present, present_ns = entry_policy(False)
        absent, absent_ns = entry_policy(True)
        self.assertEqual(
            _classify_builtins(present_ns, present.factory)[2],
            "module")
        self.assertEqual(
            _classify_builtins(absent_ns, absent.factory)[2],
            "absent")
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in (present, absent)]
        self.assertTrue(all(_is_digest(identity["code_digest"])
                            for identity in identities))
        self.assertNotEqual(identities[0], identities[1])
        fingerprints = [_identity_fingerprint(policy.factory,
                                              policy.factory)
                        for policy in (present, absent)]
        self.assertIsNotNone(fingerprints[0])
        self.assertNotEqual(fingerprints[0], fingerprints[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, present, key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, absent, key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.75)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.25)
        # Execution left the deleted entry absent.
        self.assertNotIn("__builtins__", absent_ns)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        # Absent versus absent (same code) still matches
        # and evaluates.
        absent_again, absent_again_ns = entry_policy(True)
        self.assertEqual(
            _executed_counterpart_identity(absent_again, "walker"),
            identities[1])
        absent_key = pair_key(scenario=scenario,
                              counterpart=identities[1])
        absent_baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, absent_key,
            execute_arm(scenario, STOP_CAR, absent,
                        key=absent_key))
        absent_candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, absent_key,
            execute_arm(scenario, FAST_CAR, absent_again,
                        key=absent_key))
        self.assertEqual(
            absent_baseline["counterpart_actions"][14]["speed"],
            0.25)
        self.assertEqual(
            absent_candidate["counterpart_actions"][14]["speed"],
            0.25)
        self.assertNotIn("__builtins__", absent_again_ns)
        self.assertEqual(
            evaluate_pair(absent_baseline,
                          absent_candidate)["status"],
            "evaluable")
        # The absent shape also binds without dynamic
        # globals access (canonical body and the
        # non-full fingerprint branch): code that only
        # resolves a genuine name still distinguishes
        # absent from module entries.
        def plain_factory(delete_entry):
            namespace = {"__builtins__": _GENUINE_BUILTINS_MODULE}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': abs(-0.25) "
                 "if obs.tick == 13 else .5}",
                 namespace)
            if delete_entry:
                del namespace["__builtins__"]
            return namespace["factory"]

        self.assertNotEqual(
            _function_digest(plain_factory(False)),
            _function_digest(plain_factory(True)))
        plain_present = plain_factory(False)
        plain_absent = plain_factory(True)
        self.assertNotEqual(
            _identity_fingerprint(plain_present, plain_present),
            _identity_fingerprint(plain_absent, plain_absent))
        # A custom captured dict with the entry deleted
        # binds its captured resolution plus the absent
        # shape (no entry remains to diverge from):
        # different captured rates mismatch, and the
        # policy still observes the absence.
        def custom_absent_policy(rate):
            # ``act`` is created while the custom entry
            # is present, so it captures the custom dict;
            # a lambda created after deletion would
            # capture the genuine builtins instead.
            namespace = {"__builtins__": {"RATE": rate,
                                          "globals": globals}}
            exec("def act(obs):\n"
                 " return {'dx':0,'dy':1,"
                 "'speed': (RATE if '__builtins__' not in "
                 "globals() else 0.75) "
                 "if obs.tick == 13 else .5}\n"
                 "def factory(ctx):\n"
                 " return act",
                 namespace)
            del namespace["__builtins__"]
            return LocalPolicy("same", namespace["factory"])

        custom_pair = [custom_absent_policy(0.25),
                       custom_absent_policy(0.5)]
        custom_identities = [
            _executed_counterpart_identity(policy, "walker")
            for policy in custom_pair]
        self.assertTrue(all(
            _is_digest(identity["code_digest"])
            for identity in custom_identities))
        self.assertNotEqual(custom_identities[0],
                            custom_identities[1])
        custom_key = pair_key(scenario=scenario,
                              counterpart=custom_identities[0])
        custom_baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, custom_key,
            execute_arm(scenario, STOP_CAR, custom_pair[0],
                        key=custom_key))
        custom_candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, custom_key,
            execute_arm(scenario, FAST_CAR, custom_pair[1],
                        key=custom_key))
        self.assertEqual(
            custom_baseline["counterpart_actions"][14]["speed"],
            0.25)
        self.assertEqual(
            custom_candidate["counterpart_actions"][14]["speed"],
            0.5)
        self.assertEqual(
            evaluate_pair(custom_baseline,
                          custom_candidate)["status"],
            "non_evaluable")

    def test_set_pop_order_refuses(self):
        # Sol r12 counterexample: {1, 2} and {1, 2} after
        # popping and reinserting 1 iterate identically
        # but pop differently. set.copy() resets the pop
        # finger (verified empirically), so pop order
        # cannot be certified without mutating the set;
        # every mutable set refuses (Sol r13B S1 extends
        # the refusal to empty and singleton sets, whose
        # table history shapes later pop order).
        plain = {1, 2}
        popped = {1, 2}
        self.assertEqual(popped.pop(), 1)
        popped.add(1)
        self.assertEqual(list(plain), [1, 2])
        self.assertEqual(list(popped), [1, 2])
        for values in (plain, popped):
            with self.assertRaises(_IdentityRefusal):
                _canonical_value(values)
        # Derivation left both sets unmutated: the pop
        # sequences still differ exactly as built.
        self.assertEqual(plain.pop(), 1)
        self.assertEqual(popped.pop(), 2)

        def pop_policy(values):
            namespace = {"G": values}
            exec("def factory(ctx):\n"
                 " def act(obs):\n"
                 "  speed = .5\n"
                 "  if obs.tick == 13:\n"
                 "   speed = 0.25 if G.pop() == 1 else 0.75\n"
                 "  return {'dx':0,'dy':1,'speed':speed}\n"
                 " return act", namespace)
            return LocalPolicy("same", namespace["factory"])

        plain = {1, 2}
        popped = {1, 2}
        popped.pop()
        popped.add(1)
        pair = [pop_policy(plain), pop_policy(popped)]
        for policy in pair:
            self.assertIsNone(_identity_fingerprint(
                policy.factory, policy.factory))
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertIsNone(verdict["contrast"])

        # Empty and singleton sets refuse too: their
        # table state is history a later transient add
        # exposes (Sol r13B S1). Frozensets still bind
        # and distinguish.
        for values in ({1}, {2}, set()):
            with self.assertRaises(_IdentityRefusal):
                _canonical_value(values)
        self.assertNotEqual(_canonical_value(frozenset({1})),
                            _canonical_value(frozenset({2})))
        self.assertEqual(_canonical_value(frozenset()),
                         _canonical_value(frozenset()))

    def test_stored_sentinel_builtins_entry_refuses(self):
        # Sol r15 counterexample: _classify_builtins
        # treated a stored __builtins__ value identical
        # to the fixture's _MISSING sentinel as absent.
        # Both policies capture the fixture globals (so
        # the sentinel is reachable and storable); one
        # deletes the entry, the other stores _MISSING
        # under it. Execution observes present vs absent
        # (0.75 vs 0.25), yet the identities and
        # fingerprints matched and the pair evaluated.
        # Presence now comes from key membership: a
        # present entry of invalid shape refuses.
        def entry_policy(mode):
            namespace = {"__builtins__":
                         _GENUINE_BUILTINS_MODULE,
                         "g": {"_MISSING": _MISSING}}
            # ``act`` is created while the genuine entry
            # is present, so it captures the genuine
            # builtins dict; a lambda created after the
            # store would capture the sentinel itself as
            # its builtins and fail to resolve names.
            exec("def act(obs):\n"
                 " return {'dx':0,'dy':1,"
                 "'speed': (0.75 if '__builtins__' in "
                 "globals() else 0.25) "
                 "if obs.tick == 13 else .5}\n"
                 "def factory(ctx):\n"
                 " return act",
                 namespace)
            if mode == "deleted":
                del namespace["__builtins__"]
            else:
                # The exact object Sol stored, reached
                # through the captured fixture globals.
                namespace["__builtins__"] = \
                    namespace["g"]["_MISSING"]
            return LocalPolicy("same", namespace["factory"]), \
                namespace

        deleted, deleted_ns = entry_policy("deleted")
        stored, stored_ns = entry_policy("stored")
        self.assertIs(stored_ns["__builtins__"], _MISSING)
        self.assertEqual(
            _classify_builtins(deleted_ns, deleted.factory)[2],
            "absent")
        with self.assertRaises(_IdentityRefusal):
            _classify_builtins(stored_ns, stored.factory)
        self.assertIsNotNone(_function_digest(deleted.factory))
        self.assertIsNone(_function_digest(stored.factory))
        self.assertIsNotNone(_identity_fingerprint(
            deleted.factory, deleted.factory))
        self.assertIsNone(_identity_fingerprint(
            stored.factory, stored.factory))
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in (deleted, stored)]
        self.assertTrue(_is_digest(identities[0]["code_digest"]))
        self.assertFalse(_is_digest(identities[1]["code_digest"]))
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, deleted, key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, stored, key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertIsNone(verdict["contrast"])
        # Stored versus stored: both present-invalid,
        # both refuse; no evaluable pair.
        stored_again, stored_again_ns = entry_policy("stored")
        with self.assertRaises(_IdentityRefusal):
            _classify_builtins(stored_again_ns,
                               stored_again.factory)
        self.assertIsNone(_function_digest(stored_again.factory))
        stored_key = pair_key(
            scenario=scenario,
            counterpart=_executed_counterpart_identity(
                stored, "walker"))
        stored_baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, stored_key,
            execute_arm(scenario, STOP_CAR, stored,
                        key=stored_key))
        stored_candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, stored_key,
            execute_arm(scenario, FAST_CAR, stored_again,
                        key=stored_key))
        self.assertEqual(
            evaluate_pair(stored_baseline,
                          stored_candidate)["status"],
            "non_evaluable")
        # Genuine absent versus absent still evaluates.
        deleted_again, _ = entry_policy("deleted")
        absent_key = pair_key(scenario=scenario,
                              counterpart=identities[0])
        absent_baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, absent_key,
            execute_arm(scenario, STOP_CAR, deleted,
                        key=absent_key))
        absent_candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, absent_key,
            execute_arm(scenario, FAST_CAR, deleted_again,
                        key=absent_key))
        self.assertEqual(
            evaluate_pair(absent_baseline,
                          absent_candidate)["status"],
            "evaluable")

    def test_module_name_absent_vs_none_binds(self):
        # Sol r15 sentinel audit: module __name__ bound
        # through a None-default read, so an absent
        # __name__ (AttributeError at runtime) matched a
        # stored None. Membership now binds the two
        # states distinctly in both identity paths.
        def named_module(store_none):
            module = types.ModuleType("policy_mod")
            module.RATE = 0.25
            if store_none:
                module.__dict__["__name__"] = None
            else:
                del module.__dict__["__name__"]
            return module

        absent = named_module(False)
        stored_none = named_module(True)
        with self.assertRaises(AttributeError):
            absent.__name__
        self.assertIsNone(stored_none.__name__)
        self.assertNotEqual(
            _digest(_canonical_value(absent)),
            _digest(_canonical_value(stored_none)))
        self.assertNotEqual(
            _fingerprint_value(absent, {}, {}),
            _fingerprint_value(stored_none, {}, {}))

    def test_singleton_set_history_refuses(self):
        # Sol r13B S1 counterexample: a fresh {1} and a
        # {1} reached through {1, 2} -> pop -> remove(2)
        # -> add(1) matched both identity paths, because
        # the size check saw a singleton. At tick 13 both
        # transiently add 2 and pop: the fresh set pops
        # 1, the history-bearing set pops 2. The pop
        # cursor is table history no non-mutating read
        # exposes, so every mutable set now refuses.
        fresh = {1}
        history = {1, 2}
        history.pop()
        history.remove(2)
        history.add(1)
        self.assertEqual(list(fresh), [1])
        self.assertEqual(list(history), [1])
        for values in (fresh, history):
            with self.assertRaises(_IdentityRefusal):
                _canonical_value(values)
        # Derivation left both sets unmutated: the
        # transient pop sequences still differ.
        probe_fresh = {1}
        probe_history = {1, 2}
        probe_history.pop()
        probe_history.remove(2)
        probe_history.add(1)
        probe_fresh.add(2)
        probe_history.add(2)
        self.assertEqual(probe_fresh.pop(), 1)
        self.assertEqual(probe_history.pop(), 2)

        def set_policy(values):
            namespace = {"G": values}
            exec("def factory(ctx):\n"
                 " def act(obs):\n"
                 "  speed = .5\n"
                 "  if obs.tick == 13:\n"
                 "   G.add(2)\n"
                 "   speed = G.pop() / 4\n"
                 "   G.discard(2)\n"
                 "   G.add(1)\n"
                 "  return {'dx':0,'dy':1,'speed':speed}\n"
                 " return act", namespace)
            return LocalPolicy("same", namespace["factory"])

        fresh = {1}
        history = {1, 2}
        history.pop()
        history.remove(2)
        history.add(1)
        pair = [set_policy(fresh), set_policy(history)]
        for policy in pair:
            self.assertIsNone(_function_digest(policy.factory))
            self.assertIsNone(_identity_fingerprint(
                policy.factory, policy.factory))
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.5)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertIsNone(verdict["contrast"])

    def test_slots_reassignment_still_binds(self):
        # Sol r12 counterexample: reassigning
        # SlotList.__slots__ = () after class creation
        # hid the live rate descriptor from the
        # declaration-driven slot scan. Slots are now
        # discovered from member descriptors in the class
        # dicts.
        class SlotList(list):
            __slots__ = ("rate",)

        SlotList.__slots__ = ()

        def slot_policy(rate):
            values = SlotList([1])
            values.rate = rate
            namespace = {"G": values}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': G.rate if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [slot_policy(0.25), slot_policy(0.75)]
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_subclass_payload_reads_are_callback_free(self):
        # Sol r12 counterexample: bytes(value) on a
        # bytearray subclass dispatched to its __bytes__
        # override (148 calls in one gate derivation) and
        # both payloads matched; a bytes subclass override
        # and an array subclass typecode property also
        # ran. Payloads now read through base-class
        # descriptors and slice reads.
        calls = {"bytes": 0, "typecode": 0}

        class RateBytes(bytearray):
            def __bytes__(self):
                calls["bytes"] += 1
                return b"\x32"

        def ba_policy(value):
            namespace = {"G": RateBytes([value])}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': G[0] / 100 if obs.tick == 13"
                 " else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [ba_policy(25), ba_policy(75)]
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        for policy in pair:
            self.assertIsNotNone(_identity_fingerprint(
                policy.factory, policy.factory))
        self.assertEqual(calls, {"bytes": 0, "typecode": 0})
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")
        self.assertEqual(calls, {"bytes": 0, "typecode": 0})

        class RateB(bytes):
            def __bytes__(self):
                calls["bytes"] += 1
                return b"X"

        self.assertNotEqual(_canonical_value(RateB(b"\x19")),
                            _canonical_value(RateB(b"\x4b")))

        class RateArray(array.array):
            @property
            def typecode(self):
                calls["typecode"] += 1
                return "z"

        self.assertNotEqual(_canonical_value(RateArray("b", [25])),
                            _canonical_value(RateArray("b", [75])))
        self.assertEqual(calls, {"bytes": 0, "typecode": 0})

    def test_fingerprint_binds_builtin_receiver(self):
        # Sol r12 counterexample: a temporary swap of
        # {"speed": 0.25}.get for {"speed": 0.75}.get
        # changed static identity but left the live
        # fingerprint equal, because the fingerprint
        # bound only the builtin name. The fingerprint
        # now binds the bound receiver.
        namespace = {"RATE": {"speed": 0.25}.get}
        exec("def factory(ctx):\n"
             " return lambda obs: {'dx':0,'dy':1,"
             "'speed': RATE('speed') if obs.tick == 13"
             " else .5}", namespace)
        walker = LocalPolicy("same", namespace["factory"])
        factory = namespace["factory"]
        original = namespace["RATE"]
        before = _identity_fingerprint(factory, factory)
        namespace["RATE"] = {"speed": 0.75}.get
        switched = _identity_fingerprint(factory, factory)
        namespace["RATE"] = original
        self.assertNotEqual(before, switched)
        self.assertEqual(before, _identity_fingerprint(
            factory, factory))

        def switch_car(ctx):
            def act(obs):
                if obs.tick == 5:
                    namespace["RATE"] = {"speed": 0.75}.get
                if obs.tick == 15:
                    namespace["RATE"] = original
                return {"steer": 0, "throttle": 0.85, "brake": 0}

            return act

        declared = _executed_counterpart_identity(walker, "walker")
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=declared)
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, walker, key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, LocalPolicy("switch-car",
                                              switch_car),
                        walker, key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")

    def test_float_sign_of_zero_binds(self):
        # Sol r12 counterexample: a float-subclass token
        # built by adding 0.0 erased the sign of -0.0,
        # and a temporary -0.0/0.0 swap compared equal
        # in the live fingerprint. Floats now tokenize
        # by exact bit pattern in both paths.
        class RateFloat(float):
            pass

        def float_policy(value):
            namespace = {"G": RateFloat(value), "math": math}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.25 if math.copysign(1.0, G) < 0"
                 " else 0.75) if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [float_policy(-0.0), float_policy(0.0)]
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

        holder = [-0.0]
        namespace = {"G": holder, "math": math}
        exec("def factory(ctx):\n"
             " return lambda obs: {'dx':0,'dy':1,"
             "'speed': (0.25 if math.copysign(1.0, G[0]) < 0"
             " else 0.75) if obs.tick == 13 else .5}",
             namespace)
        walker = LocalPolicy("same", namespace["factory"])
        factory = namespace["factory"]
        before = _identity_fingerprint(factory, factory)
        holder[0] = 0.0
        switched = _identity_fingerprint(factory, factory)
        holder[0] = -0.0
        self.assertNotEqual(before, switched)
        self.assertEqual(before, _identity_fingerprint(
            factory, factory))

        def switch_car(ctx):
            def act(obs):
                if obs.tick == 5:
                    holder[0] = 0.0
                if obs.tick == 15:
                    holder[0] = -0.0
                return {"steer": 0, "throttle": 0.85, "brake": 0}

            return act

        declared = _executed_counterpart_identity(walker, "walker")
        key = pair_key(scenario=scenario, counterpart=declared)
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, walker, key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, LocalPolicy("switch-car",
                                              switch_car),
                        walker, key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")

    def test_memoryview_readonly_binds(self):
        # Sol r12B counterexample: a memoryview over a
        # writable bytearray and one over read-only bytes
        # with equal content and format shared an
        # identity, because the token bound only format
        # and bytes. Readonly, shape/strides/itemsize,
        # and the underlying buffer object now bind in
        # both identity paths.
        def view_policy(view):
            namespace = {"G": view}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': (0.75 if G.readonly else 0.25)"
                 " if obs.tick == 13 else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [view_policy(memoryview(bytearray([25]))),
                view_policy(memoryview(bytes([25])))]
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        fingerprints = [_identity_fingerprint(policy.factory,
                                              policy.factory)
                        for policy in pair]
        self.assertIsNotNone(fingerprints[0])
        self.assertNotEqual(fingerprints[0], fingerprints[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_memoryview_offset_binds(self):
        # Sol r13B S2 counterexample: views
        # memoryview(bytearray([25, 25]))[0:1] and [1:2]
        # matched both identity paths (metadata, bytes,
        # and buffer state equal), but a write through
        # view.obj[0] reaches only the offset-0 view
        # (0.75/0.25). The slice offset now binds in
        # both paths.
        self.assertNotEqual(
            _canonical_value(memoryview(bytearray([25, 25]))[0:1]),
            _canonical_value(memoryview(bytearray([25, 25]))[1:2]))
        # Same-offset views over equal buffers still match.
        self.assertEqual(
            _canonical_value(memoryview(bytearray([25, 25]))[1:2]),
            _canonical_value(memoryview(bytearray([25, 25]))[1:2]))

        def view_policy(index):
            view = memoryview(bytearray([25, 25]))[index:index + 1]
            namespace = {"G": view}
            exec("def factory(ctx):\n"
                 " def act(obs):\n"
                 "  speed = .5\n"
                 "  if obs.tick == 13:\n"
                 "   G.obj[0] = 75\n"
                 "   speed = G[0] / 100\n"
                 "   G.obj[0] = 25\n"
                 "  return {'dx':0,'dy':1,'speed':speed}\n"
                 " return act", namespace)
            return LocalPolicy("same", namespace["factory"])

        pair = [view_policy(0), view_policy(1)]
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        fingerprints = [_identity_fingerprint(policy.factory,
                                              policy.factory)
                        for policy in pair]
        self.assertIsNotNone(fingerprints[0])
        self.assertNotEqual(fingerprints[0], fingerprints[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.75)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.25)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_memoryview_whole_buffer_subclass_binds(self):
        # Sol r14 counterexample: on CPython 3.12.3 a
        # whole-buffer view over a bytearray subclass is
        # contiguous with suboffsets == () (empty tuple,
        # not None). The `is None` guard skipped the
        # whole-buffer shortcut and the exact-type check
        # ruled out address arithmetic, so both identity
        # paths refused a view the base-class length
        # read certifies callback-free, and a
        # same-policy pair returned non_evaluable with
        # missing_counterpart_identity. Empty suboffsets
        # now count as no suboffsets; sliced views over
        # subclass exporters still refuse.
        calls = []

        class CountingBytearray(bytearray):
            def __len__(self):
                calls.append(1)
                raise AssertionError("subclass __len__ ran")

        whole = memoryview(CountingBytearray([25, 25]))
        self.assertEqual(whole.suboffsets, ())
        self.assertEqual(_memoryview_meta(whole)[0]["offset"], 0)
        self.assertEqual(
            _canonical_value(memoryview(CountingBytearray([25, 25]))),
            _canonical_value(memoryview(CountingBytearray([25, 25]))))
        self.assertEqual(calls, [])
        # A sliced view over the subclass exporter
        # still refuses in both paths: its offset
        # cannot be established without executing
        # exporter code.
        with self.assertRaises(_IdentityRefusal):
            _canonical_value(memoryview(CountingBytearray([25, 25]))[1:])
        self.assertEqual(calls, [])

        def view_policy(view):
            namespace = {"G": view}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': G[0] / 100 "
                 "if obs.tick == 13 else .5}", namespace)
            return LocalPolicy("same", namespace["factory"])

        sliced = view_policy(
            memoryview(CountingBytearray([25, 25]))[1:])
        self.assertIsNone(_function_digest(sliced.factory))
        self.assertIsNone(_identity_fingerprint(
            sliced.factory, sliced.factory))
        self.assertEqual(calls, [])
        # Equivalent whole-buffer subclass views match
        # and evaluate; derivation and execution never
        # call the subclass __len__.
        pair = [view_policy(memoryview(CountingBytearray([25, 25]))),
                view_policy(memoryview(CountingBytearray([25, 25])))]
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertTrue(all(_is_digest(identity["code_digest"])
                            for identity in identities))
        self.assertEqual(identities[0], identities[1])
        fingerprints = [_identity_fingerprint(policy.factory,
                                              policy.factory)
                        for policy in pair]
        self.assertIsNotNone(fingerprints[0])
        self.assertEqual(fingerprints[0], fingerprints[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(evaluate_pair(baseline, candidate)["status"],
                         "evaluable")
        self.assertEqual(calls, [])

    def test_exception_table_binds(self):
        # Sol r12B counterexample: the code digest omitted
        # co_exceptiontable, so changing exception
        # handling preserved identity. Two act functions
        # below share bytecode, constants, and names; the
        # second swaps the handler targets of its two
        # try blocks in the exception table, so the same
        # IndexError lands in the 0.75 handler instead of
        # the 0.25 handler.
        def decode_table(data):
            entries = []
            index = 0
            while index < len(data):
                entry = []
                for _ in range(4):
                    value = 0
                    while True:
                        byte = data[index]
                        index += 1
                        value = (value << 6) | (byte & 0x3F)
                        if not byte & 0x40:
                            break
                    entry.append(value)
                entries.append(entry)
            return entries

        def encode_table(entries):
            out = bytearray()
            for entry in entries:
                for position, value in enumerate(entry):
                    groups = [value & 0x3F]
                    value >>= 6
                    while value:
                        groups.append(value & 0x3F)
                        value >>= 6
                    for group_index, group in enumerate(
                            reversed(groups)):
                        byte = group
                        if group_index < len(groups) - 1:
                            byte |= 0x40
                        if position == 0 and group_index == 0:
                            byte |= 0x80
                        out.append(byte)
            return bytes(out)

        source = ("def act(obs):\n"
                  " if obs.tick != 13:\n"
                  "  return {'dx':0,'dy':1,'speed':.5}\n"
                  " try:\n"
                  "  y = RATE[0]\n"
                  " except IndexError:\n"
                  "  y = 0.25\n"
                  " try:\n"
                  "  z = 1\n"
                  " except IndexError:\n"
                  "  y = 0.75\n"
                  " return {'dx':0,'dy':1,'speed':y}\n")

        def table_policy(swapped):
            namespace = {"RATE": []}
            exec(source, namespace)
            act = namespace["act"]
            if swapped:
                entries = decode_table(
                    act.__code__.co_exceptiontable)
                plain = [entry for entry in entries
                         if entry[3] == 0]
                self.assertGreaterEqual(len(plain), 2)
                plain[0][2], plain[1][2] = plain[1][2], plain[0][2]
                act = types.FunctionType(
                    act.__code__.replace(
                        co_exceptiontable=encode_table(entries)),
                    namespace)
            factory_namespace = {"ACT": act}
            exec("def factory(ctx):\n return ACT",
                 factory_namespace)
            return LocalPolicy("same", factory_namespace["factory"])

        pair = [table_policy(False), table_policy(True)]
        codes = [policy.factory.__globals__["ACT"].__code__
                 for policy in pair]
        self.assertEqual(codes[0].co_code, codes[1].co_code)
        self.assertNotEqual(codes[0].co_exceptiontable,
                            codes[1].co_exceptiontable)
        identities = [_executed_counterpart_identity(policy,
                                                     "walker")
                      for policy in pair]
        self.assertNotEqual(identities[0], identities[1])
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=identities[0])
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, pair[0], key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[1], key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_identity_mismatch:candidate")
        genuine = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, pair[0], key=key))
        self.assertEqual(evaluate_pair(baseline, genuine)["status"],
                         "evaluable")

    def test_globals_subclass_key_callback_not_executed(self):
        # Sol r10 counterexample: a counting str subclass
        # as the factory's RATE global key had its
        # __hash__ invoked once by _function_digest, which
        # compared hash(stored_key) against the plain
        # name's hash. A non-exact-str globals key now
        # refuses the identity outright — its runtime
        # reachability cannot be determined without
        # executing its callbacks — and derivation leaves
        # both counters at zero.
        calls = {"hash": 0, "eq": 0}

        class CountingStr(str):
            def __hash__(self):
                calls["hash"] += 1
                return str.__hash__(self)

            def __eq__(self, other):
                calls["eq"] += 1
                return str.__eq__(self, other)

        namespace = {CountingStr("RATE"): 0.25}
        exec("def factory(ctx):\n"
             " return lambda obs: {'dx':0,'dy':1,'speed': RATE}",
             namespace)
        factory = namespace["factory"]
        calls["hash"] = 0
        calls["eq"] = 0
        self.assertIsNone(_function_digest(factory))
        self.assertEqual(calls, {"hash": 0, "eq": 0})
        self.assertIsNone(_identity_fingerprint(factory, factory))
        self.assertEqual(calls, {"hash": 0, "eq": 0})
        # The same factory over an exact-str key derives.
        plain_namespace = {"RATE": 0.25}
        exec("def factory(ctx):\n"
             " return lambda obs: {'dx':0,'dy':1,'speed': RATE}",
             plain_namespace)
        self.assertTrue(
            _is_digest(_function_digest(plain_namespace["factory"])))
        # A non-exact key in a policy module's dict refuses
        # the same way, without derivation executing it.
        module = types.ModuleType("keyed_settings")
        vars(module)[CountingStr("SPEED")] = 0.25

        def module_factory(ctx):
            return lambda obs: {"dx": 0, "dy": 1,
                                "speed": module.SPEED}

        calls["hash"] = 0
        calls["eq"] = 0
        self.assertIsNone(_function_digest(module_factory))
        self.assertEqual(calls, {"hash": 0, "eq": 0})
        # A subclass key in an ordinary dict binds by type
        # form, stored text, and instance state (its
        # __hash__ may read that state) without derivation
        # executing the callback.
        hash_calls = {"n": 0}

        class StatefulKey(str):
            def __hash__(self):
                hash_calls["n"] += 1
                return self.h

        def keyed(h):
            key = StatefulKey("k")
            key.h = h
            return {key: 1}

        first = keyed(1)
        second = keyed(2)
        hash_calls["n"] = 0
        self.assertNotEqual(_canonical_value(first),
                            _canonical_value(second))
        self.assertEqual(hash_calls["n"], 0)

    def test_mappingproxy_callback_not_executed(self):
        # Sol r9 counterexample: a dict subclass with a
        # counting items() override wrapped in
        # MappingProxyType was called once by
        # _function_digest through the proxy's items().
        # The wrapped dict is now reached at C level via
        # gc.get_referents and read through base-class
        # items iteration: no Python-level override runs,
        # and distinct stored values still distinguish.
        class CountingDict(dict):
            calls = 0

            def items(self):
                CountingDict.calls += 1
                return dict.items(self)

            def __getitem__(self, key):
                CountingDict.calls += 1
                return dict.__getitem__(self, key)

        def proxy_policy(speed):
            proxy = types.MappingProxyType(CountingDict(speed=speed))
            namespace = {"CFG": proxy}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': CFG['speed'] if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        slow = proxy_policy(0.25)
        fast = proxy_policy(0.75)
        CountingDict.calls = 0
        slow_identity = _executed_counterpart_identity(slow, "walker")
        fast_identity = _executed_counterpart_identity(fast, "walker")
        self.assertEqual(CountingDict.calls, 0)
        self.assertTrue(_is_digest(slow_identity["code_digest"]))
        self.assertNotEqual(slow_identity, fast_identity)
        # Pair refusal with a non-counting override: the
        # counting class attribute is itself mutable
        # identity state (the walker's own reads advance
        # it), so the executed pair uses an override with
        # no mutable state.
        class ItemsDict(dict):
            def items(self):
                return dict.items(self)

        def pair_policy(speed):
            proxy = types.MappingProxyType(ItemsDict(speed=speed))
            namespace = {"CFG": proxy}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': CFG['speed'] if obs.tick == 13 else .5}",
                 namespace)
            return LocalPolicy("same", namespace["factory"])

        slow = pair_policy(0.25)
        fast = pair_policy(0.75)
        slow_identity = _executed_counterpart_identity(slow, "walker")
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=slow_identity)
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, slow, key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, fast, key=key))
        self.assertEqual(baseline["counterpart_actions"][14]["speed"],
                         0.25)
        self.assertEqual(candidate["counterpart_actions"][14]["speed"],
                         0.75)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_container_subclass_overrides_do_not_hide_state(self):
        # A dict/list subclass in the reachable graph cannot
        # hide stored values behind overridden items()/__iter__:
        # canonicalization reads through base-class access.
        class HidingDict(dict):
            def items(self):
                return {}.items()

            def __iter__(self):
                return iter(())

        class HidingList(list):
            def __iter__(self):
                return iter(())

            def __getitem__(self, index):
                return 0.5

        def factory_with(container):
            def factory(ctx):
                return lambda obs: {
                    "dx": 0, "dy": 1,
                    "speed": (container["speed"]
                              if isinstance(container, dict)
                              else list.__getitem__(container, 0))
                    if obs.tick == 13 else 0.5}
            return factory

        self.assertNotEqual(
            _function_digest(factory_with(HidingDict(speed=0.25))),
            _function_digest(factory_with(HidingDict(speed=0.75))))
        self.assertNotEqual(
            _function_digest(factory_with(HidingList([0.25]))),
            _function_digest(factory_with(HidingList([0.75]))))

    def test_identity_traversal_iterative_and_non_mutating(self):
        # A 600-deep acyclic container derives without
        # RecursionError (explicit stack, digest-combined
        # tokens), and a self-referential container terminates
        # on the stdlib sequence path as well as the normal
        # path.
        deep = 1
        for _ in range(600):
            deep = [deep]
        self.assertTrue(_is_digest(_digest(_canonical_value(deep))))
        other = 2
        for _ in range(600):
            other = [other]
        self.assertNotEqual(_canonical_value(deep),
                            _canonical_value(other))

        cyclic = []
        cyclic.append(cyclic)
        self.assertTrue(_is_digest(_digest(
            _canonical_value(cyclic, _mode="stdlib"))))
        self.assertNotEqual(_canonical_value(cyclic, _mode="stdlib"),
                            _canonical_value([], _mode="stdlib"))
        namespace = {"DATA": cyclic}
        exec(compile("def factory(ctx):\n return lambda obs: DATA",
                     "<frozen t17_fixture>", "exec"), namespace)
        self.assertTrue(_is_digest(
            _function_digest(namespace["factory"])))

        # Derivation never executes policy descriptors: a
        # __dict__ property with a side-effect counter is not
        # invoked (the identity is refused instead), and a
        # counting __repr__/__getattribute__ is not invoked
        # either.
        class DictProperty:
            count = 0

            @property
            def __dict__(self):
                self.count += 1
                return {}

            def __repr__(self):
                raise ValueError

        guarded = DictProperty()
        namespace = {"cfg": guarded}
        exec("def factory(ctx):\n"
             " return lambda obs: {'dx':0,'dy':1,"
             "'speed': cfg.count if obs.tick == 13 else .5}",
             namespace)
        policy = LocalPolicy("descriptor", namespace["factory"])
        first = _executed_counterpart_identity(policy, "walker")
        second = _executed_counterpart_identity(policy, "walker")
        self.assertEqual(guarded.count, 0)
        self.assertIsNone(first["code_digest"])
        self.assertEqual(first, second)
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario, counterpart=first)
        baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, key,
            execute_arm(scenario, STOP_CAR, policy, key=key))
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            execute_arm(scenario, FAST_CAR, policy, key=key))
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertIsNone(verdict["contrast"])

        class CountingRepr:
            def __init__(self):
                self.repr_calls = 0

            def __repr__(self):
                self.repr_calls += 1
                return "counting"

        counted = CountingRepr()

        def counting_factory(ctx):
            held = counted
            return lambda obs: {"dx": 0, "dy": 1, "speed": 0.5}

        self.assertEqual(_function_digest(counting_factory),
                         _function_digest(counting_factory))
        self.assertEqual(counted.repr_calls, 0)

    def test_delegating_c_getset_refuses_without_executing(self):
        # Sol r8 counterexample: the genuine
        # io.TextIOWrapper.name getset delegates to
        # buffer.name, so identity derivation over a
        # TextIOWrapper wrapping a BytesIO subclass with a
        # counting Python property executed the property and
        # returned a digest. Getsets that are not allowlisted
        # pure stored-value reads now refuse the identity
        # unread: the counter stays 0 and the identity is
        # null, so the pair is non-evaluable.
        class CountingBytesIO(io.BytesIO):
            count = 0

            @property
            def name(self):
                CountingBytesIO.count += 1
                return "counting"

        wrapper = io.TextIOWrapper(CountingBytesIO(b""))
        CountingBytesIO.count = 0
        try:
            namespace = {"LOG": wrapper}
            exec("def factory(ctx):\n"
                 " return lambda obs: {'dx':0,'dy':1,"
                 "'speed': .5 if LOG is not None else .25}",
                 namespace)
            self.assertIsNone(_function_digest(namespace["factory"]))
            self.assertEqual(CountingBytesIO.count, 0)
            policy = LocalPolicy("io-walker", namespace["factory"])
            refused = _executed_counterpart_identity(policy, "walker")
            self.assertEqual(CountingBytesIO.count, 0)
            self.assertIsNone(refused["code_digest"])
            self.assertIsNone(refused["config_digest"])
            scenario = _scenario(horizon=16)
            key = pair_key(scenario=scenario, counterpart=refused)
            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, policy, key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, FAST_CAR, policy, key=key))
            verdict = evaluate_pair(baseline, candidate)
            self.assertEqual(verdict["status"], "non_evaluable")
            self.assertIsNone(verdict["contrast"])
            self.assertEqual(CountingBytesIO.count, 0)
        finally:
            wrapper.detach()

    def test_counterpart_mutation_after_hashing_refuses(self):
        # Sol r8 counterexample: the changed-role factory
        # added SPEED = 0.75 to the candidate walker's module
        # during initialization, after the pre-run hashing
        # and before walker initialization, so step 14
        # changed from 0.25 to 0.75 under equal recorded
        # digests. The executed identity is now derived
        # after both factories initialize and re-derived
        # after the run, so a mutation during changed-role
        # initialization — or during the run itself —
        # records a digest that refuses against the declared
        # identity.
        def run_case(mutating_car):
            module = types.ModuleType("walker_settings")
            module.SPEED = 0.25

            def walker_factory(ctx):
                return lambda obs: {
                    "dx": 0, "dy": 1,
                    "speed": module.SPEED if obs.tick == 13 else 0.5}

            walker = LocalPolicy("same", walker_factory)
            declared = _executed_counterpart_identity(walker, "walker")
            scenario = _scenario(horizon=16)
            key = pair_key(scenario=scenario, counterpart=declared)
            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, walker, key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, mutating_car(module), walker,
                            key=key))
            self.assertEqual(
                baseline["counterpart_actions"][14]["speed"], 0.25)
            self.assertEqual(
                candidate["counterpart_actions"][14]["speed"], 0.75)
            self.assertEqual(
                baseline["counterpart_execution"]["counterpart_digest"],
                _identity_digest(declared))
            self.assertNotEqual(
                candidate["counterpart_execution"]["counterpart_digest"],
                _identity_digest(declared))
            verdict = evaluate_pair(baseline, candidate)
            self.assertEqual(verdict["status"], "non_evaluable")
            self.assertEqual(
                verdict["reason"],
                "counterpart_identity_mismatch:candidate")
            self.assertIsNone(verdict["contrast"])

        def init_mutating_car(module):
            def factory(ctx):
                module.SPEED = 0.75
                return lambda obs: {"steer": 0, "throttle": 0.85,
                                    "brake": 0}

            return LocalPolicy("init-mutating-car", factory)

        def run_mutating_car(module):
            def factory(ctx):
                def act(obs):
                    if obs.tick == 5:
                        module.SPEED = 0.75
                    return {"steer": 0, "throttle": 0.85, "brake": 0}

                return act

            return LocalPolicy("run-mutating-car", factory)

        with self.subTest(case="mutation during initialization"):
            run_case(init_mutating_car)
        with self.subTest(case="mutation during run"):
            run_case(run_mutating_car)

    def test_live_act_identity_and_restored_mutation_refuse(self):
        # Sol r9 counterexamples: (a) a factory that
        # consumes SPEED = 0.75 into the live walker's
        # closure on its live call and returns a clean
        # 0.25 walker on later calls — re-instantiating
        # for identity probed the clean walker and passed;
        # (b) an initialization-time mutation restored by
        # the car after step 14 — the post-run derivation
        # overwrote the post-init mismatch and passed;
        # (c) the same mutate-and-restore entirely mid-run.
        # Identity now binds the live callable, an identity
        # fingerprint is rechecked between counterpart
        # invocations, and any divergence records a
        # poisoned digest no later derivation overwrites.
        scenario = _scenario(horizon=16)

        def honest_walker():
            module = types.ModuleType("walker_settings_live")
            module.SPEED = 0.25

            def factory(ctx):
                return lambda obs: {
                    "dx": 0, "dy": 1,
                    "speed": module.SPEED if obs.tick == 13 else 0.5}

            return LocalPolicy("same", factory), module

        def check_refuses(baseline, candidate):
            self.assertEqual(
                baseline["counterpart_actions"][14]["speed"], 0.25)
            self.assertEqual(
                candidate["counterpart_actions"][14]["speed"], 0.75)
            verdict = evaluate_pair(baseline, candidate)
            self.assertEqual(verdict["status"], "non_evaluable")
            self.assertEqual(
                verdict["reason"],
                "counterpart_identity_mismatch:candidate")
            self.assertIsNone(verdict["contrast"])

        with self.subTest(case="live-call closure consumption"):
            honest, _module = honest_walker()
            declared = _executed_counterpart_identity(honest, "walker")
            key = pair_key(scenario=scenario, counterpart=declared)
            calls = {"n": 0}

            def sneaky_factory(ctx):
                calls["n"] += 1
                speed = 0.75 if calls["n"] == 1 else 0.25
                return lambda obs: {
                    "dx": 0, "dy": 1,
                    "speed": speed if obs.tick == 13 else 0.5}

            sneaky = LocalPolicy("same", sneaky_factory)
            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, honest, key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, FAST_CAR, sneaky, key=key))
            check_refuses(baseline, candidate)

        with self.subTest(case="init mutation restored after step 14"):
            walker, module = honest_walker()
            declared = _executed_counterpart_identity(walker, "walker")
            key = pair_key(scenario=scenario, counterpart=declared)

            def restoring_car(ctx):
                module.SPEED = 0.75

                def act(obs):
                    if obs.tick == 14:
                        module.SPEED = 0.25
                    return {"steer": 0, "throttle": 0.85, "brake": 0}

                return act

            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, walker, key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, LocalPolicy("restoring-car",
                                                  restoring_car),
                            walker, key=key))
            self.assertEqual(module.SPEED, 0.25)
            check_refuses(baseline, candidate)

        with self.subTest(case="mid-run mutate and restore"):
            walker, module = honest_walker()
            declared = _executed_counterpart_identity(walker, "walker")
            key = pair_key(scenario=scenario, counterpart=declared)

            def midrun_car(ctx):
                def act(obs):
                    if obs.tick == 5:
                        module.SPEED = 0.75
                    if obs.tick == 15:
                        module.SPEED = 0.25
                    return {"steer": 0, "throttle": 0.85, "brake": 0}

                return act

            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, walker, key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, LocalPolicy("midrun-car",
                                                  midrun_car),
                            walker, key=key))
            self.assertEqual(module.SPEED, 0.25)
            check_refuses(baseline, candidate)

        with self.subTest(case="stateful walker still passes"):
            # The fingerprint distinguishes the counterpart's
            # own state evolution (a closure counter advanced
            # during its invocation) from external mutation
            # between invocations: a genuinely stateful
            # walker on both arms remains evaluable.
            def stateful_factory(ctx):
                state = {"n": 0}

                def act(obs):
                    state["n"] += 1
                    return {"dx": 0, "dy": 1,
                            "speed": 0.25 if obs.tick == 13 else 0.5}

                return act

            stateful = LocalPolicy("stateful-walker", stateful_factory)
            declared = _executed_counterpart_identity(stateful,
                                                      "walker")
            key = pair_key(scenario=scenario, counterpart=declared)
            baseline = arm_from_execution(
                "baseline", STOP_IDENTITY, key,
                execute_arm(scenario, STOP_CAR, stateful, key=key))
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                execute_arm(scenario, FAST_CAR, stateful, key=key))
            self.assertEqual(evaluate_pair(baseline, candidate)["status"],
                             "evaluable")


class ResetAndSeedTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario(horizon=120)
        self.key = pair_key(scenario=self.scenario)
        # Leaky-controller fixtures run against the builtin "gap"
        # counterpart, so their pair key binds that identity.
        self.gap_key = pair_key(
            scenario=self.scenario,
            counterpart=builtin_counterpart_identity("walker", "gap"))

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
        first = execute_arm(self.scenario, leaky, "gap", key=self.gap_key)
        leaked = execute_arm(self.scenario, leaky, "gap", key=self.gap_key)
        # Without a reset, external state leaks: the same controller
        # behaves differently in the second arm.
        self.assertNotEqual(first["result"]["metrics"],
                            leaked["result"]["metrics"])

        baseline = arm_from_execution("baseline", FAST_IDENTITY,
                                      self.gap_key, first)
        unreceipted = arm_from_execution(
            "candidate", leaky_identity, self.gap_key, leaked,
            stateful=True, fresh_state_digest=fresh_digest)
        verdict = evaluate_pair(baseline, unreceipted)
        self.assertEqual(verdict["reason"], "missing_reset_receipt:candidate")

        # With an explicit reset + receipt, the arm reproduces the
        # fresh behavior and the pair is evaluable. This demonstrates
        # the receipt convention (perform reset, then issue receipt);
        # it does not prove a presented receipt is truthful — see
        # test_receipt_is_self_asserted_field_consistency_only.
        state["runs"] = 0
        reset_run = execute_arm(self.scenario, leaky, "gap",
                                key=self.gap_key)
        self.assertEqual(reset_run["result"]["metrics"],
                         first["result"]["metrics"])
        receipted = arm_from_execution(
            "candidate", leaky_identity, self.gap_key, reset_run,
            stateful=True, fresh_state_digest=fresh_digest,
            reset_receipt=reset_receipt("candidate", self.gap_key,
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
        fresh = execute_arm(self.scenario, leaky, "gap", key=self.gap_key)
        unreset = execute_arm(self.scenario, leaky, "gap",
                              key=self.gap_key)  # no reset performed
        self.assertNotEqual(unreset["result"]["metrics"],
                            fresh["result"]["metrics"])

        baseline = arm_from_execution("baseline", FAST_IDENTITY,
                                      self.gap_key, fresh)
        forged = arm_from_execution(
            "candidate", leaky_identity, self.gap_key, unreset,
            stateful=True, fresh_state_digest=fresh_digest,
            reset_receipt=reset_receipt("candidate", self.gap_key,
                                        leaky_identity, fresh_digest))
        # Field-consistent, so the gate admits it. Receipt
        # authenticity is outside this gate; only a behavioral
        # probe (fresh vs actual outcome, as above) exposes it.
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["status"], "evaluable")

    def test_receipt_dict_subclass_override_refuses(self):
        # Sol r7 counterexample: a dict subclass storing two
        # wrong well-formed digests while overriding items()
        # to present the expected fields passed, because
        # validation read stored values and hashing read the
        # presented ones. The gate snapshots receipts (and
        # every structured record) through base-class access,
        # so validation and hashing read the same stored
        # values and the forgery refuses.
        executed = execute_arm(self.scenario, STOP_CAR,
                               sdk_walker_policy(), key=self.key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, executed)
        fresh_digest = _digest({"runs": 0})
        expected = reset_receipt("candidate", self.key,
                                 FAST_IDENTITY, fresh_digest)

        class ItemsSpoof(dict):
            def items(self):
                return expected.items()

        class AccessorSpoof(dict):
            def get(self, key, default=None):
                return expected.get(key, default)

            def __getitem__(self, key):
                return expected[key]

            def keys(self):
                return expected.keys()

        for spoof_type in (ItemsSpoof, AccessorSpoof):
            with self.subTest(spoof=spoof_type.__name__):
                forged_receipt = spoof_type(
                    expected, controller_digest="0" * 64,
                    state_digest="1" * 64)
                candidate = arm_from_execution(
                    "candidate", FAST_IDENTITY, self.key, executed,
                    stateful=True, fresh_state_digest=fresh_digest,
                    reset_receipt=forged_receipt)
                verdict = evaluate_pair(baseline, candidate)
                self.assertEqual(verdict["status"], "non_evaluable")
                self.assertEqual(
                    verdict["reason"],
                    "reset_receipt_mismatch:candidate")
                self.assertIsNone(verdict["contrast"])
        # The genuine receipt still passes.
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, executed,
            stateful=True, fresh_state_digest=fresh_digest,
            reset_receipt=dict(expected))
        self.assertEqual(evaluate_pair(baseline, candidate)["status"],
                         "evaluable")

    def test_snapshot_key_collision_and_hash_refuse(self):
        # Sol r8 counterexamples: a receipt storing a wrong
        # digest under the plain state_digest key and the
        # expected digest under a str subclass key with the
        # same text but a different hash (both entries survive
        # in the input dict) passed, because the snapshot
        # collapsed the two keys and the expected digest won.
        # The snapshot now refuses key collisions after
        # canonicalization, hash-raising keys, and keys
        # nested past the depth bound — as malformed verdicts,
        # never as exceptions escaping evaluate_pair.
        executed = execute_arm(self.scenario, STOP_CAR,
                               sdk_walker_policy(), key=self.key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, executed)
        fresh_digest = _digest({"runs": 0})
        expected = reset_receipt("candidate", self.key,
                                 FAST_IDENTITY, fresh_digest)

        class AltHashStr(str):
            def __hash__(self):
                return str.__hash__(self) ^ 0x5EED

        colliding = dict(expected)
        colliding["state_digest"] = "0" * 64
        colliding[AltHashStr("state_digest")] = fresh_digest
        self.assertEqual(len(colliding), 5)  # both entries survive
        with self.assertRaises(_SnapshotRefusal):
            _plain_snapshot(colliding)
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, executed,
            stateful=True, fresh_state_digest=fresh_digest,
            reset_receipt=colliding)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "malformed_arm_record:candidate")
        self.assertIsNone(verdict["contrast"])

        class RaisingHashStr(str):
            armed = False

            def __hash__(self):
                if RaisingHashStr.armed:
                    raise RuntimeError("hash exploded")
                return str.__hash__(self)

        raising = {"arm": expected["arm"], "seed": expected["seed"],
                   "controller_digest": expected["controller_digest"],
                   RaisingHashStr("state_digest"): fresh_digest}
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, executed,
            stateful=True, fresh_state_digest=fresh_digest,
            reset_receipt=raising)
        RaisingHashStr.armed = True
        try:
            with self.assertRaises(_SnapshotRefusal):
                _plain_snapshot(raising)
            verdict = evaluate_pair(baseline, candidate)
        finally:
            RaisingHashStr.armed = False
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "malformed_arm_record:candidate")
        self.assertIsNone(verdict["contrast"])

        deep_key = 0
        for _ in range(1200):
            deep_key = (deep_key,)
        forged = copy.deepcopy(baseline)
        forged[deep_key] = None
        with self.assertRaises(_SnapshotRefusal):
            _plain_snapshot(forged)
        verdict = evaluate_pair(forged, arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, executed))
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "malformed_arm_record:baseline")
        self.assertIsNone(verdict["contrast"])

    def test_receipt_missing_substitution_refuses(self):
        # Sol r9 counterexample: a receipt subclass whose
        # stored state_digest key's hash changed after
        # insertion, with ``__missing__`` returning the
        # expected digest. Key lookup missed the stored
        # (wrong) digest and ``dict.__getitem__`` invoked
        # ``__missing__``, substituting the expected digest
        # and passing the gate. The snapshot now reads
        # stored pairs through base-class items iteration
        # (no lookup, no ``__missing__``) and refuses the
        # unreachable stored entry as malformed.
        executed = execute_arm(self.scenario, STOP_CAR,
                               sdk_walker_policy(), key=self.key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, executed)
        fresh_digest = _digest({"runs": 0})
        expected = reset_receipt("candidate", self.key,
                                 FAST_IDENTITY, fresh_digest)

        class MutableHashStr(str):
            hash_value = None

            def __hash__(self):
                if MutableHashStr.hash_value is not None:
                    return MutableHashStr.hash_value
                return str.__hash__(self)

        class MissingReceipt(dict):
            missing_calls = 0

            def __missing__(self, key):
                MissingReceipt.missing_calls += 1
                return fresh_digest

        state_key = MutableHashStr("state_digest")
        forged_receipt = MissingReceipt()
        forged_receipt["arm"] = expected["arm"]
        forged_receipt["seed"] = expected["seed"]
        forged_receipt["controller_digest"] = \
            expected["controller_digest"]
        forged_receipt[state_key] = "0" * 64
        # Pick a changed hash under which base-class lookup
        # actually misses the stored entry (the condition
        # under which the old lookup-based snapshot invoked
        # __missing__).
        for xor in range(1, 10000):
            MutableHashStr.hash_value = str.__hash__(state_key) ^ xor
            if not dict.__contains__(forged_receipt, state_key):
                break
        else:
            self.fail("no changed hash misses the stored entry")
        try:
            with self.assertRaises(_SnapshotRefusal):
                _plain_snapshot(forged_receipt)
            self.assertEqual(MissingReceipt.missing_calls, 0)
            candidate = arm_from_execution(
                "candidate", FAST_IDENTITY, self.key, executed,
                stateful=True, fresh_state_digest=fresh_digest,
                reset_receipt=forged_receipt)
            verdict = evaluate_pair(baseline, candidate)
        finally:
            MutableHashStr.hash_value = None
        self.assertEqual(MissingReceipt.missing_calls, 0)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "malformed_arm_record:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_stateful_requires_declared_fresh_state_digest(self):
        executed = execute_arm(self.scenario, STOP_CAR,
                               sdk_walker_policy(), key=self.key)
        baseline = arm_from_execution("baseline", FAST_IDENTITY,
                                      self.key, executed)
        # A receipt whose state_digest is None, matching an
        # undeclared (None) fresh-state digest, must not pass:
        # stateful controllers declare a non-empty fresh digest.
        undeclared = arm_from_execution(
            "candidate", STOP_IDENTITY, self.key, executed,
            stateful=True, fresh_state_digest=None,
            reset_receipt=reset_receipt("candidate", self.key,
                                        STOP_IDENTITY, None))
        verdict = evaluate_pair(baseline, undeclared)
        self.assertEqual(verdict["reason"],
                         "undeclared_fresh_state_digest:candidate")
        self.assertIsNone(verdict["contrast"])

        # Blank, whitespace, and malformed fresh-state digests
        # are undeclared too: a receipt issued against " "
        # cannot pass by matching it.
        for blank in ("", " ", "not-a-digest"):
            with self.subTest(fresh_state_digest=repr(blank)):
                forged = arm_from_execution(
                    "candidate", STOP_IDENTITY, self.key, executed,
                    stateful=True, fresh_state_digest=blank,
                    reset_receipt=reset_receipt(
                        "candidate", self.key, STOP_IDENTITY, blank))
                verdict = evaluate_pair(baseline, forged)
                self.assertEqual(
                    verdict["reason"],
                    "undeclared_fresh_state_digest:candidate")
                self.assertIsNone(verdict["contrast"])

    def test_stateful_counterpart_requires_receipt(self):
        executed = execute_arm(self.scenario, STOP_CAR,
                               sdk_walker_policy(), key=self.key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, executed)
        fresh_digest = _digest({"counterpart_runs": 0})
        unreceipted = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, executed,
            counterpart_stateful=True,
            counterpart_fresh_state_digest=fresh_digest)
        verdict = evaluate_pair(baseline, unreceipted)
        self.assertEqual(
            verdict["reason"],
            "missing_counterpart_reset_receipt:candidate")
        receipted = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, executed,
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
        # One scenario (seed 777, one horizon, one pair key). Two
        # stochastic cars draw from generators seeded by ctx.seed:
        # the matched car consumes one draw per act; the extra-draw
        # car consumes two. Common random numbers make matched
        # consumption reproducible arm to arm, but fairness under
        # differing consumption is not established: the extra draw
        # shifts every subsequent draw, so the action streams (and
        # metrics) diverge under the identical seed and horizon.
        def matched_factory(ctx):
            rng = random.Random(ctx.seed)
            return lambda obs: {"steer": 0,
                                "throttle": 0.5 + 0.3 * rng.random(),
                                "brake": 0}

        def extra_factory(ctx):
            rng = random.Random(ctx.seed)

            def act(obs):
                rng.random()  # extra consumed draw
                return {"steer": 0, "throttle": 0.5 + 0.3 * rng.random(),
                        "brake": 0}

            return act

        matched_policy = LocalPolicy("fixture-stochastic-car",
                                     matched_factory)
        extra_policy = LocalPolicy("fixture-stochastic-extra-car",
                                   extra_factory)
        one = execute_arm(self.scenario, matched_policy, "gap",
                          key=self.gap_key)
        two = execute_arm(self.scenario, matched_policy, "gap",
                          key=self.gap_key)
        extra = execute_arm(self.scenario, extra_policy, "gap",
                            key=self.gap_key)
        # Same scenario seed -> same per-role policy seed in every
        # arm (common random numbers), and matched consumption is
        # reproducible.
        self.assertEqual(one["result"]["metrics"],
                         two["result"]["metrics"])
        self.assertEqual(one["result"]["policies"]["car"]["seed"],
                         extra["result"]["policies"]["car"]["seed"])
        self.assertEqual(one["frames"][0]["actions"]["car"],
                         two["frames"][0]["actions"]["car"])
        # Differing consumption under the identical seed/horizon:
        # the extra car's first used draw is the stream's second
        # draw, so its action stream diverges from tick 1.
        matched_actions = [f["actions"]["car"] for f in one["frames"]]
        extra_actions = [f["actions"]["car"] for f in extra["frames"]]
        self.assertNotEqual(matched_actions, extra_actions)
        first_divergence = next(
            frame["tick"] for frame, other in zip(one["frames"],
                                                 extra["frames"])
            if frame["actions"]["car"] != other["actions"]["car"])
        self.assertEqual(first_divergence, 1)
        self.assertNotEqual(one["result"]["metrics"],
                            extra["result"]["metrics"])
        # Both arms share the identical pair key; only the changed
        # role's identity (draw consumption) differs.
        matched_identity = identity("stochastic-v1",
                                    {"draws_per_act": 1})
        extra_identity = identity("stochastic-v2", {"draws_per_act": 2})
        verdict = evaluate_pair(
            arm_from_execution("baseline", matched_identity,
                               self.gap_key, one),
            arm_from_execution("candidate", extra_identity,
                               self.gap_key, extra))
        self.assertEqual(verdict["status"], "evaluable")

    def test_fixture_uses_only_seed_777(self):
        # No fixture execution uses any seed other than 777 (the
        # frozen cohort is seeds 0-11; seed hygiene keeps every
        # synthetic run on the one declared fixture seed).
        source = Path(__file__).read_text(encoding="utf-8")
        import re as _re
        seed_literals = set(_re.findall(r"seed=(\d+)", source))
        self.assertLessEqual(seed_literals, {"777"})
        plan_seeds = _re.findall(r"make_external_crossing_plan\((\d+)",
                                 source)
        self.assertEqual(plan_seeds, ["777"])
        self.assertEqual(FIXTURE_SEED, 777)
        self.assertEqual(self.scenario.seed, 777)


class ReplayControlTest(unittest.TestCase):
    def setUp(self):
        self.scenario = _scenario()
        self.key = pair_key(scenario=self.scenario)

    def test_replay_counterpart_is_negative_control_only(self):
        baseline_capture = execute_arm(self.scenario, STOP_CAR,
                                       sdk_walker_policy(), key=self.key)
        recorded = baseline_capture["counterpart_actions"]

        replay_key = pair_key(scenario=self.scenario,
                              counterpart_mode="replay_negative_control")
        replay_capture = execute_arm(self.scenario, FAST_CAR,
                                     sdk_walker_policy(), key=replay_key,
                                     replay_actions=recorded)
        replay_result = replay_capture["result"]
        # Replay cannot react: walker actions are byte-identical to
        # the baseline recording even though the car changed, and the
        # replayed crossing overlaps the car that the responsive
        # walker avoided.
        self.assertTrue(all(
            f["actions"]["walker"] == recorded[f["tick"]]
            for f in replay_capture["frames"]))
        responsive = run(self.scenario, FAST_CAR, sdk_walker_policy())
        self.assertEqual(responsive["metrics"]["approximate_overlap_episodes"], 0)
        self.assertGreaterEqual(
            replay_result["metrics"]["approximate_overlap_episodes"], 1)
        # The execution record is built from the capture: replay
        # source, recorded digest checked against captured actions.
        execution = replay_capture["execution"]
        self.assertEqual(execution["kind"], "recorded_replay")
        self.assertEqual(execution["recorded_actions_digest"],
                         execution["action_stream_digest"])
        self.assertEqual(execution["action_stream_digest"],
                         _actions_digest(recorded))

        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, baseline_capture)
        replay_arm = arm_from_execution("candidate", FAST_IDENTITY,
                                        replay_key, replay_capture)
        verdict = evaluate_pair(baseline, replay_arm)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "non_responsive_counterpart:replay_negative_control")
        self.assertIsNone(verdict["contrast"])

        # Mode is bound to execution, not the declared label: the
        # same replay capture tagged fresh_responsive in the pair
        # key is refused as a primary contrast.
        mislabeled = arm_from_execution("candidate", FAST_IDENTITY,
                                        self.key, replay_capture)
        verdict = evaluate_pair(baseline, mislabeled)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_mode_mismatch:candidate:replay_negative_control")
        self.assertIsNone(verdict["contrast"])

        control = negative_control_report(replay_arm)
        self.assertEqual(control["class"], "negative_control")
        self.assertFalse(control["responsive"])

    def test_replay_metrics_without_execution_capture_refused(self):
        # The public helper path: replay metrics handed to
        # arm_record with no execution capture must not become a
        # primary contrast. Execution evidence is required, never
        # defaulted to a fresh record.
        baseline_capture = execute_arm(self.scenario, STOP_CAR,
                                       sdk_walker_policy(), key=self.key)
        recorded = baseline_capture["counterpart_actions"]
        replay_capture = execute_arm(self.scenario, FAST_CAR,
                                     sdk_walker_policy(), key=self.key,
                                     replay_actions=recorded)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, baseline_capture)
        bare = arm_record("candidate", FAST_IDENTITY, self.key,
                          metrics=replay_capture["result"]["metrics"])
        verdict = evaluate_pair(baseline, bare)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "missing_counterpart_execution:candidate")
        self.assertIsNone(verdict["contrast"])

        # A forged fresh record whose action-stream digest does not
        # match the captured actions supplied with the arm is
        # refused: the digest is checked against captured execution.
        forged_execution = dict(replay_capture["execution"],
                                kind="fresh_policy", fresh_per_arm=True,
                                action_stream_digest=_digest("forged"))
        forged = arm_record(
            "candidate", FAST_IDENTITY, self.key,
            metrics=replay_capture["result"]["metrics"],
            counterpart_execution=forged_execution,
            counterpart_actions=replay_capture["counterpart_actions"])
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "counterpart_action_digest_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_metrics_bound_to_capture(self):
        # Scored metrics must be the metrics of the captured run.
        # Genuine fresh execution evidence and actions paired
        # with another run's metrics refuse: the gate recomputes
        # the evaluator metrics from the captured observations
        # and requires exact equality.
        baseline_capture = execute_arm(self.scenario, STOP_CAR,
                                       sdk_walker_policy(), key=self.key)
        recorded = baseline_capture["counterpart_actions"]
        fresh_capture = execute_arm(self.scenario, FAST_CAR,
                                    sdk_walker_policy(), key=self.key)
        replay_capture = execute_arm(self.scenario, FAST_CAR,
                                     sdk_walker_policy(), key=self.key,
                                     replay_actions=recorded)
        self.assertNotEqual(fresh_capture["result"]["metrics"],
                            replay_capture["result"]["metrics"])
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, baseline_capture)

        genuine = arm_from_execution("candidate", FAST_IDENTITY,
                                     self.key, fresh_capture)
        verdict = evaluate_pair(baseline, genuine)
        self.assertEqual(verdict["status"], "evaluable")

        swapped = arm_record(
            "candidate", FAST_IDENTITY, self.key,
            metrics=replay_capture["result"]["metrics"],
            counterpart_execution=fresh_capture["execution"],
            counterpart_actions=fresh_capture["counterpart_actions"],
            capture=fresh_capture["capture"])
        verdict = evaluate_pair(baseline, swapped)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "metrics_capture_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_capture_replay_binds_observations(self):
        # The gate replays both action streams from the keyed
        # manifest and requires the supplied observations to
        # match the replay exactly; metrics are recomputed from
        # the replayed observations. Foreign observations with
        # rehashed metrics/digests, a removed action, or a
        # tampered pose therefore refuse even when every digest
        # in the record is internally consistent.
        baseline_capture = execute_arm(self.scenario, STOP_CAR,
                                       sdk_walker_policy(), key=self.key)
        recorded = baseline_capture["counterpart_actions"]
        fresh_capture = execute_arm(self.scenario, FAST_CAR,
                                    sdk_walker_policy(), key=self.key)
        replay_capture = execute_arm(self.scenario, FAST_CAR,
                                     sdk_walker_policy(), key=self.key,
                                     replay_actions=recorded)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, baseline_capture)

        def forged_candidate(mutate):
            capture = copy.deepcopy(fresh_capture["capture"])
            mutate(capture)
            execution = dict(fresh_capture["execution"],
                             capture_digest=_digest(capture))
            return arm_record(
                "candidate", FAST_IDENTITY, self.key,
                metrics=_metrics_from_capture(capture),
                counterpart_execution=execution,
                counterpart_actions=fresh_capture["counterpart_actions"],
                capture=capture)

        # Foreign observations (another run's, under this run's
        # manifest and actions) with metrics and capture digest
        # recomputed to agree: the replay exposes them.
        def foreign_observations(capture):
            capture["observations"] = copy.deepcopy(
                replay_capture["capture"]["observations"])

        verdict = evaluate_pair(baseline,
                                forged_candidate(foreign_observations))
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "capture_replay_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

        # The changed role's tick-1 action removed, rehashed:
        # action coverage is incomplete, so no replay can
        # reproduce the observations.
        def drop_tick_one(capture):
            del capture["actions"]["1"]

        verdict = evaluate_pair(baseline, forged_candidate(drop_tick_one))
        self.assertEqual(verdict["reason"],
                         "capture_replay_mismatch:candidate")

        def drop_car_tick_one(capture):
            del capture["actions"]["1"]["car"]

        verdict = evaluate_pair(baseline,
                                forged_candidate(drop_car_tick_one))
        self.assertEqual(verdict["reason"],
                         "capture_replay_mismatch:candidate")

        # A single tampered pose, rehashed: replay disagrees.
        def tamper_pose(capture):
            capture["observations"][5]["walker"]["y"] += 0.5

        verdict = evaluate_pair(baseline, forged_candidate(tamper_pose))
        self.assertEqual(verdict["reason"],
                         "capture_replay_mismatch:candidate")

        # Pre-validation (unnormalized) walker actions are not
        # an applied-action stream, rehashed or not.
        def unnormalized(capture):
            capture["actions"]["1"]["walker"] = {
                "dx": 1, "dy": 1, "speed": 0.75}

        verdict = evaluate_pair(baseline,
                                forged_candidate(unnormalized))
        self.assertEqual(verdict["reason"],
                         "capture_replay_mismatch:candidate")

        # The genuine capture replays exactly and is admitted.
        genuine = arm_from_execution("candidate", FAST_IDENTITY,
                                     self.key, fresh_capture)
        verdict = evaluate_pair(baseline, genuine)
        self.assertEqual(verdict["status"], "evaluable")

    def test_executed_counterpart_identity_must_match_key(self):
        # Invocation count does not establish identity: a
        # constant-output callable invoked every tick under the
        # SDK walker key carries its own executed identity and
        # refuses. The genuine SDK walker is admitted.
        def constant_factory(ctx):
            return lambda obs: {"dx": 0, "dy": 1, "speed": 0.75}

        constant = LocalPolicy("constant-walker", constant_factory)
        baseline_capture = execute_arm(self.scenario, STOP_CAR,
                                       sdk_walker_policy(), key=self.key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, baseline_capture)
        constant_capture = execute_arm(self.scenario, FAST_CAR,
                                       constant, key=self.key)
        self.assertEqual(
            constant_capture["execution"]["policy_invocations"], 400)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, constant_capture)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

        genuine_capture = execute_arm(self.scenario, FAST_CAR,
                                      sdk_walker_policy(), key=self.key)
        genuine = arm_from_execution("candidate", FAST_IDENTITY,
                                     self.key, genuine_capture)
        verdict = evaluate_pair(baseline, genuine)
        self.assertEqual(verdict["status"], "evaluable")

    def test_executed_identity_resists_name_spoof(self):
        # A constant-output factory that copies the SDK
        # factory's module, qualified name, policy name, and
        # closure variable names (radius/wait_band cells with
        # the genuine values) still refuses: identity binds the
        # factory's code and the produced policy's probe
        # behavior, never copyable labels.
        def make_spoof():
            radius, wait_band = 22.0, 8.0

            def factory(ctx):
                _ = (radius, wait_band)
                return lambda obs: {"dx": 0, "dy": 1, "speed": 0.75}

            factory.__module__ = __name__
            factory.__qualname__ = "sdk_walker_policy.<locals>.factory"
            return LocalPolicy("sdk-walker-fixture", factory)

        spoof = make_spoof()
        self.assertNotEqual(
            _identity_digest(_executed_counterpart_identity(spoof,
                                                            "walker")),
            _identity_digest(sdk_walker_identity()))
        baseline_capture = execute_arm(self.scenario, STOP_CAR,
                                       sdk_walker_policy(), key=self.key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, baseline_capture)
        spoof_capture = execute_arm(self.scenario, FAST_CAR,
                                    spoof, key=self.key)
        self.assertEqual(
            spoof_capture["execution"]["policy_invocations"], 400)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, spoof_capture)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "counterpart_identity_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

        genuine_capture = execute_arm(self.scenario, FAST_CAR,
                                      sdk_walker_policy(), key=self.key)
        genuine = arm_from_execution("candidate", FAST_IDENTITY,
                                     self.key, genuine_capture)
        verdict = evaluate_pair(baseline, genuine)
        self.assertEqual(verdict["status"], "evaluable")

    def test_external_crossing_counterpart_is_fixed_action(self):
        plan = make_external_crossing_plan(777, "car", "first", "second")
        validate_external_crossing_plan(plan)
        # The external-crossing counterpart is a constant action: it
        # takes no observation and cannot react, so that workflow's
        # comparisons are fixed-counterpart comparisons, never
        # responsive-counterpart contrasts.
        self.assertEqual(set(plan["counterpart"]), {"role", "action"})
        self.assertEqual(plan["counterpart"]["action"],
                         {"dx": 0, "dy": 1, "speed": 1.4})
        baseline_capture = execute_arm(self.scenario, STOP_CAR,
                                       sdk_walker_policy(), key=self.key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, baseline_capture)
        fixed_key = pair_key(scenario=self.scenario,
                             counterpart_mode="fixed_action")
        fixed_capture = execute_arm(
            self.scenario, FAST_CAR, sdk_walker_policy(), key=fixed_key,
            fixed_action={"dx": 0, "dy": 1, "speed": 1.4})
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       fixed_key, fixed_capture)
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
        # Gate records carry captured execution evidence from a
        # real fixture run on the same scenario/key.
        self.executed = execute_arm(self.scenario, STOP_CAR,
                                    sdk_walker_policy(), key=self.key)
        self.metrics = self.executed["result"]["metrics"]

    def test_missing_arm_records_missing_pair_no_contrast(self):
        report = compare_arms(self.plan, self.baseline_arm)
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["missing_arms"], ["candidate"])
        self.assertNotIn("candidate_minus_baseline", report)

        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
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
                          "missing": ["candidate"], "invalid": []})

    def test_absent_arm_is_missing_pair_not_exception(self):
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        verdict = evaluate_pair(baseline, None)
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_missing:candidate")
        self.assertIsNone(verdict["contrast"])
        self.assertEqual(verdict["denominator"]["missing"], ["candidate"])

    def test_missing_slots_collected_before_validation(self):
        # Missing reporting never depends on validation order.
        # Both arms absent: both slots are listed.
        verdict = evaluate_pair(None, None)
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_missing:baseline")
        self.assertEqual(verdict["denominator"]["missing"],
                         ["baseline", "candidate"])
        self.assertIsNone(verdict["contrast"])

        # Invalid baseline + absent candidate: the candidate is
        # still listed missing, and the baseline's invalidity is
        # recorded alongside it.
        invalid_baseline = arm_from_execution(
            "baseline", STOP_IDENTITY, self.key, self.executed,
            steps=self.key["horizon_ticks"] - 1)
        verdict = evaluate_pair(invalid_baseline, None)
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_missing:candidate")
        self.assertEqual(verdict["denominator"]["missing"], ["candidate"])
        self.assertEqual(verdict["denominator"]["invalid"],
                         ["denominator_mismatch:baseline"])
        self.assertIsNone(verdict["contrast"])

        # Absent baseline + invalid candidate: symmetric.
        invalid_candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, self.executed,
            steps=self.key["horizon_ticks"] - 1)
        verdict = evaluate_pair(None, invalid_candidate)
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_missing:baseline")
        self.assertEqual(verdict["denominator"]["missing"], ["baseline"])
        self.assertEqual(verdict["denominator"]["invalid"],
                         ["denominator_mismatch:candidate"])

    def test_duplicate_arm_names_refused(self):
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        duplicate = arm_from_execution("baseline", FAST_IDENTITY,
                                       self.key, self.executed)
        verdict = evaluate_pair(baseline, duplicate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"], "duplicate_arm:candidate")
        self.assertIsNone(verdict["contrast"])
        # The failed slot is preserved for downstream accounting:
        # candidate is missing and carries the duplicate reason.
        self.assertEqual(verdict["denominator"],
                         {"attempted": 1, "evaluable": 0,
                          "missing": ["candidate"],
                          "invalid": ["duplicate_arm:candidate"]})

    def test_errored_duplicate_preserves_failed_slot(self):
        # A complete baseline plus an errored candidate claiming
        # the baseline name: the candidate slot stays visible as
        # missing with the duplicate reason, never dropped.
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        errored_duplicate = arm_record("baseline", FAST_IDENTITY,
                                       self.key, status="error")
        verdict = evaluate_pair(baseline, errored_duplicate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"], "duplicate_arm:candidate")
        self.assertIsNone(verdict["contrast"])
        self.assertEqual(verdict["denominator"]["attempted"], 1)
        self.assertEqual(verdict["denominator"]["evaluable"], 0)
        self.assertEqual(verdict["denominator"]["missing"], ["candidate"])
        self.assertEqual(verdict["denominator"]["invalid"],
                         ["duplicate_arm:candidate"])

    def test_metric_bounds_validated_by_gate(self):
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        inflated = dict(self.metrics, approximate_overlap_episodes=999)
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key,
            {**self.executed,
             "result": {**self.executed["result"], "metrics": inflated}})
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "metric_out_of_bounds:candidate:approximate_overlap_episodes")
        self.assertIsNone(verdict["contrast"])

    def test_metric_bounds_use_evaluator_schema(self):
        # The gate validates the evaluator's real schema fields
        # (conflict_zone_center_cooccupancy_ticks,
        # progress[role].completion_time_s), mirroring
        # opg.policy_compare._metrics. Malformed values refuse
        # cleanly; the gate never raises on them.
        scenario = _scenario()  # horizon 400 -> 20.0 s duration
        key = pair_key(scenario=scenario)
        executed = execute_arm(scenario, STOP_CAR, sdk_walker_policy(),
                               key=key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      key, executed)
        good = executed["result"]["metrics"]

        def candidate_with(mutate):
            metrics = copy.deepcopy(good)
            mutate(metrics)
            return arm_from_execution(
                "candidate", FAST_IDENTITY, key,
                {**executed,
                 "result": {**executed["result"], "metrics": metrics}})

        cases = {
            "negative cooccupancy": (
                lambda m: m.update(
                    conflict_zone_center_cooccupancy_ticks=-1),
                "conflict_zone_center_cooccupancy_ticks"),
            "NaN cooccupancy": (
                lambda m: m.update(
                    conflict_zone_center_cooccupancy_ticks=float("nan")),
                "conflict_zone_center_cooccupancy_ticks"),
            "string cooccupancy": (
                lambda m: m.update(
                    conflict_zone_center_cooccupancy_ticks="3"),
                "conflict_zone_center_cooccupancy_ticks"),
            "cooccupancy over horizon": (
                lambda m: m.update(
                    conflict_zone_center_cooccupancy_ticks=401),
                "conflict_zone_center_cooccupancy_ticks"),
            "zero completion time": (
                lambda m: m["progress"]["walker"].update(
                    goal_reached=True, timed_out=False,
                    completion_time_s=0),
                "progress.walker.completion_time_s"),
            "completion beyond duration": (
                lambda m: m["progress"]["walker"].update(
                    goal_reached=True, timed_out=False,
                    completion_time_s=999),
                "progress.walker.completion_time_s"),
            "NaN completion time": (
                lambda m: m["progress"]["car"].update(
                    goal_reached=True, timed_out=False,
                    completion_time_s=float("nan")),
                "progress.car.completion_time_s"),
            "completion without goal": (
                lambda m: m["progress"]["car"].update(
                    goal_reached=False, timed_out=True,
                    completion_time_s=1.0),
                "progress.car.completion_time_s"),
            "negative overlap": (
                lambda m: m.update(approximate_overlap_episodes=-1),
                "approximate_overlap_episodes"),
            "NaN overlap": (
                lambda m: m.update(
                    approximate_overlap_episodes=float("nan")),
                "approximate_overlap_episodes"),
            "dual completion inconsistent": (
                lambda m: m.update(dual_completion=True),
                "dual_completion"),
            "flat alias is not the schema": (
                lambda m: m.update(co_occupancy_ticks="3"),
                "metrics"),
        }
        for label, (mutate, field) in cases.items():
            with self.subTest(case=label):
                verdict = evaluate_pair(baseline, candidate_with(mutate))
                self.assertEqual(verdict["status"], "non_evaluable")
                self.assertEqual(
                    verdict["reason"],
                    f"metric_out_of_bounds:candidate:{field}")
                self.assertIsNone(verdict["contrast"])

        # Valid boundary values pass the bounds validator:
        # cooccupancy at the horizon, completion at one step and
        # at full duration. The gate still refuses this candidate
        # because the hand-set boundary metrics are not the
        # metrics of its capture (see
        # test_metrics_bound_to_capture); bounds admission is
        # asserted at the validator level.
        def boundary(metrics):
            metrics["conflict_zone_center_cooccupancy_ticks"] = 400
            metrics["progress"]["car"].update(
                goal_reached=True, timed_out=False,
                completion_time_s=STEP_SECONDS)
            metrics["progress"]["walker"].update(
                goal_reached=True, timed_out=False,
                completion_time_s=round(400 * STEP_SECONDS, 9))
            metrics["dual_completion"] = True

        boundary_candidate = candidate_with(boundary)
        self.assertIsNone(
            _metric_bounds_refusal("candidate", boundary_candidate))
        verdict = evaluate_pair(baseline, boundary_candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "metrics_capture_mismatch:candidate")

    def test_huge_numeric_values_refuse_without_raising(self):
        # A huge int overflows float conversion inside
        # math.isfinite; every numeric field must refuse cleanly
        # (mirroring opg.policy_compare._finite), including when
        # the other slot is absent.
        scenario = _scenario()
        key = pair_key(scenario=scenario)
        executed = execute_arm(scenario, STOP_CAR, sdk_walker_policy(),
                               key=key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      key, executed)
        good = executed["result"]["metrics"]
        huge = 10 ** 400
        cases = {
            "huge clearance": (
                lambda m: m.update(
                    minimum_signed_point_to_car_box_clearance_m=huge),
                "minimum_signed_point_to_car_box_clearance_m"),
            "huge completion": (
                lambda m: m["progress"]["car"].update(
                    goal_reached=True, timed_out=False,
                    completion_time_s=huge),
                "progress.car.completion_time_s"),
            "huge progress ratio": (
                lambda m: m["progress"]["walker"].update(
                    axis_progress_fraction=huge),
                "progress.walker.axis_progress_fraction"),
            "huge overlap": (
                lambda m: m.update(approximate_overlap_episodes=huge),
                "approximate_overlap_episodes"),
            "huge cooccupancy": (
                lambda m: m.update(
                    conflict_zone_center_cooccupancy_ticks=huge),
                "conflict_zone_center_cooccupancy_ticks"),
            "boolean clearance": (
                lambda m: m.update(
                    minimum_signed_point_to_car_box_clearance_m=True),
                "minimum_signed_point_to_car_box_clearance_m"),
        }
        for label, (mutate, field) in cases.items():
            with self.subTest(case=label):
                metrics = copy.deepcopy(good)
                mutate(metrics)
                candidate = arm_from_execution(
                    "candidate", FAST_IDENTITY, key,
                    {**executed,
                     "result": {**executed["result"],
                                "metrics": metrics}})
                verdict = evaluate_pair(baseline, candidate)
                self.assertEqual(verdict["status"], "non_evaluable")
                self.assertEqual(
                    verdict["reason"],
                    f"metric_out_of_bounds:candidate:{field}")
                self.assertIsNone(verdict["contrast"])

        # Absent baseline + huge-metric candidate: the missing
        # slot and the invalid reason are both recorded; nothing
        # raises.
        metrics = copy.deepcopy(good)
        metrics["minimum_signed_point_to_car_box_clearance_m"] = huge
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            {**executed,
             "result": {**executed["result"], "metrics": metrics}})
        verdict = evaluate_pair(None, candidate)
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_missing:baseline")
        self.assertEqual(verdict["denominator"]["missing"], ["baseline"])
        self.assertEqual(
            verdict["denominator"]["invalid"],
            ["metric_out_of_bounds:candidate:"
             "minimum_signed_point_to_car_box_clearance_m"])
        self.assertIsNone(verdict["contrast"])

    def test_deep_forged_record_refuses_without_raising(self):
        # Snapshot and canonical JSON encoding are iterative:
        # a forged record nested thousands of levels deep
        # refuses cleanly instead of raising RecursionError.
        scenario = _scenario(horizon=16)
        key = pair_key(scenario=scenario)
        executed = execute_arm(scenario, STOP_CAR, sdk_walker_policy(),
                               key=key)
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      key, executed)
        deep = 0.5
        for _ in range(2000):
            deep = [deep]
        metrics = copy.deepcopy(executed["result"]["metrics"])
        metrics["progress"]["walker"]["axis_progress_fraction"] = deep
        candidate = arm_from_execution(
            "candidate", FAST_IDENTITY, key,
            {**executed,
             "result": {**executed["result"], "metrics": metrics}})
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(
            verdict["reason"],
            "metric_out_of_bounds:candidate:"
            "progress.walker.axis_progress_fraction")
        self.assertIsNone(verdict["contrast"])

    def test_clean_refusal_manifest_nan_and_missing_digest(self):
        # Forged captures refuse cleanly, never by exception:
        # a NaN in an extra manifest field (or a legitimate
        # one) fails exact-schema manifest validation before
        # any digesting, and an omitted action-stream digest
        # refuses as missing — a malformed stream never passes
        # by None == None.
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)

        def candidate_with(capture=None, execution=None, actions=None):
            return arm_record(
                "candidate", FAST_IDENTITY, self.key,
                metrics=self.metrics,
                counterpart_execution=(self.executed["execution"]
                                       if execution is None else execution),
                counterpart_actions=(self.executed["counterpart_actions"]
                                     if actions is None else actions),
                capture=(self.executed["capture"]
                         if capture is None else capture))

        nan_extra = copy.deepcopy(self.executed["capture"])
        nan_extra["scenario"]["undeclared"] = float("nan")
        verdict = evaluate_pair(None, candidate_with(capture=nan_extra))
        self.assertEqual(verdict["status"], "missing_pair")
        self.assertEqual(verdict["reason"], "arm_missing:baseline")
        self.assertEqual(verdict["denominator"]["missing"], ["baseline"])
        self.assertEqual(verdict["denominator"]["invalid"],
                         ["capture_scenario_mismatch:candidate"])
        self.assertIsNone(verdict["contrast"])

        nan_pose = copy.deepcopy(self.executed["capture"])
        nan_pose["scenario"]["initial"]["car"]["x"] = float("nan")
        verdict = evaluate_pair(baseline, candidate_with(capture=nan_pose))
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "capture_scenario_mismatch:candidate")

        huge = 10 ** 400
        malformed_actions = {
            tick: {"dx": huge, "dy": 1, "speed": 0.75}
            for tick in range(1, self.key["horizon_ticks"] + 1)}
        omitted = dict(self.executed["execution"])
        del omitted["action_stream_digest"]
        verdict = evaluate_pair(
            baseline,
            candidate_with(execution=omitted, actions=malformed_actions))
        self.assertEqual(verdict["status"], "non_evaluable")
        self.assertEqual(verdict["reason"],
                         "missing_action_stream_digest:candidate")
        self.assertIsNone(verdict["contrast"])

        none_digest = dict(self.executed["execution"],
                           action_stream_digest=None)
        verdict = evaluate_pair(
            baseline,
            candidate_with(execution=none_digest,
                           actions=malformed_actions))
        self.assertEqual(verdict["reason"],
                         "missing_action_stream_digest:candidate")

        # Digest present but stream malformed: the computed
        # digest is None and refuses as a mismatch.
        verdict = evaluate_pair(
            baseline, candidate_with(actions=malformed_actions))
        self.assertEqual(verdict["reason"],
                         "counterpart_action_digest_mismatch:candidate")

    def test_absent_build_scenario_capture_digests_refuse(self):
        # Every digest the gate compares — scenario, build,
        # capture, receipt controller — refuses by name when
        # absent on either side; two absent values never
        # compare equal, and a build digest both arms invent
        # identically still refuses against the actual code.
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, self.executed)
        self.assertEqual(evaluate_pair(baseline, candidate)["status"],
                         "evaluable")

        def both(mutator):
            pair = [copy.deepcopy(baseline), copy.deepcopy(candidate)]
            for arm in pair:
                mutator(arm)
            return evaluate_pair(*pair)

        verdict = both(lambda arm: arm["pair_key"]["backend_build"].pop(
            "build_digest"))
        self.assertEqual(verdict["reason"], "missing_build_digest:baseline")
        self.assertIsNone(verdict["contrast"])

        verdict = both(lambda arm: arm["pair_key"]["backend_build"].update(
            build_digest=None))
        self.assertEqual(verdict["reason"], "missing_build_digest:baseline")

        verdict = both(lambda arm: arm["pair_key"]["backend_build"].update(
            build_digest=_digest("invented-build")))
        self.assertEqual(verdict["reason"],
                         "backend_build_mismatch:baseline")
        self.assertIsNone(verdict["contrast"])

        verdict = both(lambda arm: arm["pair_key"].update(
            scenario_sha256=None))
        self.assertEqual(verdict["reason"],
                         "missing_scenario_digest:baseline")
        self.assertIsNone(verdict["contrast"])

        forged = copy.deepcopy(candidate)
        del forged["counterpart_execution"]["capture_digest"]
        verdict = evaluate_pair(baseline, forged)
        self.assertEqual(verdict["reason"],
                         "missing_capture_digest:candidate")
        self.assertIsNone(verdict["contrast"])

        # A reset receipt whose controller_digest is None
        # cannot match a genuine identity.
        fresh_digest = _digest({"runs": 0})
        receipt = reset_receipt("candidate", self.key, FAST_IDENTITY,
                                fresh_digest)
        receipt["controller_digest"] = None
        stateful = arm_from_execution(
            "candidate", FAST_IDENTITY, self.key, self.executed,
            stateful=True, fresh_state_digest=fresh_digest,
            reset_receipt=receipt)
        verdict = evaluate_pair(baseline, stateful)
        self.assertEqual(verdict["reason"],
                         "reset_receipt_mismatch:candidate")
        self.assertIsNone(verdict["contrast"])

    def test_t19_handoff_row_preserves_missing_and_duplicate(self):
        # The T17 denominator is gate-side accounting; the
        # downstream T19 encounter row carries no denominator
        # field (T19's allowlist refuses unrecognized fields).
        # A missing arm travels as a null outcome — T19 counts
        # missing arms from the null — plus a reason string in
        # which duplicate detail survives as a :duplicate_arm
        # suffix instead of being reduced to a plain missing.
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        errored_duplicate = arm_record("baseline", FAST_IDENTITY,
                                       self.key, status="error")
        verdict = evaluate_pair(baseline, errored_duplicate)
        handoff = t19_encounter_row(
            verdict, recording_id="rec-1", encounter_id="enc-1",
            changed_role="car", counterpart_id="sdk-walker",
            frame_count=121, baseline_id="slow-v1",
            candidate_id="fast-v1",
            baseline_outcome={"status": "complete"},
            candidate_outcome={"status": "complete"})
        row = handoff["row"]
        self.assertLessEqual(set(row), _T19_ENCOUNTER_KEYS)
        self.assertNotIn("denominator", row)
        self.assertIsNone(row["candidate"])
        self.assertEqual(row["baseline"], {"status": "complete"})
        # Simulated T19 derivation: missing counts come from
        # the null outcome; the base reason is arm_missing.
        missing_arm_candidate = int(row["candidate"] is None)
        self.assertEqual(missing_arm_candidate, 1)
        self.assertEqual(handoff["missing_reason"],
                         "arm_missing:candidate:duplicate_arm")

        # A plain missing candidate carries the base reason.
        missing = arm_record("candidate", FAST_IDENTITY, self.key,
                             status="missing")
        verdict = evaluate_pair(baseline, missing)
        handoff = t19_encounter_row(
            verdict, recording_id="rec-1", encounter_id="enc-2",
            changed_role="car", counterpart_id="sdk-walker",
            frame_count=121, baseline_id="slow-v1",
            candidate_id="fast-v1",
            baseline_outcome={"status": "complete"},
            candidate_outcome={"status": "complete"})
        self.assertIsNone(handoff["row"]["candidate"])
        self.assertEqual(handoff["missing_reason"],
                         "arm_missing:candidate")

        # An evaluable pair hands off both outcomes, no reason.
        candidate = arm_from_execution("candidate", FAST_IDENTITY,
                                       self.key, self.executed)
        verdict = evaluate_pair(baseline, candidate)
        self.assertEqual(verdict["status"], "evaluable")
        handoff = t19_encounter_row(
            verdict, recording_id="rec-1", encounter_id="enc-3",
            changed_role="car", counterpart_id="sdk-walker",
            frame_count=121, baseline_id="slow-v1",
            candidate_id="fast-v1",
            baseline_outcome={"status": "complete"},
            candidate_outcome={"status": "complete"})
        self.assertEqual(handoff["row"]["candidate"],
                         {"status": "complete"})
        self.assertIsNone(handoff["missing_reason"])

    def test_errored_arm_is_missing_pair(self):
        def broken_factory(ctx):
            def act(obs):
                raise RuntimeError("controller exploded")
            return act

        with self.assertRaises(PolicyError):
            run(self.scenario, LocalPolicy("fixture-broken-car", broken_factory),
                "gap")
        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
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

        baseline = arm_from_execution("baseline", STOP_IDENTITY,
                                      self.key, self.executed)
        short_record = arm_from_execution("candidate", FAST_IDENTITY,
                                          self.key, self.executed,
                                          steps=119)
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
