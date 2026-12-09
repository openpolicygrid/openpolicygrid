import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.capture_resolve import resolve_capture
from opg.capture_scenario import capture_scenario
from opg.encounter import _digest
from opg.policy_offline import _load_scenario
from test_capture_resolve import encode, fixture


class CaptureScenarioTest(unittest.TestCase):
    def test_standard_scenario_matches_capture_resolution_without_evaluation(self):
        raw, ticket = encode(fixture())
        with patch("opg.evaluate.run") as run:
            scenario = capture_scenario(io.BytesIO(raw), ticket, seed=3, ticks=17)
            run.assert_not_called()
        resolution = resolve_capture(io.BytesIO(raw), ticket, seed=3, ticks=17)
        manifest = scenario.manifest()
        self.assertEqual(_digest(manifest), resolution["scenario_sha256"])
        self.assertEqual(manifest["source"]["tick"], 2)
        self.assertNotIn("-private", json.dumps(manifest))

    def test_cli_output_is_accepted_by_offline_loader_and_fails_closed(self):
        raw, ticket = encode(fixture())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trace = root / "trace.jsonl"
            ticket_path = root / "ticket.json"
            scenario_path = root / "scenario.json"
            trace.write_bytes(raw)
            ticket_path.write_text(json.dumps(ticket))
            args = [sys.executable, "-m", "opg.capture_scenario", str(trace), str(ticket_path),
                    "--seed", "4", "--ticks", "12"]
            result = subprocess.run(args, capture_output=True, check=True)
            scenario_path.write_bytes(result.stdout)
            scenario = _load_scenario(scenario_path)
            self.assertEqual(scenario.manifest(), json.loads(result.stdout))
            self.assertEqual(scenario.horizon_ticks, 12)
            for bad in (raw[:-1], raw.replace(b'"tick": 2', b'"tick":  2', 1)):
                trace.write_bytes(bad)
                result = subprocess.run(args, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    unittest.main()
