"""Exercise a fitted artifact through actual loopback controls."""
import hashlib
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from opg.decision_fit import fit_decisions
from opg.decision_policy import run_decision_policy
from opg.decision_split import build_split
from opg.seat_invites import write_new_invites
from test_decision_split import sample
from test_policy_seat import gated_room


class DecisionPolicyTest(unittest.TestCase):
    def test_fitted_cli_uses_scoped_features_and_applies_command(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)

            def save(name, value):
                path = base / name
                path.write_text(json.dumps(value), encoding="utf-8")
                return path

            visible = sample("b")
            visible["rows"][0]["observation"]["nearby"] = [
                {"role": "walker", "x": 0, "y": 0, "yaw": 0, "speed": 0}]
            visible["rows"][0]["action"]["throttle"] = 0.75
            train = [save("a.json", sample("a")), save("b.json", visible)]
            holdout = save("holdout.json", sample("c"))
            fit = fit_decisions(build_split(train, [holdout]), train)
            fit_path = save("fit.json", fit)
            seats_file = base / "private-seats.json"
            seats = write_new_invites(seats_file)
            secrets = json.loads(seats_file.read_bytes())["invites"].values()
            trace = StringIO()
            with gated_room(seats, trace) as (room, port):
                response = subprocess.run([
                    sys.executable, "-m", "opg.decision_policy", str(fit_path),
                    "--arm", "stump", "--seconds", ".35", "--port", str(port),
                    "--seat-invites", str(seats_file),
                ], capture_output=True, text=True, timeout=5)
                self.assertEqual(response.returncode, 0, response.stderr)
                report = json.loads(response.stdout)
                self.assertGreater(report["loop"]["accepted_acknowledgments"], 0)
                self.assertEqual(report["application_status"], "not_observed_by_client")
                self.assertEqual(report["decision_rule"]["feature"], "peer.visible")
                encoded = json.dumps(fit, sort_keys=True, separators=(",", ":")).encode()
                self.assertEqual(report["fit_sha256"], hashlib.sha256(encoded).hexdigest())
                self.assertEqual(room.status()["slots"]["car"]["state"], "unclaimed")
            frames = [json.loads(line) for line in trace.getvalue().splitlines()[1:]]
            applied = [entry["action"] for frame in frames for entry in frame["applied"].values()
                       if entry["role"] == "car" and entry["source"] == "command"]
            self.assertTrue(applied)
            self.assertTrue(all(action["throttle"] == .25 for action in applied))
            for secret in secrets:
                self.assertNotIn(secret, response.stdout + response.stderr + trace.getvalue())
            self.assertNotIn(str(seats_file), response.stdout + response.stderr)

    def test_invalid_fit_precedes_any_room_access(self):
        with patch("opg.decision_policy.fetch_room_status") as status:
            with self.assertRaises(ValueError):
                run_decision_policy({"schema": "invalid"}, arm="constant")
            status.assert_not_called()
