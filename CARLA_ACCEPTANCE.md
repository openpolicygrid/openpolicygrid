# CARLA crosswalk acceptance runbook

Use this on an authorized, **dedicated** simulator host. This is a proposed
validation procedure, not a report of a completed CARLA run. The local
development backend and fake-CARLA tests do not establish CARLA physics,
browser input latency, production readiness, or road safety.

## 1. Pin the runtime

Start with CARLA **0.9.16** server and Python client; this is a proposed
compatibility pin, not the latest CARLA or an OPG-certified release. Use an
x86-64 Ubuntu 22.04 workstation with a dedicated NVIDIA GPU (upstream recommends
RTX 2070-class or better and at least 8 GB VRAM), sufficient disk space
(upstream package estimate: about 20 GB; leave extra for containers and
traces), and Python 3.10–3.12. The Linux 0.9.16 wheels are x86-64 with glibc
2.31+. The ARM64 Pi is a candidate coding worker, not this simulator host.
[CARLA hardware and OS requirements](https://carla.readthedocs.io/en/0.9.16/start_quickstart/#before-you-begin)
· [0.9.16 wheels](https://pypi.org/project/carla/0.9.16/#files)

Use the [tagged workstation package](https://github.com/carla-simulator/carla/releases/tag/0.9.16)
or, on Linux with Docker and a working NVIDIA Container Toolkit, try the
[documented off-screen CARLA image](https://carla.readthedocs.io/en/0.9.16/build_docker/).
The following adapts the upstream Docker example to expose its RPC and stream
ports only on local loopback rather than using host networking. Keep the host
private and check local firewall policy as well. The adapted command has not
been run here. [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/)

```sh
docker pull carlasim/carla:0.9.16
docker run --rm --name opg-carla --runtime=nvidia \
  -e NVIDIA_VISIBLE_DEVICES=all -e NVIDIA_DRIVER_CAPABILITIES=all \
  -p 127.0.0.1:2000:2000 -p 127.0.0.1:2001:2001 \
  carlasim/carla:0.9.16 bash CarlaUE4.sh -RenderOffScreen -nosound
```

On that workstation, use an isolated Python environment and install the
matching client (`python -m pip install carla==0.9.16`). Record the server
package or image digest, client wheel, OPG revision, map, Python/OS/GPU,
driver, and browser version. Do not expose the OPG HTTP room publicly.

## 2. Prepare one crossing before starting OPG

1. Select one unsignalized crossing on the loaded map, with car travel along
   +x and pedestrian travel along +y. Inspect both actual approaches, actor
   headings, clearance, and walkable ground in CARLA. Create your own
   `crosswalk.json` using the shape in [CARLA_PREFLIGHT.md](CARLA_PREFLIGHT.md);
   do not reuse unverified coordinates from another map.
2. From the OPG project directory, run the offline then authorized live
   read-only checks. The live preflight does not load maps, alter the clock,
   spawn actors, subscribe to sensors, or tick. Stop on `failed`. Investigate
   and record any `needs_review`; neither status nor a successful exact lane
   sample proves usable pedestrian ground or unobstructed spawn.

   ```sh
   mkdir -p evidence
   python -m opg.carla_preflight crosswalk.json > evidence/preflight-offline.json
   python -m opg.carla_preflight crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3 > evidence/preflight-live.json
   ```

3. Start from a dedicated world with no background traffic, Traffic Manager,
   or competing settings/tick clients. Record initial world settings and
   relevant actor IDs before each trial. OPG is the only tick owner at a
   0.05 s simulated step. For claims about repeated physics outcomes, follow
   the pinned CARLA advice on synchronous mode before reload, per-run reload,
   and command batching; this runbook is not a determinism experiment.
   [CARLA synchrony and determinism](https://carla.readthedocs.io/en/0.9.16/adv_synchrony_timestep/#physics-determinism)

## 3. Run separate trials and save evidence

Execute from the OPG checkout with the matching client environment. Start the
room in the foreground, set `trial` to a distinct value per run, and stop it
normally with Ctrl+C so trace buffers and adapter cleanup run. Avoid retaining
authorization headers or browser storage in evidence.

```sh
trial=manual-car
python -m opg.server --carla-host 127.0.0.1 --carla-port 2000 \
  --carla-config crosswalk.json --trace "evidence/${trial}.jsonl"
# After normal shutdown, in that shell:
python -m opg.timing "evidence/${trial}.jsonl" > "evidence/${trial}-timing.json"
python -m opg.replay "evidence/${trial}.jsonl" "evidence/${trial}-playback.html"
```

| Trial | Participants | What to verify |
| --- | --- | --- |
| `manual-car` | Actual browser driver at `http://127.0.0.1:8765`; separate terminal: `python -m opg.policy walker --seconds 60` | Browser input moves the car, both roles have commands applied on the same tick, and the crossing is visually separated. |
| `manual-walker` | Actual browser pedestrian; separate terminal: `python -m opg.policy car --seconds 60` | Same checks with roles swapped. |
| `contact-control` | Two deliberately controlled actors in the isolated simulator only | A controlled low-speed contact produces a car-sensor callback whose `other_carla_actor_id` matches the episode pedestrian. Continue for extra ticks before leaving to collect delayed callbacks. No contact outside the simulated world is involved. |

For the clean trials, check movement, key-release response, and separation
visually; absence of a sensor event alone does **not** show a clean crossing.
After a clean pass, test command loss/disconnect and slot reuse: verify fallback
with the old actor ID and its lease expiry before rejoining. Log a target
horizon and wall-clock budget **before** testing (e.g. 60 s after both
participants join, plus a declared sensor collection window; this is a test
budget, not a latency target). Stop and mark incomplete on timeout, participant
loss, join failure, settings failure, or simulator/tick discontinuity. If a
stage needs longer, record the actual budget and reason and rerun with a new
artifact name. After each graceful stop, confirm that both participant actors
and attached sensors are gone and that pre-run world settings were restored.

## 4. Sign off only on observed results

- Keep the config, preflight reports, raw JSONL, timing summaries, replay files,
  and independent browser/CARLA observations. Save hashes of the config and
  traces, exact run parameters, and a per-trial result with failure reasons.
  Generated HTML is **recorded playback**, not CARLA re-simulation.
- Check sequential `carla_frame` values and that role IDs/modes identify the
  intended controller in each trace. Report wall tick interval and server
  enqueue-to-dispatch p50/p95/sample count by role/mode; neither a nominal 50 ms
  step nor dispatch timing measures keyboard-to-physics or browser rendering.
  Distinguish holds from watchdog fallback; holds alone are not missed updates.
- For positive contact, match `sensor_frame` to the originating state, not
  `collected_frame`, and retain late frames and duplicate callbacks. Buffer
  overflow, invalid events, or pending callbacks qualify the evidence; even
  zero reported losses is **not** a completeness guarantee. Keep missing
  evidence unverified, not “no collision.” [CARLA collision sensor](https://carla.readthedocs.io/en/0.9.16/ref_sensors/#collision-detector)

See [CARLA_VALIDATION.md](CARLA_VALIDATION.md) for adapter and contact semantics
and [RELEASE_GATES.md](RELEASE_GATES.md) for broader experiment requirements.
