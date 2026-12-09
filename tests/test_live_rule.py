import contextlib
import io
import json
from pathlib import Path
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from opg.engine import ToyEngine
from opg.live_rule import main, run_live_rule
from opg.room_status import fetch_room_status
from opg.server import Room, handlers


def walker_spec(field="car.x"):
    return {
        "schema": "opg.rules.v1",
        "role": "walker",
        "rules": [{
            "when": [{"field": field, "op": "lt", "value": 0}],
            "action": {"dx": 0, "dy": 1, "speed": 1.4},
        }],
        "fallback": {"dx": 0, "dy": 1, "speed": 1.4},
    }


@contextlib.contextmanager
def running_room():
    room = Room(ToyEngine(), io.StringIO())
    stop = Event()
    with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as httpd:
        server = Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        def advance():
            while not stop.wait(0.03):
                with room.lock:
                    room.advance()
        clock = Thread(target=advance)
        server.start()
        clock.start()
        try:
            yield httpd.server_port
        finally:
            stop.set()
            httpd.shutdown()
            server.join()
            clock.join()


class LiveRuleTests(unittest.TestCase):
    def test_actual_cli_and_role_release(self):
        with tempfile.TemporaryDirectory() as folder, running_room() as port:
            path = Path(folder) / "local-private-name.json"
            path.write_text(json.dumps(walker_spec()))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main([str(path), "--port", str(port), "--seconds", "0.5"])
            self.assertEqual(code, 0)
            raw = out.getvalue()
            report = json.loads(raw)
            self.assertEqual(report["role"], "walker")
            self.assertEqual(report["policy"]["id"], "rules-v1:" + report["policy"]["sha256"])
            self.assertGreaterEqual(report["clock"]["last_room_tick"],
                                    report["clock"]["first_room_tick"])
            self.assertGreater(report["neutral_missing_count"], 0)
            self.assertGreater(report["loop"]["accepted_acknowledgments"], 0)
            self.assertEqual(report["application_status"], "not_observed_by_client")
            self.assertEqual(fetch_room_status(port=port)["slots"]["walker"]["state"], "unclaimed")
            self.assertNotIn("local-private-name", raw)
            self.assertNotIn("token", raw)
            self.assertNotIn("actor_id", raw)

    def test_incompatible_policy_is_rejected_before_status_check(self):
        with patch("opg.live_rule.fetch_room_status") as status:
            with self.assertRaises(ValueError):
                run_live_rule(walker_spec("walker_goal_y"))
        status.assert_not_called()

    def test_nonkinematic_or_stopped_room_fails_before_controller_runs(self):
        for state, backend in (("running", "carla"), ("stopped", "kinematic-dev")):
            with self.subTest(state=state, backend=backend), patch(
                "opg.live_rule.fetch_room_status", return_value={"state": state, "backend": backend}
            ), patch("opg.live_rule.run_live_policy") as runner:
                with self.assertRaises(ValueError):
                    run_live_rule(walker_spec())
                runner.assert_not_called()
