import json
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from opg.paired_series import paired_series
from opg.paired_verify import load_verified_paired_input
import test_paired_verify


class PairedSeriesTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def build(self, name, tick, **options):
        fixture = test_paired_verify.PairedVerifyTest()
        fixture.dir = directory = self.root / name
        directory.mkdir()
        fixture.make_bundle(capture_tick=tick, **options)
        return directory

    def test_series_uses_verified_capture_ticks(self):
        first = self.build("private-first", 1)
        next_ = self.build("private-second", 3)
        result = paired_series([first, next_])
        self.assertEqual(result, paired_series([next_, first]))
        cohort = result["cohort_result"]
        self.assertEqual(cohort["weighting"], "equal_per_recording_not_per_tick")
        self.assertEqual(cohort["summary"]["recording_count"], 2)
        self.assertEqual(sorted(row["pairs"][0]["tick"] for row in cohort["recordings"]), [1, 3])
        output = subprocess.check_output([sys.executable, "-m", "opg.paired_series", str(first), str(next_)], text=True)
        self.assertEqual(json.loads(output), result)
        self.assertNotIn("private-", output)

    def test_preflight_failure_prevents_simulation(self):
        first = self.build("first", 1)
        incompatible = self.build("incompatible", 1, candidate="stopped")
        broken = self.build("broken", 3)
        (broken / "capture-ticket.json").write_text("{}")
        with patch("opg.evaluate.compare_walkers") as compare:
            with self.assertRaisesRegex(ValueError, "distinct trace"):
                paired_series([first, first])
            with self.assertRaisesRegex(ValueError, "share the same"):
                paired_series([first, incompatible])
            with self.assertRaisesRegex(ValueError, "artifact_hash_mismatch"):
                paired_series([first, broken])
            compare.assert_not_called()

    def test_simulation_reuses_frozen_read(self):
        first = self.build("first", 1)
        next_ = self.build("next", 3)

        def verify_then_change(directory):
            snapshot = load_verified_paired_input(directory)
            (directory / "trace.jsonl").write_text("changed after verification")
            return snapshot

        with patch("opg.paired_series.load_verified_paired_input", side_effect=verify_then_change):
            self.assertEqual(paired_series([first, next_])["cohort_result"]["summary"]["recording_count"], 2)
