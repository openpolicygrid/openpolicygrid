"""Analyze local Room timing telemetry without loading controllers."""
import argparse
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median


SOURCES = {"command": "new", "hold": "held", "fallback": "watchdog"}


class Samples:
    def __init__(self):
        self.values = []

    def add(self, value):
        if (type(value) not in (int, float) or value < 0
                or not math.isfinite(value)):
            raise ValueError("Invalid millisecond sample")
        self.values.append(value)

    def report(self):
        ordered = sorted(self.values)
        if not ordered:
            return dict(n=0, p50=None, p95=None, max=None)
        return dict(n=len(ordered), p50=median(ordered),
                    p95=ordered[math.ceil(.95*len(ordered))-1], max=ordered[-1])


class Delivery:
    def __init__(self):
        self.counts = dict(new=0, held=0, watchdog=0)
        self.latency = Samples()

    def add(self, action, tick):
        source = action.get("source")
        if not isinstance(source, str) or source not in SOURCES:
            raise ValueError("Unknown applied action source")
        self.counts[SOURCES[source]] += 1
        if source == "command":
            queued = action.get("accepted_after_tick")
            if type(queued) is not int or not 0 <= queued < tick or tick-queued > 6:
                raise ValueError("Invalid accepted_after_tick")
            self.latency.add(action.get("enqueue_to_apply_ms"))

    def report(self):
        return dict(applied_ticks=self.counts,
                    enqueue_to_apply_ms=self.latency.report())


def summarize(records):
    iterator = iter(records)
    manifest = json.loads(next(iterator, "null"))
    if not isinstance(manifest, dict) or manifest.get("type") != "manifest":
        raise ValueError("Expected room trace manifest")
    if type(manifest.get("timing_schema")) is not int or manifest["timing_schema"] != 1:
        raise ValueError("This trace does not contain supported timing telemetry; record a new run")
    intervals = Samples()
    by_mode = defaultdict(Delivery)
    by_actor = defaultdict(Delivery)
    tick_count = 0
    for line_number, line in enumerate(iterator, 2):
        try:
            row = json.loads(line)
            tick_count += 1
            if not isinstance(row, dict) or type(row.get("tick")) is not int or row["tick"] != tick_count:
                raise ValueError("Expected consecutive ticks starting at 1")
            if not isinstance(row.get("timing"), dict) or "tick_interval_ms" not in row["timing"]:
                raise ValueError("Missing tick interval")
            interval = row["timing"]["tick_interval_ms"]
            if tick_count > 1:
                intervals.add(interval)
            elif interval is not None:
                raise ValueError("First tick interval must be null")
            applied = row.get("applied")
            if not isinstance(applied, dict):
                raise ValueError("Missing applied actions")
            for actor, action in applied.items():
                if not isinstance(action, dict):
                    raise ValueError("Invalid applied action")
                role, mode = action.get("role"), action.get("mode")
                if role not in ("car", "walker") or mode not in ("manual", "policy"):
                    raise ValueError("Invalid role/mode on applied action")
                by_mode[(role, mode)].add(action, tick_count)
                by_actor[(actor, role, mode)].add(action, tick_count)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"Line {line_number}: {exc}") from exc
    return dict(timing_schema=1, backend=manifest.get("backend"),
                target_step_seconds=manifest.get("step_seconds"),
                ticks=tick_count, wall_tick_interval_ms=intervals.report(),
                by_role_mode=[dict(role=role, mode=mode, **stats.report())
                              for (role, mode), stats in sorted(by_mode.items())],
                by_actor=[dict(actor=actor, role=role, mode=mode, **stats.report())
                          for (actor, role, mode), stats in sorted(by_actor.items())])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    args = parser.parse_args()
    try:
        with args.trace.open(encoding="utf-8") as records:
            report = summarize(records)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
