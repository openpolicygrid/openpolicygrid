import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.external_crossing_plan import make_external_crossing_plan

_CONTROLLER = """
import json
import sys

expected_role, behavior = sys.argv[1:]
count = 0
for line in sys.stdin:
    request = json.loads(line)
    assert set(request) == {'schema', 'type', 'request_id', 'tick', 'role', 'ego', 'nearby', 'road'}
    assert request['schema'] == 'opg.policy-stdio.v1'
    assert request['role'] == expected_role
    assert request['tick'] == count and request['request_id'] == count + 1
    assert 'id' not in request['ego']
    assert all('id' not in peer for peer in request['nearby'])
    count += 1
    if behavior == 'closed' and count == 4:
        break
    if expected_role == 'car':
        walker = request['nearby'][0]
        action = {'steer': 0, 'throttle': .65, 'brake': 0}
        if walker['y'] < -3.6:
            action = {'steer': 0, 'throttle': 0, 'brake': 1}
    else:
        action = {'dx': 0, 'dy': 1, 'speed': 1.4 if request['tick'] < 30 else 1.1}
    response = {key: request[key] for key in ('schema', 'request_id', 'tick', 'role')}
    response.update(type='action', action=action)
    if behavior == 'wrong-role':
        response['role'] = 'car' if expected_role == 'walker' else 'walker'
    if behavior == 'abstain':
        response['action'] = None
    print(json.dumps(response), flush=True)
print(count, file=sys.stderr)
"""


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _json(path):
    return json.loads(path.read_text())


@unittest.skipUnless(os.name == "posix", "requires POSIX process shutdown and separate pipes")
class ExternalCrossingArmTest(unittest.TestCase):
    def _harness(self, temporary, role, behavior, arm="candidate"):
        directory = Path(temporary)
        plan = make_external_crossing_plan(13, role, "first", "second")
        source = directory / "input-plan.json"
        source.write_text(json.dumps(plan))
        output = directory / "arm"
        request_read, request_write = os.pipe()
        reply_read, reply_write = os.pipe()
        controller = command = None
        try:
            try:
                controller = subprocess.Popen(
                    [sys.executable, "-u", "-c", _CONTROLLER, role, behavior],
                    stdin=request_read, stdout=reply_write, stderr=subprocess.PIPE, text=True,
                )
                command = subprocess.Popen(
                    [sys.executable, "-m", "opg.external_crossing_arm", str(source), arm, str(output)],
                    stdin=reply_read, stdout=request_write, stderr=subprocess.PIPE, text=True,
                )
            finally:
                for fd in (request_read, request_write, reply_read, reply_write):
                    os.close(fd)
            _, diagnostic = command.communicate(timeout=12)
            _, count = controller.communicate(timeout=3)
            return command.returncode, diagnostic, controller.returncode, count, plan, output
        finally:
            for process in (command, controller):
                if process is not None and process.poll() is None:
                    process.kill()
                    process.communicate(timeout=3)

    def test_trusted_external_controller_operates_either_role(self):
        for role, arm in (("car", "baseline"), ("walker", "candidate")):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as temporary:
                code, diagnostic, controller_code, count, plan, output = self._harness(
                    temporary, role, "ok", arm
                )
                self.assertEqual(code, 0, diagnostic)
                self.assertEqual(controller_code, 0, count)
                self.assertEqual(count.strip(), "90")
                result = _json(output / "external-crossing-arm.json")
                self.assertEqual(result["arm"], arm)
                self.assertEqual(result["declared_label"], plan["variants"][arm])
                self.assertEqual(result["role"], role)
                self.assertEqual(result["plan_sha256"], plan["plan_sha256"])
                self.assertEqual(result["counterpart"], plan["counterpart"])
                self.assertEqual(result["external_action_changes"], 1)
                self.assertEqual(result["fresh_command_ticks"], {"car": 90, "walker": 90})
                self.assertGreater(result["metrics"]["car_progress_m"], 7)
                for key, filename in (("trace_sha256", "trace.jsonl"),
                                      ("receipt_sha256", "receipt.json"),
                                      ("termination_sha256", "termination.json"),
                                      ("plan_file_sha256", "plan.json")):
                    self.assertEqual(result[key], _sha(output / filename))

    def test_abstention_wrong_role_and_interrupted_pipe_fail_closed(self):
        for behavior, error in (("wrong-role", "pipe or protocol error"),
                                ("abstain", "abstained"), ("closed", "pipe or protocol error")):
            with self.subTest(behavior=behavior), tempfile.TemporaryDirectory() as temporary:
                code, diagnostic, _, _, _, output = self._harness(temporary, "walker", behavior)
                self.assertNotEqual(code, 0)
                self.assertIn(error, diagnostic)
                self.assertFalse((output / "external-crossing-arm.json").exists())


if __name__ == "__main__":
    unittest.main()
