# T02 · Native simulator host — desk audit and blocked capability receipt

**Status: BLOCKED.** No approved dedicated GPU host exists for this project
today, so no native execution is authorized or unlocked by this document.
This is the desk-audit portion of T02 only: what the pinned source requires
from a host, what was verified without one, and the exact checklist a future
approved host must pass. No CARLA package was downloaded, installed, or run
for this audit, and no qualification item below is marked passed.

- Source pin: `729c849361b89388fab8581ec97c3824b7505e4f` (preview 0.75.0),
  audited on branch `work/T02-desk` at base `b74eda9`.
- Audit date: 2026-12-08 (desk machine described in §5).
- Card: T02 "Select a compatible native simulator host"; upstream registry
  U1 (CARLA) and U2 (ScenarioRunner) in plan `03-UPSTREAM.md`.

## 1. Proposed baseline

**CARLA 0.9.16 client and matching 0.9.16 server**, as a bounded feasibility
baseline for the existing adapter — not a forever dependency and not an
OPG-certified release. Grounds in the pinned source:

- `CARLA_ACCEPTANCE.md` §1 proposes exactly this pin and calls it "a
  proposed compatibility pin, not the latest CARLA or an OPG-certified
  release."
- The adapter enforces client/server version equality at runtime:
  `opg/carla_preflight.py` `_inspect_versions` fails the check when
  `client.get_client_version()` differs from `client.get_server_version()`,
  before any scenery inspection.
- Plan registry U1 records that OPG already targets 0.9.16 and treats the
  1.x/UE5 line as a migration candidate, not a drop-in upgrade.

A separate UE5/1.x migration question is recorded in §8. There is no dual
support in the pilot.

## 2. What the pinned source actually requires from a host

### 2.1 Adapter inventory at the pin

12 modules, 1,720 lines total (`opg/carla_*.py`):

| Module | Role |
| --- | --- |
| `carla_preflight.py` | Offline config validation + read-only live checks (versions, map, blueprints, lanes, crosswalk metadata) |
| `carla_engine.py` | Synchronous world session: settings apply/restore, spawn, batched controls, collision-sensor callbacks, tick |
| `carla_session.py` | Bounded episode session over the engine |
| `carla_episode.py` | Episode result shaping (contact evidence `not_assessed` in v1) |
| `carla_episode_check.py` | Offline verification of a recorded session result |
| `carla_run.py` | Guarded CLI: validate-only by default; `--execute` path for an operator-controlled run |
| `carla_plan.py` | Native-map episode plan validation |
| `carla_prepare.py` | Preparation/metadata gates before a session |
| `carla_gate.py` | Admission gate for native runs |
| `carla_observation.py` | Map-relative scoped observation projection (22 m scope radius) |
| `carla_policies.py` | Declarative rule policies over scoped observations |
| `carla_compare.py` | Native candidate comparison plumbing |

13 companion documents sit at the repository root (`CARLA_ACCEPTANCE.md`,
`CARLA_RUN.md`, `CARLA_PREFLIGHT.md`, `CARLA_VALIDATION.md`, and per-module
notes). 13 test files (`tests/test_carla*.py`, 64 tests) exercise the
adapter against injected fakes only; they do not verify a real server
(`CARLA_PREFLIGHT.md`, "Report and next step").

### 2.2 CARLA API surface actually used

The `carla` package is imported lazily in exactly three places
(`opg/carla_engine.py`, `opg/carla_preflight.py`, `opg/carla_run.py`), so
the kinematic preview and the offline paths never require it. Symbols the
adapter depends on:

- Connection: `carla.Client(host, port)`, `client.set_timeout(...)`,
  `client.get_client_version()`, `client.get_server_version()`,
  `client.get_world()`, `client.apply_batch_sync(commands, False)`.
- World/settings: `world.get_settings()`, `world.apply_settings(...)`
  (sets `synchronous_mode=True`, `fixed_delta_seconds=0.05`, then verifies
  by re-reading; restores the previous snapshot on exit and verifies the
  restoration), `world.tick()` / `world.tick(timeout)`,
  `world.get_blueprint_library()`, `world.get_map()`,
  `world.get_snapshot()`, `try_spawn_actor` / `spawn_actor`.
- Controls (batched, one batch per tick): `carla.command.ApplyVehicleControl`
  with `carla.VehicleControl`, `carla.command.ApplyWalkerControl` with
  `carla.WalkerControl(direction, speed)`, `carla.command.DestroyActor`.
- Blueprints: `vehicle.*` (car), `walker.pedestrian.*` (walker),
  `sensor.other.collision` (attached to the car; `sensor.listen(...)`
  callback records `sensor_frame` and the other actor's ID).
- Map queries (preflight, read-only): exact driving-lane `get_waypoint`
  lookups without projection to a nearby lane, and OpenDRIVE crosswalk
  polygons via the map's crosswalk metadata.
- Actor state: `get_transform()`, `get_velocity()`.

Not used at the pin: no Traffic Manager API is referenced anywhere in
`opg/carla_*.py` (verified by grep), and no camera/LiDAR sensors — contact
evidence comes only from the collision sensor, and episode v1 reports it as
`not_assessed` (`opg/carla_episode.py`). An empty callback stream is not
evidence of no contact (plan `02-BASELINE.md`).

**Desk-flagged compatibility risk (UNVERIFIED):** `opg/carla_engine.py`
reads `sensor.is_listening` as a property during cleanup. The 0.9.16
release changelog states `Sensor.is_listening` "was defined twice (property
and method), cleaned and clarified it as a method." If the 0.9.16 client
exposes it only as a method, the property-style read returns a bound method
(always truthy), which changes cleanup behavior. This must be checked
against the real 0.9.16 client on the host (checklist item Q7); it is not
asserted as breakage here.

### 2.3 Timing and determinism assumptions

- Simulated step is fixed at **0.05 s**; the engine raises if asked for any
  other timestep (`opg/carla_engine.py`: "CARLA timestep must be 0.05
  seconds"). OPG is the **only tick owner**; the runbook requires a
  dedicated world with no background traffic, no Traffic Manager, and no
  competing settings/tick clients (`CARLA_ACCEPTANCE.md` §2.3).
- Synchronous mode is applied and verified before ticking, and the prior
  settings are restored and verified afterwards; an unverified restoration
  makes the run `inconclusive` and the world must not be assumed reusable
  (`CARLA_RUN.md`).
- RPC timeouts are capped: 3 s default in live preflight (hard bound
  0 < timeout ≤ 30 s), and per-RPC timeouts capped at 3 s and by remaining
  plan budget in `carla_run.py`. These are cooperative budgets, not hard
  process deadlines.
- Determinism is **not established**: the runbook explicitly says it "is
  not a determinism experiment" and points at upstream synchronous-mode /
  per-run reload / command-batching discipline for repeated-physics claims.
  No physics substep configuration is set by the adapter at the pin.

### 2.4 Map and placement requirements

A host is not usable until one real crossing is surveyed on its loaded map:

- A `crosswalk.json` config naming the already-loaded map (short name, e.g.
  `Town01`), road geometry (`crossing_x`, `center_y`,
  `crossing_half_width`, `half_width`, meters, positive half-widths), and
  per-role blueprint + concrete `x/y/z` spawn location with optional yaw.
  No such config for any real map exists in the repository at the pin
  (verified: no `crosswalk*.json` file present).
- Geometry assumptions baked into preflight: car approaches along +x
  (spawn yaw within 20° of +x, on a driving lane, encountering a +x-aligned
  lane at the crossing x); walker approaches from −y, spawning off any
  driving lane and inside the stripe's x bounds.
- Known limits by design: an exact lane lookup is not a ground-support
  check; walker ground support stays `unverified`; car spawn height outside
  [−0.5, +2] m of the lane waypoint is a `needs_review` diagnostic; the
  crosswalk-polygon check samples points (2 m vertical tolerance) and is
  not a footprint or route check (`CARLA_PREFLIGHT.md`).

### 2.5 Network and ownership requirements

- Server RPC on TCP 2000 and stream on 2001 (upstream defaults). OPG's
  guarded paths fix the address to `127.0.0.1` (`carla_run.py`
  `_LOCAL_HOST`); the acceptance runbook's Docker example publishes both
  ports on loopback only and warns against host networking and public
  exposure of the OPG room.
- Exclusive ownership: one operator, one dedicated world, manual placement
  review acknowledged via `--exclusive-world --placement-reviewed` before
  any `--execute` run; the command does not load/reload maps, configure a
  Traffic Manager, destroy foreign actors, or retry a failed episode
  (`CARLA_RUN.md`).

## 3. Host requirements (desk-compiled)

| Requirement | Value | Source |
| --- | --- | --- |
| OS / arch | Dedicated Linux x86-64 host; Ubuntu 22.04 workstation (upstream package supports Ubuntu 20.04/22.04 and Windows 10/11; the card narrows to Linux x86-64) | T02 card; `CARLA_ACCEPTANCE.md` §1; CARLA 0.9.16 quick start |
| GPU | Dedicated NVIDIA GPU, RTX 2070-class or better, ≥ 8 GB VRAM | `CARLA_ACCEPTANCE.md` §1; quick start "Before you begin" |
| Disk | ~20 GB for the CARLA package, plus headroom for containers and traces | Quick start; `CARLA_ACCEPTANCE.md` §1 |
| Python | Intersection of OPG ≥ 3.10 (`pyproject.toml`) and CARLA 3.7–3.12 → **3.10–3.12**; Linux 0.9.16 wheels are x86-64, glibc 2.31+ | `pyproject.toml`; quick start; `CARLA_ACCEPTANCE.md` §1 |
| Client install | `pip install carla==0.9.16` in an isolated environment; pip ≥ 20.3 | `CARLA_ACCEPTANCE.md` §1; quick start |
| Server package | Tagged 0.9.16 workstation package (`CARLA_0.9.16.tar.gz` for Ubuntu; `AdditionalMaps_0.9.16.tar.gz` optional) or Docker image `carlasim/carla:0.9.16` with NVIDIA Container Toolkit, off-screen | 0.9.16 release page; `CARLA_ACCEPTANCE.md` §1 |
| Ports | 2000 (RPC) and 2001 (stream), loopback only | Quick start; `CARLA_ACCEPTANCE.md` §1 |
| Ownership | Exclusive, operator-authorized, private host; no competing tick/settings clients | T02 card; `CARLA_ACCEPTANCE.md` §2.3; `CARLA_RUN.md` |

Desk comparison performed 2026-12-08 against the two references the card
names: the 0.9.16 release page (Ubuntu/Windows packages and additional
maps listed; built from the `ue4/0.9.16` line) and the 0.9.16 quick start
(OS/GPU/disk/ports/Python requirements above). One staleness note: the
quick-start text still calls 0.9.15 "the latest release" in its download
section; the 0.9.16 release page itself is the authority for the pin. No
build was guessed from tags alone, and no package or image digest is
recorded because nothing was downloaded.

## 4. What the desk audit verified — and what it cannot

Verified without a host (this audit, 2026-12-08):

- Adapter inventory and API surface above, by direct inspection of the 12
  `opg/carla_*.py` modules at the pin (grep + read).
- Fake-CARLA test suite: `python3 -m unittest discover -s tests -p
  'test_carla*.py'` → **64 tests, OK** on this machine. This verifies
  adapter logic against injected fakes only.
- Offline preflight path exists and needs no CARLA install
  (`CARLA_PREFLIGHT.md`); the version-equality gate, settings
  apply/verify/restore logic, and guarded `--execute` contract are present
  in code as described.

Cannot be verified without an approved host (all NOT RUN, §6): real
client/server version reporting, map loading and blueprint availability,
lane/crosswalk queries against a real map, spawn clearance and walker
ground support, synchronous ticking behavior and frame sequencing,
collision-sensor callback delivery and completeness, settings restoration
on a real world, wall-clock pacing, and every acceptance trial. Passing
mocks does not authorize native work (plan `04-EXECUTION.md` rule 4).

## 5. Capability receipt for the only machine at hand — BLOCKED

Redacted receipt for this desk machine (the Muse VM), recorded so the
blocked state is explicit rather than assumed:

- OS/arch: Linux x86_64 (`uname -srm`: Linux 7.0.0-56-generic x86_64) —
  architecture compatible; OS is not an Ubuntu 22.04 workstation image.
- Python: 3.12.3 — inside the 3.10–3.12 intersection.
- GPU: **none** — `nvidia-smi` absent, no `/dev/nvidia*` devices.
- CARLA client: **not installed** (`import carla` →
  `ModuleNotFoundError`); no server package or image present.
- Disk: 128 GB free on the workspace volume — capacity is not the blocker.
- Operator authorization for native execution on this machine: **none**;
  it is a shared agent VM, not an exclusive simulator host. The ARM64 Pi
  mentioned in the runbook is likewise not a native simulator host (T02
  card).

**Receipt verdict: BLOCKED.** Missing requirements: dedicated NVIDIA GPU
(≥ 8 GB VRAM) with working driver, an operator-authorized exclusive host,
and the CARLA 0.9.16 server + matching client installed with recorded
digests. This blocked receipt is a valid planning result; it does not
unlock T21–T28 native execution.

## 6. Qualification checklist for a future approved host

Every item is **NOT RUN**. An item may be marked passed only with the named
evidence recorded on the host; "available AND compatible AND
operator-authorized" must all hold before native work unlocks.

| # | Item | Exact procedure / command | Evidence to record |
| --- | --- | --- | --- |
| Q1 | Operator authorization + exclusive ownership | Named operator confirms in writing: dedicated host, no other tick/settings clients during runs | Authorization note + host identifier (redacted as needed) |
| Q2 | OS/arch + GPU/driver | `uname -srm`; `nvidia-smi` (model, VRAM, driver version) | Command output; GPU ≥ RTX 2070-class, ≥ 8 GB VRAM |
| Q3 | Server package/image pinned | Download `CARLA_0.9.16.tar.gz` from the 0.9.16 release **or** `docker pull carlasim/carla:0.9.16`; hash what was obtained (`sha256sum` of tarball, or image digest from `docker images --digests`) | Package/image digest; never a tag alone |
| Q4 | Client pinned | Isolated env: `python3 -m pip install carla==0.9.16`; record `python3 --version`, wheel filename + hash | Python 3.10–3.12; wheel hash |
| Q5 | Server starts loopback-only | `./CarlaUE4.sh -RenderOffScreen -nosound` or the runbook's Docker command publishing `127.0.0.1:2000`/`2001` only; confirm ports not reachable off-host | Launch command; port listing |
| Q6 | Crossing surveyed + config written | Inspect one unsignalized crossing on the loaded map; author `crosswalk.json` per `CARLA_PREFLIGHT.md` shape from surveyed positions | Config file + its SHA-256; map name |
| Q7 | API-drift spot checks | In the client env, check `Sensor.is_listening` form (property vs method) against `opg/carla_engine.py` usage; confirm `carla.command` import path | Observed API form; any adapter fix filed separately |
| Q8 | Offline preflight | `python3 -m opg.carla_preflight crosswalk.json > evidence/preflight-offline.json` | Status `offline_valid`, exit 0 |
| Q9 | Live read-only preflight | `python3 -m opg.carla_preflight crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3 > evidence/preflight-live.json` | `version_match` pass with reported version string; overall status; every `needs_review`/`unverified` item dispositioned |
| Q10 | Acceptance trials | Per `CARLA_ACCEPTANCE.md` §3: `manual-car`, `manual-walker`, `contact-control`, each with predeclared horizon/budget, graceful Ctrl+C shutdown, timing + replay artifacts | Per-trial result + failure reasons; sequential `carla_frame` check; actor/sensor cleanup and settings restoration confirmed after each |
| Q11 | Guarded session path | `opg carla-run PLAN --car-spec … --walker-spec …` validate-only, then one `--execute --exclusive-world --placement-reviewed --result …` run; `opg carla-episode-check` on the result | Exit codes; session result file; episode-check verdict |
| Q12 | Receipt issued | Compile Q1–Q11 evidence into the capability receipt (available AND compatible AND operator-authorized) or a renewed blocked receipt naming the missing requirement | Receipt committed under `docs/native/` by the native runtime lead |

## 7. Missing pieces and open risks

- No surveyed crossing or `crosswalk.json` exists for any real map (§2.4);
  Q6 is real fieldwork on the host, not paperwork.
- No recorded server/client digests exist yet (Q3/Q4); T04's inventory
  likewise carries CARLA rows as UNVERIFIED until artifacts are obtained.
- Contact completeness is unproven by design: episode v1 reports
  `not_assessed`, and even zero reported sensor losses is not a
  completeness guarantee (`CARLA_ACCEPTANCE.md` §4). Native contact claims
  stay at "observed during window" or unknown until Q10 evidence says more
  (plan Gate C).
- Determinism of repeated physics outcomes is not established (§2.3);
  native comparisons (T27) inherit this until a determinism procedure is
  qualified.
- The `Sensor.is_listening` drift risk (§2.2) may require a small adapter
  fix once Q7 runs; that fix is outside T02's write scope.
- ScenarioRunner (U2) is not required for the first crossing; adopt only
  if a bounded scenario transfer beats the existing plan + anchors, pinned
  to the 0.9.16 line. No mandate to install.

## 8. UE5 / 1.x migration question (recorded, not pursued)

CARLA's 1.x/UE5 line is a separate migration candidate (registry U1), not a
drop-in upgrade of the 0.9.16 baseline. The pilot qualifies 0.9.16 only.
Revisit when: 0.9.16 qualification (Q1–Q12) is complete **and** a concrete
need appears (e.g., a required map, sensor, or physics behavior absent in
0.9.16), at which point the migration gets its own host-qualification pass
with old/new digests, compatibility results, and a rollback path. Old
results keep the 0.9.16 profile.

## 9. Handoff

`T02 | base b74eda9 | branch work/T02-desk | changed docs/native/host-candidate.md | unittest test_carla*.py: 64 pass / 0 fail / 0 skip (fakes only) | artifact: this blocked capability receipt | not tested: every host-dependent item Q1–Q12 | decision requested: none — native execution stays blocked until an operator-approved GPU host exists and Q1–Q12 pass.`
