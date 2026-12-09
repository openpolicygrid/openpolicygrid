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
- **Scope exception (recorded for principal approval, Sol r1 fix 3):** the
  T21 card names two writable paths (`docs/native/map-survey.md`,
  `native/fixtures/anchor-schema.json`). The Modal probe is a third path,
  retained as a fixture because the host evidence below is only
  reproducible with it. It is test tooling, not runtime code; every
  registered function in it is either pin-gated fail-closed (tarball
  SHA-256 before extraction, successful extraction before install,
  wheel SHA-256 before install, successful install and fail-closed
  non-root setup before launch, and a completion marker — written
  only after extraction plus inventory, carrying the tarball hash —
  as the proof that the Volume-cached tree passed inventory in the
  invocation that wrote it (any pre-existing marker is invalidated
  before inventory on every run, so a failed inventory leaves no
  marker, fix round 5; the inventory rejects symlinked or
  zero-byte launcher/binary/map artifacts, and the marker is
  invalidated before any re-extraction deletion, fix round 6;
  the inventory validates artifact structure (complete x86-64
  ELF, shebang + execute bits, package magic, Engine/VERSION,
  single-link), fix round 7; the inventory validates ELF
  load/entry metadata, launcher usability, Engine payload,
  VERSION content, and `.umap` package headers, malformed
  markers cannot wedge stage0, and a partial tarball resumes
  instead of stranding, fix round 8);
  no size-trust cache, no PyPI fallback) or
  fatal-returning (see the
  probe integrity note in §6). If the principal
  declines the exception, the probe moves out of the card diff and this
  receipt stands as the evidence record. **Sol r8 ruling:
  ACCEPT-WITH-CONDITIONS** — `opg/carla_preflight.py`,
  `opg/carla_plan.py`, `opg/carla_episode_check.py`, and the
  `tests/test_carla_*.py` files are approved T21 scope for the
  survey's preflight/plan contract, conditional on preserving
  verification of existing v1 plan receipts (legacy digest
  acceptance, fix round 8) and clearing the r8 blockers.
  **Fix round 10 scope addition (Sol r10 residual b):**
  `opg/carla_compare.py` is approved T21 scope for the single
  change of loading the stored plan document verbatim in its
  CLI (the same legacy-receipt preservation the r8 condition
  requires), so legacy-bound sessions verify through the
  compare CLI as they do through the episode-check CLI.
- Fix-round runs (Sol r1 ACCEPT-WITH-FIXES, 2026-12-09): exact-transform
  probe `ap-0BjzyUDO6v4ac0DUos8tO2`; signal-status survey
  `ap-iGs54R0bJPnS7mnLGDNCZb` (Town02 + Town01 restart race, §4);
  mid-block survey `ap-DR7y6nIfR6D2ITnuD403sk`; final evidence run
  `ap-1MXFFrRyr9V9KhUuLJ4UEC`. Fix-round billing: metered
  **28.59 → 29.00** (spend **$0.41**, cap $0.80), billed **$0.00**.
- Modal runs (profile `realkhagendra`): Stage 0 fetch
  `ap-pcOIg5zfD2uzbQxCYXfQrz`; GPU attempts `ap-AwbNWuV3LNlNyiOdsNpOD5`
  (root refusal), `ap-6HdQzkGmr54oVrzeHNJ9ny` + `ap-wxb1ISQaxLV6To4zNmPCHE`
  (Volume non-root denial), `ap-DbxSEbVn09fLhPAofAsmBU` (copy timeout),
  `ap-XeLkuR2Of45B4JnoCJCnsj` (first full session, Town01_Opt),
  `ap-ca3Ff6BHzv8WMTnB7UVtUn` (server segfault on stale-actor destroy),
  `ap-nNAHZHn7UOLFAuC2F7n0oJ` (Town03 load wedge),
  `ap-gsmvdnsKbXlCMWsxbx38m1` (probe bug, no server fault),
  `ap-5BIygpPv2lKL2P0JRaSuWd` (final: survey + preflight + plan + prepare).
- Billing (hard guard): metered **27.93 → 28.59** (probe spend **$0.66**,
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
  succeed. No Modal port forwarding was configured. Fix-round
  off-container test (separate Modal container, server live): connection
  attempts to the server container's addresses on 2000/2001 returned
  `ConnectionRefusedError` (loopback address of the probing container)
  and `OSError: No route to host` (server container's private address) —
  the server was not reachable off-container, but it binds `0.0.0.0`
  in-container, so **a dedicated host must still enforce loopback-only
  publishing; Q5's exposure criterion is met by platform isolation here,
  not by the server's bind address.**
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
- Shutdown: SIGINT exited cleanly in two early attempts; in the final
  original run and every fix-round run SIGINT did not stop the server
  within 30 s and terminate was required
  (`terminate_after_sigint_timeout`, recorded process returncode **-15**;
  `sigint_clean` is now recorded only when the exit status is 0).
  Graceful Ctrl+C shutdown (Q10) is therefore **not reliably
  established** on this host.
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
`apply_control` directly. Fix-round import-path check (real 0.9.16
client): `import carla.command` succeeds; `ApplyVehicleControl`,
`ApplyWalkerControl`, `DestroyActor`, `SpawnActor` are all present, and
`client.apply_batch_sync` exists. Real batch execution against the
server remains T24 scope.

## 4. Crossing survey (Q6)

Town01's OpenDRIVE carries **no crosswalk polygons** in 0.9.16
(`get_crosswalks()` returned 0 on Town01_Opt, Town01, and Town02), so no
map-marked crossing exists to adopt; the stripe is derived from road
geometry and recorded plainly so the preflight crosswalk-metadata check
dispositions it as unmapped rather than the survey inventing metadata.
**Stripe-substitution flag (owner approval requested, not claimed):**
the card asks for one existing unsignalized crossing; because Town01
carries no crosswalk polygons at all, this survey derives the stripe at
a genuinely unsignalized location (below). Accepting a derived stripe in
place of a map-marked crossing is an owner/principal decision; Q9 stays
`NEEDS_REVIEW` on exactly this point.

### Signal-status survey (fix round)

The original survey chose junction 54. The fix round measured signal
status directly (traffic-light actors + their stop waypoints):

- **Town01:** all 9 +x junction approaches are signal-controlled
  (nearest traffic light 5.7–8.6 m from the stripe centre; nearest stop
  waypoint 10.8–15.7 m). Junction 54: light at 7.06 m, stop waypoint at
  13.02 m. The original junction-54 anchor is therefore **superseded**:
  it is not an unsignalized crossing.
- **Town02:** all 6 +x junction approaches are likewise
  signal-controlled (light 6.4–8.3 m; stop waypoint 12.2–14.2 m).
- **Mid-block scan (Town01):** 7 straight +x non-junction stretches far
  from any signal were found. The surveyed crossing is the road-3
  mid-block stretch: nearest traffic light **34.22 m**, nearest stop
  waypoint **26.75 m**, sidewalk ground on both sides. No signal governs
  this crossing.

### Surveyed crossing: Town01 road 3, mid-block

Method: +x driving-lane waypoints with a 25 m straight run ahead and
20 m behind on the same road/lane, outside every junction; road
y-extent at the crossing measured by exact (non-projected) driving-lane
lookups every 0.5 m; ground measured by downward `cast_ray` (walkable
surface = highest Roads/Sidewalks hit; sub-surface hits recorded but
never used as ground) **before any actor was spawned**, so no ray can
hit an actor.

| Survey item | Value |
| --- | --- |
| Map / OpenDRIVE digest | `Town01` / `97a7f6ac…e2b709` |
| Crossing frame origin | (43.38066864013672, −0.03054332733154297, 0.0) m; +x = car approach, +y = walker crossing; v1 projection translates origin only, no rotation (lane yaw 359.981°, i.e. −0.019°) |
| Road geometry | crossing_x 43.3807, center_y −0.0305, road y-range [−4.0305, 3.9695], half_width 4.0 m, crossing_half_width 1.5 m; road 3 lane 1, lane width 4.0 m |
| Signal status | Unsignalized: nearest traffic light 34.22 m, nearest stop waypoint 26.75 m; mid-block, no junction |
| Car spawn | `vehicle.audi.a2` at (23.3807, 1.9760, 0.0), yaw 359.981° — 20.0 m before the stripe centre on the +x lane |
| Walker spawn | `walker.pedestrian.0022` at (43.3807, −6.0305, 1.0558), yaw 90° — 2.0 m south of the road edge on the south sidewalk (raycast ground z 0.1043, `Sidewalks`), inside the stripe's x-bounds, off every driving lane |
| Goal corridors | Car goal x 54.8807 (beyond far stripe edge 44.8807); walker goal y 8.9695 (beyond far road edge 3.9695) |
| Local/native round-trip | Car local (−20.0000, +2.0065), walker local (0.0000, −6.0000) relative to the frame origin; translation-only, exact by construction; recorded tolerance 0.01 m |
| Config | `crosswalk.json` SHA-256 `be8b87ac6887a7b69271dfbb410da8fc08774fecfa2ae74f5d65875d5f1f7d98` (canonical JSON) |

### Spawn clearance and ground confirmation (exact planned transforms)

Attempted transforms are the planned transforms above, recorded
separately from settled transforms (Sol r1 fix 1; the original survey's
z+0.5 m attempts are superseded):

- `try_spawn_actor` succeeded for both actors at the exact planned
  transforms (car z = 0.0; walker z = 1.0558 = raycast ground 0.1043 +
  measured pedestrian origin offset 0.9515).
- Sustained support over **120 synchronous ticks** (sampled every 10):
  car origin z range **0.007 m** (−0.0079…−0.0009, settled z −0.0079,
  pitch 0.064°, speed 0.0); walker origin z **constant 1.0558**
  (range 0.0000, pitch/roll 0.0, speed 0.0). Neither actor fell, sank,
  or drifted.
- Raycast ground survey (pre-actor): centreline reads `Sidewalks`
  z 0.1043 (y −6.03…−4.03) → `Roads` z 0.0 (y −3.53…3.97) →
  `Sidewalks` z 0.1039 (y 4.47…7.97) → terrain z 0.087 (y 8.47…8.97);
  stripe edges (±1.5 m) read the same profile; car corridor reads
  `Roads` z 0.0 at every 2 m sample from spawn to goal. One obstruction
  feature: a vegetation row on the north sidewalk at y ≈ 4.97
  (raycast `Vegetation` up to z 0.68 at the centreline, `Static`
  z 0.27 at both stripe edges). No guardrail anywhere in the south
  approach band (grid scan empty).
- Walker settle probes (teleport to raycast ground + origin offset,
  20 ticks, rest check): supported at walker spawn, south sidewalk,
  south road edge, stripe centre, north sidewalk, walker goal, and
  both stripe-edge midpoints (resting origin z = ground + 0.9515,
  speed 0.0). At the north road edge the walker rests stable (speed
  0.0) with origin z 1.0282 vs the road-plane expectation 0.9515 —
  the +0.077 m offset is the curb rise at that exact edge point.

### Placement review by role

- **Car approach:** 20 m straight run-up on road 3 lane 1; corridor
  raycast `Roads` z 0.0 throughout; driven traversal (throttle 0.6)
  reached the goal x 54.8807 in 171 ticks, origin z −0.0117…−0.0073
  throughout. No obstruction.
- **Walker crossing:** closed-loop calibrated traversal (per-tick
  steering toward the stripe centreline; WalkerControl direction
  mapping calibrated from two measured probes, effective speed
  1.4 m/s) reached the goal y 8.9695 in 174 ticks with maximum
  x-deviation **1.287 m** (inside the 1.5 m stripe half-width).
  Origin z ranged 0.9515…1.6515: the walker steps up over the
  north-sidewalk vegetation row at y ≈ 4.97 and remains supported;
  the route is traversable, with the vegetation step-up recorded as
  the one surface irregularity.
- **Blueprints:** car `vehicle.audi.a2`, walker
  `walker.pedestrian.0022`, collision sensor `sensor.other.collision`
  — all present (live preflight). Recorded allowed attributes:
  vehicle — `has_dynamic_doors`, `generation`, `number_of_wheels`,
  `special_type`, `base_type`, `object_type`, `sticky_control`,
  `color`, `terramechanics`, `ros_publish_tf`, `ros_frame_id`,
  `ros_name`, `has_lights`, `role_name`; walker —
  `can_use_wheelchair`, `generation`, `gender`, `use_wheelchair`,
  `speed`, `age`, `ros_publish_tf`, `ros_frame_id`, `is_invincible`,
  `ros_name`, `role_name`; collision sensor — `ros_publish_tf`,
  `ros_frame_id`, `ros_name`, `role_name`.
- Placement review: native map lead (role), via this probe record.
  No map or mesh data is redistributed; only coordinates and digests.

### Anchor sidecar instance (schema: `native/fixtures/anchor-schema.json`)

```json
{
  "schema_version": "anchor/v1",
  "map": {"name": "Town01",
          "opendrive_sha256": "97a7f6ac67812567e5c8ee0599cd823b23f80f30f3f97c502212e38b72e2b709"},
  "build": {"server_version": "0.9.16", "client_version": "0.9.16",
            "server_package_sha256": "09e3ebb28df17962f0c997e66f4b914ad5ea6f1d6a6dbbf13c9f87eb38346d57",
            "client_wheel_sha256": "ace4724791470bf8f8d8a504043acea33c00ba80f209b4cd552a7cdd1f22322c"},
  "crossing_frame": {"origin": {"x": 43.38066864013672, "y": -0.03054332733154297, "z": 0.0},
                     "x_axis": "car approach direction, aligned with the driving-lane direction at the crossing",
                     "y_axis": "walker crossing direction, from the negative-y approach side toward positive y",
                     "tolerance_m": 0.01},
  "road": {"crossing_x": 43.38066864013672, "center_y": -0.03054332733154297,
           "crossing_half_width": 1.5, "half_width": 4.0},
  "car_spawn": {"blueprint": "vehicle.audi.a2", "road_id": 3, "lane_id": 1,
                "transform": {"location": {"x": 23.38066864013672, "y": 1.9759749174118042, "z": 0.0},
                              "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 359.9813232421875}},
                "clearance": {"spawn_clear": true, "ground_confirmed": true,
                              "attempted_transform": {"location": {"x": 23.38066864013672, "y": 1.9759749174118042, "z": 0.0},
                                                      "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 359.9813232421875}},
                              "sustained_ticks": 120, "z_range_m": 0.007,
                              "settled_transform": {"location": {"x": 23.381052017211914, "y": 1.975974678993225, "z": -0.007881240919232368},
                                                    "rotation": {"pitch": 0.06352075934410095, "roll": 8.142224416397836e-13, "yaw": -0.0186767540872097}}}},
  "walker_spawn": {"blueprint": "walker.pedestrian.0022",
                   "transform": {"location": {"x": 43.38066864013672, "y": -6.030543327331543, "z": 1.0558},
                                 "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 90.0}},
                   "clearance": {"spawn_clear": true, "ground_confirmed": true,
                                 "attempted_transform": {"location": {"x": 43.38066864013672, "y": -6.030543327331543, "z": 1.0558},
                                                         "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 90.0}},
                                 "sustained_ticks": 120, "z_range_m": 0.0,
                                 "settled_transform": {"location": {"x": 43.38066864013672, "y": -6.030542850494385, "z": 1.055799961090088},
                                                       "rotation": {"pitch": 0.0, "roll": 0.0, "yaw": 89.99998474121094}}}},
  "plan_reference": {"plan_digest": "3c6e10a44fb151fa8242ef5994ca5d477893d49f9bb5228dc32db1bf6341d48a",
                     "crosswalk_config_sha256": "be8b87ac6887a7b69271dfbb410da8fc08774fecfa2ae74f5d65875d5f1f7d98"},
  "review": {"reviewer_role": "native map lead",
             "host_boundary": "Surveyed on an ephemeral Modal T4 container (gVisor), owner-designated test host 2026-12-09; not an authorized dedicated host. Re-survey or re-confirm on the dedicated host before T24 qualification.",
             "surveyed_utc": "2026-12-09T20:12:00Z"}
}
```

## 5. OPG chain results (Q8, Q9, card verification)

Against the road-3 mid-block config (`be8b87ac…`):

- `python3 -m unittest discover -s tests -p test_carla_plan.py` → **3 tests
  OK** (local, base `eef1df4`).
- Offline preflight → exit 0, `offline_valid`.
- Live preflight (`--host 127.0.0.1 --port 2000 --timeout 3`) → exit 1,
  **`needs_review`**: pass on config, version_match (0.9.16), loaded_map,
  car/walker/collision blueprints, car_spawn_lane (0.0°), car_spawn_elevation
  (+0.00 m), walker_spawn_lane, crossing_lane; `walker_ground_support`
  **unverified** (by design — dispositioned by the exact-transform
  spawn/sustained/settle evidence in §4); `crosswalk_metadata`
  **needs_review** (Town01 OpenDRIVE has no crosswalk polygons — the
  derived-stripe substitution flagged in §4 is the open review item).
- `opg carla-plan` → exit 0; plan digest
  `3c6e10a44fb151fa8242ef5994ca5d477893d49f9bb5228dc32db1bf6341d48a`
  (horizon 120 ticks, step 0.05 s, goals car_x 54.8807 / walker_y 8.9695).
  Correction (fix round 8, Sol r8 defect 9): the survey
  producer originally hashed the plan with default JSON
  separators, recording `dc97e44c…`; the canonical
  `plan_digest()` value above (`3c6e10a4…`) is the verifiable
  reference for the unchanged recorded plan, and the producer
  now emits canonical separators.
- `opg carla-prepare episode-plan.json --inspect-local --port 2000
  --timeout 3` → exit 1, `needs_review`, same two dispositions.
- Walkable clearance inspected separately from metadata: §4
  exact-transform spawns, 120-tick sustained support, raycast ground
  profile, settle probes, and both role traversals.

## 6. Q1–Q12 disposition

| # | Item | Verdict | Evidence |
| --- | --- | --- | --- |
| Q1 | Operator authorization + exclusive ownership | **PARTIAL** | Owner designated Modal as test host 2026-12-09; single client per ephemeral container. Not a dedicated host; shared tenancy. |
| Q2 | OS/arch + GPU/driver | **PASS (container)** | Ubuntu 22.04 userland x86_64 (gVisor kernel); Tesla T4 15 GB ≥ 8 GB floor; driver 620.70.06. RTX 2070-class equivalence still unverified. |
| Q3 | Server package pinned | **PASS** | Tarball SHA-256 `09e3ebb2…`, 8,346,095,504 B, official URL HEAD-verified; replay verifies the hash before extraction and fails on mismatch; extraction failure is fatal before install/launch (fix round 3); the Volume-cached tree is trusted only when its completion marker records this hash after a successful extraction and inventory — a markerless tree (e.g. a partial extraction persisted by Modal background commits) is deleted and re-extracted (fix round 4); the marker is invalidated before inventory on every run and rewritten only after the strengthened inventory (launcher, non-empty server binary, pinned wheel hash, non-empty Maps with Town01/Town02 `.umap`) passes, so a failed inventory leaves no marker (fix round 5); the inventory requires each artifact to be a regular in-tree file by `lstat` with a minimum plausible size (ELF magic on the binary), rejecting symlinked or zero-byte launcher/binary/maps, and re-extraction invalidates the marker before deleting the tree (fix round 6). |
| Q4 | Client pinned | **PASS** | cp311 wheel SHA-256 `ace47247…` verified before install (missing/mismatched wheel is fatal, no fallback; install failure is fatal before launch); Python 3.11.17. |
| Q5 | Server starts loopback-only | **PARTIAL** | Starts headless, ports 2000/2001 LISTEN; off-container connection attempts from a separate container refused/no-route (§2). Server binds 0.0.0.0 in-container; loopback enforcement remains a dedicated-host duty. |
| Q6 | Crossing surveyed + config | **PASS** | §4: unsignalized mid-block crossing (road 3; nearest light 34.22 m), config SHA-256 `be8b87ac…`, exact-transform clearance + 120-tick sustained support + both traversals. Derived-stripe substitution flagged for owner approval (no crosswalk polygons exist on Town01). |
| Q7 | API-drift spot checks | **PASS (answered)** | §3: `is_listening` is a method (property-style read confirmed drift, fix filed for adapter owner); `carla.command` import path recorded (all batch symbols present). Real batch execution is T24. |
| Q8 | Offline preflight | **PASS** | Exit 0, `offline_valid`. |
| Q9 | Live read-only preflight | **NEEDS_REVIEW** | Version/map/blueprints/lanes/elevation pass; ground support unverified-by-design (dispositioned §4); crosswalk metadata unmapped on Town01 (derived stripe — owner/principal acceptance open). |
| Q10 | Acceptance trials | **NOT RUN** | Probe sessions are not the §3 trial set; contact completeness unestablished; SIGINT shutdown unreliable (returncode -15 after terminate in every fix-round run). |
| Q11 | Guarded session path | **NOT RUN** | `carla-plan` exit 0 and `carla-prepare --inspect-local` recorded; `carla-run --execute` and episode-check not run. |
| Q12 | Receipt issued | **THIS DOCUMENT** | Modal qualifies as a test host; dedicated-host qualification remains open (below). |

Probe integrity note (T21 fix rounds 2–5, Sol r2–r5): Modal registers
every `@app.function` in `native/fixtures/modal-probe/modal_probe.py`
as directly invocable (`modal run modal_probe.py::<name>`, `.remote()`,
`.spawn()`) whether or not a `@app.local_entrypoint` wrapper exists, so
removing wrappers in fix round 2 did not by itself retire anything
(Sol r3). The exact registered surface after fix round 6 (code-only;
no Modal run, spend unchanged at $1.07 metered / $0.00 billed).
Fix round 4 (Sol r4) closed two holes in the round-3 gates: the
non-root setup shell joined its steps with semicolons and returned
the final `id` status, so a failed mkdir/chown/chmod could still
pass the launch gate — it is now a single `&&` chain
(`_nonroot_setup_cmd`) whose any-step failure exits nonzero; and
`stage0` trusted `CarlaUE4.sh` alone as proof of a complete Volume
extraction, although Modal background commits can persist a partial
tree — completeness is now proven only by the
`.opg-extraction-complete` marker (pinned tarball SHA-256, written
via tmp+rename after extraction and inventory succeed), and a
markerless or mismatched tree is deleted and re-extracted.
Fix round 5 (Sol r5) closed a retention hole in that marker flow:
with a current-hash marker and `CarlaUE4.sh` present, `stage0`
skipped extraction, and if inventory then failed it returned fatal
but left the marker in place; the inventory also never checked the
server binary and let an empty `Maps` directory pass `ls`, so the
marker could be rewritten for an incomplete tree. `stage0` now
invalidates any pre-existing marker before inventory on every path
(a failed inventory leaves no marker), the inventory checks the
launcher, a present non-empty server binary
(`CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping`), the pinned
wheel SHA-256, and a non-empty `Maps` directory containing
`Town01.umap` and `Town02.umap`, and the marker is written only
after that inventory passes — the marker-plus-launcher predicate is
now only a skip-extraction hint, re-inventoried on every run. The
completeness claim is scoped to match: the marker certifies that
the inventory passed within the `stage0` invocation that wrote it;
`stage0` has no cross-invocation writer isolation and Modal
Volumes resolve concurrent writes per-file last-write-wins, so
`stage0` must be run by a single writer at a time. The Modal SDK
import is also guarded so the offline checks run in a bare sandbox
without the SDK.
Fix round 6 (Sol r6) closed two remaining holes in that flow.
First, the round-5 inventory still renewed the marker for an
incomplete cached tree under a single writer: it followed
symlinks, so `CarlaUE4-Linux-Shipping` symlinked to `/bin/true`
outside the tree passed as a non-empty binary, and zero-byte
`CarlaUE4.sh`, `Town01.umap`, and `Town02.umap` files passed
their presence checks. The inventory now requires every checked
artifact (launcher, server binary, wheel, each expected map) to
be a regular file inside the tree — `lstat` rejects symlinks at
the final component and a realpath containment check rejects
escapes through symlinked parent directories — with minimum
plausible sizes (launcher ≥ 64 B, binary ≥ 1 MiB, each map
≥ 64 KiB; real CARLA artifacts are orders of magnitude larger)
and ELF magic on the server binary. Second, the re-extraction
path started `rm -rf` while the old marker was still present
and invalidated it only after the extraction call returned, so
an interruption mid-extraction left the marker certifying a
partially deleted tree; `stage0` now invalidates the marker and
its tmp file before the destructive step and aborts without
deleting anything if invalidation fails. These fixes carry
offline mock checks in the probe (`python3 modal_probe.py
--offline-check`, 38/38 pass, no Modal calls, no SDK required),
including marker+launcher with a failing inventory leaving no
marker, empty `Maps` failing, a missing server binary failing,
symlinked launcher/binary/maps failing, zero-byte
launcher/binary/maps failing, a non-ELF or undersized binary
failing, the exact round-6 repro tree losing its marker, and
source order keeping marker invalidation before the
re-extraction `rm -rf`.
Fix round 7 (Muse red-team pass ahead of Sol r7; Sol remains
acceptance authority) closed the plausible-size remainder of
that defect class: the round-6 floors accepted truncated or
garbage artifacts (ELF magic plus padding, zero-filled maps, a
non-shebang non-executable launcher, the first 2 MiB of a real
ELF, a wrong-architecture ELF), never checked `Engine/`,
`VERSION`, or execute bits, and could not see hardlinks. No
per-file SHA-256 or exact size for the server binary, maps, or
launcher is recorded in this repo (only the tarball and wheel
pins), so instead of inventing pins the inventory now validates
structure: the binary must parse as a complete 64-bit x86-64
ELF (program headers and every segment's file extent within
EOF, section header table within EOF when present), the
launcher must carry a shebang, launcher and binary must be
executable, each `.umap` must carry the UE4 package magic,
`Engine/` and `VERSION` must be present, and checked artifacts
must be single-link (`st_nlink == 1`, rejecting hardlinks to
external files); floors rose toward the documented real sizes
(binary ≥ 8 MiB, each map ≥ 1 MiB). A truncated extraction
cannot satisfy the ELF segment bounds, which is the
partial-extraction failure the inventory exists to detect; the
tarball SHA-256 pin remains the content guarantee, and exact
per-file hashes/sizes remain unpinned until recorded from a
verified tree. The same round fixed a non-UTF8 marker wedging
`stage0` (bytes read; unreadable marker = incomplete),
inventory filesystem errors raising instead of failing closed,
tarball hash gates substring-matching `sha256sum` stdout
without an exit-code check (now exit 0 plus exact first-field
match at `stage0` and every runner), a present-but-broken
Modal SDK crashing `--offline-check` (any `ImportError` caught;
SDK construction deferred), plan digests differing across
equivalent yaws (yaw canonicalized modulo 360), the preflight
CLI accepting inputs the plan contract rejects (bounded
duplicate-rejecting load; extra fields and `.`/`..` map names
rejected in `validate_config`), and `OverflowError` escaping
live preflight inspection (now a structured failed/needs-review
report). Offline checks: `python3 modal_probe.py
--offline-check`, 60/60 pass; `tests.test_carla_plan` +
`tests.test_carla_preflight`, 14 tests OK. No Modal runs were
spent on this round; whether the Modal Volume filesystem
preserves execute bits and link counts for a genuine extracted
tree is unverified offline and is the one stage0 behavior a
future Modal run should confirm (the inventory fails closed if
it does not).

| Registered name | Kind | Callable behavior |
| --- | --- | --- |
| `stage0_main` | local entrypoint | Live; calls `stage0.remote()`. |
| `stage0` | function (CPU) | Live fetch: tarball SHA-256 verified before extraction (cached and post-download paths); extraction onto the Volume is trusted only via the completion marker written after extraction and inventory succeed — Modal background commits can persist partial writes, so a markerless/mismatched tree is deleted and re-extracted rather than inventoried, and extraction or inventory failure is fatal with no marker written (fix round 4). Any pre-existing marker is invalidated before inventory on every run (cached tree included), the inventory checks the launcher, a non-empty server binary, the pinned wheel hash, and a non-empty `Maps` containing `Town01.umap`/`Town02.umap`, and the marker is rewritten only after that inventory passes, so a failed inventory leaves no marker (fix round 5); each inventoried artifact must be a regular in-tree file by `lstat` at or above a minimum plausible size (ELF magic on the binary), rejecting symlinked or zero-byte launcher/binary/maps, and re-extraction invalidates the marker before `rm -rf`, aborting if invalidation fails (fix round 6); the inventory validates structure (complete x86-64 ELF parse, launcher shebang + execute bits, `.umap` package magic, `Engine/` + `VERSION` present, single-link artifacts), a non-UTF8 marker reads as incomplete, inventory filesystem errors fail closed, and tarball hash gates require exit 0 plus an exact first-field match (fix round 7); no install, no launch. |
| `survey5_main` | local entrypoint | Live; calls `survey5.remote()`. |
| `survey5` | function (T4 GPU) | Live final runner: tarball hash, then successful extraction, then wheel hash, then successful install, then successful non-root setup — each fatal on failure — before any server launch. The non-root setup is a single `&&` chain (fix round 4), so any useradd/mkdir/chown/chmod failure exits nonzero and blocks launch; the earlier semicolon form could return the final `id` status and pass despite a failed permission step. |
| `fix_round`, `survey2`, `survey3`, `survey4` | functions (T4 GPU) | Superseded intermediate runners with no local wrappers, but still directly callable and executable; each carries the same fail-closed gate chain as `survey5` (extraction/install/non-root exit gates added in fix round 3; non-root setup made a fail-closed `&&` chain in fix round 4). |
| `stage1` | function (T4 GPU) | Directly callable but returns a retired fatal immediately (fix round 2); body retained unreachable for the record. Its original path recorded a failed wheel verification without gating execution and extracted the tarball unverified. |
| `prep_permissions` | function (CPU) | Directly callable but returns a retired fatal before any mutation (fix round 3); it previously chowned/chmodded the cached CARLA tree and committed the volume without pin checks. Body retained unreachable for the record. |
| `vol_ls` | function (CPU) | Returns a retired fatal (fix round 3); was a read-only volume inventory with no artifact use. `stage0` reports volume state. |
| `off_container_probe` | function (CPU) | Returns a retired fatal (fix round 3); its Q5 socket-probe evidence is already recorded in §2 and its pairing wrapper was removed in fix round 2. `fix_round` invoked directly records `off_container` as not received. |

Every registered function is therefore either pin-gated fail-closed
(`stage0`, `fix_round`, `survey2`–`survey5`, and the two local
entrypoints delegating to `stage0`/`survey5`) or fatal-returning
(`stage1`, `prep_permissions`, `vol_ls`, `off_container_probe`).
Successful extraction is a launch prerequisite in every runner that
extracts, and non-root setup success now means every setup step
succeeded (fix round 4). The GPU runners extract fresh to
container-local disk on each run and gate on the extraction exit
status directly; only `stage0`'s Volume-cached tree persists across
containers, and it is trusted only when `stage0`'s per-run
inventory passes and writes the completion marker described above
(a marker from an earlier run is invalidated and re-earned, never
trusted by itself). `stage1`'s extraction/launch code sits unreachable
behind its fatal. Q5 remains **PARTIAL**, Q9 remains **NEEDS_REVIEW**
pending owner approval of the derived mid-block stripe substitution
(§4), and Q10/Q11 remain **NOT RUN**.

## 7. What this does and does not establish for T23–T28

Establishes: CARLA 0.9.16 server + pinned client run end-to-end on a
T4-class GPU with Vulkan offscreen rendering; the OPG adapter's version
gate, blueprint/lane/elevation preflight checks, plan compilation, and
prepare inspection all work against a real server; one genuinely
unsignalized Town01 crossing (road-3 mid-block; every +x junction
approach on Town01 and Town02 is signal-controlled) is surveyed with
exact-transform clearance, sustained ground support, stripe-contained
walker traversal, and a compiled plan; the `is_listening` drift is real
and precisely located, and the `carla.command` import path is present;
synchronous ticking at the OPG cadence is comfortably feasible
(55–74 Hz observed vs 20 Hz target, Low quality, small camera —
feasibility only).

Does not establish: dedicated-host qualification (Q1/Q5/Q10/Q11 remain
open); acceptance of the derived stripe in place of a map-marked
crossing (owner/principal decision, §4); contact-evidence completeness
(T23 still needs its physical sensor check); tick-ownership contention
behavior (T22/T24); determinism of repeated physics; native pacing
under T35's method; graceful-shutdown reliability; stability across map
reloads or server restarts in one container (run 3's restart raced
teardown and the server segfaulted — treat each map as a fresh server).
T24's qualification receipt must still be earned on an authorized
dedicated host, re-confirming this survey (or re-surveying) there.
Nothing here unlocks native outcome runs.

## 8. Handoff

`T21 | base eef1df4 | branch work/T21-card | changed docs/native/map-survey.md, native/fixtures/anchor-schema.json, native/fixtures/modal-probe/modal_probe.py (scope exception recorded in header, principal approval requested) | test_carla_plan.py: 3 pass / 0 fail / 0 skip; live chain: preflight offline_valid, live needs_review (2 dispositions recorded), carla-plan exit 0, carla-prepare --inspect-local needs_review | artifact: Town01 road-3 unsignalized mid-block crossing survey (exact-transform clearance, 120-tick sustained support, stripe-contained traversals) + Modal test-host evidence, fix-round spend $0.41 metered / $0.00 billed (round total $1.07 / $0.00); fix rounds 3–6 code-only (extraction/install/non-root gates, retired legacy functions, fail-closed non-root `&&` chain, extraction completion marker invalidated before a strengthened inventory — launcher, server binary, pinned wheel hash, non-empty Maps with Town01/Town02 `.umap`, each a regular in-tree file by `lstat` with minimum plausible sizes and ELF magic on the binary — rewritten only after it passes, and invalidated before any re-extraction deletion; offline mock checks 38/38, runnable without the Modal SDK) | not tested: Q10 acceptance trials, Q11 guarded execute path, carla.command batch execution, contact completeness, dedicated-host properties | decision requested: derived-stripe substitution acceptance (§4) and probe scope exception (header); dedicated-host designation still required for T24 qualification.`
