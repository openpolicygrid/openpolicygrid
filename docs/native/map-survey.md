# T21 · Native-map crossing survey and Modal qualification evidence

**Status: surveyed on a Modal test host; NOT a dedicated-host qualification.**
The owner designated Modal GPU as the T21–T28 test host on 2026-12-09. This
document records (a) one surveyed unsignalized crossing on Town01 with
spawn-clearance and ground evidence gathered separately from metadata, and
(b) the T02 Q1–Q12 checklist dispositioned against what actually ran. Modal
containers are ephemeral and shared-tenancy: this evidence qualifies Modal
as a *testing* host for native desk/smoke work. It does not satisfy the
authorized-dedicated-host requirement for T24's qualification receipt or
for T25–T28 native claims.

- Base revision: `eef1df4` (integration head at claim), branch `work/T21-card`.
- Probe code: `native/fixtures/modal-probe/modal_probe.py` (staged; every
  step records into JSON; failures recorded verbatim).
- Modal runs (profile `realkhagendra`): Stage 0 fetch
  `ap-pcOIg5zfD2uzbQxCYXfQrz`; GPU attempts `ap-AwbNWuV3LNlNyiOdsNpOD5`
  (root refusal), `ap-6HdQzkGmr54oVrzeHNJ9ny` + `ap-wxb1ISQaxLV6To4zNmPCHE`
  (Volume non-root denial), `ap-DbxSEbVn09fLhPAofAsmBU` (copy timeout),
  `ap-XeLkuR2Of45B4JnoCJCnsj` (first full session, Town01_Opt),
  `ap-ca3Ff6BHzv8WMTnB7UVtUn` (server segfault on stale-actor destroy),
  `ap-nNAHZHn7UOLFAuC2F7n0oJ` (Town03 load wedge),
  `ap-gsmvdnsKbXlCMWsxbx38m1` (probe bug, no server fault),
  `ap-5BIygpPv2lKL2P0JRaSuWd` (final: survey + preflight + plan + prepare).
- Billing (hard guard): metered **27.93 → 28.63** (probe spend **$0.70**,
  cap $1.50), billed **$0.00** before and after every run. Cheapest GPU
  first: Tesla T4 throughout; no A10G escalation was needed.

## 1. Host and build fingerprint (Q2–Q4)

| Item | Observed |
| --- | --- |
| Container OS | Ubuntu 22.04 userland, Linux 4.19.0-gvisor x86_64 (gVisor sandbox, not a workstation kernel) |
| GPU | Tesla T4, 15,360 MiB VRAM, driver 620.70.06, CUDA UMD 13.5 (`nvidia-smi`) |
| Vulkan | Loader 1.3.204; platform ships no NVIDIA ICD registration — probe registered `libGLX_nvidia.so.0` via `VK_ICD_FILENAMES`; `vulkaninfo` then reports GPU0 Tesla T4, `PHYSICAL_DEVICE_TYPE_DISCRETE_GPU`, NVIDIA driver, API 1.4.357 |
| Server package | `CARLA_0.9.16.tar.gz`, 8,346,095,504 bytes, SHA-256 `09e3ebb28df17962f0c997e66f4b914ad5ea6f1d6a6dbbf13c9f87eb38346d57`, from the official release URL (HEAD-verified 200 before download) |
| Client | Tarball wheel `carla-0.9.16-cp311-cp311-manylinux_2_31_x86_64.whl`, SHA-256 `ace4724791470bf8f8d8a504043acea33c00ba80f209b4cd552a7cdd1f22322c`; Python 3.11.17 (inside the 3.10–3.12 intersection) |
| Versions | Client `0.9.16`, server `0.9.16`, `version_match` pass |
| Storage choice | Tarball + extracted tree cached on Modal Volume `opg-carla-0916`; each GPU run extracts to container-local disk (154 s) because the Volume FS denies non-root access and UE4 refuses root |

## 2. Server session evidence (Q5, Stage 1/2)

- Launch: `./CarlaUE4.sh -RenderOffScreen -nosound -carla-rpc-port=2000
  -quality-level=Low` as non-root user `carla` from container-local disk.
  RPC port open **10.0 s** after launch in every successful attempt.
- Ports: `/proc/net/tcp` shows `2000` and `2001` in LISTEN (`0A`) bound to
  `0.0.0.0` inside the container; socket connects to `127.0.0.1:2000`
  succeed. No Modal port forwarding was configured, so the server was not
  reachable off-container — but the server itself does not bind loopback
  only. **A dedicated host must still enforce loopback-only publishing;
  Q5's exposure criterion is met by platform isolation here, not by the
  server's bind address.**
- World: `load_world("Town01")` in 14.56 s (Town01_Opt: 14.11 s in the
  earlier session). Map `Carla/Maps/Town01`, OpenDRIVE SHA-256
  `97a7f6ac67812567e5c8ee0599cd823b23f80f30f3f97c502212e38b72e2b709`
  (973,108 bytes), 255 spawn points.
- Synchronous session at the OPG cadence (`fixed_delta_seconds=0.05`):
  ego `vehicle.tesla.model3` spawned, `sensor.other.collision` + 320×240
  `sensor.camera.rgb` attached; **100 ticks in 1.80 s = 55.48 Hz** on
  Town01 (74.13 Hz on Town01_Opt), frames strictly sequential (36–135),
  **99 camera frames received** (Vulkan rendering path live), 0 collision
  events (no contact occurred; completeness not established). Both rates
  clear the 20 Hz OPG target on a T4 at Low quality — a feasibility data
  point, not a T35 native pacing claim.
- Settings: synchronous mode applied, then restored and re-read verified
  (`synchronous_mode=false`, `fixed_delta_seconds=null`) after the session.
- Shutdown: SIGINT exited cleanly in two attempts; in the final run SIGINT
  did not stop the server within 30 s and terminate was required
  (`terminate_after_sigint_timeout`). Graceful Ctrl+C shutdown (Q10) is
  therefore **not reliably established** on this host.
- Stability boundary: a single `load_world` + session is stable; repeated
  `load_world` calls wedge or crash the server (Signal 11 after destroying
  stale post-reload actor handles; 60 s load timeout on the third map).
  Native runners must treat map reloads as a fresh-server operation until
  a dedicated host proves otherwise.

## 3. Q7 answered: `Sensor.is_listening` is a method in 0.9.16

Introspected on the real client against a listening collision sensor:

```
descriptor_type = function        (inspect.getattr_static)
live_type       = method          (callable)
live_value      = True            (is_listening())
property-style read truthy = True (bound method object)
```

`opg/carla_engine.py:185` reads `sensor.is_listening` as a property during
cleanup. On the real 0.9.16 client that read returns a bound method —
always truthy — so cleanup takes the "still listening" branch even for a
stopped sensor. The desk-flagged drift risk in T02 §2.2 is **confirmed
real**. The fix (call `sensor.is_listening()`) is an adapter change outside
T21's write scope; it is filed here for the T24/adapter owner and must land
before any native session claims cleanup correctness. The probe exercised
`apply_control` directly; the `carla.command` batch path used by the OPG
engine was **not** exercised against the real server (T24 scope).

## 4. Crossing survey (Q6)

Town01's OpenDRIVE carries **no crosswalk polygons** in 0.9.16:
`get_crosswalks()` returned 0 on Town01_Opt, Town01, and Town02. The
crossing was therefore derived from junction road geometry, with every
dimension measured from waypoints — recorded plainly so the preflight
crosswalk-metadata check dispositions it as unmapped rather than the
survey inventing metadata.

Method: generated 3,266 driving waypoints (2 m spacing); found 9 junction
approaches whose lane yaw is within 20° of +x; chose junction **54**,
approach road 2 lane 1 (lane width 4.0 m, yaw 0.006°). The stripe centre
sits 1.5 m inside the junction entry along +x; road y-extent at the
crossing was measured by exact (non-projected) driving-lane lookups every
0.5 m across y.

| Survey item | Value |
| --- | --- |
| Map / OpenDRIVE digest | `Town01` / `97a7f6ac…e2b709` |
| Crossing frame origin | (148.4597930908203, 0.20446979999542236, 0.0) m; +x = car approach, +y = walker crossing; v1 projection translates origin only, no rotation (lane yaw 0.006°) |
| Road geometry | crossing_x 148.4598, center_y 0.2045, road y-range [−3.5455, 3.9545], half_width 3.75 m, crossing_half_width 1.5 m |
| Car spawn | `vehicle.audi.a2` at (132.9598, 1.9532, 0.0), yaw 0.006°, road 2 lane 1 — 12 m before the approach waypoint, 15.5 m before the stripe centre, on a +x driving lane |
| Walker spawn | `walker.pedestrian.0022` at (148.4598, −5.5455, 1.0571), yaw 90° — 2.0 m south of the road edge, inside the stripe's x-bounds, off every driving lane |
| Goal corridors | Car goal x 159.9598 (beyond far stripe edge 149.9598); walker goal y 8.9545 (beyond far road edge 3.9545) |
| Local/native round-trip | Car local (−15.5000, +1.7487), walker local (0.0000, −5.7500) relative to the frame origin; translation-only, exact by construction; recorded tolerance 0.01 m |
| Config | `crosswalk.json` SHA-256 `a4e724c0716aa2e1ec26560b0970b39ce9497bd655263ad9ff9bd66ac3e7bdd0` (canonical JSON) |

Spawn clearance and ground confirmation were gathered **separately from
metadata**, as the card requires:

- `try_spawn_actor` succeeded for both actors at the surveyed transforms
  (`car_spawn_clear`, `walker_spawn_clear`).
- After 5 settling ticks: car transform (132.9598, 1.9532, z 0.1815,
  pitch/roll 0.0) — vehicle rest height on the lane; walker transform
  (148.4598, −5.5455, z 1.0571, pitch/roll 0.0, yaw 90.0) — pedestrian
  origin height, stable, confirming a usable walking surface at the spawn
  (the preflight lane query alone cannot establish this).
- Elevation: road plane z = 0.0 across the crossing; car spawn z minus
  waypoint z = +0.00 m.

Blueprints: car `vehicle.audi.a2` (first `vehicle.*` in library order;
`vehicle.tesla.model3` also present and used for the tick session),
walker `walker.pedestrian.0022`, collision sensor `sensor.other.collision`
— all confirmed present by live preflight. No map or mesh data is
redistributed by this survey; only coordinates and digests are recorded.
Placement review: native map lead (role), via this probe record.

### Anchor sidecar instance (schema: `native/fixtures/anchor-schema.json`)

```json
{
  "schema_version": "anchor/v1",
  "map": {"name": "Town01",
          "opendrive_sha256": "97a7f6ac67812567e5c8ee0599cd823b23f80f30f3f97c502212e38b72e2b709"},
  "build": {"server_version": "0.9.16", "client_version": "0.9.16",
            "server_package_sha256": "09e3ebb28df17962f0c997e66f4b914ad5ea6f1d6a6dbbf13c9f87eb38346d57",
            "client_wheel_sha256": "ace4724791470bf8f8d8a504043acea33c00ba80f209b4cd552a7cdd1f22322c"},
  "crossing_frame": {"origin": {"x": 148.4597930908203, "y": 0.20446979999542236, "z": 0.0},
                     "x_axis": "car approach direction, aligned with the driving-lane direction at the crossing",
                     "y_axis": "walker crossing direction, from the negative-y approach side toward positive y",
                     "tolerance_m": 0.01},
  "road": {"crossing_x": 148.4597930908203, "center_y": 0.20446979999542236,
           "crossing_half_width": 1.5, "half_width": 3.75},
  "car_spawn": {"blueprint": "vehicle.audi.a2", "road_id": 2, "lane_id": 1,
                "transform": {"location": {"x": 132.9597930908203, "y": 1.9531891345977783, "z": 0.0},
                              "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 0.0061187744140625}},
                "clearance": {"spawn_clear": true, "ground_confirmed": true,
                              "settled_transform": {"location": {"x": 132.9597930908203, "y": 1.9531890153884888, "z": 0.18150001764297485},
                                                    "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 0.006118773482739925}}}},
  "walker_spawn": {"blueprint": "walker.pedestrian.0022",
                   "transform": {"location": {"x": 148.4597930908203, "y": -5.545530200004578, "z": 1.05713951587677},
                                 "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 90.0}},
                   "clearance": {"spawn_clear": true, "ground_confirmed": true,
                                 "settled_transform": {"location": {"x": 148.4597930908203, "y": -5.545530319213867, "z": 1.05713951587677},
                                                       "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 89.99998474121094}}}},
  "plan_reference": {"plan_digest": "2fc4986cfa7aae28998d38234070b69f6b8d7bca6f6e2b393abb9b2d756d4624",
                     "crosswalk_config_sha256": "a4e724c0716aa2e1ec26560b0970b39ce9497bd655263ad9ff9bd66ac3e7bdd0"},
  "review": {"reviewer_role": "native map lead",
             "host_boundary": "Surveyed on an ephemeral Modal T4 container (gVisor), owner-designated test host 2026-12-09; not an authorized dedicated host. Re-survey or re-confirm on the dedicated host before T24 qualification.",
             "surveyed_utc": "2026-12-09T19:23:00Z"}
}
```

## 5. OPG chain results (Q8, Q9, card verification)

- `python3 -m unittest discover -s tests -p test_carla_plan.py` → **3 tests
  OK** (local, base `eef1df4`).
- Offline preflight → exit 0, `offline_valid`.
- Live preflight (`--host 127.0.0.1 --port 2000 --timeout 3`) → exit 1,
  **`needs_review`**: pass on config, version_match (0.9.16), loaded_map,
  car/walker/collision blueprints, car_spawn_lane (0.0°), car_spawn_elevation
  (+0.00 m), walker_spawn_lane, crossing_lane; `walker_ground_support`
  **unverified** (by design — dispositioned by the separate spawn/settle
  ground confirmation in §4); `crosswalk_metadata` **needs_review**
  (Town01 OpenDRIVE has no crosswalk polygons — dispositioned by the
  junction-derived survey method; a reviewer must either accept the
  junction-derived stripe or re-survey on a map whose OpenDRIVE carries
  crosswalk objects).
- `opg carla-plan` → exit 0; plan digest
  `2fc4986cfa7aae28998d38234070b69f6b8d7bca6f6e2b393abb9b2d756d4624`
  (horizon 120 ticks, step 0.05 s, goals car_x 159.9598 / walker_y 8.9545).
- `opg carla-prepare episode-plan.json --inspect-local --port 2000
  --timeout 3` → exit 1, `needs_review`, same two dispositions;
  `plan_sha256` matches the compiled plan digest.
- Walkable clearance inspected separately from metadata: §4 spawn/settle
  evidence (walker stable at z 1.0571, pitch/roll 0.0, 2.0 m off-road).

## 6. Q1–Q12 disposition

| # | Item | Verdict | Evidence |
| --- | --- | --- | --- |
| Q1 | Operator authorization + exclusive ownership | **PARTIAL** | Owner designated Modal as test host 2026-12-09; single client per ephemeral container. Not a dedicated host; shared tenancy. |
| Q2 | OS/arch + GPU/driver | **PASS (container)** | Ubuntu 22.04 userland x86_64 (gVisor kernel); Tesla T4 15 GB ≥ 8 GB floor; driver 620.70.06. |
| Q3 | Server package pinned | **PASS** | Tarball SHA-256 `09e3ebb2…`, 8,346,095,504 B, official URL HEAD-verified. |
| Q4 | Client pinned | **PASS** | cp311 wheel SHA-256 `ace47247…`; Python 3.11.17. |
| Q5 | Server starts loopback-only | **PARTIAL** | Starts headless, ports 2000/2001 LISTEN, unreachable off-container (no forwarding). Server binds 0.0.0.0 in-container; loopback enforcement remains a dedicated-host duty. |
| Q6 | Crossing surveyed + config | **PASS** | §4: junction-derived crossing, config SHA-256 `a4e724c0…`, clearance + ground confirmed separately. |
| Q7 | API-drift spot checks | **PASS (answered)** | §3: `is_listening` is a method; OPG property read confirmed as drift, fix filed for adapter owner. `carla.command` batch path not exercised (T24). |
| Q8 | Offline preflight | **PASS** | Exit 0, `offline_valid`. |
| Q9 | Live read-only preflight | **NEEDS_REVIEW** | Version/map/blueprints/lanes/elevation pass; ground support unverified-by-design (dispositioned §4); crosswalk metadata unmapped on Town01 (dispositioned §4). |
| Q10 | Acceptance trials | **NOT RUN** | Probe session (100 sync ticks, sequential frames, camera delivery, settings restore) is not the §3 trial set; contact completeness unestablished; SIGINT shutdown unreliable. |
| Q11 | Guarded session path | **NOT RUN** | `carla-plan` exit 0 and `carla-prepare --inspect-local` recorded; `carla-run --execute` and episode-check not run. |
| Q12 | Receipt issued | **THIS DOCUMENT** | Modal qualifies as a test host; dedicated-host qualification remains open (below). |

## 7. What this does and does not establish for T23–T28

Establishes: CARLA 0.9.16 server + pinned client run end-to-end on a
T4-class GPU with Vulkan offscreen rendering; the OPG adapter's version
gate, blueprint/lane/elevation preflight checks, plan compilation, and
prepare inspection all work against a real server; one Town01 crossing is
surveyed with clearance/ground evidence and a compiled plan; the
`is_listening` drift is real and precisely located; synchronous ticking at
the OPG cadence is comfortably feasible (55–74 Hz observed vs 20 Hz
target, Low quality, small camera — feasibility only).

Does not establish: dedicated-host qualification (Q1/Q5/Q10/Q11 remain
open); contact-evidence completeness (T23 still needs its physical sensor
check); tick-ownership contention behavior (T22/T24); determinism of
repeated physics; native pacing under T35's method; graceful-shutdown
reliability; stability across map reloads. T24's qualification receipt
must still be earned on an authorized dedicated host, re-confirming this
survey (or re-surveying) there. Nothing here unlocks native outcome runs.

## 8. Handoff

`T21 | base eef1df4 | branch work/T21-card | changed docs/native/map-survey.md, native/fixtures/anchor-schema.json, native/fixtures/modal-probe/modal_probe.py | test_carla_plan.py: 3 pass / 0 fail / 0 skip; live chain: preflight offline_valid, live needs_review (2 dispositions recorded), carla-plan exit 0, carla-prepare --inspect-local needs_review | artifact: Town01 junction-54 crossing survey + Modal test-host evidence, spend $0.70 metered / $0.00 billed | not tested: Q10 acceptance trials, Q11 guarded execute path, carla.command batch path, contact completeness, dedicated-host properties | decision requested: none for testing; dedicated-host designation still required for T24 qualification.`
