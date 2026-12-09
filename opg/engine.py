"""Engine interface and development backend. Positions are metres."""
import math

ROAD = {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6}

class ToyEngine:
    """Kinematic integration only; not a vehicle dynamics or contact simulator."""
    name = "kinematic-dev"
    road = ROAD

    def __init__(self, *, live_start=None):
        self._live_start = None
        if live_start is not None:
            # The offline scenario layer imports ToyEngine; keep this load
            # local to the configured live-room path to avoid a cycle.
            from .live_start import normalize_live_start
            self._live_start = normalize_live_start(live_start)
        self.actors = {}
        self.events = []
        self.contacts = set()

    @property
    def live_start(self):
        if self._live_start is None:
            return None
        return {**self._live_start, **{
            role: dict(self._live_start[role]) for role in ("car", "walker")
        }}

    def spawn(self, ident, role):
        if any(a["role"] == role for a in self.actors.values()):
            raise ValueError("Development room supports one car and one walker")
        if self._live_start is None:
            x, y = (-15., -1.8) if role == "car" else (0., -6.)
            pose = dict(x=x, y=y, yaw=0., speed=0.)
        else:
            pose = self._live_start[role]
        self.actors[ident] = dict(id=ident, role=role, **pose)

    def remove(self, ident):
        self.actors.pop(ident, None)

    def step(self, actions, dt):
        self.events = []
        for ident, a in self.actors.items():
            u = actions[ident]
            if a["role"] == "car":
                a["speed"] = min(12., max(0., a["speed"] + dt*(3*u["throttle"]-8*u["brake"]-0.25*a["speed"])))
                a["yaw"] += dt * a["speed"] * math.tan(u["steer"]*0.5)/2.7
                dx, dy = math.cos(a["yaw"]), math.sin(a["yaw"])
            else:
                dx, dy = u["dx"], u["dy"]
                if abs(dx)+abs(dy) > 0:
                    a["yaw"] = math.atan2(dy, dx)
                a["speed"] = u["speed"]
            a["x"] = max(-40., min(40., a["x"] + dt*a["speed"]*dx))
            a["y"] = max(-25., min(25., a["y"] + dt*a["speed"]*dy))
        car = next((a for a in self.actors.values() if a["role"] == "car"), None)
        walk = next((a for a in self.actors.values() if a["role"] == "walker"), None)
        now = set()
        if car and walk:
            x, y = walk["x"]-car["x"], walk["y"]-car["y"]
            c, s = math.cos(car["yaw"]), math.sin(car["yaw"])
            if abs(x*c+y*s) <= 2.35 and abs(-x*s+y*c) <= 1.12:
                pair = (car["id"], walk["id"])
                now.add(pair)
                if pair not in self.contacts:
                    self.events.append({"type": "approximate_overlap", "actors": list(pair)})
        self.contacts = now

    def snapshot(self):
        return [dict(a) for a in self.actors.values()]

    def close(self):
        pass
