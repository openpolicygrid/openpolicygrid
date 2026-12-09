import io
import json
import unittest
from opg.engine import ToyEngine
from opg.server import Room,validate

class CrosswalkTest(unittest.TestCase):
    def setUp(self):
        self.trace=io.StringIO()
        self.room=Room(ToyEngine(),self.trace)

    def test_two_clients_commands_and_fallback(self):
        c=self.room.join("car","manual")["actor"]
        w=self.room.join("walker","policy")["actor"]
        self.room.command(c,{"tick":1,"action":dict(steer=0,throttle=1,brake=0)})
        self.room.command(w,{"tick":1,"action":dict(dx=0,dy=1,speed=2)})
        with self.assertRaises(ValueError):
            self.room.command(c,{"tick":1,"action":dict(steer=0,throttle=0,brake=1)})
        for _ in range(4):
            self.room.advance()
        manifest, first, _, _, last=map(json.loads,self.trace.getvalue().splitlines())
        self.assertEqual(manifest["backend"],"kinematic-dev")
        self.assertEqual(first["applied"][c]["source"],"command")
        self.assertEqual(first["applied"][w]["mode"],"policy")
        self.assertEqual(last["applied"][c]["source"],"fallback")
        self.assertEqual(last["applied"][w]["source"],"fallback")
        out={a["id"]:a for a in last["actors"]}
        self.assertGreater(out[c]["x"],-15)
        self.assertGreater(out[w]["y"],-6)
        with self.assertRaises(ValueError):
            self.room.command(c,{"tick":1,"action":dict(steer=0,throttle=1,brake=0)})

    def test_expired_connection_releases_role(self):
        session=self.room.join("car","policy")
        self.room.actors[session["actor"]]["last"]-=10
        self.room.advance()
        self.assertNotIn(session["token"],self.room.tokens)
        self.assertFalse(self.room.snapshot["actors"])
        self.room.join("car","manual")

    def test_wrong_inputs(self):
        for value in [float("nan"),float("inf"),2,True]:
            with self.assertRaises(ValueError):
                validate("car",dict(steer=value,throttle=1,brake=0))
        u=validate("walker",dict(dx=1,dy=1,speed=1))
        self.assertAlmostEqual(u["dx"]**2+u["dy"]**2,1)

    def test_overlap_labels_are_not_collision_physics(self):
        c=self.room.join("car","manual")["actor"]
        w=self.room.join("walker","manual")["actor"]
        self.room.engine.actors[w].update(x=-15.0,y=-1.8)
        self.room.advance()
        self.assertEqual(self.room.snapshot["events"],[{"type":"approximate_overlap","actors":[c,w]}])
        self.room.advance()
        self.assertEqual(self.room.snapshot["events"],[])
