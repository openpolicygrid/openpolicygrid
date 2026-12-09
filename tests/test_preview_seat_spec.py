import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.live_rule_adapter import compile_live_rule
from opg.policy_spec import load_spec, normalize_spec, spec_digest
from opg.practice import _EXAMPLE_PEERS
from opg.preview_seat_spec import write_preview_seat_spec


@unittest.skipUnless(os.name == "posix", "uses atomic local publication")
class PreviewSeatSpecTest(unittest.TestCase):
    def test_each_named_policy_role_compiles_as_fresh_live_rule(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for role in ("car", "walker"):
                output = directory / f"{role}.json"
                self.assertEqual(write_preview_seat_spec(role, output), spec_digest(_EXAMPLE_PEERS[role]))
                with output.open("rb") as stream:
                    spec = load_spec(stream)
                self.assertEqual(spec, normalize_spec(_EXAMPLE_PEERS[role], expected_role=role))
                adapter = compile_live_rule(spec, role)
                pose = {"x": 0, "y": 0, "yaw": 0, "speed": 0}
                peer = "car" if role == "walker" else "walker"
                first = adapter({"tick": 0, "ego": {"role": role, **pose},
                                 "nearby": [{"role": peer, **pose}]})
                fields = {"dx", "dy", "speed"} if role == "walker" else {"steer", "throttle", "brake"}
                self.assertEqual(set(first), fields)
            self.assertEqual({p.name for p in directory.iterdir()}, {"car.json", "walker.json"})

    def test_refuses_existing_file_and_symlink_without_touching_targets(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            destination = directory / "spec.json"
            original = b"original contents\n"
            destination.write_bytes(original)
            with self.assertRaisesRegex(ValueError, "new local filename"):
                write_preview_seat_spec("walker", destination)
            self.assertEqual(destination.read_bytes(), original)
            link = directory / "linked.json"
            missing = directory / "must-not-be-created"
            link.symlink_to(missing)
            with self.assertRaisesRegex(ValueError, "new local filename"):
                write_preview_seat_spec("car", link)
            self.assertTrue(link.is_symlink())
            self.assertFalse(missing.exists())
            self.assertEqual({p.name for p in directory.iterdir()}, {"spec.json", "linked.json"})

    def test_cli_writes_only_the_spec_and_prints_review_guidance(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "walker.json"
            result = subprocess.run(
                [sys.executable, "-m", "opg.preview_seat_spec", "walker", str(output)],
                text=True, capture_output=True, timeout=5, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Review it before using live-rule", result.stdout)
            spec = json.loads(output.read_bytes())
            self.assertEqual(spec["role"], "walker")
            self.assertEqual(set(spec), {"schema", "role", "rules", "fallback"})


if __name__ == "__main__":
    unittest.main()
