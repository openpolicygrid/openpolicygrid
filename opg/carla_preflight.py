"""Read-only checks for an explicitly selected CARLA crosswalk configuration."""
import argparse
import importlib
import ipaddress
import json
import math
from pathlib import Path
import re
import sys

STATUS_EXIT = {"offline_valid": 0, "live_checks_passed": 0, "needs_review": 1, "failed": 2}
COLLISION_SENSOR = "sensor.other.collision"
HEADING_TOLERANCE_DEG = 20.0
CROSSWALK_ELEVATION_TOLERANCE_M = 2.0
CAR_SPAWN_Z_TOLERANCE_M = (-0.5, 2.0)
LOCATION_FIELDS = {"x", "y", "z"}
MAX_JSON_BYTES = 32768
LIMITATIONS = [
    "No actors were spawned, no world ticks issued, and no settings changed.",
    "Map metadata cannot establish spawn clearance, collision behavior, or tick ownership.",
    "Walker ground support is unverified; a non-driving point may still lack a usable surface.",
    "A passing preflight is not a live simulation, physics validation, or safety result.",
]


class ConfigError(ValueError):
    """Malformed configuration or contradictory reference geometry."""


def _object(value, field):
    if not isinstance(value, dict):
        raise ConfigError(f"{field} must be an object")
    return value


def _number(value, field, *, positive=False):
    try:
        valid = (type(value) in (int, float) and math.isfinite(value)
                 and abs(value) <= 1_000_000 and (not positive or value > 0))
    except OverflowError:
        valid = False
    if not valid:
        qualifier = "positive, " if positive else ""
        raise ConfigError(f"{field} must be a {qualifier}finite number within ±1,000,000")
    return float(value)


def _angle(a, b):
    return abs((a - b + 180) % 360 - 180)


def _canonical_yaw(value, field):
    """Normalize yaw to [0, 360) decimal-exactly (fix round 8,
    Sol r8 defect 7). Float modulo made 360.1 normalize to
    0.10000000000002274 (a different digest from 0.1) and
    -1e-20 to 360.0, which revalidated to 0.0. Decimal
    arithmetic on the shortest-repr decimal string makes
    decimal-equivalent headings identical and snaps values
    within 1e-12 of the wrap to 0.0.

    Fix round 9 (Sol r9 defect 2): the snap must be a fixed
    point of the float conversion. -1.01e-12 wraps to the
    Decimal 359.99999999999899, just below the snap threshold,
    but float() rounds it to 359.999999999999, which a second
    pass snaps to 0.0 — so hashing a supplied plan and hashing
    its normalized form could differ. Iterate the
    Decimal-modulo/snap/float step until the float stops
    changing (at most a few passes; the snap only moves values
    to 0.0), which makes normalize(normalize(x)) ==
    normalize(x) by construction."""
    from decimal import Decimal

    current = _number(value, field)
    for _ in range(4):
        yaw = Decimal(str(current)) % Decimal(360)
        if yaw < 0:
            yaw += Decimal(360)
        if yaw == 0 or yaw >= Decimal(360) - Decimal("1e-12"):
            return 0.0
        result = float(yaw)
        if result == current:
            return result
        current = result
    return current


MAX_BLUEPRINT_CHARS = 160


def _blueprint(value, role):
    prefix = "vehicle" if role == "car" else "walker.pedestrian"
    if (not isinstance(value, str) or len(value) > MAX_BLUEPRINT_CHARS
            or not re.fullmatch(re.escape(prefix) + r"\.[A-Za-z0-9_.-]+", value)):
        raise ConfigError(f"{role}.blueprint must identify a {prefix}.* blueprint")
    return value


def validate_config(raw):
    """Validate OPG's +x car / +y pedestrian reference geometry without importing CARLA.

    Field sets are exact (fix round 7, D-6): unknown fields and
    "."/".." or over-long map names are rejected here so preflight
    and the plan compiler enforce one contract.
    """
    source = _object(raw, "configuration")
    if set(source) != {"map", "road", "car", "walker"}:
        raise ConfigError("configuration requires exactly map, road, car, and walker")
    name = source.get("map")
    if (not isinstance(name, str) or len(name) > 120 or name in (".", "..")
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", name)):
        raise ConfigError("map must be a short CARLA map name, not an asset path")
    geometry = _object(source.get("road"), "road")
    if set(geometry) != {"crossing_x", "center_y", "crossing_half_width", "half_width"}:
        raise ConfigError("road requires exactly crossing_x, center_y, crossing_half_width, and half_width")
    road = {key: _number(geometry.get(key), f"road.{key}", positive=key.endswith("width"))
            for key in ("crossing_x", "center_y", "crossing_half_width", "half_width")}
    config = dict(map=name, road=road)
    for role in ("car", "walker"):
        actor = _object(source.get(role), role)
        if set(actor) not in ({"blueprint", "location"}, {"blueprint", "location", "yaw"}):
            raise ConfigError(f"{role} requires blueprint and location, with optional yaw")
        coordinates = _object(actor.get("location"), f"{role}.location")
        if set(coordinates) != LOCATION_FIELDS:
            raise ConfigError(f"{role}.location requires exactly x, y, and z")
        config[role] = dict(blueprint=_blueprint(actor.get("blueprint"), role),
                            location={k: _number(coordinates[k], f"{role}.location.{k}") for k in "xyz"},
                            yaw=_canonical_yaw(actor.get("yaw", 0), f"{role}.yaw"))
    cx, cy, hw, cw = (road[k] for k in ("crossing_x", "center_y", "half_width", "crossing_half_width"))
    car = config["car"]["location"]
    walk = config["walker"]["location"]
    if car["x"] >= cx - cw:
        raise ConfigError("car must start upstream of the crossing, traveling along positive x")
    if abs(car["y"] - cy) >= hw:
        raise ConfigError("car must start inside the configured road bounds")
    if _angle(config["car"]["yaw"], 0) > HEADING_TOLERANCE_DEG:
        raise ConfigError(f"car yaw must be within {HEADING_TOLERANCE_DEG:g} degrees of +x")
    if walk["y"] >= cy - hw:
        raise ConfigError("walker must start outside the road on the negative-y side")
    if abs(walk["x"] - cx) >= cw:
        raise ConfigError("walker must start along the configured crossing stripe")
    return config


def _report(mode, checks):
    statuses = {c["status"] for c in checks}
    if "failed" in statuses:
        status = "failed"
    elif "needs_review" in statuses:
        status = "needs_review"
    else:
        status = "live_checks_passed" if mode == "live" else "offline_valid"
    return dict(schema=1, mode=mode, status=status, checks=checks, limitations=LIMITATIONS)


def _inspection(config, host, port, timeout, carla_module, record):
    if carla_module is None:
        try:
            carla_module = importlib.import_module("carla")
        except ImportError:
            record("carla_client", "failed", "Install the Python client matching the intended CARLA server.")
            return
    client = carla_module.Client(host, port)
    client.set_timeout(timeout)
    if _inspect_versions(client, record):
        _inspect_world(config, carla_module, client.get_world(), record)


def _inspect_versions(client, record):
    local_version, server_version = client.get_client_version(), client.get_server_version()
    if not isinstance(local_version, str) or not local_version.strip():
        record("version_match", "failed", "CARLA client did not report a usable version.")
        return False
    if local_version != server_version:
        record("version_match", "failed", f"Client {local_version!r} does not match server {server_version!r}.")
        return False
    record("version_match", "pass", f"Client and server report {local_version!r}.")
    return True


def _inspect_world(config, carla_module, world, record):
    map_ = world.get_map()
    map_name = map_.name.rstrip("/").split("/")[-1]
    if map_name != config["map"]:
        record("loaded_map", "failed", f"Loaded {map_name!r}; expected {config['map']!r}. No map was loaded by this check.")
        return
    record("loaded_map", "pass", f"Configured map {map_name!r} is loaded.")
    library = world.get_blueprint_library()
    for role, key in (("car_blueprint", config["car"]["blueprint"]),
                      ("walker_blueprint", config["walker"]["blueprint"]),
                      ("collision_sensor_blueprint", COLLISION_SENSOR)):
        try:
            bp = library.find(key)
        except (IndexError, KeyError, RuntimeError, ValueError):
            bp = None
        found = bp is not None and getattr(bp, "id", None) == key
        record(role, "pass" if found else "failed",
               f"Found {key!r}." if found else f"The loaded blueprint library lacks {key!r}.")
    car, walk, road = config["car"], config["walker"], config["road"]

    def driving_point(location):
        return map_.get_waypoint(carla_module.Location(**location), project_to_road=False,
                                 lane_type=carla_module.LaneType.Driving)

    car_waypoint = driving_point(car["location"])
    if car_waypoint is None:
        record("car_spawn_lane", "failed", "Car spawn is not on an exact driving-lane waypoint.")
    else:
        yaw_gap = _angle(car_waypoint.transform.rotation.yaw, car["yaw"])
        aligned = yaw_gap <= HEADING_TOLERANCE_DEG
        record("car_spawn_lane", "pass" if aligned else "failed",
               f"Configured car yaw and driving-lane yaw differ by {yaw_gap:.1f} degrees.")
        low, high = CAR_SPAWN_Z_TOLERANCE_M
        ground_z = car_waypoint.transform.location.z
        try:
            finite_ground = math.isfinite(ground_z)
        except OverflowError:
            finite_ground = False
        if not finite_ground:
            record("car_spawn_elevation", "needs_review", "Driving-lane waypoint has no finite elevation.")
        else:
            height_delta = car["location"]["z"] - ground_z
            record("car_spawn_elevation", "pass" if low <= height_delta <= high else "needs_review",
                   f"Car spawn z minus waypoint z is {height_delta:+.2f} m; "
                   f"heuristic range is [{low:g}, {high:g}] m.")
    walk_safe_start = driving_point(walk["location"]) is None
    record("walker_spawn_lane", "pass" if walk_safe_start else "failed",
           "Walker spawn is outside exact driving-lane geometry." if walk_safe_start
           else "Walker spawn is on a driving lane.")
    record("walker_ground_support", "unverified",
           "A driving-lane query cannot find a walkable surface beneath this spawn.")
    approach_location = dict(car["location"], x=road["crossing_x"])
    approach = driving_point(approach_location)
    if approach is None:
        record("crossing_lane", "failed", "The car's straight line does not meet an exact driving lane at crossing_x.")
    else:
        crossing_yaw = _angle(approach.transform.rotation.yaw, 0)
        record("crossing_lane", "pass" if crossing_yaw <= HEADING_TOLERANCE_DEG else "failed",
               f"The crossing driving lane points {crossing_yaw:.1f} degrees away from +x; no connectivity was proved.")
    _inspect_crosswalks(map_, config, approach, record)



def inspect_bound_world(raw, *, carla_module, client, world):
    """Inspect supplied handles without importing CARLA, reconnecting, or mutating."""
    checks = []

    def record(name, status, detail):
        checks.append(dict(check=name, status=status, detail=detail))

    try:
        config = validate_config(raw)
    except ConfigError as exc:
        record("config", "failed", str(exc))
        return _report("live", checks)
    record("config", "pass", "Configuration is plausible for the +x-car / +y-walker reference setup.")
    try:
        if _inspect_versions(client, record):
            _inspect_world(config, carla_module, world, record)
    except (AttributeError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
        record("carla_inspection", "failed", "Read-only inspection of the supplied CARLA handles failed.")
    return _report("live", checks)


def _crosswalk_polygons(locations):
    # CARLA emits a flattened list, repeating the first vertex after each polygon.
    polygon, polygons = [], []
    for point in locations:
        xyz = tuple(float(getattr(point, coord)) for coord in "xyz")
        if not all(math.isfinite(v) and abs(v) <= 1_000_000 for v in xyz):
            raise ValueError("invalid polygon coordinate")
        if polygon and all(math.isclose(a, b, rel_tol=0, abs_tol=1e-5)
                           for a, b in zip(xyz, polygon[0])):
            if len(polygon) < 3:
                raise ValueError("degenerate crosswalk polygon")
            polygons.append(polygon)
            polygon = []
        else:
            polygon.append(xyz)
    if polygon:
        raise ValueError("unclosed crosswalk polygon")
    return polygons


def _contains_xy(polygon, px, py):
    inside = False
    for (x1, y1, _), (x2, y2, _) in zip(polygon, polygon[1:] + polygon[:1]):
        cross = (px - x1) * (y2 - y1) - (py - y1) * (x2 - x1)
        if (abs(cross) <= 1e-7 and min(x1, x2) <= px <= max(x1, x2)
                and min(y1, y2) <= py <= max(y1, y2)):
            return True
        if (y1 > py) != (y2 > py) and px < x1 + (x2 - x1) * (py - y1) / (y2 - y1):
            inside = not inside
    return inside


def _inspect_crosswalks(map_, config, approach, record):
    try:
        polygons = _crosswalk_polygons(map_.get_crosswalks())
    except (AttributeError, OverflowError, TypeError, ValueError, RuntimeError):
        record("crosswalk_metadata", "needs_review", "No usable CARLA crosswalk polygons; inspect the crossing visually.")
        return
    if not polygons:
        record("crosswalk_metadata", "needs_review", "Map reports no crosswalk polygons; inspect the crossing visually.")
        return
    cx, cy, hw, cw = (config["road"][k] for k in
                      ("crossing_x", "center_y", "half_width", "crossing_half_width"))
    car_y = config["car"]["location"]["y"]
    walk_x = config["walker"]["location"]["x"]
    if approach is None:
        record("crosswalk_metadata", "needs_review", "Cannot check crosswalk elevation without a crossing waypoint.")
        return
    reference_z = approach.transform.location.z
    samples = [(cx, cy), (cx, car_y), (walk_x, cy - hw), (walk_x, cy + hw), (cx - cw, cy), (cx + cw, cy)]
    def reference_match(poly):
        heights = [point[2] for point in poly]
        return (min(heights) - CROSSWALK_ELEVATION_TOLERANCE_M <= reference_z <=
                max(heights) + CROSSWALK_ELEVATION_TOLERANCE_M and
                all(_contains_xy(poly, x, y) for x, y in samples))
    compatible = any(reference_match(poly) for poly in polygons)
    record("crosswalk_metadata", "pass" if compatible else "needs_review",
           "One mapped crosswalk polygon covers the sampled stripe and approach at a plausible elevation."
           if compatible else "No single mapped polygon covers all sampled crossing points at a plausible elevation.")


def _endpoint(host, port, timeout):
    if host is None:
        return
    if not isinstance(host, str) or not host or len(host) > 253:
        raise ValueError("provide a single CARLA hostname or IP address")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                            r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?", host):
            raise ValueError("provide a single CARLA hostname or IP address, not a URL or network range") from None
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    if type(timeout) not in (int, float) or not 0 < timeout <= 30:
        raise ValueError("timeout must be above 0 and at most 30 seconds")


def preflight(raw, *, host=None, port=2000, timeout=3.0, carla_module=None):
    """Return a structured report. No CARLA import or connection is made without a host."""
    checks = []
    mode = "offline" if host is None else "live"
    def record(name, status, detail):
        checks.append(dict(check=name, status=status, detail=detail))
    try:
        config = validate_config(raw)
    except ConfigError as exc:
        record("config", "failed", str(exc))
        return _report(mode, checks)
    record("config", "pass", "Configuration is plausible for the +x-car / +y-walker reference setup.")
    if host is not None:
        try:
            _endpoint(host, port, timeout)
        except ValueError as exc:
            record("endpoint", "failed", str(exc))
        else:
            try:
                _inspection(config, host, port, timeout, carla_module, record)
            except (AttributeError, OSError, OverflowError, RuntimeError, TypeError, ValueError) as exc:
                record("carla_inspection", "failed", f"Read-only CARLA inspection could not complete: {exc}")
    return _report(mode, checks)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _constant(_):
    raise ValueError("Nonstandard JSON number")


def _load_config(path):
    """Bounded strict JSON load matching carla_plan (fix round 7,
    D-6): at most 32 KiB of UTF-8, duplicate keys and nonstandard
    number constants rejected, so the preflight CLI cannot accept
    inputs the plan contract rejects. Fix round 8 (Sol r8
    defect 11): the file is opened O_NONBLOCK and must be a
    regular file by fstat, so a FIFO (with or without a writer)
    fails promptly instead of blocking the CLI on open/read."""
    import os
    import stat

    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("CARLA configuration must be a regular file")
        with os.fdopen(fd, "rb") as stream:
            fd = None
            raw = stream.read(MAX_JSON_BYTES + 1)
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("CARLA configuration exceeds 32 KiB")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                          parse_constant=_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Expected bounded UTF-8 JSON") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="candidate OPG crosswalk JSON file")
    parser.add_argument("--host", help="explicit CARLA host; omission selects offline validation")
    parser.add_argument("--port", type=int, help="CARLA server port (default: 2000 in live mode)")
    parser.add_argument("--timeout", type=float, help="CARLA RPC timeout in seconds (default: 3 in live mode)")
    args = parser.parse_args(argv)
    if args.host is None and (args.port is not None or args.timeout is not None):
        parser.error("--port and --timeout require an explicit --host")
    try:
        raw = _load_config(args.config)
    except (OSError, ValueError) as exc:
        report = _report("offline" if args.host is None else "live",
                         [dict(check="config", status="failed", detail=f"Cannot read configuration: {exc}")])
    else:
        report = preflight(raw, host=args.host,
                           port=2000 if args.port is None else args.port,
                           timeout=3.0 if args.timeout is None else args.timeout)
    print(json.dumps(report, indent=2, allow_nan=False))
    return STATUS_EXIT[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
