"""Real Chromium keyboard input against the local room and stand-alone policy."""

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]


def until(check, label, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result is not None:
            return result
        time.sleep(0.025)
    raise AssertionError(f"Timed out waiting for {label}")


@contextlib.contextmanager
def child(log, *args):
    with log.open("w", encoding="utf-8") as output:
        proc = subprocess.Popen([sys.executable, *args], cwd=ROOT,
                                stdout=output, stderr=subprocess.STDOUT)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                try:
                    # SIGTERM flushes the room's trace; SIGINT gives policy.py
                    # an opportunity to release its role before exiting.
                    if args[1] == "opg.policy" and os.name != "nt":
                        proc.send_signal(signal.SIGINT)
                    else:
                        proc.terminate()
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


def room_url(proc, log):
    output = log.read_text(encoding="utf-8")
    if proc.poll() is not None:
        raise AssertionError(f"Room exited before startup: {output}")
    match = re.search(r"(?m)^OpenPolicyGrid kinematic-dev: (http://127\.0\.0\.1:\d+)/$", output)
    return match[1] if match else None


def actor_state(base, policy, policy_log, role, check):
    if policy.poll() is not None:
        raise AssertionError(f"Policy exited early: {policy_log.read_text(encoding='utf-8')}")
    with urlopen(base + "/world", timeout=2) as response:
        frame = json.load(response)
    state = {entry["role"]: entry for entry in frame["actors"]}
    if len(state) == 2 and check(state[role]):
        return state[role]
    return None


def applied_manual(rows, role):
    return [(row["tick"], entry["action"]) for row in rows
            for entry in row["applied"].values()
            if (entry["role"], entry["mode"], entry["source"]) == (role, "manual", "command")]


def moved_and_released(commands, positive):
    moved = [tick for tick, action in commands if positive(action)]
    return moved and commands[-1][0] > moved[-1]


def flushed_rows(trace):
    # Read complete records only while the server is still appending.
    complete = trace.read_text(encoding="utf-8").split("\n")[1:-1]
    return map(json.loads, complete)


def concurrent_commands(rows, role, partner, positive):
    for row in rows:
        applied = row["applied"].values()
        manual = any((x["role"], x["mode"], x["source"]) == (role, "manual", "command")
                     and positive(x["action"]) for x in applied)
        policy = any((x["role"], x["mode"], x["source"]) == (partner, "policy", "command")
                     for x in applied)
        if manual and policy:
            return row["tick"]
    return None


@unittest.skipIf(os.name == "nt", "Graceful subprocess trace capture requires POSIX signals")
class RealBrowserTest(unittest.TestCase):
    def missing_runtime(self, reason):
        if os.environ.get("OPG_REQUIRE_REAL_BROWSER") == "1":
            self.fail(reason)
        self.skipTest(reason)

    def test_keyboard_against_external_policy_in_both_roles(self):
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            self.missing_runtime("Playwright Python is not installed; see BROWSER_VALIDATION.md")
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(
                    headless=True, chromium_sandbox=True,
                    executable_path=os.environ.get("OPG_CHROMIUM_EXECUTABLE"),
                )
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    self.missing_runtime("Chromium is not installed; see BROWSER_VALIDATION.md")
                raise
            with contextlib.closing(browser):
                for role, partner, button, key, axis in (
                    ("car", "walker", "Drive a car", "ArrowUp", "x"),
                    ("walker", "car", "Walk", "ArrowDown", "y"),
                ):
                    with self.subTest(manual=role, policy=partner):
                        self.exercise_role(browser, role, partner, button, key, axis)

    def exercise_role(self, browser, role, partner, button, key, axis):
        positive = (lambda action: action["throttle"] == 1) if role == "car" else (
            lambda action: action["speed"] > 0 and action["dy"] > 0)
        with tempfile.TemporaryDirectory(prefix="opg-browser-") as folder:
            trace = Path(folder) / "room.jsonl"
            server_log = Path(folder) / "server.log"
            policy_log = Path(folder) / "policy.log"
            with child(server_log, "-m", "opg.server", "--port", "0", "--trace", str(trace)) as server:
                base = until(lambda: room_url(server, server_log), "room URL")
                with child(policy_log, "-m", "opg.policy", partner, "--url", base,
                           "--seconds", "30") as policy, contextlib.closing(browser.new_page()) as page:
                    page.goto(base, wait_until="load", timeout=8000)
                    page.bring_to_front()
                    page.get_by_role("button", name=button, exact=True).click(timeout=5000)
                    page.get_by_text(re.compile(rf"^{role} controls active")).wait_for(timeout=5000)
                    self.assertTrue(page.evaluate("document.hasFocus()"), "Browser page must have focus")
                    initially = until(lambda: actor_state(base, policy, policy_log, role,
                                                          lambda state: state["speed"] == 0),
                                      "stationary manual actor alongside a policy actor")
                    page.keyboard.down(key)
                    try:
                        until(lambda: actor_state(base, policy, policy_log, role,
                                                  lambda state: state[axis] > initially[axis] + 0.08),
                              f"{role} motion from real browser keydown")
                        until(lambda: concurrent_commands(flushed_rows(trace), role, partner, positive),
                              "one applied tick with movement from the held key and a policy command")
                    finally:
                        page.keyboard.up(key)
                    until(lambda: actor_state(base, policy, policy_log, role,
                                              lambda state: state["speed"] == 0),
                          f"{role} to stop after real browser keyup")
                    until(lambda: True if moved_and_released(
                        applied_manual(flushed_rows(trace), role), positive) else None,
                          "flushed trace with an applied neutral command after keyup")
                    page.get_by_role("button", name="Leave to spectate", exact=True).click(timeout=5000)
                    page.get_by_text(re.compile(r"^Spectating")).wait_for(timeout=5000)
            self.assertEqual(server.returncode, 0, server_log.read_text(encoding="utf-8"))
            rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()][1:]
            commands = applied_manual(rows, role)
            moved = [tick for tick, action in commands if positive(action)]
            self.assertTrue(moved, "No applied browser movement command in trace")
            post = [action for tick, action in commands if tick > moved[-1]]
            self.assertTrue(post, "No applied neutral command after keyup")
            if role == "car":
                self.assertTrue(all(action["throttle"] == 0 and action["brake"] == 1 for action in post))
            else:
                self.assertTrue(all(action["speed"] == 0 for action in post))
            self.assertIsNotNone(concurrent_commands(rows, role, partner, positive),
                                 "No tick with both manual movement and an independent policy command")
