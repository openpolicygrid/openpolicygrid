"""Compare the exact captures from completed local paired-reference bundles."""

import argparse
import io
from itertools import islice
import json

from .encounter_cohort_plan import MAX_RECORDINGS, MIN_RECORDINGS, build_cohort_plan
from .encounter_cohort_run import run_cohort
from .encounter_study import load_plan
from .evidence_verify import _Problem
from .paired_verify import load_verified_paired_input

SCHEMA = "opg.paired-series.v1"


def paired_series(directories):
    """Verify all bundles, then run a matched cohort on their frozen inputs."""
    sources = list(islice(directories, MAX_RECORDINGS + 1))
    if not MIN_RECORDINGS <= len(sources) <= MAX_RECORDINGS:
        raise ValueError(f"Provide {MIN_RECORDINGS}..{MAX_RECORDINGS} paired-reference directories")

    bindings = []
    for ordinal, directory in enumerate(sources, 1):
        try:
            verified = load_verified_paired_input(directory)
            plan = load_plan(io.BytesIO(verified.plan_json))
        except _Problem as exc:
            raise ValueError(f"Recording {ordinal}: {exc.code}") from None
        except OSError:
            raise ValueError(f"Recording {ordinal}: input unavailable") from None
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValueError(f"Recording {ordinal}: invalid artifact or binding") from None
        bindings.append((io.BytesIO(verified.trace), plan))

    cohort = build_cohort_plan(plan for _, plan in bindings)
    result = run_cohort(cohort, bindings)
    return {
        "schema": SCHEMA,
        "input_scope": "verified_local_paired_reference_captures",
        "authenticity": "not_verified",
        "controller_identity": "not_verified",
        "cohort_plan": cohort,
        "cohort_result": result,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="+", metavar="DIR")
    args = parser.parse_args(argv)
    try:
        result = paired_series(args.directories)
        rendered = json.dumps(result, indent=2, sort_keys=True, allow_nan=False)
    except (ValueError, RuntimeError, RecursionError) as exc:
        parser.error(str(exc))
    print(rendered)


if __name__ == "__main__":
    main()
