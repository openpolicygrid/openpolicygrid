import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from opg.compare_view import make_report, render_html
from opg.evaluate import compare, compare_walkers
from opg.scenario import Scenario

ROOT = Path(__file__).resolve().parents[1]


def split_html(html):
    payload = re.search(r'<script type="application/json" id="report-data">(.*?)</script>',
                        html, re.DOTALL).group(1)
    js = re.search(r"<script>\s*(.*?)</script>", html, re.DOTALL).group(1)
    return payload, js


class CompareViewTest(unittest.TestCase):
    def test_paired_report_matches_benchmark_for_both_roles(self):
        scenario = Scenario.seeded(7)
        for changed, fixed, compare_fn in (("car", "walker", compare),
                                           ("walker", "car", compare_walkers)):
            with self.subTest(changed=changed):
                report = make_report(scenario, role=changed)
                expected = compare_fn(scenario)
                self.assertEqual(report["changed_role"], changed)
                self.assertEqual(report["first_changed_action_tick"],
                                 expected[f"first_{changed}_action_difference_tick"])
                self.assertEqual(report["response_action_tick"], expected[f"{fixed}_response"]["action_tick"])
                for arm in ("baseline", "candidate"):
                    frames = report[arm]["frames"]
                    self.assertEqual(report[arm]["metrics"], expected[arm]["metrics"])
                    self.assertEqual(len(frames), scenario.horizon_ticks)
                    self.assertEqual(frames[0]["observation_tick"], 0)
                    self.assertEqual(frames[-1]["action_tick"], scenario.horizon_ticks)
                    self.assertEqual(frames[-1]["observation_tick"], scenario.horizon_ticks - 1)
                    self.assertEqual(frames[0]["car"], scenario.manifest()["initial"]["car"])
                    self.assertNotEqual(frames[0]["car"], frames[-1]["car"])
                    self.assertNotEqual(frames[0]["walker"], frames[-1]["walker"])
                response = report["response_action_tick"]
                f, g = (report[a]["frames"][response-1] for a in ("baseline", "candidate"))
                self.assertNotEqual(f[changed], g[changed])
                self.assertNotEqual(f["actions"][fixed], g["actions"][fixed])

    def test_identical_and_nonreactive_controls_have_no_witness(self):
        scenario = Scenario.seeded(7)
        report = make_report(scenario, role="walker", candidate="gap")
        self.assertIsNone(report["first_changed_action_tick"])
        self.assertIsNone(report["response_action_tick"])
        self.assertEqual(report["baseline"], report["candidate"])
        report = make_report(scenario, role="walker", car="assertive")
        self.assertEqual(report["first_changed_action_tick"], 1)
        self.assertIsNone(report["response_action_tick"])

    def test_html_encodes_payload_and_policy_labels(self):
        report = make_report(Scenario.seeded(7, horizon_ticks=2))
        label = '</script><img src=x onerror="x()">&\u2028'
        report["baseline"]["policies"]["car"] = label
        html = render_html(report)
        payload, _ = split_html(html)
        self.assertEqual(json.loads(payload), report)
        self.assertNotIn("<", payload)
        self.assertNotIn(label, html)
        self.assertIn("&lt;/script&gt;&lt;img", html)
        self.assertIn("not recorded playback", html)
        self.assertIn("No human-intent inference", html)
        self.assertIn("completed", html)
        self.assertNotRegex(html, r'(?i)<script\s+src=|\bfetch\s*\(')

    def test_real_cli_deterministic_exclusive_and_accepts_both_roles(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            manifest = directory / "start.json"
            manifest.write_text(json.dumps(Scenario.seeded(7, horizon_ticks=10).manifest()))
            path = directory / "pair.html"
            cmd = [sys.executable, "-m", "opg.compare_view", str(manifest)]
            opts = ["--role", "walker", "--baseline", "gap", "--candidate", "walk", "--car", "yield"]
            subprocess.run(cmd + [str(path)] + opts, cwd=ROOT, check=True)
            original = path.read_bytes()
            self.assertEqual(json.loads(split_html(original.decode())[0])["changed_role"], "walker")
            refused = subprocess.run(cmd + [str(path)] + opts, cwd=ROOT, capture_output=True)
            self.assertEqual(refused.returncode, 2)
            self.assertEqual(path.read_bytes(), original)
            second = directory / "second.html"
            subprocess.run(cmd + [str(second)] + opts, cwd=ROOT, check=True)
            self.assertEqual(second.read_bytes(), original)
            car_path = directory / "cars.html"
            subprocess.run(cmd + [str(car_path)], cwd=ROOT, check=True)
            self.assertEqual(json.loads(split_html(car_path.read_text())[0])["changed_role"], "car")
            for bad in (["--role", "walker", "--candidate", "assertive"], ["--car", "yield"]):
                failure = subprocess.run(cmd + [str(directory / "no.html")] + bad,
                                         cwd=ROOT, capture_output=True)
                self.assertEqual(failure.returncode, 2)
                self.assertFalse((directory / "no.html").exists())

    @unittest.skipUnless(shutil.which("node"), "Node unavailable; offline script harness not run")
    def test_offline_script_progresses_and_shared_jumps_are_observation_ticks(self):
        report = make_report(Scenario.seeded(7), role="walker")
        _, js = split_html(render_html(report))
        # Execute the inline program with a duck-typed DOM and canvas; this is
        # a JS control-flow/render-call check, not a genuine browser test.
        harness = r"""
const assert=require('node:assert/strict');
const input=JSON.parse(require('node:fs').readFileSync(0,'utf-8'));
const ids={};
const context=new Proxy({canvas:{width:640,height:340}},
{get(o,k){return k in o ? o[k] : ()=>{};}});
for(const id of ['report-data','scrub','clock','play','change','response',
    'baseline','candidate','baseline-state','candidate-state']){
  ids[id]={value:0,textContent:'',events:{},getContext(){return context;},
  addEventListener(type,handler){this.events[type]=handler;}};
}
ids['report-data'].textContent=JSON.stringify(input.report);
let tickfn=null;
global.window={setInterval(fn){tickfn=fn;return 1;},clearInterval(){tickfn=null;}};
global.document={getElementById:id=>ids[id]};
require('node:vm').runInThisContext(input.script);
assert.match(ids.clock.textContent,/Observation tick 0/);
assert.notEqual(ids['baseline-state'].textContent,ids['candidate-state'].textContent);
ids.response.events.click();
assert.match(ids.clock.textContent,/Observation tick 134 .*, before applying action tick 135/);
assert.notEqual(ids['baseline-state'].textContent,ids['candidate-state'].textContent);
ids.play.events.click(); assert.ok(tickfn);
tickfn(); assert.match(ids.clock.textContent,/Observation tick 135/);
ids.change.events.click(); assert.equal(tickfn,null);
assert.match(ids.clock.textContent,/Observation tick 0/);
ids.scrub.value=399;ids.scrub.events.input();
assert.match(ids.clock.textContent,/Observation tick 399 .*action tick 400/);
"""
        subprocess.run(["node", "-e", harness], input=json.dumps({"report": report, "script": js}),
                       text=True, cwd=ROOT, check=True)


if __name__ == "__main__":
    unittest.main()
