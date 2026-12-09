"""Read-only structural and evidence audit for OpenPolicyGrid Room JSONL traces."""
import argparse
from collections import Counter
import hashlib
import json
import math
import sys

from .server import FALLBACK, validate


BACKENDS = ("kinematic-dev", "carla")
MODES = ("manual", "policy")
SOURCES = ("command", "hold", "fallback")
OVERLAP = "approximate_overlap"
COLLISION = "carla_collision_sensor"
CALLBACK_LOSS = ("carla_sensor_buffer_overflow", "carla_sensor_invalid_event")
EVENTS = (OVERLAP, COLLISION, *CALLBACK_LOSS)
MAX_DETAILS = 100


def _pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def _non_json_number(_):
    raise ValueError("non-JSON number")


def _number(value):
    # Arbitrarily large integers are finite, even if not convertible to float.
    return type(value) is int or type(value) is float and math.isfinite(value)


def _integer(value, minimum=0):
    return type(value) is int and minimum <= value < 2**64


class _Audit:
    def __init__(self):
        self.backend = None
        self.road = None
        self.declares_timing = False
        self.errors = Counter()
        self.unknowns = Counter()
        self.details = []
        self.ticks = 0
        self.paired = 0
        self.last_carla = None
        self.carla_frames = {}
        self.contact_status = None
        self.contact_status_rows = 0
        self.event_rows = 0
        self.event_counts = Counter()
        self.late = 0
        self.linked = 0
        self.unlinked = 0
        self.loss = 0
        self.actors_seen = {}
        self.previous_carla_ids = {}
        self.history = {}
        self.commands = Counter()
        self.actions = 0
        self.command_unknown = False

    def finding(self, code, line, *, unknown=False):
        level = "unknown" if unknown else "error"
        (self.unknowns if unknown else self.errors)[code] += 1
        if len(self.details) < MAX_DETAILS:
            self.details.append(dict(level=level, code=code, line=line))

    def manifest(self, row):
        if (row.get("type") != "manifest" or type(row.get("schema")) is not int
                or row["schema"] != 1):
            self.finding("unsupported_manifest", 1)
        backend = row.get("backend")
        if backend not in BACKENDS:
            self.finding("unsupported_backend", 1)
        else:
            self.backend = backend
        road = row.get("road")
        if not isinstance(road, dict):
            self.finding("invalid_manifest_road", 1)
        else:
            self.road = road
        step = row.get("step_seconds")
        if not _number(step) or step <= 0:
            self.finding("invalid_step_seconds", 1)
        timing_version = row.get("timing_schema")
        self.declares_timing = type(timing_version) is int and timing_version == 1
        if "timing_schema" in row and not self.declares_timing:
            self.finding("unrecognized_timing_schema", 1, unknown=True)

    def actors(self, row, line):
        previous_carla_ids, self.previous_carla_ids = self.previous_carla_ids, {}
        actors = row.get("actors")
        if not isinstance(actors, list):
            self.finding("invalid_actor_list", line)
            return {}
        by_id, roles, carla_ids = {}, set(), set()
        for actor in actors:
            if not isinstance(actor, dict):
                self.finding("invalid_actor", line)
                continue
            ident, role = actor.get("id"), actor.get("role")
            if not isinstance(ident, str) or not ident or role not in ("car", "walker"):
                self.finding("invalid_actor_identity", line)
                continue
            if ident in by_id or role in roles:
                self.finding("duplicate_actor_id_or_role", line)
            roles.add(role)
            old_role = self.actors_seen.setdefault(ident, role)
            if old_role != role:
                self.finding("actor_role_changed", line)
            if not all(_number(actor.get(field)) for field in ("x", "y", "yaw", "speed")):
                self.finding("invalid_actor_state", line)
            elif actor["speed"] < 0:
                self.finding("invalid_actor_state", line)
            carla_id = actor.get("carla_actor_id")
            if self.backend == "carla":
                previous_carla_id = previous_carla_ids.get(ident)
                if "carla_actor_id" not in actor:
                    self.finding("missing_carla_actor_id", line, unknown=True)
                elif not _integer(carla_id) or carla_id in carla_ids:
                    self.finding("invalid_carla_actor_id", line)
                    carla_id = None
                else:
                    carla_ids.add(carla_id)
                    if previous_carla_id is not None and carla_id != previous_carla_id:
                        self.finding("carla_actor_id_changed", line)
                self.previous_carla_ids[ident] = previous_carla_id if carla_id is None else carla_id
            by_id[ident] = (role, carla_id)
        if len(by_id) == 2 and roles == {"car", "walker"}:
            self.paired += 1
        return by_id

    def applied(self, row, actors, tick, line):
        applied = row.get("applied")
        previous = self.history
        self.history = {}
        if "applied" not in row:
            self.command_unknown = True
            self.finding("missing_applied_actions", line, unknown=True)
            for ident in actors:
                last_mode, last_command, _ = previous.get(ident, (None, None, False))
                self.history[ident] = (last_mode, last_command, True)
            return
        if not isinstance(applied, dict):
            self.finding("invalid_applied_actions", line)
            return
        if applied.keys() != actors.keys():
            self.finding("applied_actor_mismatch", line)
        for ident in actors:
            if ident not in applied:
                continue
            role, _ = actors[ident]
            last_mode, last_command, uncertain_origin = previous.get(ident, (None, None, False))
            data = applied[ident]
            if not isinstance(data, dict):
                self.finding("invalid_applied_entry", line)
                continue
            self.actions += 1
            mode = data.get("mode")
            if "mode" not in data:
                self.command_unknown = True
                self.finding("missing_action_mode", line, unknown=True)
                mode = last_mode
            elif mode not in MODES or last_mode is not None and last_mode != mode:
                self.finding("invalid_or_changed_action_mode", line)
            if "role" not in data:
                self.command_unknown = True
                self.finding("missing_action_role", line, unknown=True)
            elif role != data["role"]:
                self.finding("applied_role_mismatch", line)
            u = data.get("action")
            try:
                normalized = validate(role, u)
                if role == "walker" and (
                    math.hypot(u["dx"], u["dy"]) > 1 + 1e-12
                    or normalized["speed"] != u["speed"]
                ):
                    self.finding("invalid_applied_action", line)
            except (ValueError, TypeError, OverflowError):
                self.finding("invalid_applied_action", line)
            source = data.get("source")
            if source not in SOURCES:
                if "source" in data:
                    self.finding("invalid_action_source", line)
                else:
                    self.command_unknown = True
                    self.finding("missing_action_source", line, unknown=True)
                self.history[ident] = (mode, last_command, True)
                continue
            self.commands[(role, mode if mode in MODES else "unknown", source)] += 1
            if source == "command":
                last_command, uncertain_origin = (tick, u), False
                if "accepted_after_tick" not in data:
                    self.command_unknown = True
                    self.finding("missing_accept_tick", line, unknown=True)
                else:
                    accept = data["accepted_after_tick"]
                    if not _integer(accept) or not 1 <= tick - accept <= 6:
                        self.finding("invalid_accept_tick", line)
            elif "accepted_after_tick" in data or "enqueue_to_apply_ms" in data:
                self.finding("accept_metadata_on_noncommand", line)
            if source == "hold":
                if uncertain_origin:
                    self.command_unknown = True
                    self.finding("unknown_hold_origin", line, unknown=True)
                elif last_command is None or not 1 <= tick - last_command[0] <= 2 or last_command[1] != u:
                    self.finding("invalid_hold_origin_or_payload", line)
            if source == "fallback":
                if u != FALLBACK[role]:
                    self.finding("invalid_fallback_payload", line)
                if last_command is not None and 1 <= tick - last_command[0] <= 2:
                    self.finding("fallback_while_command_hold_required", line)
            self.history[ident] = (mode, last_command, uncertain_origin)

    def carla_row(self, row, actors, tick, line):
        frame = row.get("carla_frame")
        if "carla_frame" not in row:
            self.finding("missing_carla_frame", line, unknown=True)
        elif not _integer(frame):
            self.finding("invalid_carla_frame", line)
            frame = None
        else:
            if self.last_carla is not None:
                last_frame, last_tick = self.last_carla
                if frame - last_frame != tick - last_tick:
                    self.finding("nonconsecutive_carla_frame", line)
            self.last_carla = frame, tick
            self.carla_frames[frame] = actors
        status = row.get("carla_contact_status")
        if "carla_contact_status" not in row:
            self.finding("missing_contact_status", line, unknown=True)
        else:
            fields = ("pending_callbacks", "dropped_callbacks", "invalid_callbacks")
            if not isinstance(status, dict) or not all(_integer(status.get(key)) for key in fields):
                self.finding("invalid_contact_status", line)
            else:
                latest = {key: status[key] for key in fields}
                if self.contact_status and any(latest[key] < self.contact_status[key] for key in fields[1:]):
                    self.finding("nonmonotonic_contact_totals", line)
                self.contact_status = latest
                self.contact_status_rows += 1
        return frame

    def events(self, row, actors, frame, line):
        if "events" not in row:
            self.finding("missing_events", line, unknown=True)
            return
        events = row["events"]
        if not isinstance(events, list):
            self.finding("invalid_event_list", line)
            return
        self.event_rows += 1
        for event in events:
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                self.finding("invalid_event", line)
                continue
            kind = event["type"]
            if kind not in EVENTS:
                self.event_counts["unrecognized"] += 1
                self.finding("unrecognized_event_type", line, unknown=True)
                continue
            self.event_counts[kind] += 1
            if (kind == OVERLAP and self.backend != "kinematic-dev"
                    or kind != OVERLAP and self.backend != "carla"):
                self.finding("event_backend_mismatch", line)
                continue
            if kind == OVERLAP:
                ids = event.get("actors")
                if (not isinstance(ids, list) or len(ids) != 2
                        or any(not isinstance(ident, str) for ident in ids)
                        or set(ids) != actors.keys() or len(actors) != 2):
                    self.finding("invalid_overlap_actor_links", line)
                continue
            collected = event.get("collected_frame")
            if not _integer(collected) or (frame is not None and collected != frame):
                self.finding("invalid_event_collection_frame", line)
                continue
            if frame is None:
                self.finding("uncheckable_event_collection_frame", line, unknown=True)
            if kind in CALLBACK_LOSS:
                dropped = event.get("dropped")
                if not _integer(dropped, 1):
                    self.finding("invalid_callback_loss_count", line)
                else:
                    self.loss += dropped
                continue
            sensor, delay = event.get("sensor_frame"), event.get("late_frames")
            if (not _integer(sensor) or not _integer(delay) or sensor > collected
                    or collected - sensor != delay):
                self.finding("invalid_sensor_frame_or_delay", line)
                continue
            self.late += int(delay > 0)
            ident, carla_id = event.get("actor"), event.get("carla_actor_id")
            if not isinstance(ident, str) or not ident or not _integer(carla_id):
                self.finding("invalid_sensor_actor_link", line)
                continue
            if "impulse_xyz" in event:
                impulse = event["impulse_xyz"]
                if (not isinstance(impulse, list) or len(impulse) != 3
                        or not all(_number(value) for value in impulse)):
                    self.finding("invalid_sensor_impulse", line)
            else:
                self.finding("missing_sensor_impulse", line, unknown=True)
            other = event.get("other_carla_actor_id")
            if other is not None and not _integer(other):
                self.finding("invalid_other_carla_actor_id", line)
            source = self.carla_frames.get(sensor)
            if source is None:
                self.unlinked += 1
                self.finding("sensor_frame_not_in_recording", line, unknown=True)
            elif ident not in source or source[ident][0] != "car":
                self.unlinked += 1
                self.finding("sensor_actor_not_in_source_frame", line)
            elif source[ident][1] is None:
                self.unlinked += 1
                self.finding("sensor_source_actor_id_unknown", line, unknown=True)
            elif source[ident][1] != carla_id:
                self.unlinked += 1
                self.finding("sensor_actor_id_mismatch", line)
            else:
                self.linked += 1

    def row(self, row, line):
        self.ticks += 1
        tick = row.get("tick")
        expected = line - 1
        if not _integer(tick, 1) or tick != expected:
            self.finding("nonconsecutive_room_tick", line)
        if self.backend is not None and row.get("backend") != self.backend:
            self.finding("frame_backend_mismatch", line)
        if self.road is not None and row.get("road") != self.road:
            self.finding("frame_road_mismatch", line)
        actors = self.actors(row, line)
        self.applied(row, actors, expected, line)
        carla_frame = self.carla_row(row, actors, expected, line) if self.backend == "carla" else None
        self.events(row, actors, carla_frame, line)

    def report(self, digest):
        provenance = ("invalid_trace" if self.errors else "unknown" if not self.actions else
                      "partial" if self.command_unknown else "internally_consistent")
        if self.backend == "carla":
            loss_detected = self.loss or self.contact_status and (
                self.contact_status["dropped_callbacks"] or self.contact_status["invalid_callbacks"])
            contact = "known_callback_loss" if loss_detected else "completeness_unverified"
        elif self.backend == "kinematic-dev":
            contact = "kinematic_proxy_only"
        else:
            contact = "unknown"
        return {
            "audit_schema": 1, "trace_sha256": digest, "backend": self.backend,
            "structurally_usable": not self.errors, "frame_rows": self.ticks,
            "paired_role_rows": self.paired, "recording_complete": "unverified",
            "physical_behavior": "unverified", "command_provenance": provenance,
            "timing_schema_1_declared": self.declares_timing,
            "applied_counts": [dict(role=role, mode=mode, source=source, count=count)
                               for (role, mode, source), count in sorted(self.commands.items())],
            "events": {
                "rows_with_event_lists": self.event_rows, "reported_counts": dict(self.event_counts),
                "contact_evidence": contact, "late_sensor_events": self.late,
                "linked_to_source_carla_frame": self.linked,
                "unlinked_from_source_carla_frame": self.unlinked,
                "latest_contact_status_totals": self.contact_status,
                "rows_with_contact_status_totals": self.contact_status_rows,
            },
            "findings": {
                "errors": dict(self.errors), "unknowns": dict(self.unknowns), "details": self.details,
                "omitted_details": sum(self.errors.values()) + sum(self.unknowns.values()) - len(self.details),
            },
        }


def audit(records):
    """Read a binary file/iterable once; return audit of the exact raw bytes."""
    result, digest, lines = _Audit(), hashlib.sha256(), 0
    for lines, raw in enumerate(records, 1):
        digest.update(raw)
        try:
            row = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                             parse_constant=_non_json_number)
        except (ValueError, RecursionError):
            result.finding("invalid_json_record", lines)
            if lines > 1:
                result.history = {}
                result.previous_carla_ids = {}
            continue
        if not isinstance(row, dict):
            result.finding("invalid_record_type", lines)
            result.history = {}
            result.previous_carla_ids = {}
        elif lines == 1:
            result.manifest(row)
        else:
            result.row(row, lines)
    if not lines:
        result.finding("empty_trace", 1)
    elif not result.ticks:
        result.finding("no_frame_rows", 1)
    return result.report(digest.hexdigest())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", help="Room JSONL file; use - to read exact bytes from stdin")
    args = parser.parse_args(argv)
    try:
        if args.trace == "-":
            result = audit(sys.stdin.buffer)
        else:
            with open(args.trace, "rb") as records:
                result = audit(records)
    except OSError:
        print("Could not read trace", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["structurally_usable"] else 1


if __name__ == "__main__":
    sys.exit(main())
