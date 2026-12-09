# Check local terminal-preview prerequisites

Run the check on the Linux computer that will host the private preview.
Pass the **new directory name you intend to use later**, not an existing
room directory:

```sh
opg preview-doctor ./preview-session
```

For a portable archive, use the same arguments after the archive filename:

```sh
python3 -I ./openpolicygrid.pyz preview-doctor ./preview-session
```

The command prints one JSON report. It checks for Python 3.10 or newer,
POSIX process and anonymous pipe primitives, an ephemeral literal-loopback
bind and local HTTP round trip, and a safe output parent that can create
and remove a private scratch directory. It also checks whether the selected
output name is unused, including dangling symlinks. It does not create
or modify the selected path, resolve a host name, or contact any external
service. Successful scratch probes leave no file or directory behind.

- **`ready_for_local_preview`** (exit 0): these prerequisite checks passed.
  Use [the terminal preview guide](TERMINAL_PREVIEW.md) to launch the room.
- **`prerequisites_failed`** (exit 1): read the individual `checks`.
  For an existing target, choose a new name. For an unavailable or unsafe
  parent, choose an existing local directory you own, without symlink
  components. A failed loopback bind means the HTTP round trip was not
  attempted. A scratch cleanup failure is reported separately.

The report includes no paths, port numbers, host names, or raw exception
messages. It is a point-in-time check, not a reservation or a guarantee
that the next command will succeed. It does not start a simulation room,
launch a controller, or test human input, a browser, or CARLA.
