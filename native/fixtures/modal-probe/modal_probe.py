"""T21 Modal qualification probe for CARLA 0.9.16 (testing only).

Stage 0 (CPU): fetch + hash + extract the official CARLA 0.9.16 Linux
tarball into a Modal Volume; inventory the PythonAPI client wheels.
Stage 1 (T4 GPU): environment report (nvidia-smi, Vulkan), start the
CarlaUE4 server headless, connect the pinned Python client, load the
smallest map, spawn ego + collision sensor + RGB camera, tick 100
synchronous steps, answer Q7 (Sensor.is_listening form), survey one
+x/+y-aligned unsignalized crossing, author crosswalk.json, and run the
OPG offline/live preflight plus carla-plan/carla-prepare checks.

Every step records into a JSON result; failures are recorded verbatim,
never hidden. Run with:
  MODAL_PROFILE=realkhagendra modal run modal_probe.py::stage0
  MODAL_PROFILE=realkhagendra modal run modal_probe.py::stage1
"""

import json
import time

import modal

CARLA_URL = "https://carla-releases.s3.us-east-005.backblazeb2.com/Linux/CARLA_0.9.16.tar.gz"
VOL = "/vol"
TARBALL = f"{VOL}/CARLA_0.9.16.tar.gz"
CARLA_DIR = f"{VOL}/carla-0.9.16"

app = modal.App("opg-t21-carla-probe")
volume = modal.Volume.from_name("opg-carla-0916", create_if_missing=True)

image = (
    modal.Image.from_registry("ubuntu:22.04", add_python="3.11")
    .apt_install(
        "curl", "ca-certificates", "tar", "gzip", "aria2",
        "libvulkan1", "vulkan-tools", "mesa-vulkan-drivers",
        "libgl1", "libegl1", "libx11-6", "libxext6", "libxi6",
        "libxrandr2", "libxcursor1", "libxinerama1",
        "libpng16-16", "libjpeg-turbo8", "libtiff5",
        "libsdl2-2.0-0", "libomp5", "iproute2", "procps",
    )
    .add_local_dir("../../../opg", "/root/opg")
)


def _run(cmd, timeout=600, cwd=None):
    import subprocess

    t0 = time.time()
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=timeout, cwd=cwd)
        return {
            "cmd": cmd, "exit": p.returncode,
            "seconds": round(time.time() - t0, 2),
            "stdout": p.stdout[-6000:], "stderr": p.stderr[-3000:],
        }
    except subprocess.TimeoutExpired as e:
        return {
            "cmd": cmd, "exit": "timeout",
            "seconds": round(time.time() - t0, 2),
            "stdout": (e.stdout or b"")[-2000:] if isinstance(e.stdout, bytes) else (e.stdout or "")[-2000:],
            "stderr": f"TimeoutExpired after {timeout}s",
        }


@app.function(image=image, volumes={VOL: volume}, timeout=300, cpu=1.0, memory=2048)
def vol_ls():
    R = _run(f"ls -la {VOL} 2>&1; du -sh {VOL}/* 2>/dev/null; df -h {VOL} | tail -1")
    print(json.dumps(R, indent=2))
    return R


@app.function(image=image, volumes={VOL: volume}, timeout=1200, cpu=2.0, memory=4096)
def stage0():
    import os

    R = {"stage": 0, "steps": {}}
    R["steps"]["env"] = _run("uname -srm; python3 --version; df -h /vol | tail -1")
    if os.path.exists(TARBALL) and os.path.getsize(TARBALL) > 8_000_000_000:
        R["steps"]["download"] = {"skipped": "tarball already on volume",
                                  "bytes": os.path.getsize(TARBALL)}
    else:
        # Append-resume the persisted partial (7.0 GB survived the first
        # attempt's timeout); commit immediately so a later timeout cannot
        # lose fetched bytes. aria2 remains the fallback for a cold volume.
        R["steps"]["download"] = _run(
            f"curl -L --retry 5 --retry-delay 5 -C - -o {TARBALL} {CARLA_URL} "
            f"&& ls -l {TARBALL}",
            timeout=1150)
        volume.commit()
        R["steps"]["download"]["volume_committed"] = True
    R["steps"]["sha256"] = _run(f"sha256sum {TARBALL}", timeout=600)
    volume.commit()
    if not os.path.exists(f"{CARLA_DIR}/CarlaUE4.sh"):
        R["steps"]["extract"] = _run(
            f"mkdir -p {CARLA_DIR} && tar -xzf {TARBALL} -C {CARLA_DIR} && ls {CARLA_DIR}",
            timeout=1100)
    else:
        R["steps"]["extract"] = {"skipped": "already extracted"}
    R["steps"]["wheels"] = _run(
        f"ls -l {CARLA_DIR}/PythonAPI/carla/dist/ 2>/dev/null; "
        f"sha256sum {CARLA_DIR}/PythonAPI/carla/dist/*.whl 2>/dev/null | head")
    R["steps"]["maps"] = _run(
        f"ls {CARLA_DIR}/CarlaUE4/Content/Carla/Maps/ 2>/dev/null | head -30; "
        f"du -sh {CARLA_DIR}")
    volume.commit()
    print(json.dumps(R, indent=2))
    return R


@app.function(image=image, volumes={VOL: volume}, timeout=1200, gpu="T4",
              cpu=4.0, memory=16384)
def stage1():
    import os
    import socket
    import subprocess
    import sys

    R = {"stage": 1, "steps": {}, "timings": {}}
    t_all = time.time()

    R["steps"]["env"] = _run(
        "uname -srm; python3 --version; echo ---; nvidia-smi; echo ---; "
        "ls /usr/share/vulkan/icd.d/ 2>/dev/null; echo ---; "
        "vulkaninfo --summary 2>&1 | head -40")
    # Locate the NVIDIA Vulkan ICD / GLX driver mounted by the platform.
    R["steps"]["nvidia_vulkan_discovery"] = _run(
        "ls /dev/nvidia* 2>&1; echo ---; "
        "find /usr /opt -name '*nvidia*icd*.json' -o -name 'libGLX_nvidia.so*' "
        "-o -name 'libnvidia-glcore.so*' 2>/dev/null | head; echo ---; "
        "ldconfig -p 2>/dev/null | grep -i nvidia | head; echo ---; "
        "ls /usr/local/nvidia 2>&1 | head")
    icd = None
    disc = R["steps"]["nvidia_vulkan_discovery"]["stdout"]
    for line in disc.splitlines():
        line = line.strip()
        if line.endswith(".json") and "nvidia" in line.lower():
            icd = line
            break
    if icd is None and "libGLX_nvidia" in disc:
        # Register the standard NVIDIA ICD descriptor ourselves.
        _run("mkdir -p /tmp/vkicd && printf '%s' "
             "'{\"file_format_version\":\"1.0.0\",\"ICD\":"
             "{\"library_path\":\"libGLX_nvidia.so.0\",\"api_version\":\"1.3.0\"}}' "
             "> /tmp/vkicd/nvidia_icd.json && cat /tmp/vkicd/nvidia_icd.json")
        icd = "/tmp/vkicd/nvidia_icd.json"
    R["nvidia_icd"] = icd
    if icd:
        R["steps"]["vulkan_with_nvidia_icd"] = _run(
            f"VK_ICD_FILENAMES={icd} vulkaninfo --summary 2>&1 | "
            "grep -E 'deviceName|driverName|apiVersion|deviceType|GPU[0-9]' | head -20")
    R["steps"]["carla_tree"] = _run(
        f"ls {CARLA_DIR} | head; test -x {CARLA_DIR}/CarlaUE4.sh && echo server_script_ok")

    # Install pinned client from the tarball wheel (provenance), PyPI fallback.
    inst = _run(
        f"WHL=$(ls {CARLA_DIR}/PythonAPI/carla/dist/carla-0.9.16-cp311-*.whl 2>/dev/null | head -1); "
        f"if [ -n \"$WHL\" ]; then echo \"wheel=$WHL\"; sha256sum \"$WHL\"; "
        f"python3 -m pip install -q \"$WHL\"; else echo no_cp311_wheel; "
        f"python3 -m pip install -q carla==0.9.16; fi; "
        f"python3 -c \"import carla; print('carla import ok')\"",
        timeout=600)
    R["steps"]["client_install"] = inst

    # Start server headless as a non-root user (UE4 refuses root). The
    # Modal Volume FS denies non-root access entirely (attempts 1-2:
    # exec/chmod Permission denied even for uid-1000-owned files), so the
    # tree is copied to container-local disk first, as on a real host.
    local_dir = "/tmp/carla-local"
    # Extract straight from the tarball (one sequential Volume read);
    # per-file cp -a from the Volume timed out at 900 s (attempt 4).
    R["steps"]["local_copy"] = _run(
        "df -h /tmp | tail -1; "
        f"mkdir -p {local_dir} && tar -xzf {TARBALL} -C {local_dir} "
        "CarlaUE4 Engine CarlaUE4.sh VERSION && "
        f"ls {local_dir} && du -sh {local_dir}",
        timeout=1000)
    R["steps"]["nonroot_setup"] = _run(
        "id carla 2>/dev/null || useradd -m -s /bin/bash carla; "
        f"mkdir -p {local_dir}/CarlaUE4/Saved {local_dir}/Engine/DerivedDataCache /tmp/xdg; "
        f"chown -R carla:carla {local_dir} /tmp/xdg /home/carla; "
        "chmod 700 /tmp/xdg; id carla; "
        f"runuser -u carla -- test -x {local_dir}/CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping "
        "&& echo carla_can_exec_binary",
        timeout=900)
    log_path = "/tmp/carla_server.log"
    log_f = open(log_path, "w")
    os.chmod(log_path, 0o666)
    env = dict(os.environ, HOME="/home/carla", XDG_RUNTIME_DIR="/tmp/xdg")
    if R.get("nvidia_icd"):
        env["VK_ICD_FILENAMES"] = R["nvidia_icd"]
    t0 = time.time()
    proc = subprocess.Popen(
        ["runuser", "-u", "carla", "--", "./CarlaUE4.sh", "-RenderOffScreen",
         "-nosound", "-carla-rpc-port=2000", "-quality-level=Low"],
        cwd=local_dir, stdout=log_f, stderr=subprocess.STDOUT, env=env)
    R["server_pid"] = proc.pid
    port_open = False
    while time.time() - t0 < 300:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", 2000), timeout=2):
                port_open = True
                break
        except OSError:
            time.sleep(5)
    R["timings"]["server_port_wait_s"] = round(time.time() - t0, 1)
    R["server_port_open"] = port_open
    R["server_alive"] = proc.poll() is None
    # Port evidence via /proc/net/tcp (netlink/ss unavailable under gVisor):
    # 2000 = 0x07D0, 2001 = 0x07D1; state 0A = LISTEN.
    R["steps"]["ports"] = _run(
        "grep -E ':(07D0|07D1) ' /proc/net/tcp /proc/net/tcp6 2>/dev/null; "
        "python3 -c \"import socket; "
        "[print(p, end=': ') or print(socket.create_connection(('127.0.0.1',p),timeout=2) and 'open') "
        "if True else None for p in (2000,2001)]\" 2>&1 | head -5")

    if port_open:
        try:
            R["probe"] = _probe_client(R)
        except Exception as e:  # record, never hide
            import traceback

            R["probe_error"] = f"{type(e).__name__}: {e}"
            R["probe_traceback"] = traceback.format_exc()[-4000:]

    # Shutdown: graceful SIGINT first (Q10 evidence), then terminate.
    import signal as _signal

    try:
        proc.send_signal(_signal.SIGINT)
        proc.wait(timeout=30)
        R["shutdown"] = "sigint_clean"
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=30)
            R["shutdown"] = "terminate_after_sigint_timeout"
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            R["shutdown"] = "kill_after_terminate_timeout"
    log_f.close()
    R["steps"]["server_log_tail"] = _run(f"tail -60 {log_path}")
    R["timings"]["total_s"] = round(time.time() - t_all, 1)
    print(json.dumps(R, indent=2, default=str))
    return R


def _probe_client(R):
    import hashlib
    import inspect
    import math
    import os
    import queue
    import subprocess
    import time

    import carla

    P = {"steps": {}}
    R["probe"] = P
    client = carla.Client("127.0.0.1", 2000)
    client.set_timeout(60.0)
    P["client_version"] = client.get_client_version()
    P["server_version"] = client.get_server_version()
    P["version_match"] = P["client_version"] == P["server_version"]

    t0 = time.time()
    world = client.load_world("Town01")
    P["timings"] = {"load_world_s": round(time.time() - t0, 2)}
    cmap = world.get_map()
    P["map_name_raw"] = cmap.name
    P["map_short"] = cmap.name.split("/")[-1]
    try:
        xodr = cmap.to_opendrive()
        P["opendrive_sha256"] = hashlib.sha256(xodr.encode()).hexdigest()
        P["opendrive_bytes"] = len(xodr.encode())
    except Exception as e:
        P["opendrive_error"] = f"{type(e).__name__}: {e}"
    P["spawn_point_count"] = len(cmap.get_spawn_points())
    bps = world.get_blueprint_library()
    veh_bps = [b.id for b in bps.filter("vehicle.*")]
    walk_bps = [b.id for b in bps.filter("walker.pedestrian.*")]
    P["vehicle_blueprints"] = veh_bps[:12]
    P["walker_blueprints"] = walk_bps[:8]
    P["collision_bp"] = bps.find("sensor.other.collision").id
    P["camera_bp"] = bps.find("sensor.camera.rgb").id

    # Synchronous session: ego + collision sensor + small RGB camera.
    settings = world.get_settings()
    P["settings_before"] = {
        "synchronous_mode": settings.synchronous_mode,
        "fixed_delta_seconds": settings.fixed_delta_seconds,
    }
    settings.synchronous_mode = True
    settings.fixed_delta_seconds = 0.05
    world.apply_settings(settings)

    spawn_pts = cmap.get_spawn_points()
    ego_bp = bps.find("vehicle.tesla.model3") if "vehicle.tesla.model3" in veh_bps else bps.filter("vehicle.*")[0]
    ego_bp.set_attribute("role_name", "hero")
    ego = None
    for sp in spawn_pts:
        ego = world.try_spawn_actor(ego_bp, sp)
        if ego is not None:
            P["ego_spawn"] = {"x": sp.location.x, "y": sp.location.y, "z": sp.location.z,
                              "yaw": sp.rotation.yaw}
            break
    P["ego_blueprint"] = ego_bp.id
    P["ego_spawned"] = ego is not None

    col_events, cam_frames = queue.Queue(), queue.Queue()
    col_sensor = cam_sensor = None
    if ego is not None:
        col_sensor = world.spawn_actor(
            bps.find("sensor.other.collision"), carla.Transform(), attach_to=ego)
        col_sensor.listen(lambda ev: col_events.put(ev.frame))
        cam_bp = bps.find("sensor.camera.rgb")
        cam_bp.set_attribute("image_size_x", "320")
        cam_bp.set_attribute("image_size_y", "240")
        cam_bp.set_attribute("sensor_tick", "0.05")
        cam_sensor = world.spawn_actor(
            cam_bp, carla.Transform(carla.Location(x=1.5, z=2.4)), attach_to=ego)
        cam_sensor.listen(lambda img: cam_frames.put((img.frame, img.width, img.height)))

    # Q7: Sensor.is_listening form on the real 0.9.16 client.
    if col_sensor is not None:
        static = inspect.getattr_static(col_sensor, "is_listening", None)
        live = col_sensor.is_listening
        P["q7_is_listening"] = {
            "descriptor_type": type(static).__name__ if static is not None else None,
            "live_type": type(live).__name__,
            "live_callable": callable(live),
            "live_value": live() if callable(live) else live,
            "property_style_read_truthy": bool(live),
        }

    # 100 synchronous ticks at the OPG cadence.
    n_ticks = 100
    t0 = time.time()
    frames = []
    for _ in range(n_ticks):
        if ego is not None:
            ego.apply_control(carla.VehicleControl(throttle=0.3))
        frames.append(world.tick())
    wall = time.time() - t0
    P["ticks"] = {
        "n": n_ticks, "wall_s": round(wall, 2),
        "hz": round(n_ticks / wall, 2),
        "frames_sequential": frames == list(range(frames[0], frames[0] + n_ticks)),
        "first_frame": frames[0], "last_frame": frames[-1],
    }
    time.sleep(1.0)
    P["camera_frames_received"] = cam_frames.qsize()
    if not cam_frames.empty():
        P["camera_frame_sample"] = cam_frames.get()
    P["collision_events_received"] = col_events.qsize()
    if ego is not None:
        tf = ego.get_transform()
        P["ego_after_ticks"] = {"x": tf.location.x, "y": tf.location.y, "z": tf.location.z,
                                "yaw": tf.rotation.yaw}

    # Destroy tick-test actors before any map reload: load_world destroys
    # actors server-side, and destroying stale handles afterwards timed
    # out and crashed the server in attempt 6 (Signal 11).
    for s in (cam_sensor, col_sensor):
        if s is not None:
            try:
                s.stop()
            except Exception:
                pass
            try:
                s.destroy()
            except Exception as e:
                P.setdefault("cleanup_errors", []).append(f"sensor destroy: {e}")
    if ego is not None:
        try:
            ego.destroy()
        except Exception as e:
            P.setdefault("cleanup_errors", []).append(f"ego destroy: {e}")
    cam_sensor = col_sensor = ego = None
    world.tick()

    # --- Survey: find a +x-road / +y-walker unsignalized crossing. ---
    # get_crosswalks() returns 0 polygons on Town01_Opt, Town01 and Town02
    # in 0.9.16 (attempts 5-7), and repeated load_world wedges the server,
    # so this survey derives the crossing from junction road geometry on
    # the single loaded map and records the method plainly.
    P["survey"] = _survey_junction(world, cmap, bps, P["map_short"])
    # OPG preflight / plan / prepare against the surveyed config.
    if P["survey"].get("crosswalk_config"):
        cfg = P["survey"]["crosswalk_config"]
        with open("/tmp/crosswalk.json", "w") as f:
            json.dump(cfg, f, indent=2)
        P["crosswalk_sha256"] = hashlib.sha256(
            json.dumps(cfg, sort_keys=True).encode()).hexdigest()
        env = dict(os.environ, PYTHONPATH="/root")
        for name, cmd in [
            ("preflight_offline", "python3 -m opg.carla_preflight /tmp/crosswalk.json"),
            ("preflight_live", "python3 -m opg.carla_preflight /tmp/crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3"),
        ]:
            p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                               timeout=120, env=env)
            P["steps"][name] = {"exit": p.returncode, "stdout": p.stdout[-4000:],
                                "stderr": p.stderr[-1500:]}
        road = cfg["road"]
        car_goal = road["crossing_x"] + road["crossing_half_width"] + 10
        walk_goal = road["center_y"] + road["half_width"] + 5
        p = subprocess.run(
            f"python3 -m opg carla-plan /tmp/crosswalk.json --car-goal-x {car_goal} "
            f"--walker-goal-y {walk_goal} --ticks 120 --timeout 30",
            shell=True, capture_output=True, text=True, timeout=120, env=env)
        P["steps"]["carla_plan"] = {"exit": p.returncode, "stdout": p.stdout[-4000:],
                                    "stderr": p.stderr[-1500:]}
        if p.returncode == 0:
            with open("/tmp/episode-plan.json", "w") as f:
                f.write(p.stdout)
            try:
                plan = json.loads(p.stdout)
                canon = json.dumps(plan, sort_keys=True, separators=(",", ":"))
                P["plan_digest"] = hashlib.sha256(canon.encode()).hexdigest()
            except Exception as e:
                P["plan_digest_error"] = str(e)
            p2 = subprocess.run(
                "python3 -m opg carla-prepare /tmp/episode-plan.json --inspect-local --port 2000 --timeout 3",
                shell=True, capture_output=True, text=True, timeout=120, env=env)
            P["steps"]["carla_prepare_inspect"] = {
                "exit": p2.returncode, "stdout": p2.stdout[-4000:],
                "stderr": p2.stderr[-1500:]}

    # Cleanup: settings restore + verify (actors destroyed earlier).
    settings.synchronous_mode = False
    settings.fixed_delta_seconds = None
    try:
        world.apply_settings(settings)
    except Exception as e:
        P.setdefault("cleanup_errors", []).append(f"settings restore: {e}")
    after = world.get_settings()
    P["settings_restored"] = {
        "synchronous_mode": after.synchronous_mode,
        "fixed_delta_seconds": after.fixed_delta_seconds,
    }
    world.tick()
    return P


def _survey(world, cmap, bps, map_short):
    import math

    import carla

    S = {"candidates_examined": 0}
    try:
        polys = cmap.get_crosswalks()
    except Exception as e:
        S["crosswalks_error"] = f"{type(e).__name__}: {e}"
        return S
    S["crosswalk_polygon_count"] = len(polys)

    def yaw_close(yaw, target, tol=20.0):
        d = abs((yaw - target + 180.0) % 360.0 - 180.0)
        return d <= tol

    chosen = None
    for poly in polys:
        if not poly:
            continue
        xs = [p.x for p in poly]
        ys = [p.y for p in poly]
        zs = [p.z for p in poly]
        cx, cy, cz = sum(xs) / len(xs), sum(ys) / len(ys), sum(zs) / len(zs)
        S["candidates_examined"] += 1
        wp = cmap.get_waypoint(carla.Location(x=cx, y=cy, z=cz),
                               project_to_road=True,
                               lane_type=carla.LaneType.Driving)
        if wp is None:
            continue
        yaw = wp.transform.rotation.yaw
        # OPG projection: car approaches along +x (lane yaw ~ 0).
        if not yaw_close(yaw, 0.0):
            continue
        # Car spawn: 12 m back along the lane from the crossing centre.
        prev = wp.previous(12.0)
        if not prev:
            continue
        car_wp = prev[0]
        if not yaw_close(car_wp.transform.rotation.yaw, 0.0):
            continue
        half_x = max((max(xs) - min(xs)) / 2.0, 0.5)
        half_y = max((max(ys) - min(ys)) / 2.0, 0.5)
        # Walker spawn: south of the road edge, inside stripe x-bounds.
        walker_y = min(ys) - 2.0
        walker_loc = carla.Location(x=cx, y=walker_y, z=cz + 0.5)
        on_road = cmap.get_waypoint(walker_loc, project_to_road=False,
                                    lane_type=carla.LaneType.Driving)
        if on_road is not None:
            continue
        chosen = {
            "centroid": {"x": cx, "y": cy, "z": cz},
            "polygon_x_range": [min(xs), max(xs)],
            "polygon_y_range": [min(ys), max(ys)],
            "polygon_z_range": [min(zs), max(zs)],
            "lane_yaw_deg": yaw,
            "car_waypoint": {
                "x": car_wp.transform.location.x, "y": car_wp.transform.location.y,
                "z": car_wp.transform.location.z,
                "yaw": car_wp.transform.rotation.yaw,
                "road_id": car_wp.road_id, "lane_id": car_wp.lane_id,
            },
            "walker_candidate": {"x": cx, "y": walker_y, "z": cz + 0.5},
            "crossing_half_width": half_x, "half_width": half_y,
        }
        break

    if chosen is None:
        S["chosen"] = None
        S["note"] = "no +x-aligned crossing with off-road walker approach found"
        return S
    S["chosen"] = chosen

    # Spawn-clearance + ground confirmation (separate from metadata).
    car_tf = carla.Transform(
        carla.Location(x=chosen["car_waypoint"]["x"], y=chosen["car_waypoint"]["y"],
                       z=chosen["car_waypoint"]["z"] + 0.5),
        carla.Rotation(yaw=chosen["car_waypoint"]["yaw"]))
    car_actor = world.try_spawn_actor(bps.filter("vehicle.*")[0], car_tf)
    S["car_spawn_clear"] = car_actor is not None
    walk_tf = carla.Transform(
        carla.Location(x=chosen["walker_candidate"]["x"],
                       y=chosen["walker_candidate"]["y"],
                       z=chosen["walker_candidate"]["z"]),
        carla.Rotation(yaw=90.0))
    walk_actor = world.try_spawn_actor(bps.filter("walker.pedestrian.*")[0], walk_tf)
    S["walker_spawn_clear"] = walk_actor is not None
    if walk_actor is not None:
        for _ in range(5):
            world.tick()
        wtf = walk_actor.get_transform()
        S["walker_ground_transform"] = {
            "x": wtf.location.x, "y": wtf.location.y, "z": wtf.location.z,
            "pitch": wtf.rotation.pitch, "roll": wtf.rotation.roll,
            "yaw": wtf.rotation.yaw,
        }
    if car_actor is not None:
        ctf = car_actor.get_transform()
        S["car_ground_transform"] = {
            "x": ctf.location.x, "y": ctf.location.y, "z": ctf.location.z,
            "pitch": ctf.rotation.pitch, "roll": ctf.rotation.roll,
            "yaw": ctf.rotation.yaw,
        }
        car_actor.destroy()
    if walk_actor is not None:
        walk_actor.destroy()

    S["crosswalk_config"] = {
        "map": map_short,
        "road": {
            "crossing_x": chosen["centroid"]["x"],
            "center_y": chosen["centroid"]["y"],
            "crossing_half_width": chosen["crossing_half_width"],
            "half_width": chosen["half_width"],
        },
        "car": {
            "blueprint": bps.filter("vehicle.*")[0].id,
            "location": {"x": chosen["car_waypoint"]["x"],
                         "y": chosen["car_waypoint"]["y"],
                         "z": chosen["car_waypoint"]["z"]},
            "yaw": chosen["car_waypoint"]["yaw"],
        },
        "walker": {
            "blueprint": bps.filter("walker.pedestrian.*")[0].id,
            "location": {"x": chosen["walker_candidate"]["x"],
                         "y": chosen["walker_candidate"]["y"],
                         "z": chosen["walker_ground_transform"]["z"]
                         if S.get("walker_ground_transform") else chosen["walker_candidate"]["z"]},
            "yaw": 90.0,
        },
    }
    return S


@app.function(image=image, volumes={VOL: volume}, timeout=1200, cpu=2.0, memory=4096)
def prep_permissions():
    """One-time: hand the CARLA tree to uid 1000 so the non-root server
    user (UE4 refuses root) can execute it from the Volume."""
    R = {"steps": {}}
    R["steps"]["chown"] = _run(
        f"chown -R 1000:1000 {CARLA_DIR} && "
        f"chmod 755 {CARLA_DIR}/CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping && "
        f"ls -l {CARLA_DIR}/CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping",
        timeout=1100)
    volume.commit()
    print(json.dumps(R, indent=2))
    return R


@app.local_entrypoint()
def prep_main():
    print(json.dumps(prep_permissions.remote(), indent=2, default=str))


@app.local_entrypoint()
def stage0_main():
    print(json.dumps(stage0.remote(), indent=2, default=str))


@app.local_entrypoint()
def stage1_main():
    print(json.dumps(stage1.remote(), indent=2, default=str))


def _survey_junction(world, cmap, bps, map_short):
    """Derive one unsignalized crossing from junction geometry.

    Town01's OpenDRIVE carries no crosswalk polygons in 0.9.16
    (get_crosswalks() == []), so the stripe is placed at a junction
    entry on a +x-aligned approach lane and every dimension is measured
    from waypoints, not assumed. The OPG preflight crosswalk-metadata
    check will disposition this honestly as unmapped.
    """
    import math

    import carla

    S = {"method": "junction-derived (no OpenDRIVE crosswalk polygons on this map)"}
    try:
        S["crosswalk_polygon_count"] = len(cmap.get_crosswalks())
    except Exception as e:
        S["crosswalks_error"] = f"{type(e).__name__}: {e}"

    def yaw_close(yaw, target=0.0, tol=20.0):
        return abs((yaw - target + 180.0) % 360.0 - 180.0) <= tol

    wps = cmap.generate_waypoints(2.0)
    S["waypoints_generated"] = len(wps)
    approaches = []
    for wp in wps:
        if wp.is_junction or not yaw_close(wp.transform.rotation.yaw):
            continue
        nxt = wp.next(2.0)
        if nxt and nxt[0].is_junction:
            approaches.append(wp)
    S["plus_x_junction_approaches"] = len(approaches)
    if not approaches:
        S["chosen"] = None
        S["note"] = "no +x-aligned junction approach found"
        return S

    # Prefer an approach with a long straight run-up (car spawn 12 m back
    # must stay on the same +x lane, outside the junction).
    chosen = None
    for wp in approaches:
        prev = wp.previous(12.0)
        if not prev:
            continue
        car_wp = prev[0]
        if car_wp.is_junction or not yaw_close(car_wp.transform.rotation.yaw):
            continue
        entry = wp.next(2.0)[0]
        # Stripe centre: 1.5 m inside the junction entry along +x.
        crossing_x = entry.transform.location.x + 1.5
        yc = wp.transform.location.y
        # Measure road y-extent at the crossing by scanning for driving
        # lanes across y (exact lookups, no projection).
        ys = []
        y = yc - 20.0
        while y <= yc + 20.0:
            hit = cmap.get_waypoint(
                carla.Location(x=crossing_x, y=y, z=wp.transform.location.z),
                project_to_road=False, lane_type=carla.LaneType.Driving)
            if hit is not None:
                ys.append(y)
            y += 0.5
        if not ys:
            continue
        y_min, y_max = min(ys), max(ys)
        center_y = (y_min + y_max) / 2.0
        half_width = (y_max - y_min) / 2.0
        walker_y = y_min - 2.0
        walker_loc = carla.Location(x=crossing_x, y=walker_y,
                                    z=wp.transform.location.z + 0.5)
        if cmap.get_waypoint(walker_loc, project_to_road=False,
                             lane_type=carla.LaneType.Driving) is not None:
            continue
        chosen = {
            "junction_id": entry.junction_id,
            "entry_waypoint": {"x": entry.transform.location.x,
                               "y": entry.transform.location.y,
                               "z": entry.transform.location.z,
                               "yaw": entry.transform.rotation.yaw,
                               "road_id": entry.road_id, "lane_id": entry.lane_id},
            "approach_waypoint": {"x": wp.transform.location.x,
                                  "y": wp.transform.location.y,
                                  "z": wp.transform.location.z,
                                  "yaw": wp.transform.rotation.yaw,
                                  "road_id": wp.road_id, "lane_id": wp.lane_id,
                                  "lane_width": wp.lane_width},
            "car_waypoint": {"x": car_wp.transform.location.x,
                             "y": car_wp.transform.location.y,
                             "z": car_wp.transform.location.z,
                             "yaw": car_wp.transform.rotation.yaw,
                             "road_id": car_wp.road_id, "lane_id": car_wp.lane_id},
            "crossing_x": crossing_x, "center_y": center_y,
            "road_y_range": [y_min, y_max], "half_width": half_width,
            "crossing_half_width": 1.5,
            "walker_candidate": {"x": crossing_x, "y": walker_y,
                                 "z": wp.transform.location.z + 0.5},
        }
        break
    if chosen is None:
        S["chosen"] = None
        S["note"] = "no approach satisfied run-up/road-extent/walker checks"
        return S
    S["chosen"] = chosen

    car_tf = carla.Transform(
        carla.Location(x=chosen["car_waypoint"]["x"], y=chosen["car_waypoint"]["y"],
                       z=chosen["car_waypoint"]["z"] + 0.5),
        carla.Rotation(yaw=chosen["car_waypoint"]["yaw"]))
    car_actor = world.try_spawn_actor(bps.filter("vehicle.*")[0], car_tf)
    S["car_spawn_clear"] = car_actor is not None
    walk_tf = carla.Transform(
        carla.Location(x=chosen["walker_candidate"]["x"],
                       y=chosen["walker_candidate"]["y"],
                       z=chosen["walker_candidate"]["z"]),
        carla.Rotation(yaw=90.0))
    walk_actor = world.try_spawn_actor(bps.filter("walker.pedestrian.*")[0], walk_tf)
    S["walker_spawn_clear"] = walk_actor is not None
    for _ in range(5):
        world.tick()
    if walk_actor is not None:
        wtf = walk_actor.get_transform()
        S["walker_ground_transform"] = {
            "x": wtf.location.x, "y": wtf.location.y, "z": wtf.location.z,
            "pitch": wtf.rotation.pitch, "roll": wtf.rotation.roll,
            "yaw": wtf.rotation.yaw}
    if car_actor is not None:
        ctf = car_actor.get_transform()
        S["car_ground_transform"] = {
            "x": ctf.location.x, "y": ctf.location.y, "z": ctf.location.z,
            "pitch": ctf.rotation.pitch, "roll": ctf.rotation.roll,
            "yaw": ctf.rotation.yaw}
        car_actor.destroy()
    if walk_actor is not None:
        walk_actor.destroy()

    S["crosswalk_config"] = {
        "map": map_short,
        "road": {"crossing_x": chosen["crossing_x"],
                 "center_y": chosen["center_y"],
                 "crossing_half_width": chosen["crossing_half_width"],
                 "half_width": chosen["half_width"]},
        "car": {"blueprint": bps.filter("vehicle.*")[0].id,
                "location": {"x": chosen["car_waypoint"]["x"],
                             "y": chosen["car_waypoint"]["y"],
                             "z": chosen["car_waypoint"]["z"]},
                "yaw": chosen["car_waypoint"]["yaw"]},
        "walker": {"blueprint": bps.filter("walker.pedestrian.*")[0].id,
                   "location": {"x": chosen["walker_candidate"]["x"],
                                "y": chosen["walker_candidate"]["y"],
                                "z": S["walker_ground_transform"]["z"]
                                if S.get("walker_ground_transform")
                                else chosen["walker_candidate"]["z"]},
                   "yaw": 90.0},
    }
    return S
