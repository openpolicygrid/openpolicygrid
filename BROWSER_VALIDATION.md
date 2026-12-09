# Real-browser local smoke test

This optional test runs the simulator on loopback, starts a separate `opg.policy`
process, and opens the served page in **actual Chromium**. It changes roles in
fresh rooms: browser car + Python pedestrian, then browser pedestrian + Python
car. Real browser keydown must change the manual actor's position. Keyup must
stop it and produce a neutral command in the room trace. While the key stays
held, the test waits for a trace row with a manual movement command and a
separate policy command applied **on the same tick**. This proves simultaneous
command delivery, not that the policy reacted to the manual action. The test
also exercises the page's Leave button without mocking the DOM or network.

On a Linux/macOS development host with Python 3.10+ and a working Chromium
sandbox, install the optional Playwright package and its matching headless
browser from [the official Playwright guide](https://playwright.dev/python/docs/browsers):

```sh
python -m pip install playwright
python -m playwright install --only-shell chromium
OPG_REQUIRE_REAL_BROWSER=1 python -m unittest discover -s tests -p test_browser_e2e.py -v
```

Alternatively, if the host already has a compatible packaged Chromium, set
`OPG_CHROMIUM_EXECUTABLE` to its executable path. Chromium's sandbox stays
enabled in either case. An ordinary test-suite run skips this test when its
optional dependencies are absent. The explicit command above fails rather than
silently skipping for missing Playwright/Chromium on Linux/macOS.

**Current verification:** Playwright Python was present in the managed workspace,
but no Chromium executable was available. Its supported Headless Shell download
was denied with HTTP 403. The real-browser test did not run here. The Node event
harness and HTTP tests are separate and do not substitute for real browser
evidence. This test also cannot verify mobile touch, browser input latency,
CARLA, or real-world vehicle behavior.
