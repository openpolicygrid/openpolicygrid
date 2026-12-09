"""Command-line entry point for the OpenPolicyGrid tools."""

import argparse
import sys
from importlib import import_module, metadata


# Only dispatch to bundled tools, keeping optional imports behind the chosen
# command. Existing Python module entry points remain unchanged.
COMMANDS = {
    "server": ("server", "start the loopback simulator"),
    "external-crossing-plan": ("external_crossing_plan", "freeze a crossing design for trusted external policies"),
    "external-crossing-compare": ("external_crossing_compare", "verify and compare two frozen external crossing arms"),
    "external-crossing-arm": ("external_crossing_arm", "record a strict crossing arm over caller-owned pipes"),
    "crossing-policy-plan": ("crossing_policy_plan", "freeze two local declarative crossing policies"),
    "crossing-policy-run": ("crossing_policy_run", "run a frozen pair of local crossing policies"),
    "crossing-onset-design": ("crossing_onset_design", "write a frozen scripted walker-onset design"),
    "crossing-onset-study": ("crossing_onset_study", "run the frozen walker-onset study"),
    "crossing-experiment": ("crossing_experiment", "compare two scripted controls in matched local rooms"),
    "preview-doctor": ("preview_doctor", "check local Linux preview prerequisites"),
    "preview-support": ("preview_support", "verify a private preview outcome and summarize without raw data"),
    "preview-seat-spec": ("preview_seat_spec", "write an illustrative local policy for one preview seat"),
    "manual-seat": ("manual_seat", "control one local paired seat from the terminal"),
    "captured-policy-handoff": ("captured_policy_handoff", "bundle and check a private derived comparison without raw trace"),
    "paired-room": ("paired_room", "launch a loopback room for independently controlled seats"),
    "practice": ("practice", "launch a local human-versus-policy practice room"),
    "room-status": ("room_status", "inspect local role slots and the current tick"),
    "room-check": ("room_check", "check compatibility and seat availability without joining"),
    "policy": ("policy", "join a local room with a bundled reference policy"),
    "policy-stdio": ("policy_stdio", "connect a trusted local policy over private pipes"),
    "policy-offline": ("policy_offline", "run a fresh offline scenario with a trusted local policy"),
    "policy-input": ("policy_input", "inspect the role-scoped model input contract"),
    "policy-plan": ("policy_plan", "predeclare a matched external policy comparison"),
    "policy-compare": ("policy_compare", "compare completed external policy runs against their plan"),
    "policy-suite": ("policy_suite", "predeclare and summarize multiple external policy comparisons"),
    "live-rule": ("live_rule", "run a local declarative policy in the live room"),
    "live-start-example": ("live_start", "write an example for configured local starting poses"),
    "replay": ("replay", "export playback of recorded states"),
    "evaluate": ("evaluate", "evaluate or compare reactive policies"),
    "encounter": ("encounter", "compare policies from a recorded encounter"),
    "encounter-catalog": ("encounter_catalog", "find reusable ticks in a recorded encounter"),
    "capture-resolve": ("capture_resolve", "verify a captured tick against its exact recording"),
    "capture-policy-room": ("capture_policy_room", "record a strict two-seat encounter and prepare a fresh policy case"),
    "capture-timing-design": ("capture_timing_design", "freeze a captured cohort and counterpart delay settings"),
    "capture-timing-study": ("capture_timing_study", "compare policy ranks across delays on captured starts"),
    "captured-policy-case": ("captured_policy_case", "bind a strict recorded encounter to a fresh external policy plan"),
    "captured-policy-compare": ("captured_policy_compare", "compare two external runs from a verified recorded encounter"),
    "capture-scenario": ("capture_scenario", "export a verified capture as a fresh offline scenario"),
    "capture-study": ("capture_study", "rerun a paired comparison from an exact capture"),
    "perturb-plan": ("perturb_plan", "predeclare small offsets from an exact capture"),
    "perturb-run": ("perturb_run", "measure action sensitivity around an exact capture"),
    "encounter-plan": ("encounter_plan", "freeze selected trace moments before comparing"),
    "encounter-study": ("encounter_study", "execute a frozen paired-encounter plan"),
    "encounter-cohort-plan": ("encounter_cohort_plan", "predeclare a study spanning distinct recordings"),
    "encounter-cohort-run": ("encounter_cohort_run", "run a predeclared recording cohort"),
    "encounter-report": ("encounter_report", "render a paired encounter study as offline HTML"),
    "compare-view": ("compare_view", "export an offline paired-run comparison"),
    "trace-audit": ("trace_audit", "audit a recorded Room trace without changing it"),
    "decision-export": ("decision_export", "export reconstructed observation and fresh action pairs"),
    "issued-export": ("issued_decision_export", "export fresh commands with exact server-issued observations"),
    "decision-split": ("decision_split", "partition issued exports by recording hash"),
    "decision-fit": ("decision_fit", "fit a small baseline on training recordings only"),
    "decision-score": ("decision_score", "score held-out action fit and optional fresh outcomes"),
    "decision-policy": ("decision_policy", "run a fitted baseline as a trusted live policy"),
    "decision-probes": ("decision_probes", "diagnose frozen policies across matched fresh simulations"),
    "decision-support": ("decision_support", "check rollout observations against training support"),
    "termination-verify": ("termination_verify", "verify a strict trial termination against its recording"),
    "trial-audit": ("trial_audit", "verify both explicit first actions on simulation tick one"),
    "paired-verify": ("paired_verify", "verify the files and bindings of a paired reference"),
    "paired-pack": ("paired_pack", "package a completed local study for offline verification"),
    "paired-series": ("paired_series", "compare exact captures across verified recordings"),
    "receipt": ("receipt", "verify a clean-stop receipt against a Room trace"),
    "evidence": ("evidence", "bundle sanitized reports for a recorded Room trace"),
    "evidence-verify": ("evidence_verify", "check a local evidence bundle against its manifest"),
    "timing": ("timing", "summarize server-side command timing"),
    "timing-study": ("timing_study", "compare policies under fixed simulated delays"),
    "timing-factorial": ("timing_factorial", "separate observation and actuation delay effects"),
    "study": ("study", "compare policies across distinct scenario seeds"),
    "scenario-suite": ("scenario_suite", "run a predeclared suite of paired scenarios"),
    "carla-preflight": ("carla_preflight", "check a candidate CARLA setup"),
    "carla-plan": ("carla_plan", "compile explicit native CARLA geometry into an episode plan"),
    "carla-prepare": ("carla_prepare", "validate a CARLA episode plan offline by default"),
    "carla-episode-check": ("carla_episode_check", "check saved CARLA episode consistency without a simulator"),
    "carla-run": ("carla_run", "validate a planned CARLA run offline by default"),
    "carla-compare": ("carla_compare", "compare matched saved CARLA episode results"),
    "local-demo": ("local_demo", "generate a loopback demo and artifacts"),
}


def main(argv=None):
    """Dispatch a command, passing its arguments through unchanged."""
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="opg",
        description="Local OpenPolicyGrid tools.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="commands:\n" + "\n".join(
            f"  {name:<16} {description}" for name, (_, description) in COMMANDS.items()
        ),
    )
    try:
        version = metadata.version("openpolicygrid")
    except metadata.PackageNotFoundError:
        version = "(uninstalled source checkout)"
    parser.add_argument("--version", action="version", version=f"%(prog)s {version}")
    parser.add_argument("command", metavar="COMMAND", choices=COMMANDS)
    if not args:
        parser.print_help()
        return
    selected = parser.parse_args(args[:1]).command
    module = import_module(f".{COMMANDS[selected][0]}", package="opg")
    # Several original entry points read sys.argv themselves. Keep their
    # behavior (including argparse's exit codes) rather than re-parsing flags.
    previous = sys.argv
    try:
        sys.argv = [f"opg {selected}", *args[1:]]
        return module.main()
    finally:
        sys.argv = previous


if __name__ == "__main__":
    sys.exit(main())
