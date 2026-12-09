"""Write a self-contained visual comparison of two fresh kinematic rollouts."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from html import escape
import json
from pathlib import Path

from .evaluate import CAR_HALF_LENGTH, CAR_HALF_WIDTH, CAR_POLICIES, WALKER_POLICIES, run
from .scenario import ROLES, Scenario


def _policy(value, default, choices, flag):
    if value is None:
        return default
    if value not in choices:
        raise ValueError(f"{flag} must be one of: {', '.join(choices)}")
    return value


def make_report(scenario, *, role="car", baseline=None, candidate=None, car=None, walker=None):
    """Run one matched pair and keep their pre-action observations, not live states."""
    if role == "car":
        if car is not None:
            raise ValueError("--car is a fixed policy for --role walker")
        fixed = _policy(walker, "gap", WALKER_POLICIES, "--walker")
        baseline = _policy(baseline, "yield", CAR_POLICIES, "--baseline")
        candidate = _policy(candidate, "assertive", CAR_POLICIES, "--candidate")
        left = run(scenario, baseline, fixed, capture=True)
        right = run(scenario, candidate, fixed, capture=True)
    elif role == "walker":
        if walker is not None:
            raise ValueError("--walker is a fixed policy for --role car")
        fixed = _policy(car, "yield", CAR_POLICIES, "--car")
        baseline = _policy(baseline, "gap", WALKER_POLICIES, "--baseline")
        candidate = _policy(candidate, "walk", WALKER_POLICIES, "--candidate")
        left = run(scenario, fixed, baseline, capture=True)
        right = run(scenario, fixed, candidate, capture=True)
    else:
        raise ValueError("role must be car or walker")

    fixed_role = "walker" if role == "car" else "car"
    pairs = tuple(zip(left[1], right[1]))
    first_change = next((a["tick"] for a, b in pairs if a["actions"][role] != b["actions"][role]), None)
    first_fixed_change = next(((a, b) for a, b in pairs
                               if a["actions"][fixed_role] != b["actions"][fixed_role]), None)
    response_tick = None
    if first_fixed_change is not None and first_change is not None:
        a, b = first_fixed_change
        if (first_change < a["tick"]
                and getattr(a["observed"], role) != getattr(b["observed"], role)):
            response_tick = a["tick"]

    def pack(arm):
        result, frames = arm
        return {"policies": result["policies"], "metrics": result["metrics"], "frames": [
            {"observation_tick": f["observed"].tick, "action_tick": f["tick"],
             "car": asdict(f["observed"].car), "walker": asdict(f["observed"].walker),
             "actions": f["actions"]} for f in frames
        ]}

    return {"scenario": scenario.manifest(), "changed_role": role, "fixed_role": fixed_role,
            "first_changed_action_tick": first_change, "response_action_tick": response_tick,
            "car_proxy_m": [CAR_HALF_LENGTH, CAR_HALF_WIDTH],
            "baseline": pack(left), "candidate": pack(right)}


def _script_data(value):
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            .replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e"))


def _metrics(arm):
    m = arm["metrics"]
    rows = []
    for role in ROLES:
        data = m["progress"][role]
        time = data["completion_time_s"]
        outcome = f"completed at {time:.2f} s" if data["goal_reached"] else "not completed"
        rows.append(f"<li>{role.title()}: {outcome}; "
                    f"{data['axis_progress_fraction']:.1%} axis progress</li>")
    rows.extend((f"<li>Proxy overlap episodes: {m['approximate_overlap_episodes']}</li>",
                 f"<li>Both centers in crossing: {m['conflict_zone_center_cooccupancy_ticks']} ticks</li>",
                 f"<li>Minimum signed clearance: {m['minimum_signed_point_to_car_box_clearance_m']:.2f} m</li>"))
    return "<ul>" + "".join(rows) + "</ul>"


def _panel(key, title, arm):
    car, walker = (escape(arm["policies"][role]) for role in ROLES)
    return (f'<section aria-labelledby="{key}-heading"><h2 id="{key}-heading">{title}</h2>'
            f'<p>Car: <b>{car}</b> · pedestrian: <b>{walker}</b></p>'
            f'<canvas id="{key}" width="640" height="340" '
            f'aria-label="{title} simulated car and pedestrian positions"></canvas>'
            f'<p id="{key}-state" class="frame">Use JavaScript to inspect positions and actions.</p>'
            f'{_metrics(arm)}</section>')


def render_html(report):
    scenario = report["scenario"]
    source = scenario["source"]
    start = (f"initialized from kinematic trace state at source tick {source['tick']}"
             if source["kind"] == "kinematic_trace_state" else "seeded start")
    reasons = report["first_changed_action_tick"], report["response_action_tick"]
    change = str(reasons[0]) if reasons[0] is not None else "none"
    reaction = str(reasons[1]) if reasons[1] is not None else "not observed"
    changed_role = escape(report["changed_role"])
    fixed_role = escape(report["fixed_role"])
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>OpenPolicyGrid · paired rollout comparison</title>
<style>
:root{{color-scheme:light dark}}body{{max-width:78rem;padding:1rem;margin:auto;font:1rem/1.5 system-ui,sans-serif}}
.arms{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr));gap:1rem}}section{{min-width:0}}
canvas{{width:100%;height:auto;border-radius:.4rem;display:block}}
.frame{{min-height:4.4em;font-variant-numeric:tabular-nums}}button,input{{font:inherit}}button{{margin:.2rem}}
input{{width:100%}}li{{margin:.1rem 0}}h2{{margin-bottom:.15rem}}
</style>
<main>
<h1>Paired rollout comparison</h1>
<p><strong>Two fresh kinematic simulations</strong>, not recorded playback or a reenactment of original inputs.
No human-intent inference, CARLA dynamics, physical-contact detection, or road-safety inference.</p>
<p>Seed {scenario['seed']} · {escape(start)} · {scenario['horizon_ticks']} evaluation steps.
Changed role: {changed_role}. Fixed role: {fixed_role}.</p>
<p>First different {changed_role} action tick: <strong>{change}</strong>.
Later {fixed_role} action difference after observing a changed {changed_role} pose: <strong>{reaction}</strong>.</p>
<div><button type="button" id="play">Play</button>
<button type="button" id="change">Show policy difference</button>
<button type="button" id="response">Show later response</button></div>
<label for="scrub">Shared observation tick</label><input type="range" id="scrub" min="0" value="0">
<p id="clock">Pre-action observations are shown; summary metrics below cover the full horizon.</p>
<p>Blue box: car proxy footprint · pink circle: pedestrian center (orange on proxy overlap) · gold marks: goal gates.
The same world scale is used in both panels.</p>
<div class="arms">{_panel('baseline', 'Baseline', report['baseline'])}{_panel('candidate', 'Candidate', report['candidate'])}</div>
</main>
<script type="application/json" id="report-data">{_script_data(report)}</script>
<script>
{_SCRIPT}
</script>
</html>"""


_SCRIPT = """
'use strict';
const byId=id=>document.getElementById(id);
const data=JSON.parse(byId('report-data').textContent);
const scrub=byId('scrub'), clock=byId('clock'), play=byId('play');
const arms=['baseline','candidate'], colors={car:'#7dd3fc',walker:'#f9a8d4'};
const road=data.scenario.road, goals=data.scenario.goals;
const n=data.baseline.frames.length;
const [halfLength,halfBreadth]=data.car_proxy_m;
let left=-12,right=10,bottom=-7,top=6;
for(const arm of arms){
  for(const f of data[arm].frames){
    for(const actor of [f.car,f.walker]){
      left=Math.min(left,actor.x-3);right=Math.max(right,actor.x+3);
      bottom=Math.min(bottom,actor.y-3);top=Math.max(top,actor.y+3);
    }
  }
}
right=Math.max(right,goals.car_x+2);
top=Math.max(top,goals.walker_y+2);
scrub.max=n-1;
const contexts=Object.fromEntries(arms.map(arm=>[arm,byId(arm).getContext('2d')]));
let timer=null;
function draw(arm,i){
  const ctx=contexts[arm], f=data[arm].frames[i];
  const dx=f.walker.x-f.car.x, dy=f.walker.y-f.car.y;
  const c=Math.cos(f.car.yaw), s=Math.sin(f.car.yaw);
  const overlap=Math.abs(dx*c+dy*s)<=halfLength && Math.abs(-dx*s+dy*c)<=halfBreadth;
  if(ctx){
    const w=ctx.canvas.width,h=ctx.canvas.height;
    const scale=Math.min((w-24)/(right-left),(h-24)/(top-bottom));
    const ox=w/2-(left+right)*scale/2, oy=h/2+(bottom+top)*scale/2;
    const x=value=>ox+value*scale, y=value=>oy-value*scale;
    const hw=road.half_width, cw=road.crossing_half_width, cx=road.crossing_x, cy=road.center_y;
    ctx.fillStyle='#16342f';ctx.fillRect(0,0,w,h);
    ctx.fillStyle='#353e4e';ctx.fillRect(0,y(cy+hw),w,2*hw*scale);
    ctx.fillStyle='#6b778d';ctx.fillRect(x(cx-cw),y(cy+hw),2*cw*scale,2*hw*scale);
    const line=(x1,y1,x2,y2)=>{ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();};
    ctx.strokeStyle='#d4d7de';ctx.setLineDash([8,8]);line(0,y(cy),w,y(cy));ctx.setLineDash([]);
    ctx.strokeStyle='#fbbf24';line(x(goals.car_x),y(cy),x(goals.car_x),y(cy-hw));
    line(x(cx-cw),y(goals.walker_y),x(cx+cw),y(goals.walker_y));
    for(const role of ['car','walker']){
      ctx.beginPath();
      ctx.strokeStyle=colors[role];
      ctx.globalAlpha=.42;
      const trajectory=data[arm].frames;
      // Bound drawing cost for long scenarios, while showing the exact current position.
      const stride=Math.max(1,Math.ceil(i/400));
      ctx.moveTo(x(trajectory[0][role].x),y(trajectory[0][role].y));
      for(let j=1;j<i;j+=stride) ctx.lineTo(x(trajectory[j][role].x),y(trajectory[j][role].y));
      ctx.lineTo(x(f[role].x),y(f[role].y));ctx.stroke();
      ctx.globalAlpha=1;
    }
    ctx.save();ctx.translate(x(f.car.x),y(f.car.y));ctx.rotate(-f.car.yaw);
    ctx.fillStyle=colors.car;
    ctx.fillRect(-halfLength*scale,-halfBreadth*scale,2*halfLength*scale,2*halfBreadth*scale);
    ctx.strokeStyle='#082f49';line(0,0,halfLength*scale,0);ctx.restore();
    ctx.beginPath();ctx.arc(x(f.walker.x),y(f.walker.y),5,0,2*Math.PI);
    ctx.fillStyle=overlap?'#fb923c':colors.walker;ctx.fill();
  }
  function info(role){
    const p=f[role], a=f.actions[role];
    const command=role==='car' ? 'throttle '+a.throttle.toFixed(2)+', brake '+a.brake.toFixed(2)
      : 'commanded speed '+a.speed.toFixed(2);
    return (role==='car'?'Car':'Pedestrian')+' ('+p.x.toFixed(2)+', '+p.y.toFixed(2)+') m, '
       +p.speed.toFixed(2)+' m/s; '+command;
  }
  byId(arm+'-state').textContent=info('car')+' · '+info('walker')+(overlap?' · Proxy overlap':'');
}
function show(i){
  i=Math.max(0,Math.min(n-1,i));
  scrub.value=i;
  for(const arm of arms) draw(arm,i);
  const f=data.baseline.frames[i];
  clock.textContent='Observation tick '+f.observation_tick+' ('+
    (f.observation_tick*data.scenario.step_seconds).toFixed(2)+' s), before applying action tick '+
    f.action_tick+'. Summary metrics cover the full horizon ('+data.scenario.horizon_ticks+' steps).';
}
function stop(){
  if(timer!==null) window.clearInterval(timer);
  timer=null; play.textContent='Play';
}
scrub.addEventListener('input',()=>{stop();show(Number(scrub.value));});
play.addEventListener('click',()=>{
  if(timer!==null){stop();return;}
  if(n<2)return;
  if(Number(scrub.value)===n-1)show(0);
  play.textContent='Pause';
  timer=window.setInterval(()=>{
    const i=Number(scrub.value)+1;
    show(i);
    if(i>=n-1)stop();
  },data.scenario.step_seconds*1000);
});
function addJump(button,tick){
  const el=byId(button);
  el.disabled=tick===null;
  el.addEventListener('click',()=>{if(tick!==null){stop();show(tick-1);}});
}
addJump('change',data.first_changed_action_tick);
addJump('response',data.response_action_tick);
show(0);
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="kinematic scenario manifest JSON")
    parser.add_argument("output", type=Path, help="new standalone HTML file")
    parser.add_argument("--role", choices=ROLES, default="car", help="role whose policy is changed")
    parser.add_argument("--baseline")
    parser.add_argument("--candidate")
    parser.add_argument("--car", choices=CAR_POLICIES, help="fixed car for --role walker")
    parser.add_argument("--walker", choices=WALKER_POLICIES, help="fixed pedestrian for --role car")
    args = parser.parse_args(argv)
    try:
        with args.manifest.open(encoding="utf-8") as stream:
            scenario = Scenario.from_manifest(json.load(stream))
        report = make_report(scenario, role=args.role, baseline=args.baseline, candidate=args.candidate,
                             car=args.car, walker=args.walker)
        html = render_html(report)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(html)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
