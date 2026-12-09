"""T10: strict-trial exit matrix — normal endings vs broken trials.

Freezes the decision table in docs/contracts/exit-matrix.md against the
pinned runtime. Every interrupted or unverifiable ending must leave the
case directory absent: an interrupted run never becomes a comparison
input, and eligibility requires verified trace binding plus a clean
strict end plus a qualifying capture — not a successful launcher exit.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

import opg.capture_policy_room as capture_policy_room_module
from opg.capture_policy_room import capture_policy_room
from opg.captured_policy_case import make_captured_policy_case
from opg.engine import ToyEngine
from opg.receipt import write_receipt
from opg.server import FALLBACK, LEASE, Room, serve
from opg.termination_verify import TerminationVerificationError, verify_termination
from opg.trial_end import TrialEndError, write_termination

ACTIONS = {"car": {"steer": 0., "throttle": .65, "brake": 0.},
           "walker": {"dx": 0., "dy": 1., "speed": 1.4}}

# (row id, terminal state, runtime evidence, operator classification, publishable)
MATRIX = [
    ("missing_ready", "waiting", "/trial-status.ready", "awaiting_both_ready", "no"),
    ("seat_change_before_start", "waiting", "resets to false for both roles",
     "ready_cleared_seat_change", "no"),
    ("started_graceful_stop", "clean_ended",
     "stage=started`, `reason=graceful_stop`; launcher summary may add `stop_reason=timeout`",
     "started_graceful_stop", "yes, with qualifying capture"),
    ("operator_stop_staging", "never_started", "stage=staging`, `reason=graceful_stop",
     "operator_stop_staging", "no"),
    ("process_death", "broken", "no termination sidecar is published",
     "cleanup_failed_no_termination", "no"),
    ("lease_expiry_after_start", "interrupted", "reason=lease_expired",
     "lease_expiry_after_start", "no"),
    ("actor_left_after_start", "interrupted", "reason=actor_left",
     "actor_left_after_start", "no"),
    ("missing_receipt", "broken", "status=unavailable", "evidence_unavailable", "no"),
    ("mismatched_receipt", "broken", "status=invalid", "receipt_trace_mismatch", "no"),
    ("output_already_existing", "refused attempt (recording state unchanged)",
     "Termination destination already exists.", "destination_exists",
     "attempt: no (recording may still be eligible at a fresh path)"),
    ("clean_ended_no_capture", "clean_ended",
     "capture_status=no_eligible_frame_observed`; capture-policy-room `status=no_eligible_capture`; case builder skipped",
     "no_qualifying_capture", "no"),
    ("invalid_capture_ticket", "clean_ended", "case builder rejects the ticket",
     "invalid_capture_ticket", "no"),
    ("clean_ended_eligible", "clean_ended", "verified capture ticket",
     "clean_ended_eligible", "yes"),
]


def recording(root, *, ending="graceful_stop", capture=True):
    """Drive a strict paired room to one matrix ending; return evidence paths."""
    root.mkdir()
    trace, ticket, receipt, termination = (
        root / name for name in ("trace.jsonl", "ticket.json", "receipt.json", "termination.json"))
    now = [0.]
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        room = Room(ToyEngine(), stream, clock=lambda: now[0],
                    paired_start=True, strict_paired_continuity=True)
        owners = {role: room.join(role, "manual") for role in ACTIONS}
        if ending != "never_started":
            for role, joined in owners.items():
                room.ready(joined["actor"], {"action": ACTIONS[role]})
            room.advance()
            code, body = room.capture_ticket()
            assert code == 200, body
            if capture:
                ticket.write_text(json.dumps(body))
            else:
                ticket.write_text(json.dumps({"schema": "opg.capture-ticket.v1", "tick": 1,
                                              "recording_id": room.recording_id,
                                              "frame_sha256": "0" * 64}))
            for role, joined in owners.items():
                room.command(joined["actor"], {"tick": 2, "action": ACTIONS[role]})
            room.advance()
            if ending == "actor_left":
                room.leave(owners["car"]["actor"])
            elif ending == "lease_expired":
                now[0] = LEASE
                room.advance()
        room.stop.set()
        room.engine.close()
    digest = hashlib.sha256(trace.read_bytes()).hexdigest()
    write_receipt(trace, receipt, trace_sha256=digest, ticks=room.tick)
    reason = room.interruption or "graceful_stop"
    write_termination(trace, termination, trace_sha256=digest, last_tick=room.tick, reason=reason)
    return (trace, ticket, receipt, termination), owners, room


@unittest.skipUnless(os.name == "posix", "requires POSIX owner-private safe-open operations")
class StrictExitMatrixTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.case = self.directory / "case"

    def build_case(self, sources):
        return make_captured_policy_case(*sources, self.case, role="car", fixed="gap",
                                         baseline_label="before", candidate_label="after",
                                         seed=17, ticks=30)

    def test_state_model_waiting_armed_running(self):
        room = Room(ToyEngine(), open(os.devnull, "w"), clock=lambda: 0.,
                    paired_start=True, strict_paired_continuity=True)
        self.addCleanup(room.engine.close)
        pair = {role: room.join(role, "manual") for role in ACTIONS}
        status = room.trial_status()
        self.assertEqual((status["phase"], status["ready"]),
                         ("staging", {"car": False, "walker": False}))  # waiting
        room.ready(pair["car"]["actor"], {"action": ACTIONS["car"]})
        room.advance()
        self.assertEqual(room.tick, 0)  # missing_ready: no start on one ready
        room.ready(pair["walker"]["actor"], {"action": ACTIONS["walker"]})
        status = room.trial_status()
        self.assertEqual(status["ready"], {"car": True, "walker": True})  # armed
        room.advance()
        self.assertEqual((room.trial_status()["phase"], room.tick), ("running", 1))

    def test_seat_change_before_start_clears_both_ready(self):
        room = Room(ToyEngine(), open(os.devnull, "w"), clock=lambda: 0.,
                    paired_start=True, strict_paired_continuity=True)
        self.addCleanup(room.engine.close)
        pair = {role: room.join(role, "manual") for role in ACTIONS}
        for role in ACTIONS:
            room.ready(pair[role]["actor"], {"action": ACTIONS[role]})
        room.leave(pair["car"]["actor"])
        self.assertIsNone(room.interruption)
        self.assertEqual(room.trial_status()["ready"], {"car": False, "walker": False})
        pair["car"] = room.join("car", "manual")
        room.ready(pair["car"]["actor"], {"action": ACTIONS["car"]})
        room.advance()
        self.assertEqual(room.tick, 0)  # replacement alone cannot start the trial

    def test_interrupted_endings_leave_case_directory_absent(self):
        for ending in ("actor_left", "lease_expired"):
            with self.subTest(ending=ending):
                sources, owners, room = recording(self.directory / ending, ending=ending)
                self.assertEqual(room.interruption, ending)
                result = verify_termination(sources[0], sources[2], sources[3])
                self.assertEqual((result["stage"], result["reason"]), ("started", ending))
                with self.assertRaisesRegex(ValueError, "graceful termination"):
                    self.build_case(sources)
                self.assertFalse(self.case.exists())
                # No transition back: joins refused, capture unavailable, ticks frozen.
                with self.assertRaisesRegex(ValueError, "no longer accepts joins"):
                    room.join("car", "manual")
                self.assertEqual(room.capture_ticket()[0], 503)
                tick = room.tick
                room.advance()
                self.assertEqual(room.tick, tick)

    def test_operator_stop_staging_is_never_started_and_unpublishable(self):
        sources, _, _ = recording(self.directory / "staging", ending="never_started")
        result = verify_termination(sources[0], sources[2], sources[3])
        self.assertEqual((result["stage"], result["reason"], result["last_tick"]),
                         ("staging", "graceful_stop", 0))
        self.assertEqual(result["trial_audit_status"], "no_started_trial_recorded")
        with self.assertRaises(ValueError):
            self.build_case(sources)
        self.assertFalse(self.case.exists())

    def test_started_graceful_stop_clean_end_is_publishable(self):
        sources, _, _ = recording(self.directory / "clean")
        result = verify_termination(sources[0], sources[2], sources[3])
        self.assertEqual((result["stage"], result["reason"]), ("started", "graceful_stop"))
        case = self.build_case(sources)
        self.assertEqual(case["status"], "verified_local_captured_policy_case")
        self.assertTrue(self.case.is_dir())

    def test_invalid_capture_ticket_is_unpublishable(self):
        # Distinct from the launcher no-capture path: termination verifies,
        # but the ticket handed to the builder does not match the frame.
        sources, _, _ = recording(self.directory / "badticket", capture=False)
        result = verify_termination(sources[0], sources[2], sources[3])
        self.assertEqual(result["status"], "matches_local_termination")
        with self.assertRaises(ValueError):
            self.build_case(sources)
        self.assertFalse(self.case.exists())

    def test_launcher_no_eligible_capture_skips_case_builder(self):
        def fake_paired_room(recording, **kwargs):
            recording.mkdir()
            (recording / "paired-room.json").write_text(json.dumps({
                "schema": "opg.paired-room.v1",
                "status": "paired_start_recorded",
                "trace_sha256": "a" * 64,
                "frame_rows": 2,
                "receipt_status": "matches_local_clean_stop",
                "stop_reason": "timeout",
                "strict_paired_continuity": True,
                "termination_reason": "graceful_stop",
                "capture_status": "no_eligible_frame_observed",
            }), encoding="utf-8")
            return "paired_start_recorded"

        original = capture_policy_room_module.paired_room
        capture_policy_room_module.paired_room = fake_paired_room
        self.addCleanup(setattr, capture_policy_room_module, "paired_room", original)
        output = self.directory / "launcher-out"
        report = capture_policy_room(output, role="car", fixed="gap",
                                     baseline_label="before", candidate_label="after",
                                     seed=17, ticks=30, seconds=1)
        self.assertEqual(report["status"], "no_eligible_capture")
        self.assertEqual(report["capture_status"], "no_eligible_frame_observed")
        self.assertFalse((output / "case").exists())

    def test_missing_and_mismatched_receipt_are_unpublishable(self):
        sources, _, _ = recording(self.directory / "receipts")
        sources[2].unlink()
        with self.assertRaises(OSError):  # CLI maps this to status "unavailable"
            verify_termination(sources[0], sources[2], sources[3])
        with self.assertRaises(ValueError):
            self.build_case(sources)
        self.assertFalse(self.case.exists())

        sources, _, _ = recording(self.directory / "mismatch")
        receipt = json.loads(sources[2].read_text())
        sources[2].write_text(json.dumps(dict(receipt, ticks=receipt["ticks"] + 1)))
        with self.assertRaisesRegex(TerminationVerificationError, "does not match"):
            verify_termination(sources[0], sources[2], sources[3])
        with self.assertRaises(ValueError):
            self.build_case(sources)
        self.assertFalse(self.case.exists())

    def test_process_death_publishes_no_termination_or_case(self):
        trace, termination = self.directory / "trace.jsonl", self.directory / "termination.json"
        stop = threading.Event()
        stop.set()
        engine = ToyEngine()
        original_close = engine.close

        def dying_close():
            original_close()
            raise RuntimeError("simulated process death")

        engine.close = dying_close
        with self.assertRaisesRegex(RuntimeError, "simulated process death"):
            serve(engine, 0, trace, stop, paired_start=True, strict_paired_continuity=True,
                  termination_path=termination)
        self.assertFalse(termination.exists())
        self.assertFalse(self.case.exists())

    def test_output_already_existing_is_refused_and_preserved(self):
        sources, _, _ = recording(self.directory / "existing")
        before = sources[3].read_bytes()
        digest = hashlib.sha256(sources[0].read_bytes()).hexdigest()
        with self.assertRaisesRegex(TrialEndError, "already exists"):
            write_termination(sources[0], sources[3], trace_sha256=digest,
                              last_tick=2, reason="graceful_stop")
        self.assertEqual(sources[3].read_bytes(), before)
        self.build_case(sources)
        with self.assertRaises(ValueError):
            self.build_case(sources)
        self.assertTrue((self.case / "captured-policy-case.json").is_file())

    def test_failure_shell_scrubs_lease_tokens_and_actors(self):
        sources, owners, _ = recording(self.directory / "scrub", ending="actor_left")
        shell = sources[3].read_text() + sources[2].read_text()
        for joined in owners.values():
            self.assertNotIn(joined["actor"], shell)
            self.assertNotIn(joined["token"], shell)
        with self.assertRaises(OSError) as caught:
            verify_termination(sources[0], sources[2], self.directory / "absent.json")
        for joined in owners.values():
            self.assertNotIn(joined["token"], str(caught.exception))

    def test_matrix_document_covers_every_row(self):
        doc = (Path(__file__).resolve().parent.parent
               / "docs/contracts/exit-matrix.md").read_text(encoding="utf-8")
        rows = {}
        for line in doc.splitlines():
            if line.startswith("| ") and not line.startswith("| Row") \
                    and not line.startswith("| ---"):
                cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
                rows[cells[0]] = cells
        self.assertEqual(set(rows), {row[0] for row in MATRIX})
        for row_id, state, evidence, classification, publishable in MATRIX:
            with self.subTest(row=row_id):
                cells = rows[row_id]
                self.assertEqual(len(cells), 7)
                self.assertEqual(cells[2], state)
                self.assertIn(evidence, cells[3])
                self.assertEqual(cells[4], f"`{classification}`")
                self.assertEqual(cells[5], publishable)
                self.assertTrue(cells[6])  # exactly one next operator action
        # Guard required wording inside the Ending cells themselves.
        self.assertIn("before termination publication", rows["process_death"][1])
        self.assertIn("launcher timeout during staging", rows["operator_stop_staging"][1])
        self.assertIn("launcher `--seconds` deadline", rows["started_graceful_stop"][1])
        self.assertNotIn("mismatched receipt, refused output", doc)
        self.assertIn("death before termination publication / evidence failure", doc)
        self.assertIn("classifications are not runtime reason values", doc)
        self.assertIn("no paired-room deadline\n  transition", doc)
        self.assertIn("shuts down successfully without a\n  recorded interruption", doc)
        self.assertIn("not the `process_death` row", doc)
        self.assertIn("does not kill\na live operating-system process", doc)
        self.assertIn("never becomes a comparison input", doc)


if __name__ == "__main__":
    unittest.main()
