# Install and run locally

OpenPolicyGrid uses Python 3.10 or newer. Its default kinematic simulator
and command-line tools have no third-party runtime dependencies. The project
is installed from this checkout, not from a package index.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install .
opg --help
```

On Windows, run the Python and `opg` executables in `.venv\Scripts`
directly instead of activating the environment.

From an uninstalled checkout, run `python -m opg` instead. Existing module
commands such as `python -m opg.server` and `python -m opg.replay` still work.
The distribution is named `openpolicygrid`; the Python modules are under
`opg`.

## First run

```sh
opg local-demo ./demo-output
```

Use a new output directory. The demo writes a trace, a reactive comparison,
and a playback HTML file. It uses scripted manual-mode input and a separate
reference-policy process, not a human in a real browser. See [DEMO.md](DEMO.md)
for both role assignments, and use `opg server --help` for the interactive
room. The room listens on loopback.

An offline install is also possible with `setuptools>=61` and `wheel`
already installed in the current environment:

```sh
python -m pip install --no-index --no-build-isolation --no-deps .
```

The CARLA backend is optional and needs its own compatible client and
running server. Do not interpret kinematic results as physics or claim real
browser behavior without running the browser regression. See
[CARLA_PREFLIGHT.md](CARLA_PREFLIGHT.md) and
[BROWSER_VALIDATION.md](BROWSER_VALIDATION.md).
