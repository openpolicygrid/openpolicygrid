"""T13: evidence chain matrix — first broken link, no downstream metrics.

Walks trace bytes → digest → receipt → termination → ticket/frame →
scenario → plan → arms → handoff using only the existing verifiers.
Each tampered fixture must fail at its own boundary, and no case,
comparison, or handoff output may appear downstream of a break.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

from opg.capture_resolve import _resolve_capture, load_ticket
from opg.captured_policy_case import make_captured_policy_case, verify_captured_policy_case
from opg.captured_policy_compare import compare_captured_policies
from opg.captured_policy_handoff import make_captured_policy_handoff, verify_captured_policy_handoff
from opg.engine import ToyEngine
from opg.policy_offline import run_policy_offline
from opg.policy_plan import ARM_SCHEMA, load_plan, load_scenario, plan_digest, scenario_digest
from opg.receipt import verify_receipt, write_receipt
from opg.server import Room
from opg.termination_verify import TerminationVerificationError, verify_termination
from opg.trace_audit import audit
from opg.trial_audit import audit_trial
from opg.trial_end import write_termination

ACTIONS = {"car": {"steer": 0., "throttle": .65, "brake": 0.},
           "walker": {"dx": 0., "dy": 1., "speed": 1.4}}
DOC = Path(__file__).resolve().parent.parent / "docs" / "contracts" / "trace-chain.md"


def recording(root):
    """Drive a strict paired room to a clean 2-tick recording with capture."""
    root.mkdir()
    trace, ticket, receipt, termination = (
        root / name for name in ("trace.jsonl", "ticket.json", "receipt.json", "termination.json"))
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        room = Room(ToyEngine(), stream, clock=lambda: 0.,
                    paired_start=True, strict_paired_continuity=True)
        owners = {role: room.join(role, "manual") for role in ACTIONS}
        for role, joined in owners.items():
            room.ready(joined["actor"], {"action": ACTIONS[role]})
        room.advance()
        code, body = room.capture_ticket()
        assert code == 200, body
        ticket.write_text(json.dumps(body))
        for role, joined in owners.items():
            room.command(joined["actor"], {"tick": 2, "action": ACTIONS[role]})
        room.advance()
        room.engine.close()
    digest = hashlib.sha256(trace.read_bytes()).hexdigest()
    write_receipt(trace, receipt, trace_sha256=digest, ticks=room.tick)
    write_termination(trace, termination, trace_sha256=digest,
                      last_tick=room.tick, reason="graceful_stop")
    return (trace, ticket, receipt, termination), owners


def reissue(root, trace_bytes, *, receipt=True, termination=True, ticks=None):
    """Write a trace variant and optionally re-bind receipt/termination to it."""
    trace = root / "trace.jsonl"
    trace.write_bytes(trace_bytes)
    lines = trace_bytes.count(b"\n")
    tick_count = lines - 1 if ticks is None else ticks
    digest = hashlib.sha256(trace_bytes).hexdigest()
    paths = {"trace": trace}
    if receipt:
        paths["receipt"] = root / "receipt.json"
        write_receipt(trace, paths["receipt"], trace_sha256=digest, ticks=tick_count)
    if termination:
        paths["termination"] = root / "termination.json"
        write_termination(trace, paths["termination"], trace_sha256=digest,
                          last_tick=tick_count, reason="graceful_stop")
    return paths


def walk_chain(trace, ticket, receipt, termination):
    """Return (passed_links, broken_link, reason) using existing verifiers."""
    passed = []
    with open(trace, "rb") as stream:
        trial = audit_trial(stream)
    if trial["status"] != "paired_start_recorded":
        return passed, "L1", trial["status"]
    passed.append("L1")
    receipt_result = verify_receipt(trace, receipt)
    if receipt_result["status"] != "matches_local_clean_stop":
        return passed, "L2", receipt_result["status"]
    passed.append("L2")
    try:
        verify_termination(trace, receipt, termination)
    except (TerminationVerificationError, OSError) as exc:
        return passed, "L3", str(exc)
    passed.append("L3")
    try:
        with open(ticket, "rb") as stream:
            loaded = load_ticket(stream)
        with open(trace, "rb") as stream:
            resolution, scenario = _resolve_capture(stream, loaded, seed=17, ticks=30)
    except ValueError as exc:
        return passed, "L4", str(exc)
    passed.append("L4")
    if (scenario_digest(scenario) != resolution["scenario_sha256"]
            or scenario.source_tick != loaded["tick"]):
        return passed, "L5", "scenario semantic digest mismatch"
    passed.append("L5")
    return passed, None, resolution


class _ConstantWire:
    timeout = 1.

    def __init__(self, throttle):
        self.throttle = throttle

    def decide(self, _observation):
        return {"steer": 0., "throttle": self.throttle, "brake": float(not self.throttle)}


@unittest.skipUnless(os.name == "posix", "requires POSIX owner-private safe-open operations")
class EvidenceChainMatrixTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.sources, self.owners = recording(self.directory / "session-a")
        self.trace, self.ticket, self.receipt, self.termination = self.sources
        self.case = self.directory / "case"

    def build_case(self, sources=None):
        return make_captured_policy_case(
            *(self.sources if sources is None else sources), self.case,
            role="car", fixed="gap", baseline_label="before",
            candidate_label="after", seed=17, ticks=30)

    def assert_no_downstream(self):
        self.assertFalse(self.case.exists())
        self.assertFalse((self.directory / "handoff").exists())
        self.assertFalse((self.directory / "comparison-summary.json").exists())

    def test_valid_chain_reaches_verified_handoff(self):
        passed, broken, resolution = walk_chain(*self.sources)
        self.assertEqual((passed, broken), (["L1", "L2", "L3", "L4", "L5"], None))
        self.assertEqual(resolution["trace_sha256"],
                         hashlib.sha256(self.trace.read_bytes()).hexdigest())

        case = self.build_case()
        self.assertEqual(case["status"], "verified_local_captured_policy_case")
        self.assertEqual(verify_captured_policy_case(self.case), case)
        plan = load_plan(self.case / "plan.json")
        scenario = load_scenario(self.case / "scenario.json")
        self.assertEqual(plan["scenario_sha256"], scenario_digest(scenario))
        self.assertEqual(plan_digest(plan), case["plan_sha256"])

        arms = {}
        for name, throttle in (("baseline", 0.), ("candidate", 1.)):
            result = run_policy_offline("car", scenario, _ConstantWire(throttle), fixed="gap")
            path = self.directory / f"{name}.json"
            path.write_text(json.dumps(
                {"schema": ARM_SCHEMA, "plan_sha256": plan_digest(plan), "arm": name,
                 "label": plan["arms"][name], "steps": result["decisions"],
                 "status": "complete", "result": result}, sort_keys=True, indent=2) + "\n")
            arms[name] = path
        comparison = compare_captured_policies(self.case, arms["baseline"], arms["candidate"])
        self.assertEqual(comparison["status"], "verified_local_captured_policy_comparison")

        handoff = self.directory / "handoff"
        created = make_captured_policy_handoff(self.case, arms["baseline"], arms["candidate"], handoff)
        self.assertEqual(created["status"], "derived_handoff_created")
        self.assertEqual({item.name for item in handoff.iterdir()},
                         {"scenario.json", "plan.json", "comparison-summary.json",
                          "captured-policy-handoff.json"})
        verified = verify_captured_policy_handoff(handoff)
        self.assertEqual(verified["status"], "verified_derived_consistency")
        self.assertEqual(verified["source_status"], "not_rechecked_without_original_case_and_arms")
        self.assertIn("not_authentication", verified["limits"]["controller_identity"])
        for artifact in handoff.iterdir():
            raw = artifact.read_text()
            self.assertNotIn("recording_id", raw)
            for joined in self.owners.values():
                self.assertNotIn(joined["actor"], raw)
                self.assertNotIn(joined["token"], raw)

    def test_byte_hash_and_semantic_digest_are_distinct(self):
        self.build_case()
        scenario = load_scenario(self.case / "scenario.json")
        manifest = scenario.manifest()
        reformatted = json.loads(json.dumps(manifest, indent=4))
        self.assertEqual(scenario_digest(reformatted), scenario_digest(manifest))
        changed = json.loads(json.dumps(manifest))
        changed["initial"]["car"]["x"] += 1
        self.assertNotEqual(scenario_digest(changed), scenario_digest(manifest))
        # One changed byte changes the trace byte hash even when JSON stays valid.
        raw = self.trace.read_bytes()
        altered = raw.replace(b'"speed": 1.4', b'"speed": 1.5', 1)
        self.assertNotEqual(altered, raw)
        self.assertNotEqual(hashlib.sha256(altered).hexdigest(),
                            hashlib.sha256(raw).hexdigest())
        self.assertEqual(audit(io.BytesIO(altered))["trace_sha256"],
                         hashlib.sha256(altered).hexdigest())

    def test_one_byte_changed_breaks_at_ticket_link(self):
        root = self.directory / "one-byte"
        root.mkdir()
        altered = self.trace.read_bytes().replace(b'"speed": 1.4', b'"speed": 1.5', 1)
        paths = reissue(root, altered)
        passed, broken, reason = walk_chain(paths["trace"], self.ticket,
                                            paths["receipt"], paths["termination"])
        self.assertEqual(passed, ["L1", "L2", "L3"])
        self.assertEqual(broken, "L4")
        self.assertIn("Capture frame digest does not match the ticket", reason)
        with self.assertRaises(ValueError):
            self.build_case((paths["trace"], self.ticket, paths["receipt"], paths["termination"]))
        self.assert_no_downstream()

    def test_source_toggled_breaks_at_trial_audit_link(self):
        root = self.directory / "source-toggle"
        root.mkdir()
        lines = self.trace.read_bytes().splitlines(keepends=True)
        self.assertIn(b'"source": "command"', lines[1])
        lines[1] = lines[1].replace(b'"source": "command"', b'"source": "fallback"', 1)
        paths = reissue(root, b"".join(lines))
        passed, broken, reason = walk_chain(paths["trace"], self.ticket,
                                            paths["receipt"], paths["termination"])
        self.assertEqual(passed, [])
        self.assertEqual(broken, "L1")
        self.assertEqual(reason, "invalid_trace")
        with open(paths["trace"], "rb") as stream:
            structural = audit(stream)
        self.assertIn("invalid_fallback_payload", structural["findings"]["errors"])
        with self.assertRaisesRegex(TerminationVerificationError, "declared paired trial stage"):
            verify_termination(paths["trace"], paths["receipt"], paths["termination"])
        with self.assertRaises(ValueError):
            self.build_case((paths["trace"], self.ticket, paths["receipt"], paths["termination"]))
        self.assert_no_downstream()

    def test_terminal_frame_deleted_breaks_at_termination_link(self):
        root = self.directory / "truncated"
        root.mkdir()
        lines = self.trace.read_bytes().splitlines(keepends=True)
        paths = reissue(root, b"".join(lines[:2]), termination=False)
        passed, broken, reason = walk_chain(paths["trace"], self.ticket,
                                            paths["receipt"], self.termination)
        self.assertEqual(passed, ["L1", "L2"])
        self.assertEqual(broken, "L3")
        self.assertIn("Termination sidecar does not match the trace and receipt", reason)
        with self.assertRaises(ValueError):
            self.build_case((paths["trace"], self.ticket, paths["receipt"], self.termination))
        self.assert_no_downstream()

    def test_foreign_receipt_breaks_at_receipt_link(self):
        other, _ = recording(self.directory / "session-b")
        passed, broken, reason = walk_chain(self.trace, self.ticket, other[2], self.termination)
        self.assertEqual(passed, ["L1"])
        self.assertEqual(broken, "L2")
        self.assertEqual(reason, "does_not_match")
        receipt_result = verify_receipt(self.trace, other[2])
        self.assertFalse(receipt_result["sha256_matches"])
        self.assertTrue(receipt_result["ticks_match"])
        with self.assertRaises(ValueError):
            self.build_case((self.trace, self.ticket, other[2], self.termination))
        self.assert_no_downstream()

    def test_chain_document_covers_every_link_and_fixture(self):
        doc = DOC.read_text(encoding="utf-8")
        for link, verifier in (
                ("L1", "opg.trial_audit.audit_trial"), ("L2", "opg.receipt.verify_receipt"),
                ("L3", "opg.termination_verify.verify_termination"),
                ("L4", "opg.capture_resolve.load_ticket"),
                ("L5", "opg.policy_plan.scenario_digest"),
                ("L6", "opg.policy_plan.build_plan"),
                ("L7", "opg.policy_compare.compare_arms"),
                ("L8", "opg.captured_policy_handoff.make_captured_policy_handoff")):
            with self.subTest(link=link):
                row = next(line for line in doc.splitlines() if line.startswith(f"| {link} |"))
                self.assertIn(verifier, row)
        for fixture, link, reason in (
                ("one_byte_changed", "L4", "Capture frame digest does not match the ticket"),
                ("source_toggled", "L1", "invalid_trace"),
                ("terminal_frame_deleted", "L3", "Termination sidecar does not match"),
                ("foreign_receipt", "L2", "does_not_match")):
            with self.subTest(fixture=fixture):
                row = next(line for line in doc.splitlines() if line.startswith(f"| {fixture} |"))
                self.assertIn(link, row)
                self.assertIn(reason, row)
        self.assertIn("never proof of author identity", doc)
        self.assertIn("Seat invites, session capabilities, lease tokens", doc)
        self.assertIn("no metrics are produced", doc)


if __name__ == "__main__":
    unittest.main()
