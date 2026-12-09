"""Freeze the v1 local room contract against the live protocol() output.

The committed fixture (docs/contracts/room-v1-fixture.json) is generated
from opg.server.protocol() by build_fixture() below, scrubbed of any
host/port/session-specific values. These tests re-derive the fixture
from the live protocol, assert the frozen contract facts against it,
exercise the consumer compatibility decision (which must be possible
before joining, i.e. without acquiring a lease), and prove the split
between discovery, seat admission, observation, command acceptance
(ack = queued, not used) and observed application in the trace.
"""

import copy
import http.client
import io
import json
import math
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from opg.engine import ToyEngine
from opg.server import Room, handlers, protocol, validate

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "docs" / "contracts" / "room-v1-fixture.json"

# Keys that must never appear in a scrubbed discovery fixture: they would
# bind the contract snapshot to one host, port, or session.
SCRUBBED_KEYS = {
    "host", "port", "url", "actor", "token", "session", "recording_id",
    "authorization", "seat_invite", "invite",
}

EXPECTED_FIELDS = {
    "car": {"steer": (-1, 1), "throttle": (0, 1), "brake": (0, 1)},
    "walker": {"dx": (-1, 1), "dy": (-1, 1), "speed": (0, 2.5)},
}


def scrub(value):
    """Drop host/port/session-specific keys recursively."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if k not in SCRUBBED_KEYS}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def build_fixture(live):
    """Derive the contract fixture from a live protocol() document."""
    discovery = scrub(copy.deepcopy(live))
    action = discovery["action"]
    return {
        "fixture": "opg.room-v1-contract",
        "fixture_version": 1,
        "source": {
            "generated_from": "opg.server.protocol()",
            "scrubbed": True,
            "scrub_rule": (
                "host, port, URL, actor, token, session and recording "
                "identifiers are never recorded; protocol() contains none "
                "and the snapshot test fails if any appear"
            ),
        },
        "discovery": discovery,
        "contract": {
            "transport": {
                "bind": "127.0.0.1",
                "scope": discovery["scope"],
                "literal_loopback_only": True,
                "host_authority_note": (
                    "the server socket binds 127.0.0.1 only; the handler "
                    "accepts 127.0.0.1 or localhost Host authorities for "
                    "that socket, and the trusted client accepts only a "
                    "literal http://127.0.0.1 origin"
                ),
                "public_api": False,
                "experimental": discovery["experimental"],
            },
            "timing": {
                "step_seconds": discovery["step_seconds"],
                "lease_seconds": discovery["lease_seconds"],
                "hold_ticks": action["hold_ticks"],
                "tick_window": action["tick_window"],
                "target_tick_type": "integer",
                "one_per_actor_per_tick": action["one_per_actor_per_tick"],
                "window_evaluated": (
                    "against the room tick at acceptance, so a target "
                    "computed from an older observation can become stale"
                ),
            },
            "roles": {
                role: {
                    "fields": spec["fields"],
                    "fallback": spec["fallback"],
                }
                for role, spec in action["roles"].items()
            },
            "action_validation": {
                "exact_fields": action["exact_fields"],
                "bounds_inclusive": action["bounds_inclusive"],
                "value_types": "JSON numbers; booleans are not numbers",
                "reject": [
                    "booleans",
                    "NaN",
                    "Infinity",
                    "-Infinity",
                    "missing fields",
                    "extra fields",
                    "out-of-bounds values",
                    "non-integer target tick",
                ],
                "walker": {
                    "direction_length_above_1": "dx/dy scaled down to unit length",
                    "zero_direction": "speed forced to 0.0",
                },
            },
            "phases": {
                "discovery": {
                    "method": "GET",
                    "path": "/protocol",
                    "auth": "none",
                    "status": 200,
                    "side_effects": (
                        "none: does not join, refresh a lease, advance the "
                        "tick, or expose room state or credentials"
                    ),
                    "purpose": "compatibility check before joining",
                    "response": "the discovery section of this fixture",
                },
                "seat_admission": {
                    "method": "POST",
                    "path": "/join",
                    "auth": (
                        "none by default; invite gating is an optional "
                        "room configuration, and when it is enabled "
                        "admission requires exactly one "
                        "X-OPG-Seat-Invite header carrying the valid, "
                        "unspent single-use invite for the requested "
                        "role (missing, duplicate, malformed, mismatched, "
                        "or already-consumed invites are denied with 403; "
                        "a successful admission consumes that role's invite)"
                    ),
                    "seat_invite_verification": (
                        "verified by source inspection of opg/server.py "
                        "and opg/seat_invites.py; not live-exercised in T05"
                    ),
                    "request": {
                        "role": "one of discovery.roles",
                        "mode": "one of discovery.modes",
                    },
                    "status": 201,
                    "response_fields": ["actor", "token"],
                    "token_use": "Authorization: Bearer <token> for actor operations",
                    "lease_seconds": discovery["lease_seconds"],
                    "lease_refreshed_by": [
                        "observation",
                        "accepted action",
                        "ready (paired staging)",
                    ],
                    "admission_is_not": [
                        "readiness",
                        "command acceptance",
                        "observed application",
                    ],
                    "readiness_note": (
                        "in paired staging, POST /ready latches a first "
                        "action; it is applied at tick 1 only once both "
                        "seats are ready, and /action is refused (409) "
                        "while staging"
                    ),
                },
                "observation": {
                    "method": "GET",
                    "path": "/observation",
                    "auth": "Bearer actor token",
                    "status": 200,
                    "unauthenticated_status": 401,
                    "response_fields": ["tick", "ego", "nearby", "road"],
                    "ego_absent_response_fields": ["tick", "ego", "nearby"],
                    "nearby_radius_m": 22,
                    "nearby_excludes_actor_id": True,
                    "optional_fields": [
                        "observation_receipt (only on an ego-present "
                        "observation, only when decision receipts are "
                        "enabled, and only when staging is complete: "
                        "the room is not staging)"
                    ],
                    "observation_receipt_verification": (
                        "verified by source inspection of opg/server.py "
                        "and opg/observation_receipts.py; not "
                        "live-exercised in T05"
                    ),
                },
                "command_acceptance": {
                    "method": "POST",
                    "path": "/action",
                    "auth": "Bearer actor token",
                    "request": {
                        "tick": "integer target tick",
                        "action": "exactly the role fields, in bounds",
                    },
                    "status": 202,
                    "response_fields": ["accepted_tick"],
                    "ack_means": (
                        "queued for the target tick; not yet applied and "
                        "not evidence the command was used"
                    ),
                    "rejections": {
                        "400": [
                            "target offset outside the advertised window at acceptance",
                            "duplicate action for actor and tick",
                            "missing or extra action fields",
                            "boolean, nonfinite, or out-of-bounds values",
                            "non-integer target tick",
                        ],
                        "401": ["missing or invalid token"],
                        "409": ["paired trial staging; submit /ready first"],
                    },
                },
                "observed_application": {
                    "evidence": (
                        "trace frame applied[actor], written when the room "
                        "advances to the target tick"
                    ),
                    "applied_fields": ["action", "source", "role", "mode"],
                    "command_applied_fields": [
                        "enqueue_to_apply_ms",
                        "accepted_after_tick",
                    ],
                    "sources": {
                        "command": "queued command reached its target tick",
                        "hold": "previous command reused for up to hold_ticks ticks",
                        "fallback": "role fallback after the hold expires",
                    },
                    "interrupted_queue": (
                        "a queued command whose actor leaves or whose lease "
                        "expires before the target tick is discarded and "
                        "never appears as an applied command"
                    ),
                    "ack_is_not_application": True,
                },
            },
            "compatibility": {
                "supported_major_versions": [discovery["version"]["major"]],
                "minor_versions": (
                    "any minor is acceptable if all required capabilities "
                    "still match; unknown metadata is ignored"
                ),
                "decide_before_joining": True,
                "acquires_lease": False,
                "compare": "required fields and values, not dictionary order",
                "reject_if": [
                    "discovery missing or not a JSON object",
                    "name is not openpolicygrid-room",
                    "scope is not loopback-development",
                    "version.major unsupported or not an integer, or "
                    "version.minor malformed",
                    "required role not advertised",
                    "required mode not advertised",
                    "role fields missing, not number-typed, with nonfinite "
                    "or narrower-than-required bounds, or not exactly the "
                    "fields the consumer can send",
                    "tick_window missing, malformed, or unusable "
                    "(min_offset > max_offset)",
                ],
            },
        },
    }


def assess_compatibility(discovery, *, role, mode):
    """Consumer decision from discovery alone. Returns (ok, reasons).

    Pure function of the discovery document: it performs no join, so a
    client can decide compatibility without acquiring a lease. Unknown
    metadata is ignored; the advertised action fields for the role must
    be exactly the fields this v1 consumer can send, because the wire
    requires exact fields.
    """
    reasons = []
    if not isinstance(discovery, dict):
        return False, ["discovery is not a JSON object"]
    if discovery.get("name") != "openpolicygrid-room":
        reasons.append("unexpected protocol name")
    if discovery.get("scope") != "loopback-development":
        reasons.append("unexpected scope")
    version = discovery.get("version")
    major = version.get("major") if isinstance(version, dict) else None
    minor = version.get("minor") if isinstance(version, dict) else None
    if type(major) is not int or major != 1:
        reasons.append("unsupported major version")
    if type(minor) is not int or minor < 0:
        reasons.append("malformed minor version")
    if role not in (discovery.get("roles") or []):
        reasons.append(f"role not advertised: {role}")
    if mode not in (discovery.get("modes") or []):
        reasons.append(f"mode not advertised: {mode}")
    action = discovery.get("action")
    if not isinstance(action, dict):
        reasons.append("action capability missing")
        return False, reasons
    roles = action.get("roles")
    spec = roles.get(role) if isinstance(roles, dict) else None
    fields = spec.get("fields") if isinstance(spec, dict) else None
    expected = EXPECTED_FIELDS.get(role, {})
    if not isinstance(fields, dict):
        reasons.append(f"action fields missing for role: {role}")
    else:
        if set(fields) != set(expected):
            reasons.append(f"action fields for {role} are not exactly {sorted(expected)}")
        for name, fspec in fields.items():
            if not isinstance(fspec, dict) or fspec.get("type") != "number":
                reasons.append(f"field {name} is not number-typed")
                continue
            lo, hi = fspec.get("min"), fspec.get("max")
            if (type(lo) not in (int, float) or type(hi) not in (int, float)
                    or not math.isfinite(lo) or not math.isfinite(hi) or lo > hi):
                reasons.append(f"field {name} has unusable bounds")
            elif name in expected and (lo > expected[name][0] or hi < expected[name][1]):
                # The consumer may send any value in its required range;
                # narrower advertised bounds would reject valid commands.
                reasons.append(f"field {name} bounds do not cover the required range")
    window = action.get("tick_window")
    if not isinstance(window, dict):
        reasons.append("tick_window missing")
    else:
        lo, hi = window.get("min_offset"), window.get("max_offset")
        if type(lo) is not int or type(hi) is not int or lo > hi or hi < 1:
            reasons.append("tick_window unusable")
    return not reasons, reasons


def canonical(value):
    return json.dumps(value, sort_keys=True)


def reversed_keys(value):
    if isinstance(value, dict):
        return {k: reversed_keys(value[k]) for k in reversed(list(value))}
    if isinstance(value, list):
        return [reversed_keys(v) for v in value]
    return value


class FixtureSnapshotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.live = protocol()

    def test_fixture_is_derived_from_live_protocol(self):
        self.assertEqual(canonical(self.fixture), canonical(build_fixture(self.live)))
        self.assertEqual(canonical(self.fixture["discovery"]), canonical(scrub(self.live)))

    def test_fixture_contains_no_session_specific_values(self):
        def walk(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    self.assertNotIn(key, SCRUBBED_KEYS)
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)
        # The raw live discovery document itself must contain no
        # forbidden key: walking only the scrubbed fixture could never
        # fail, because scrub() already removed such keys. This is what
        # enforces the fixture's claim that a forbidden key appearing in
        # live discovery fails the snapshot test.
        walk(self.live)
        self.assertEqual(canonical(scrub(self.live)), canonical(self.live))
        walk(self.fixture)
        self.assertTrue(self.fixture["source"]["scrubbed"])

    def test_optional_path_claims_are_conditional_and_source_verified(self):
        phases = self.fixture["contract"]["phases"]
        admission = phases["seat_admission"]
        # Invite gating is an optional configuration; the header itself
        # is required, not optional, whenever that configuration is on.
        self.assertIn("optional room configuration", admission["auth"])
        self.assertIn("requires exactly one X-OPG-Seat-Invite header",
                      admission["auth"])
        self.assertIn("valid, unspent single-use invite", admission["auth"])
        self.assertNotIn("optional single-use seat invite header",
                         admission["auth"])
        self.assertIn("verified by source inspection",
                      admission["seat_invite_verification"])
        self.assertIn("not live-exercised",
                      admission["seat_invite_verification"])
        observation = phases["observation"]
        receipt_claim = observation["optional_fields"][0]
        self.assertIn("ego-present", receipt_claim)
        self.assertIn("decision receipts are enabled", receipt_claim)
        self.assertIn("staging is complete", receipt_claim)
        self.assertIn("verified by source inspection",
                      observation["observation_receipt_verification"])
        self.assertIn("not live-exercised",
                      observation["observation_receipt_verification"])

    def test_frozen_timing_roles_and_scope(self):
        discovery = self.fixture["discovery"]
        self.assertEqual(discovery["name"], "openpolicygrid-room")
        self.assertEqual(discovery["version"], {"major": 1, "minor": 0})
        self.assertEqual(discovery["scope"], "loopback-development")
        self.assertEqual(discovery["step_seconds"], 0.05)
        self.assertEqual(discovery["lease_seconds"], 5)
        self.assertEqual(discovery["roles"], ["car", "walker"])
        self.assertEqual(discovery["modes"], ["manual", "policy"])
        action = discovery["action"]
        self.assertEqual(action["hold_ticks"], 2)
        self.assertEqual(action["tick_window"], {
            "relative_to": "room_tick_at_acceptance",
            "min_offset": 1,
            "max_offset": 6,
        })
        self.assertIs(action["bounds_inclusive"], True)
        self.assertIs(action["exact_fields"], True)
        self.assertIs(action["one_per_actor_per_tick"], True)
        for role, expected in EXPECTED_FIELDS.items():
            self.assertEqual(action["roles"][role]["fields"], {
                field: {"type": "number", "min": lo, "max": hi}
                for field, (lo, hi) in expected.items()
            })
        self.assertEqual(action["roles"]["car"]["fallback"],
                         {"steer": 0.0, "throttle": 0.0, "brake": 1.0})
        self.assertEqual(action["roles"]["walker"]["fallback"],
                         {"dx": 0.0, "dy": 0.0, "speed": 0.0})
        transport = self.fixture["contract"]["transport"]
        self.assertEqual(transport["bind"], "127.0.0.1")
        self.assertIs(transport["literal_loopback_only"], True)

    def test_phases_are_split_and_ack_is_not_application(self):
        phases = self.fixture["contract"]["phases"]
        self.assertEqual(set(phases), {
            "discovery", "seat_admission", "observation",
            "command_acceptance", "observed_application",
        })
        self.assertEqual(phases["discovery"]["status"], 200)
        self.assertEqual(phases["seat_admission"]["status"], 201)
        self.assertEqual(phases["observation"]["unauthenticated_status"], 401)
        self.assertEqual(phases["command_acceptance"]["status"], 202)
        self.assertIn("queued", phases["command_acceptance"]["ack_means"])
        self.assertIs(phases["observed_application"]["ack_is_not_application"], True)
        self.assertEqual(
            set(phases["observed_application"]["sources"]),
            {"command", "hold", "fallback"},
        )


class CompatibilityDecisionTest(unittest.TestCase):
    def test_live_discovery_is_compatible_without_joining(self):
        room = Room(ToyEngine(), io.StringIO(), clock=lambda: 100.0)
        ok, reasons = assess_compatibility(protocol(), role="car", mode="policy")
        self.assertTrue(ok, reasons)
        ok, reasons = assess_compatibility(protocol(), role="walker", mode="manual")
        self.assertTrue(ok, reasons)
        # The decision used discovery only: no seat, no lease, no tick.
        self.assertEqual(room.actors, {})
        self.assertEqual(room.tick, 0)

    def test_missing_capabilities_rejected_before_joining(self):
        variants = {}
        doc = protocol(); doc["roles"] = ["car"]
        variants["walker role"] = (doc, "walker", "policy")
        doc = protocol(); doc["modes"] = ["manual"]
        variants["policy mode"] = (doc, "walker", "policy")
        doc = protocol(); del doc["action"]["roles"]["car"]["fields"]["brake"]
        variants["brake field"] = (doc, "car", "manual")
        doc = protocol(); del doc["action"]["tick_window"]
        variants["tick window"] = (doc, "walker", "policy")
        doc = protocol(); doc["name"] = "other-room"
        variants["name"] = (doc, "walker", "policy")
        doc = protocol(); doc["scope"] = "public"
        variants["scope"] = (doc, "walker", "policy")
        doc = protocol(); doc["action"]["tick_window"] = {"min_offset": 6, "max_offset": 1}
        variants["inverted window"] = (doc, "walker", "policy")
        for label, (doc, role, mode) in variants.items():
            with self.subTest(missing=label):
                ok, reasons = assess_compatibility(doc, role=role, mode=mode)
                self.assertFalse(ok)
                self.assertTrue(reasons)
        self.assertFalse(assess_compatibility(None, role="car", mode="manual")[0])
        self.assertFalse(assess_compatibility([], role="car", mode="manual")[0])

    def test_unknown_major_rejected_and_minor_additions_tolerated(self):
        for major in (0, 2, "1", True, None):
            with self.subTest(major=major):
                doc = protocol()
                doc["version"] = {"major": major, "minor": 0}
                ok, reasons = assess_compatibility(doc, role="car", mode="manual")
                self.assertFalse(ok)
                self.assertIn("unsupported major version", reasons)
        doc = protocol()
        doc["version"] = {"major": 1, "minor": 7}
        self.assertTrue(assess_compatibility(doc, role="car", mode="manual")[0])
        doc = protocol()
        doc["version"] = {"major": 1, "minor": "7"}
        ok, reasons = assess_compatibility(doc, role="car", mode="manual")
        self.assertFalse(ok)
        self.assertIn("malformed minor version", reasons)
        # Narrower advertised bounds than the consumer needs are a missing
        # capability; wider bounds still cover every required command.
        doc = protocol()
        doc["action"]["roles"]["walker"]["fields"]["speed"]["max"] = 1
        ok, reasons = assess_compatibility(doc, role="walker", mode="policy")
        self.assertFalse(ok)
        self.assertTrue(any("do not cover" in r for r in reasons))
        doc = protocol()
        doc["action"]["roles"]["walker"]["fields"]["speed"]["max"] = 3
        self.assertTrue(assess_compatibility(doc, role="walker", mode="policy")[0])

    def test_optional_extra_metadata_ignored_but_extra_action_field_rejected(self):
        doc = protocol()
        doc["future_metadata"] = {"anything": True}
        doc["action"]["future_hint"] = "ignore me"
        self.assertTrue(assess_compatibility(doc, role="car", mode="policy")[0])
        # An extra advertised action field is different: exact_fields means
        # this consumer could not construct a valid action, so it must stop.
        doc = protocol()
        doc["action"]["roles"]["car"]["fields"]["turbo"] = {"type": "number", "min": 0, "max": 1}
        ok, reasons = assess_compatibility(doc, role="car", mode="policy")
        self.assertFalse(ok)
        self.assertTrue(any("not exactly" in r for r in reasons))
        # And an extra field in a submitted action is rejected by the room.
        with self.assertRaises(ValueError):
            validate("car", {"steer": 0, "throttle": 0, "brake": 0, "turbo": 1})

    def test_dictionary_order_is_irrelevant(self):
        shuffled = reversed_keys(protocol())
        self.assertEqual(canonical(shuffled), canonical(protocol()))
        self.assertTrue(assess_compatibility(shuffled, role="walker", mode="policy")[0])


class ActionValidationTest(unittest.TestCase):
    def test_booleans_and_nonfinite_values_rejected(self):
        bad_values = [True, False, float("nan"), float("inf"), float("-inf"), "1", None]
        for role, fields in EXPECTED_FIELDS.items():
            base = {field: lo for field, (lo, _hi) in fields.items()}
            for field in fields:
                for bad in bad_values:
                    with self.subTest(role=role, field=field, bad=repr(bad)):
                        with self.assertRaises(ValueError):
                            validate(role, {**base, field: bad})

    def test_bounds_are_inclusive_and_walker_direction_rules(self):
        for role, fields in EXPECTED_FIELDS.items():
            for pick in ("min", "max"):
                action = {f: (lo if pick == "min" else hi) for f, (lo, hi) in fields.items()}
                validate(role, dict(action))  # endpoints must not raise
        with self.assertRaises(ValueError):
            validate("car", {"steer": 1.0001, "throttle": 0, "brake": 0})
        normalized = validate("walker", {"dx": 1, "dy": 1, "speed": 1})
        self.assertAlmostEqual(math.hypot(normalized["dx"], normalized["dy"]), 1.0)
        stopped = validate("walker", {"dx": 0, "dy": 0, "speed": 2})
        self.assertEqual(stopped["speed"], 0.0)


class LiveRoomContractTest(unittest.TestCase):
    def setUp(self):
        self.time = 100.0
        self.trace = io.StringIO()
        self.room = Room(ToyEngine(), self.trace, clock=lambda: self.time)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handlers(self.room))
        worker = threading.Thread(target=self.httpd.serve_forever,
                                  kwargs={"poll_interval": .02})
        worker.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.httpd.shutdown)

    def request(self, method, path, payload=None, token=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.httpd.server_port, timeout=2)
        headers = {"Authorization": "Bearer " + token} if token else {}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path,
                               None if payload is None else json.dumps(payload),
                               headers)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def join(self, role, mode):
        status, body = self.request("POST", "/join", {"role": role, "mode": mode})
        self.assertEqual(status, 201)
        return json.loads(body)

    def applied_frames(self):
        return [json.loads(line) for line in self.trace.getvalue().splitlines()[1:]]

    def test_discovery_has_no_side_effects_and_needs_no_lease(self):
        before_trace = self.trace.getvalue()
        status, body = self.request("GET", "/protocol")
        self.assertEqual(status, 200)
        ok, reasons = assess_compatibility(json.loads(body), role="car", mode="policy")
        self.assertTrue(ok, reasons)
        self.assertEqual(self.room.actors, {})
        self.assertEqual(self.room.tick, 0)
        self.assertEqual(self.trace.getvalue(), before_trace)

    def test_observation_requires_admission_and_has_frozen_shape(self):
        self.assertEqual(self.request("GET", "/observation")[0], 401)
        actor = self.join("car", "manual")
        with self.room.lock:
            self.room.advance()
        status, body = self.request("GET", "/observation", token=actor["token"])
        self.assertEqual(status, 200)
        observation = json.loads(body)
        self.assertEqual(set(observation), {"tick", "ego", "nearby", "road"})
        self.assertEqual(observation["ego"]["id"], actor["actor"])
        self.assertEqual(observation["ego"]["role"], "car")

    def test_ack_means_queued_not_applied_then_application_is_observed(self):
        actor = self.join("car", "policy")
        action = {"steer": 0.5, "throttle": 1, "brake": 0}
        status, body = self.request(
            "POST", "/action", {"tick": 2, "action": action}, token=actor["token"])
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(body), {"accepted_tick": 2})
        # Queued, not used: no trace frame has applied it yet.
        self.assertIn(2, self.room.actors[actor["actor"]]["queue"])
        self.assertEqual(self.applied_frames(), [])
        with self.room.lock:
            self.room.advance()  # tick 1: fallback, command still queued
            self.room.advance()  # tick 2: command applied
        frames = self.applied_frames()
        self.assertEqual(frames[0]["applied"][actor["actor"]]["source"], "fallback")
        applied = frames[1]["applied"][actor["actor"]]
        self.assertEqual(applied["source"], "command")
        self.assertEqual(applied["action"], action)
        self.assertEqual(applied["accepted_after_tick"], 0)
        # Hold for hold_ticks ticks, then fallback.
        with self.room.lock:
            for _ in range(3):
                self.room.advance()
        sources = [f["applied"][actor["actor"]]["source"] for f in self.applied_frames()[2:]]
        self.assertEqual(sources, ["hold", "hold", "fallback"])

    def test_queued_then_interrupted_command_is_not_counted_as_applied(self):
        actor = self.join("walker", "policy")
        action = {"dx": 0, "dy": 1, "speed": 2}
        status, _ = self.request(
            "POST", "/action", {"tick": 3, "action": action}, token=actor["token"])
        self.assertEqual(status, 202)
        status, _ = self.request("POST", "/leave", {}, token=actor["token"])
        self.assertEqual(status, 200)
        self.assertNotIn(actor["actor"], self.room.actors)
        with self.room.lock:
            for _ in range(4):
                self.room.advance()
        for frame in self.applied_frames():
            self.assertNotIn(actor["actor"], frame["applied"])
        # Same guarantee when the interruption is lease expiry, not leave.
        actor = self.join("car", "policy")
        status, _ = self.request(
            "POST", "/action",
            {"tick": self.room.tick + 3, "action": {"steer": 0, "throttle": 1, "brake": 0}},
            token=actor["token"])
        self.assertEqual(status, 202)
        self.time += 10  # beyond the 5 s lease
        with self.room.lock:
            for _ in range(4):
                self.room.advance()
        self.assertNotIn(actor["actor"], self.room.actors)
        for frame in self.applied_frames():
            self.assertNotIn(actor["actor"], frame["applied"])

    def test_moved_target_tick_is_rejected_at_acceptance(self):
        actor = self.join("car", "manual")
        action = {"steer": 0, "throttle": 0, "brake": 1}
        # Target computed from tick 0, but the room moves before acceptance.
        with self.room.lock:
            self.room.advance()
        self.assertEqual(self.room.tick, 1)
        status, _ = self.request(
            "POST", "/action", {"tick": 1, "action": action}, token=actor["token"])
        self.assertEqual(status, 400)  # offset 0: stale
        status, _ = self.request(
            "POST", "/action", {"tick": 8, "action": action}, token=actor["token"])
        self.assertEqual(status, 400)  # offset 7: beyond the window
        status, _ = self.request(
            "POST", "/action", {"tick": 7, "action": action}, token=actor["token"])
        self.assertEqual(status, 202)  # offset 6: still inside
        for bad_tick in (True, 3.0, "3"):
            status, _ = self.request(
                "POST", "/action", {"tick": bad_tick, "action": action},
                token=actor["token"])
            self.assertEqual(status, 400)

    def test_boolean_action_rejected_over_http(self):
        actor = self.join("car", "manual")
        status, _ = self.request(
            "POST", "/action",
            {"tick": 1, "action": {"steer": True, "throttle": 0, "brake": 0}},
            token=actor["token"])
        self.assertEqual(status, 400)


class PairedReadinessSplitTest(unittest.TestCase):
    def test_readiness_latches_but_application_waits_for_both_seats(self):
        trace = io.StringIO()
        room = Room(ToyEngine(), trace, clock=lambda: 100.0, paired_start=True)
        car = room.join("car", "manual")
        walker = room.join("walker", "policy")
        with self.assertRaises(ValueError):
            room.command(car["actor"], {"tick": 1, "action": {"steer": 0, "throttle": 0, "brake": 1}})
        room.ready(car["actor"], {"action": {"steer": 0, "throttle": 1, "brake": 0}})
        room.advance()
        self.assertEqual(room.tick, 0)  # one ready seat does not start the trial
        room.ready(walker["actor"], {"action": {"dx": 0, "dy": 1, "speed": 1}})
        room.advance()
        self.assertEqual(room.tick, 1)
        frame = json.loads(trace.getvalue().splitlines()[1])
        self.assertEqual(frame["applied"][car["actor"]]["source"], "command")
        self.assertEqual(frame["applied"][walker["actor"]]["source"], "command")


if __name__ == "__main__":
    unittest.main()
