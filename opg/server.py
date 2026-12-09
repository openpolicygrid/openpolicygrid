"""Local, single-authority room. Run with python -m opg.server."""
import argparse, json, math, secrets, signal, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

from .capture_status import CaptureReadiness
from .capture_ticket import digest_frame_line, ticket_payload
from .observation_receipts import (ERROR as OBSERVATION_RECEIPT_ERROR,
                                   FIELD as OBSERVATION_RECEIPT_FIELD,
                                   MAX_AGE_TICKS, ObservationReceipts)
from .receipt import ReceiptError, ReceiptTrace, check_destination, write_receipt
from .seat_invites import HEADER as SEAT_INVITE_HEADER, SeatInviteDenied, SeatInviteError, write_new_invites
from .trial_end import TrialEndError, check_termination_destination, write_termination

DT = .05
LEASE = 5
MIN_LEAD_TICKS, MAX_LEAD_TICKS = 1, 6
HOLD_TICKS = 2
MODES = ("manual", "policy")
FALLBACK = {"car": dict(steer=0., throttle=0., brake=1.),
            "walker": dict(dx=0., dy=0., speed=0.)}
LIMITS = {"car": dict(steer=(-1,1), throttle=(0,1), brake=(0,1)),
          "walker": dict(dx=(-1,1), dy=(-1,1), speed=(0,2.5))}

def protocol():
    """Describe the static loopback controller contract, not a room snapshot."""
    return {
        "name": "openpolicygrid-room",
        "version": {"major": 1, "minor": 0},
        "scope": "loopback-development",
        "experimental": True,
        "step_seconds": DT,
        "lease_seconds": LEASE,
        "roles": list(LIMITS),
        "modes": list(MODES),
        "action": {
            "bounds_inclusive": True,
            "exact_fields": True,
            "roles": {
                role: {
                    "fields": {
                        name: {"type": "number", "min": bounds[0], "max": bounds[1]}
                        for name, bounds in fields.items()
                    },
                    "fallback": dict(FALLBACK[role]),
                }
                for role, fields in LIMITS.items()
            },
            "tick_window": {
                "relative_to": "room_tick_at_acceptance",
                "min_offset": MIN_LEAD_TICKS,
                "max_offset": MAX_LEAD_TICKS,
            },
            "one_per_actor_per_tick": True,
            "hold_ticks": HOLD_TICKS,
        },
    }

def validate(role, action):
    if not isinstance(action, dict) or set(action) != set(LIMITS[role]):
        raise ValueError("Wrong action fields for role")
    for key, (lo, hi) in LIMITS[role].items():
        value = action[key]
        if type(value) not in (int, float) or not lo <= value <= hi:
            raise ValueError("Action outside bounds: " + key)
    if role == "walker":
        scale = max(1, math.hypot(action["dx"], action["dy"]))
        action = dict(action, dx=action["dx"]/scale, dy=action["dy"]/scale)
        if action["dx"] == action["dy"] == 0:
            action["speed"] = 0.
    return action

class Room:
    def __init__(self, engine, trace, *, clock=None, paired_start=False, seat_invites=None,
                 decision_receipts=False, strict_paired_continuity=False):
        if paired_start and engine.name != "kinematic-dev":
            raise ValueError("Paired start requires the kinematic room")
        if decision_receipts and engine.name != "kinematic-dev":
            raise ValueError("Decision receipts require the kinematic room")
        self.decision_receipts = decision_receipts
        self.engine, self.trace = engine, trace
        if strict_paired_continuity and not paired_start:
            raise ValueError("Strict paired continuity requires paired start")
        self.strict_paired_continuity = strict_paired_continuity
        self.interruption = None
        self.paired_start = paired_start
        if seat_invites is not None and engine.name != "kinematic-dev":
            raise SeatInviteError("Seat invites require the kinematic room")
        self._seat_invites = seat_invites
        self._initial_actions = {}
        self.clock = time.monotonic if clock is None else clock
        self.last_tick_start = None
        self.recording_id = secrets.token_hex(16)
        self._capture_frame_sha256 = None
        manifest = {"schema": 1, "type": "manifest", "backend": engine.name,
            "simulator_version": getattr(engine, "version", None), "step_seconds": DT,
            "road": engine.road, "purpose": "development; not a safety benchmark",
            "timing_schema": 1, "recording_id": self.recording_id}
        if self.paired_start:
            manifest["trial_start"] = "paired-start"
        live_start = getattr(engine, "live_start", None)
        if live_start is not None:
            from .live_start import live_start_digest
            manifest["live_start"] = {
                "config": live_start, "sha256": live_start_digest(live_start)
            }
        header = json.dumps(manifest)+"\n"
        self.trace.write(header)
        self.capture_readiness = CaptureReadiness(manifest, header)
        self.lock = threading.RLock()
        self.tokens, self.actors = {}, {}
        self.tick, self.overruns = 0, 0
        self.stop = threading.Event()
        self.error = None
        self.snapshot = self.frame([])

    def frame(self, events):
        frame = dict(tick=self.tick, backend=self.engine.name, road=self.engine.road,
                     actors=self.engine.snapshot(), events=events, overruns=self.overruns)
        carla_frame = getattr(self.engine, "frame", None)
        if carla_frame is not None:
            frame["carla_frame"] = carla_frame
        contact_status = getattr(self.engine, "contact_status", None)
        if contact_status is not None:
            frame["carla_contact_status"] = contact_status()
        return frame

    def status(self):
        """Read a coherent, sanitized view; never renew a lease or query the engine."""
        with self.lock:
            actors_in_frame = {actor["id"] for actor in self.snapshot["actors"]}
            slots = {role: {"state": "unclaimed", "mode": None} for role in LIMITS}
            for ident, actor in self.actors.items():
                slots[actor["role"]] = {
                    "state": "active" if ident in actors_in_frame else "joining",
                    "mode": actor["mode"],
                }
            tick = self.snapshot["tick"]
            return {
                "schema": 1,
                "state": "stopped" if self.stop.is_set() else ("running" if tick else "starting"),
                "backend": self.snapshot["backend"],
                "snapshot_tick": tick,
                "slots": slots,
            }

    def capture_status(self):
        """Return only eligibility of the most recently written trace frame."""
        with self.lock:
            return self.capture_readiness.snapshot(self.stop.is_set())

    def is_staging(self):
        return self.paired_start and self.tick == 0

    def trial_status(self):
        """Read a trial snapshot without renewing any actor lease."""
        with self.lock:
            phase = "stopped" if self.stop.is_set() else "staging" if self.is_staging() else "running"
            ready = dict.fromkeys(LIMITS, False)
            if phase == "staging":
                for ident in self._initial_actions:
                    ready[self.actors[ident]["role"]] = True
            return {
                "schema": 1, "mode": "paired-start" if self.paired_start else "free-run",
                "phase": phase, "tick": self.tick, "ready": ready,
            }

    def capture_ticket(self):
        """Read a match ticket only for the current eligible, written frame."""
        with self.lock:
            readiness = self.capture_readiness.snapshot(self.stop.is_set())
            tick = readiness["eligible_tick"]
            if tick is not None and self._capture_frame_sha256 is not None:
                return 200, ticket_payload(self.recording_id, tick, self._capture_frame_sha256)
            reason = readiness["reason"] if tick is None else "awaiting_frame"
            return (503 if reason == "stopped" else 409), {"reason": reason}

    def fail(self, exc):
        with self.lock:
            if self.error is None:
                self.error = exc
            self._capture_frame_sha256 = None
            self.stop.set()

    def join(self, role, mode, *, invite=None):
        with self.lock:
            if self.strict_paired_continuity and (self.tick or self.stop.is_set()):
                raise ValueError("Strict paired room no longer accepts joins")
            if self._seat_invites is not None:
                self._seat_invites.require(role, invite)
            if not isinstance(role, str) or role not in FALLBACK or mode not in MODES:
                raise ValueError("Choose car or walker and manual or policy")
            ident, token = secrets.token_hex(4), secrets.token_urlsafe(24)
            self.engine.spawn(ident, role)
            self.capture_readiness.invalidate_pair()
            self._capture_frame_sha256 = None
            self.tokens[token] = ident
            self.actors[ident] = dict(role=role, mode=mode, token=token, last=self.clock(), queue={})
            if self.decision_receipts:
                self.actors[ident]["observation_receipts"] = ObservationReceipts()
            if self.is_staging():
                self.snapshot = self.frame([])
            if self._seat_invites is not None:
                self._seat_invites.consume(role)
            return dict(actor=ident, token=token)

    def leave(self, ident, *, reason="actor_left"):
        with self.lock:
            try:
                self.engine.remove(ident)
            except Exception as exc:
                raise RuntimeError("Simulator failed to remove actor") from exc
            a = self.actors.pop(ident)
            self.tokens.pop(a["token"])
            self.capture_readiness.invalidate_pair()
            self._capture_frame_sha256 = None
            if self.is_staging():
                self._initial_actions.clear()
                self.snapshot = self.frame([])
            elif self.strict_paired_continuity and not self.stop.is_set():
                self.interruption = reason
                self.stop.set()

    def expire_leases(self, now):
        cutoff = now - LEASE
        for ident, actor in list(self.actors.items()):
            last = actor["last"]
            # Keep the pre-existing deadline boundary for non-strict rooms.
            if last < cutoff or (self.strict_paired_continuity and last == cutoff):
                self.leave(ident, reason="lease_expired")
                if self.stop.is_set():
                    break

    def ready(self, ident, msg):
        if not self.is_staging():
            raise ValueError("Trial is not staging")
        if set(msg) != {"action"}:
            raise ValueError("Expected an initial action")
        actor = self.actors[ident]
        action = dict(validate(actor["role"], msg["action"]))
        now = self.clock()
        self._initial_actions[ident] = (action, now, 0, None)
        actor["last"] = now

    def command(self, ident, msg):
        if self.is_staging():
            raise ValueError("Trial is staging; submit /ready first")
        target = msg.get("tick")
        if type(target) is not int or not MIN_LEAD_TICKS <= target-self.tick <= MAX_LEAD_TICKS:
            raise ValueError("Action tick must be within the next six ticks")
        a = self.actors[ident]
        if target in a["queue"]:
            raise ValueError("Duplicate action for that tick")
        u = validate(a["role"], msg.get("action"))
        observed = None
        if "source_observation_tick" in msg:
            observed = msg["source_observation_tick"]
            if (type(observed) is not int or not 0 <= observed <= self.tick
                    or self.tick - observed > MAX_AGE_TICKS):
                raise ValueError("Source observation tick is outside the allowed window")
        issued = None
        if OBSERVATION_RECEIPT_FIELD in msg:
            if not self.decision_receipts:
                raise ValueError(OBSERVATION_RECEIPT_ERROR)
            identifier = msg[OBSERVATION_RECEIPT_FIELD]
            issued = a["observation_receipts"].lookup(identifier, self.tick, observed)
            observed = issued["tick"]
        queued = (u, self.clock(), self.tick, observed)
        a["queue"][target] = queued if issued is None else (*queued, issued)
        if issued is not None:
            a["observation_receipts"].consume(identifier)

    def advance(self):
        self._capture_frame_sha256 = None
        tick_start = self.clock()
        if self.strict_paired_continuity and self.stop.is_set():
            return
        self.expire_leases(tick_start)
        if self.strict_paired_continuity and self.stop.is_set():
            return
        if self.is_staging():
            if len(self._initial_actions) != len(LIMITS):
                return
            for ident, first in self._initial_actions.items():
                self.actors[ident]["queue"][1] = first
            self._initial_actions.clear()
        previous_start = self.last_tick_start
        self.last_tick_start = tick_start
        actions, applied, command_times = {}, {}, {}
        self.tick += 1
        for ident, a in self.actors.items():
            queued = a["queue"].pop(self.tick, None)
            if queued is not None:
                u, enqueued, accepted_after, observed = queued[:4]
                issued = queued[4] if len(queued) == 5 else None
                command_times[ident] = (enqueued, accepted_after, observed, issued)
                a["previous"] = (self.tick, u)
                source = "command"
            elif a.get("previous") and self.tick-a["previous"][0] <= HOLD_TICKS:
                u = a["previous"][1]
                source = "hold"
            else:
                u = FALLBACK[a["role"]]
                source = "fallback"
            actions[ident] = u
            applied[ident] = dict(action=u, source=source, role=a["role"], mode=a["mode"])
        dispatch = self.clock()
        self.engine.step(actions, DT)
        for ident, (enqueued, accepted_after, observed, issued) in command_times.items():
            applied[ident]["enqueue_to_apply_ms"] = (dispatch-enqueued)*1000
            applied[ident]["accepted_after_tick"] = accepted_after
            if observed is not None:
                applied[ident]["source_observation_tick"] = observed
            if issued is not None:
                applied[ident]["issued_observation"] = issued
        self.snapshot = self.frame(self.engine.events)
        interval = None if previous_start is None else (tick_start-previous_start)*1000
        trace_frame = dict(self.snapshot, applied=applied, timing={"tick_interval_ms": interval})
        line = json.dumps(trace_frame)+"\n"
        if self.trace.write(line) != len(line):
            raise OSError("Short trace write")
        if self.tick % 20 == 0:
            self.trace.flush()
        self.capture_readiness.recorded(trace_frame, line)
        if self.capture_readiness.snapshot(False)["eligible_tick"] is not None:
            self._capture_frame_sha256 = digest_frame_line(line)

    def run(self):
        target = self.clock()
        try:
            while not self.stop.is_set():
                with self.lock:
                    if self.stop.is_set():
                        break
                    try:
                        self.advance()
                    except Exception as exc:
                        self.fail(exc)
                        break
                target += DT
                wait = target-self.clock()
                if wait < 0:
                    if not self.is_staging():
                        self.overruns += 1
                    target = self.clock()
                self.stop.wait(max(0., wait))
        except Exception as exc:
            self.fail(exc)

def handlers(room):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass

        def response(self, code, body, content="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", content)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self): self.dispatch()
        def do_POST(self): self.dispatch()

        def local_request(self):
            # Never use client-provided Host alone to decide whether an Origin
            # is local. Check the authority against the actual socket first.
            port = self.server.server_address[1]
            hosts = self.headers.get_all("Host", [])
            authorities = {f"127.0.0.1:{port}", f"localhost:{port}"}
            if port == 80:
                authorities.update(("127.0.0.1", "localhost"))
            if len(hosts) != 1 or hosts[0] not in authorities:
                return False
            # Origin may be absent for local command-line clients. If present,
            # it must be unambiguous and match this precise local authority.
            origins = self.headers.get_all("Origin", [])
            canonical_host = hosts[0].removesuffix(":80") if port == 80 else hosts[0]
            return not origins or origins == [f"http://{canonical_host}"]

        def dispatch(self):
            if not self.local_request():
                return self.response(403, {"error": "Local same-origin request required"})
            if not self.path.startswith("/") or self.path.startswith("//"):
                return self.response(400, {"error": "Local request path required"})
            path = urlsplit(self.path).path
            if self.command == "GET" and path == "/":
                return self.response(200, files("opg").joinpath("index.html").read_bytes(), "text/html; charset=utf-8")
            if self.command == "GET" and path == "/protocol":
                return self.response(200, protocol())
            if self.command == "GET" and path == "/status":
                value = room.status()
                return self.response(503 if value["state"] == "stopped" else 200, value)
            if self.command == "GET" and path == "/trial-status":
                value = room.trial_status()
                return self.response(503 if value["phase"] == "stopped" else 200, value)
            if self.command == "GET" and path == "/capture-ticket":
                status, value = room.capture_ticket()
                return self.response(status, value)
            if self.command == "GET" and path == "/capture-status":
                value = room.capture_status()
                return self.response(503 if value["reason"] == "stopped" else 200, value)
            try:
                msg = {}
                if self.command == "POST":
                    length = int(self.headers.get("Content-Length", 0))
                    if not 0 <= length <= 8192:
                        return self.response(413, {"error":"Body too large"})
                    msg = json.loads(self.rfile.read(length)) if length else {}
                    if not isinstance(msg, dict):
                        raise ValueError("Expected a JSON object")
            except (ValueError, TypeError, OverflowError) as exc:
                return self.response(400, {"error":str(exc)})
            with room.lock:
                try:
                    status, value = self.route(path, msg)
                except SeatInviteDenied as exc:
                    status, value = 403, {"error": str(exc)}
                except ValueError as exc:
                    status, value = 400, {"error":str(exc)}
                except Exception as exc:
                    room.fail(exc)
                    return self.response(503, {"error":"Simulation stopped"})
                if (status == 200 and path == "/leave"
                        and room.interruption == "actor_left"):
                    # The strict shutdown thread waits on this lock before
                    # teardown. Acknowledge the accepted leave first.
                    return self.response(status, value)
            self.response(status, value)

        def route(self, path, msg):
            if room.stop.is_set():
                return 503, {"error":"Simulation stopped"}
            # A late request cannot revive a strict lease between tick polls.
            if room.strict_paired_continuity:
                room.expire_leases(room.clock())
                if room.stop.is_set():
                    return 503, {"error":"Simulation stopped"}
            if self.command == "GET" and path == "/world":
                return 200, room.snapshot
            if self.command == "POST" and path == "/join":
                invites = self.headers.get_all(SEAT_INVITE_HEADER, [])
                invite = invites[0] if len(invites) == 1 else None
                return 201, room.join(msg.get("role"), msg.get("mode"), invite=invite)
            ident = room.tokens.get(self.headers.get("Authorization","").removeprefix("Bearer "))
            if not ident:
                return 401, {"error":"Valid actor token required"}
            a = room.actors[ident]
            if self.command == "GET" and path == "/observation":
                a["last"] = room.clock()
                actors = room.snapshot["actors"]
                ego = next((x for x in actors if x["id"] == ident), None)
                if not ego:
                    return 200, dict(tick=room.tick, ego=None, nearby=[])
                nearby = [{k:v for k,v in x.items() if k != "id"} for x in actors if x["id"] != ident
                    and math.hypot(x["x"]-ego["x"],x["y"]-ego["y"]) <= 22]
                observation = dict(tick=room.tick, ego=ego, nearby=nearby, road=room.engine.road)
                if room.decision_receipts and not room.is_staging():
                    observation[OBSERVATION_RECEIPT_FIELD] = a["observation_receipts"].issue(observation)
                return 200, observation
            if self.command == "POST" and path == "/action":
                if room.is_staging():
                    return 409, {"error":"Trial is staging; submit /ready first"}
                room.command(ident,msg)
                a["last"] = room.clock()
                return 202, {"accepted_tick":msg["tick"]}
            if self.command == "POST" and path == "/ready":
                if not room.is_staging():
                    return 409, {"error":"Trial is not staging"}
                room.ready(ident, msg)
                return 200, {"ready": True}
            if self.command == "POST" and path == "/leave":
                room.leave(ident)
                return 200, {"left":True}
            return 404, {"error":"Not found"}
    return Handler

def serve(engine, port, trace_path, shutdown, *, receipt_path=None, paired_start=False,
          seat_invites_path=None, decision_receipts=False, strict_paired_continuity=False,
          termination_path=None):
    """Own the engine and stop admitting requests when its room fails."""
    room = None
    try:
        if paired_start and engine.name != "kinematic-dev":
            raise ValueError("Paired start requires the kinematic room")
        if decision_receipts and engine.name != "kinematic-dev":
            raise ValueError("Decision receipts require the kinematic room")
        if strict_paired_continuity and not paired_start:
            raise ValueError("Strict paired continuity requires paired start")
        if termination_path is not None:
            if not strict_paired_continuity:
                raise TrialEndError("Termination requires strict paired continuity")
            check_termination_destination(termination_path, trace_path, receipt_path, seat_invites_path)
        if receipt_path is not None:
            check_destination(trace_path, receipt_path)
        seat_invites = None
        if seat_invites_path is not None:
            if engine.name != "kinematic-dev":
                raise SeatInviteError("Seat invites require the kinematic room")
            invite_path = Path(seat_invites_path)
            try:
                aliases_output = invite_path.resolve() in {
                    Path(path).resolve() for path in (trace_path, receipt_path) if path is not None
                }
            except (OSError, RuntimeError):
                raise SeatInviteError("Could not inspect seat invite destination") from None
            if aliases_output:
                raise SeatInviteError("Seat invite destination must differ from trace and receipt")
            seat_invites = write_new_invites(invite_path)
        with open(trace_path,"x",encoding="utf-8",newline="\n") as stream:
            trace = ReceiptTrace(stream) if receipt_path is not None or termination_path is not None else stream
            room = Room(engine, trace, paired_start=paired_start, seat_invites=seat_invites,
                        decision_receipts=decision_receipts,
                        strict_paired_continuity=strict_paired_continuity)
            with ThreadingHTTPServer(("127.0.0.1",port),handlers(room)) as server:
                server.timeout = .1
                thread = threading.Thread(target=room.run, name="opg-ticks")
                thread.start()
                try:
                    print(f"OpenPolicyGrid {engine.name}: http://127.0.0.1:{server.server_port}/",flush=True)
                    while not room.stop.is_set() and not shutdown.is_set():
                        server.handle_request()
                finally:
                    if room.strict_paired_continuity:
                        with room.lock:
                            room.stop.set()
                    else:
                        room.stop.set()
                    thread.join()
                with room.lock:
                    if room.error is not None:
                        raise RuntimeError("OpenPolicyGrid room failed") from room.error
    finally:
        if room is None:
            engine.close()
        else:
            # An HTTP handler may still be completing a backend operation.
            with room.lock:
                room.stop.set()
                engine.close()
    if receipt_path is not None:
        # Only reached after successful trace close and engine cleanup, never
        # for a fatal tick, failed write or failed teardown.
        write_receipt(trace_path, receipt_path, trace_sha256=trace.hexdigest(), ticks=room.tick)

    if termination_path is not None:
        write_termination(trace_path, termination_path, trace_sha256=trace.hexdigest(),
                          last_tick=room.tick, reason=room.interruption or "graceful_stop")
    if room.interruption is not None:
        print(f"Strict paired trial interrupted: {room.interruption} at tick {room.tick}", flush=True)

def main():

    p = argparse.ArgumentParser()
    p.add_argument("--port",type=int,default=8765)
    p.add_argument("--trace",default="session.jsonl")
    p.add_argument("--receipt", help="new JSON sidecar written after clean shutdown (optional)")
    backend = p.add_mutually_exclusive_group()
    backend.add_argument("--carla-config")
    backend.add_argument("--live-start", type=Path, help="local kinematic starting-pose configuration")
    p.add_argument("--paired-start", action="store_true",
                   help="wait for both roles to provide their first action before stepping")
    p.add_argument("--strict-paired-continuity", action="store_true",
                   help="stop a started paired trial when either original controller disconnects")
    p.add_argument("--termination", type=Path, metavar="NEW_FILE",
                   help="write a sanitized strict trial termination sidecar after clean shutdown")
    p.add_argument("--decision-receipts", action="store_true",
                   help="record sanitized issued observations for matched applied actions")
    p.add_argument("--seat-invites", type=Path, metavar="NEW_PRIVATE_FILE",
                   help="require single-use role invites stored in a new owner-only file")
    p.add_argument("--carla-host",default="localhost")
    p.add_argument("--carla-port",type=int,default=2000)
    args = p.parse_args()
    if args.paired_start and args.carla_config is not None:
        p.error("--paired-start is incompatible with --carla-config")
    if args.strict_paired_continuity and not args.paired_start:
        p.error("--strict-paired-continuity requires --paired-start")
    if args.termination is not None and not args.strict_paired_continuity:
        p.error("--termination requires --strict-paired-continuity")
    if args.decision_receipts and args.carla_config is not None:
        p.error("--decision-receipts is incompatible with --carla-config")
    if args.seat_invites is not None and args.carla_config is not None:
        p.error("--seat-invites is incompatible with --carla-config")
    live_start = None
    if args.live_start is not None:
        from .live_start import load_live_start
        try:
            with args.live_start.open("rb") as stream:
                live_start = load_live_start(stream)
        except OSError:
            p.error("Could not read the local live-start configuration")
        except ValueError as exc:
            p.error(str(exc))

    shutdown = threading.Event()
    def stop(_signum, _frame):
        shutdown.set()

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {signum: signal.signal(signum, stop) for signum in signals}
    try:
        if args.carla_config:
            from .carla_engine import CarlaEngine
            engine = CarlaEngine(args.carla_host,args.carla_port,args.carla_config)
        else:
            from .engine import ToyEngine
            engine = ToyEngine() if live_start is None else ToyEngine(live_start=live_start)
        try:
            serve(engine, args.port, args.trace, shutdown, receipt_path=args.receipt,
                  paired_start=args.paired_start, seat_invites_path=args.seat_invites,
                  decision_receipts=args.decision_receipts,
                  strict_paired_continuity=args.strict_paired_continuity,
                  termination_path=args.termination)
        except (ReceiptError, SeatInviteError, TrialEndError) as exc:
            p.error(str(exc))
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)

if __name__ == "__main__":
    main()
