# OpenPolicyGrid: crosswalk release gates

The contribution is a test where two independently controlled road users can react to each other, and a researcher can change just one participant and measure the difference. Use CARLA for physics. The toy backend tests the contract and the experiment machinery, not vehicle dynamics or road safety.

## One contract, two clocks

- **Benchmark track:** Reset from a versioned crosswalk scenario. Both actors decide from the same state at tick `n`; their actions apply at `n+1` unless the experiment declares a simulated delay. Do not inherit wall-clock leases, polling, or deadlines from the live room. A crashed controller is a recorded failure or invalid episode, not a silent substitution.
- **Live track:** One server owns the fixed simulation clock. Human input and external policies use the same role-specific observation and action interface. Record when an action was expected, received, and applied. Distinguish **planned hold** (client updates less often than the simulator), **missed update** (an expected action was late or missing), and **watchdog fallback**. The prototype's browser and sample policy poll more slowly than the 20 Hz simulator, so counting every hold as a miss is wrong.
- **Shared contract:** Define the coordinate frame and units, timestep, actor roles and footprint convention, road and route goals, conflict zone, initial state, seed, policy/build IDs, backend/map versions, and the mapping between simulation tick and backend frame. Keep participant observations scoped. A localhost spectator endpoint is fine for a trusted demo, but not for a scored match that claims restricted visibility.

## Three ways to run an episode

| Mode | Source of actor behavior | What it establishes |
| --- | --- | --- |
| Recorded playback | Read the saved states and events | What was observed. No simulator or controller runs. |
| Action-tape re-simulation | Reset the simulator and apply the logged action stream | Whether the same inputs reproduce outcomes to a stated tolerance. No fresh policy decisions. |
| Reactive rerun | Reset, then ask each controller to act on new observations | What changes under an intervention in the simulated world. |

## Benchmark gate

1. Publish clean-progress, deliberate-conflict, and no-progress fixtures. The scorer must distinguish them. Report per-role and joint route completion, time to goal, timeouts, conflict-zone co-occupancy, and minimum geometric clearance in metres. Label approximate overlap, backend-reported contact, and unavailable contact separately. A policy that waits forever has not succeeded.
2. Pair two controllers on identical starts and seeds. Replace one participant and check from the action traces that the unchanged counterpart actually responded to the changed behavior. An action-tape counterpart is a useful comparison, but not a reactive one. Vary approach speed, pedestrian start time or hesitation, and declared observation/actuation delay. Repeat with roles swapped and hold out scenario variants from tuning.
3. Report paired results and uncertainty with disclosed horizon, sample size, and invalid-run rules. Separate policy outcomes from infrastructure failures and count the latter. A single successful intervention proves the harness works; it does not establish that one policy is better or safer.

## Live CARLA gate

1. Pin the CARLA server/client versions, map, spawn configuration, and physics settings. Verify spawn, route and crosswalk alignment, yaw, and pedestrian direction in the local frame. Run a dedicated synchronous world with one tick owner. For repeated physics tests, enable fixed-step sync before reload, reload per repetition, and batch controls. [CARLA synchrony and determinism](https://carla.readthedocs.io/en/0.9.15/adv_synchrony_timestep/#physics-determinism).
2. Log the CARLA frame associated with each state, applied action, and event. Confirm a deliberate contact in the simulator and a clean crossing. Verify that late sensor events attach to the correct frame, relevant actor IDs are identified, and duplicate callbacks do not inflate episode collision counts. Mark incomplete sensor data unavailable. [CARLA collision sensor](https://carla.readthedocs.io/en/0.9.15/ref_sensors/#collision-detector).
3. Run a browser human and independent policy process in both role assignments. Verify disconnect fallback, role reuse, and cleanup of actors, sensors, and server settings. Record actual tick intervals, median and p95 command latency, and expected-update misses on named hardware. A fixed 50 ms simulated step is not proof of wall-clock 20 Hz. Save the scenario, command trace, episode summary, and test results so someone else can repeat the run.

Benchmark owns the runner, manifests, and scorer; live owns the adapter, timing, and client integration. Integration review owns the shared contract and signs off using those artifacts. Passing local tests does not verify CARLA. Passing both gates earns a verified crosswalk milestone, not a production or safety claim. Defer public hosting, account signup, rankings, and untrusted policy execution until access controls, isolation, and operations have their own release gates.
