"""Render a static, offline reading view of an encounter study."""
from __future__ import annotations

import argparse
from html import escape
import json
import math
from pathlib import Path

from .capture_resolve import _validate as _validate_ticket
from .capture_study import SCHEMA as CAPTURE_STUDY_SCHEMA
from .encounter import _digest
from .encounter_plan import validate_plan
from .encounter_study import SCHEMA, SPEC_STUDY_SCHEMA
from .evaluate import RUNNER_VERSION
from .scenario import BACKEND
from .study import METRICS

_MAX_INPUT = 512 * 1024
_SCOPE = "descriptive_selected_ticks_from_one_recording_not_independent_trials"
_LABELS = dict(zip(METRICS, (
    "Both reached their goals", "Approximate overlap episodes",
    "Conflict-zone co-occupancy (ticks)", "Car progress", "Pedestrian progress",
), strict=True))


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate key in encounter study")
        result[key] = value
    return result


def _invalid_constant(_text):
    raise ValueError("Nonstandard JSON number in encounter study")


def load_study(stream):
    """Decode one bounded UTF-8 JSON study without ambiguous object keys."""
    raw = stream.read(_MAX_INPUT + 1)
    if len(raw) > _MAX_INPUT:
        raise ValueError("Encounter study exceeds 512 KiB")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys,
                          parse_constant=_invalid_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Encounter study must be a UTF-8 JSON object") from exc


def _metrics(value, horizon):
    if not isinstance(value, dict) or set(value) != set(METRICS):
        raise ValueError("Missing or unknown outcome metric")
    for key, number in value.items():
        if key.endswith("_fraction"):
            if type(number) not in (int, float) or not 0 <= number <= 1:
                raise ValueError("Out-of-range progress fraction")
        elif type(number) is not int or not 0 <= number <= (
            1 if key == "dual_completion" else horizon + 1
        ):
            raise ValueError("Out-of-range outcome count")
    return value


def _checked_rows(study):
    if (not isinstance(study, dict)
            or study.get("schema") not in (SCHEMA, SPEC_STUDY_SCHEMA)
            or any(
        study.get(key) != expected for key, expected in {
            "runner": RUNNER_VERSION, "backend": BACKEND,
            "physics_contact": "unavailable", "inference_scope": _SCOPE,
        }.items()
    )):
        raise ValueError("Unsupported encounter study schema, runner, or scope")
    plan = study.get("plan")
    validate_plan(plan)
    expected = SPEC_STUDY_SCHEMA if "candidate_spec" in plan else SCHEMA
    if study.get("schema") != expected:
        raise ValueError("Encounter study and plan versions do not match")
    if study.get("plan_sha256") != _digest(plan):
        raise ValueError("Encounter study plan hash does not match")
    pairs = study.get("pairs")
    if not isinstance(pairs, list) or len(pairs) != len(plan["cases"]):
        raise ValueError("Encounter study rows do not match the plan")
    role, horizon = plan["role"], plan["horizon_ticks"]
    rows = []
    for pair, case in zip(pairs, plan["cases"], strict=True):
        if (not isinstance(pair, dict) or type(pair.get("tick")) is not int
                or pair.get("tick") != case["tick"]
                or pair.get("scenario_sha256") != case["scenario_sha256"]):
            raise ValueError("Encounter study row does not match its planned start")
        left = _metrics(pair.get("baseline"), horizon)
        right = _metrics(pair.get("candidate"), horizon)
        deltas = pair.get("candidate_minus_baseline")
        if (not isinstance(deltas, dict) or set(deltas) != set(METRICS)
                or any(type(deltas[k]) not in (int, float)
                       or deltas[k] != right[k] - left[k] for k in METRICS)):
            raise ValueError("Outcome delta does not match its outcome pair")
        if ("first_intervention_action_difference_tick" not in pair
                or "reaction_witness" not in pair):
            raise ValueError("Encounter study row lacks reaction fields")
        first = pair["first_intervention_action_difference_tick"]
        witness = pair["reaction_witness"]
        if first is not None and (type(first) is not int or not 1 <= first <= horizon):
            raise ValueError("Invalid first action difference tick")
        reaction = None
        if witness is not None:
            if (not isinstance(witness, dict) or first is None
                    or witness.get(f"after_{role}_divergence") is not True
                    or witness.get(f"{role}_observations_differ") is not True):
                raise ValueError("Invalid counterpart reaction witness")
            reaction = witness.get("action_tick")
            if type(reaction) is not int or not first < reaction <= horizon:
                raise ValueError("Invalid counterpart reaction tick")
        rows.append((case["tick"], left, right, first, reaction))
    return plan, rows


def _outcome(metric, value):
    if metric == "dual_completion":
        return "Yes" if value else "No"
    if metric.endswith("_fraction"):
        return f"{value:.1%}"
    return str(value)


def _checked_capture(capture):
    if set(capture) != {"schema", "ticket", "trace_sha256", "scenario_sha256",
                        "plan_sha256", "study"}:
        raise ValueError("Malformed capture-study fields")
    ticket = _validate_ticket(capture["ticket"])
    study = capture["study"]
    plan, rows = _checked_rows(study)
    if (study["schema"] != SCHEMA
            or len(rows) != 1
            or ticket["tick"] != rows[0][0]
            or capture["trace_sha256"] != plan["trace_sha256"]
            or capture["scenario_sha256"] != plan["cases"][0]["scenario_sha256"]
            or capture["plan_sha256"] != study["plan_sha256"]):
        raise ValueError("Capture study does not match its ticketed start and plan")
    return study, plan, rows, ticket["tick"]


def _delta(metric, value):
    if math.isclose(value, 0, abs_tol=1e-12):
        return "0"
    if metric.endswith("_fraction"):
        return f"{value * 100:+.1f} pp"
    return f"{value:+d}"


def render_report(study):
    """Validate consumed study fields and return a deterministic HTML document."""
    capture_note = ""
    if isinstance(study, dict) and study.get("schema") == CAPTURE_STUDY_SCHEMA:
        study, plan, rows, captured_tick = _checked_capture(study)
        capture_note = (
            f"<p>Capture ticket: recorded tick {captured_tick}. "
            "This view checks the report's internal links, not the original trace or ticket frame bytes.</p>\n"
        )
    else:
        plan, rows = _checked_rows(study)
    role = {"car": "car", "walker": "pedestrian"}[plan["role"]]
    counterpart = "pedestrian" if role == "car" else "car"
    names = {key: escape(plan[key]) for key in ("baseline", "candidate", "fixed")}
    candidate = (f'declarative candidate <code>{names["candidate"]}</code>'
                 if "candidate_spec" in plan else f'<strong>{names["candidate"]}</strong>')
    sections = []
    for tick, left, right, first, reaction in rows:
        details = "".join(
            f'<tr><th scope="row">{_LABELS[metric]}</th><td>{_outcome(metric, left[metric])}</td>'
            f'<td>{_outcome(metric, right[metric])}</td><td>{_delta(metric, right[metric] - left[metric])}</td></tr>'
            for metric in METRICS
        )
        first_label = "No different intervention action observed" if first is None else f"Intervention first differed at rerun tick {first}"
        witness_label = ("No qualifying counterpart reaction witness observed" if reaction is None
                         else f"{counterpart.capitalize()} reaction witnessed at rerun tick {reaction}")
        sections.append(f"""<section><h2>Recorded tick {tick}</h2>
<p>{first_label}. {witness_label}.</p>
<table><thead><tr><th scope="col">Outcome</th><th scope="col">Baseline</th>
<th scope="col">Candidate</th><th scope="col">Candidate − baseline</th></tr></thead>
<tbody>{details}</tbody></table></section>""")
    count = len(rows)
    reacted = sum(row[4] is not None for row in rows)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>OpenPolicyGrid encounter study</title><style>
*{{box-sizing:border-box}}body{{font:1rem/1.5 system-ui,sans-serif;margin:2rem auto;padding:0 1rem;max-width:68rem;background:#f7fafb;color:#152531}}
section{{background:white;border:1px solid #bfced6;border-radius:.6rem;margin:1rem 0;padding:1rem;overflow:auto}}
aside{{background:#fff1d4;border-left:.3rem solid #95600a;padding:1rem}}
table{{border-collapse:collapse;width:100%;min-width:32rem}}th,td{{text-align:left;border-bottom:1px solid #bfced6;padding:.45rem}}
code{{overflow-wrap:anywhere}}
</style></head><body><main><h1>OpenPolicyGrid encounter study</h1>
<aside><strong>Exploratory, kinematic results only.</strong> Selected starts from one recording are correlated, not independent trials.
These comparisons are descriptive. Approximate overlap is not physical contact, and the results do not establish safety.</aside>
<p>The <strong>{role}</strong> changes from <strong>{names["baseline"]}</strong> to {candidate}.
The {counterpart} keeps the <strong>{names["fixed"]}</strong> policy, but can take different actions in each fresh run.</p>
<p>Seed {plan["seed"]} · Horizon {plan["horizon_ticks"]} ticks · {count} selected starts · {reacted} with a counterpart reaction witness</p>
<p>Plan SHA-256: <code>{study["plan_sha256"]}</code>. This identifies the local plan; it does not authenticate the study.</p>
{capture_note}<p>Recorded ticks identify starting states; rerun ticks start over within each comparison.
Progress differences are percentage points (pp). Absence of a witness is not proof the other participant would never react.</p>
{"".join(sections)}</main></body></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path, help="JSON from opg encounter-study or opg capture-study")
    parser.add_argument("output", type=Path, help="new HTML file; existing files are refused")
    args = parser.parse_args(argv)
    try:
        with args.study.open("rb") as source:
            rendered = render_report(load_study(source))
        with args.output.open("x", encoding="utf-8", newline="\n") as destination:
            destination.write(rendered)
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
