# Architecture decisions and release boundaries

## Who owns time?

One environment has one authoritative tick owner. Participants choose **actions**, never next state or elapsed time. In a live encounter each role sees a consistent snapshot of tick n; independent actions are validated and applied at the eligible future tick. Only the authoritative room writes applied actions to evidence. The room can keep time while a person hesitates, but a benchmark must not allow deadlines/holds to change the scientific question without notice. Fixed simulation time (50 ms/step in the preview) does not imply real-time wall performance.

```text
human keyboard → manual client ┐                 trace + applied provenance (private)
caller model → local adapter   ├→ seat boundary → room/tick owner → engine ────┬───────┐
second independent participant ┘       ↑           ↑                         │       │
                            scoped state only     validated commands        │       │
                inspected native world OR kinematic dev, never both          │       │
         clean-stop + eligible capture ←────────────────────────────────────┘       │
         bound start → fresh arm A and fresh arm B → matched report        post-prime native
         immutable counterpart/config in each arm; its actions may differ   profile gate
```

| Decision | Chosen | Rejected / revisit condition |
|---|---|---|
| First deliverable | A single crosswalk and two interchangeable roles; same role contract for human and model | A city, policy training service or photorealistic renderer would delay testing the contribution. Expand after independent use. |
| State/controls | Car steer/throttle/brake and walker planar direction/speed; numeric ego/nearby/road. Walker chooses motion, not full-body balance. | Do not imply RGB, LiDAR, occlusion, proprioception or realism for pedestrian biomechanics. Add sensor capabilities only as separate observation classes. |
| Engine | Existing kinematic model as protocol reference; optional qualified native CARLA profile | No custom physics engine. Never infer native contact from toy overlap. |
| Controller hosting | Caller runs trusted local process; hosted policy clients send only bounded actions over scoped outbound connection | No user-supplied code running on platform; removes an entire tenant execution threat and GPU hosting burden. |
| Data and replay | Private append-only trace, existing receipts/hashes, frozen plan, two fresh simulations | Recording playback is historical; fresh counterpart may react differently. Native snapshot is not a portable world checkpoint. |
| Scientific outcome | Compare two candidates **conditional** on same opposite policy, starts, timing, observation capability, backend and horizon | Do not rank all agents on one score. Not contacting anybody is trivial if neither moves. |
| Optional deployment | Keep local runtime separately usable. Identity/edge/worker/storage appear only after private pilot earns hosting | No public exposure of current server, dependency on hosted account for local use, or promise of real-time native throughput. |

## Contracts an implementer must not collapse

**Role authority ≠ participant identity.** A signup session can request a single-use seat grant; grant is bound to room/role/epoch. Current private invites are not a multi-user authorization service. **Admission ≠ readiness ≠ action acceptance ≠ application.** A closed-loop result depends on observed *applied* inputs including hold/fallback. **Study time ≠ service time.** A run horizon is ticks; session deadlines and lease expiry are timestamped by monotonic wall clock. **A digest ≠ identity or permission.** It checks binding/integrity, not who wrote a model or whether recordings can be shared.

**Four evidence classes:** historical trace, fresh kinematic rollout, checked native episode, hosted exploratory interaction. Put class, role modes, observation capabilities, timing mode and completion reason on each report. Native positive callback and unknown contact coverage are compatible findings. A paired baseline/candidate comparison must never replace a missing physical observation with toy geometry.

## Vertical slice and seam placement

Keep existing `opg/server.py` + `opg/engine.py` + private JSONL policy wire stable for checkpoint A. Add focused fixtures/examples before changing implementation. At checkpoint B the new native contact sidecar and supervisor wrap the existing checked adapter. A new native live coordinator must **not** enable unsupported paired-start flags on the legacy server. At checkpoint C isolate ingress, identity, allocation and artifact store behind the hosted boundary. None should become mandatory imports in the Python zipapp. There is no cross-host tick consensus; bind one active owner per room and fail interrupted trials instead of migrating a clock.

**First architectural review points:** (1) an independently reacting counterpart and honest progress endpoints; (2) native map/profile calibration with positive contact control; (3) pilot value and external execution boundary. A code contribution that does not advance one of those proofs can wait. The architecture is for simulation research, not road deployment or safety certification.
