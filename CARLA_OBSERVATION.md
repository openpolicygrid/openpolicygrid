# Map-relative CARLA policy observations

`opg.carla_observation.project_carla_observation(observation, plan=plan)`
accepts a role-scoped observation from the bounded CARLA episode runner.
`PROJECTION_SCHEMA` identifies this opt-in adapter as
`opg.carla-observation-projection.v1`. It does not change the episode or
private policy wire schemas.

- Local x and y are native x minus the planned crossing x and native y minus
  the road center y, in metres. Axes do not rotate: +x and +y retain their
  native directions. Yaw (radians), speed (m/s), and both widths are unchanged.
- The projected road has `crossing_x=0` and `center_y=0`. The supplied
  observation's road geometry must match the plan, including both widths.
- The result includes role, zero-based decision tick, native frame number,
  ego, nearby, and road. The native frame is metadata, not the decision tick.
  Only the supplied peer within the runner's 22 m scope is kept. An empty
  nearby list stays empty; it does not prove the scene is clear.
- No IDs, map paths, camera data, or extra simulator fields are propagated.
  The existing policy wire only serializes its own scoped fields, so the
  native frame is not sent on v1 wire requests.

This is an origin translation, not geometry fitting, occlusion estimation,
domain equivalence, or a guarantee that a trained policy transfers. No CARLA
import, connection, or native simulation is needed to use this function.
