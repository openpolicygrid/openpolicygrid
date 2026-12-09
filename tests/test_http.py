import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

class HTTPTest(unittest.TestCase):
    def test_room_with_two_independent_clients_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.jsonl"
            with socket.socket() as s:
                s.bind(("127.0.0.1",0))
                port=s.getsockname()[1]
            base=f"http://127.0.0.1:{port}"
            server=subprocess.Popen([sys.executable,"-m","opg.server","--port",str(port),"--trace",str(path)],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    try:
                        with urlopen(base, timeout=1) as f:
                            self.assertIn("OpenPolicyGrid",f.read().decode())
                        break
                    except OSError:
                        time.sleep(.02)
                else:
                    self.fail("Local room never started")
                def call(route, body=None, token=None):
                    headers={"Authorization": "Bearer "+token} if token else {}
                    with urlopen(Request(base+route, headers=headers, data=None if body is None else json.dumps(body).encode()),timeout=2) as f:
                        return json.load(f)
                car=call("/join",dict(role="car",mode="manual"))
                external=subprocess.Popen([sys.executable,"-m","opg.policy","walker","--url",base,"--seconds","2"],
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                try:
                    deadline=time.monotonic()+1.6
                    while time.monotonic()<deadline:
                        state=call("/observation",token=car["token"])
                        if state["ego"]:
                            call("/action",dict(tick=state["tick"]+2,action=dict(steer=0,throttle=.8,brake=0)),car["token"])
                        time.sleep(.1)
                    live=call("/world")
                    roles={a["role"]:a for a in live["actors"]}
                    self.assertEqual(set(roles),{"car","walker"})
                    self.assertGreater(roles["car"]["x"],-15)
                    self.assertGreater(roles["walker"]["y"],-6)
                    with self.assertRaises(HTTPError) as failure:
                        call("/action",dict(tick=live["tick"]+2,action={}), "not-the-token")
                    self.assertEqual(failure.exception.code,401)
                    self.assertEqual(external.wait(timeout=4),0)
                finally:
                    if external.poll() is None:
                        external.terminate()
                        external.wait(timeout=4)
                call("/leave",{},car["token"])
            finally:
                import signal
                if server.poll() is None:
                    server.send_signal(signal.SIGINT)
                    server.wait(timeout=5)
            with path.open() as records:
                rows=[json.loads(line) for line in records]
            modes={a["mode"] for row in rows[1:] for a in row["applied"].values() if a["source"]=="command"}
            self.assertEqual(modes,{"manual","policy"})
            output=Path(tmp)/"replay.html"
            subprocess.run([sys.executable,"-m","opg.replay",str(path),str(output)],check=True)
            self.assertIn("Recorded states only",output.read_text())
