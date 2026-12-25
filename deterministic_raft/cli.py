"""DeterministicRaft command-line interface.

Commands:
  deterministic_raft run    --nodes 5 --seed 42 --faults chaos --steps 20000 [--timeline out.svg]
  deterministic_raft check  --seeds 300 --faults chaos [--nodes 5 --steps 5000]
  deterministic_raft replay --seed N [--nodes 5 --faults chaos --steps 20000]

All four commands also take --membership (single-server membership churn mode) and
--nemesis JSON (a declarative fault schedule, serialized by NemesisSchedule.to_json;
see deterministic_raft/nemesis.py). A violation replay hint quotes the schedule back verbatim,
so a nemesis-driven failure reproduces byte-for-byte from its printed command.

Every command asks both oracles: the invariants inside the nodes after every step, and
whether what the clients saw is linearizable (it costs less than a hundredth of the run).

Exit codes:
  0  success (all invariants held, client view linearizable, replay identical)
  1  a violation of either kind (the message contains the replay command)
  2  usage error (bad arguments, a count below 1; argparse default)
  3  undetermined: no violation, but a client-view search ran out of budget
  4  nothing checked: `check` ended without one client answer to look at
"""

from __future__ import annotations

import argparse
import sys
from typing import cast

from . import __version__
from .cluster import Cluster, RunResult
from .invariants import InvariantViolation
from .linearizability import LinearizabilityResult, check
from .nemesis import NemesisSchedule
from .report import render_report
from .timeline import render_timeline

EXIT_OK = 0
EXIT_VIOLATION = 1
EXIT_USAGE = 2
EXIT_UNDETERMINED = 3
EXIT_NOTHING_CHECKED = 4


def _execute(nodes: int, seed: int, faults: str, steps: int, membership: bool = False,
             nemesis: NemesisSchedule | None = None,
             ) -> tuple[RunResult, LinearizabilityResult, str]:
    """One run, the verdict on what its clients saw, and the command that replays it."""
    cluster = Cluster(num_nodes=nodes, seed=seed, faults=faults, membership=membership,
                      nemesis=nemesis)
    result = cluster.run(steps)
    return result, check(cluster.history), cluster.checker.replay_hint


def _exit_code(verdict: LinearizabilityResult) -> int:
    if verdict.undetermined:
        return EXIT_UNDETERMINED
    return EXIT_OK if verdict.linearizable else EXIT_VIOLATION


def _client_view(verdict: LinearizabilityResult, replay: str) -> str:
    if verdict.undetermined:
        return f"client view: UNDETERMINED ({verdict.message})"
    if not verdict.linearizable:
        return f"client view: NOT LINEARIZABLE ({verdict.message}) -- reproduce with: {replay}"
    if not verdict.checked_ops:
        return "client view: nothing to check (no client operation completed)"
    return f"client view: linearizable ({verdict.checked_ops} operations checked)"


def _print_result(result: RunResult, verdict: LinearizabilityResult, replay: str) -> None:
    s = result.stats
    print(f"virtual time: {result.virtual_time} ms  ({result.steps} steps)")
    print(f"messages: sent={s['sent']} delivered={s['delivered']} "
          f"dropped={s['dropped']} duplicated={s['duplicated']}")
    print(f"elections started={s['elections']} leaderships won={s['leaders_elected']}")
    print(f"faults: partitions={s['partitions']} heals={s['heals']} "
          f"crashes={s['crashes']} resumes={s['resumes']}")
    committed = max((n["commit_index"] for n in result.final), default=0)
    print(f"commands: submitted={s['commands_submitted']} committed={committed} "
          f"config_changes={s['config_changes']}")
    print(f"invariants: OK ({s['invariant_checks']} checks, one after every step)")
    print(_client_view(verdict, replay))
    print(f"trace digest: sha256:{result.digest}")
    print("final logs:")
    for n in result.final:
        alive = "up  " if n["alive"] else "down"
        print(f"  n{n['id']} {alive} role={n['role']:<9} term={n['term']:<3} "
              f"commit={n['commit_index']:<4} applied={n['applied']:<4} "
              f"len={n['log_length']:<4} log sha256:{n['log_sha256']}")


def cmd_run(args: argparse.Namespace) -> int:
    print(f"deterministic_raft run: nodes={args.nodes} seed={args.seed} "
          f"faults={args.faults} steps={args.steps}")
    try:
        result, verdict, replay = _execute(args.nodes, args.seed, args.faults, args.steps,
                                           args.membership, args.nemesis)
    except InvariantViolation as violation:
        print(f"INVARIANT VIOLATION: {violation}")
        return EXIT_VIOLATION
    _print_result(result, verdict, replay)
    if args.timeline:
        svg = render_timeline(result.events, result.num_nodes, result.virtual_time,
                              title=(f"DeterministicRaft seed={result.seed} faults={result.faults} "
                                     f"nodes={result.num_nodes} steps={result.steps}"))
        with open(args.timeline, "w", encoding="utf-8", newline="\n") as f:
            f.write(svg)
        print(f"timeline written: {args.timeline}")
    return _exit_code(verdict)


def cmd_check(args: argparse.Namespace) -> int:
    print(f"deterministic_raft check: seeds 0..{args.seeds - 1} nodes={args.nodes} "
          f"faults={args.faults} steps={args.steps}")
    replays: list[str] = []  # one per violation, the first is printed at the end
    checks = client_ops = undetermined = unanswered = 0
    for seed in range(args.seeds):
        try:
            result, verdict, replay = _execute(args.nodes, seed, args.faults, args.steps,
                                               args.membership, args.nemesis)
        except InvariantViolation as violation:
            replays.append(violation.replay)
            print(f"  seed {seed}: VIOLATION {violation}")
            continue
        checks += result.stats["invariant_checks"]
        client_ops += verdict.checked_ops
        if verdict.undetermined:
            undetermined += 1
            print(f"  seed {seed}: {_client_view(verdict, replay)}")
        elif not verdict.linearizable:
            replays.append(replay)
            print(f"  seed {seed}: VIOLATION {_client_view(verdict, replay)}")
        elif not verdict.checked_ops:
            unanswered += 1
    print(f"seeds={args.seeds} faults={args.faults} invariant_checks={checks} "
          f"client_ops_checked={client_ops} "
          f"violations={len(replays)} undetermined={undetermined}")
    if unanswered:
        print(f"nothing checked in {unanswered} of {args.seeds} runs: no client got an answer")
    if replays:
        print("reproduce the first failure with:")
        print(f"  {replays[0]}")
        return EXIT_VIOLATION
    if undetermined:
        return EXIT_UNDETERMINED
    return EXIT_OK if client_ops else EXIT_NOTHING_CHECKED


def cmd_replay(args: argparse.Namespace) -> int:
    """Run the same configuration twice and prove the traces are byte-identical."""
    print(f"deterministic_raft replay: nodes={args.nodes} seed={args.seed} "
          f"faults={args.faults} steps={args.steps}")
    outcomes = []
    for attempt in (1, 2):
        try:
            outcomes.append(_execute(args.nodes, args.seed, args.faults, args.steps,
                                     args.membership, args.nemesis))
        except InvariantViolation as violation:
            print(f"attempt {attempt}: INVARIANT VIOLATION: {violation}")
            return EXIT_VIOLATION
    (a, verdict, replay), (b, _, _) = outcomes  # equal traces, equal client histories
    identical = a.trace == b.trace
    print(f"attempt 1 digest: sha256:{a.digest}")
    print(f"attempt 2 digest: sha256:{b.digest}")
    if not identical:  # would indicate a determinism bug in DeterministicRaft itself
        print("replay FAILED: traces differ")
        return EXIT_VIOLATION
    print(f"replay verified: {len(a.trace)} trace events, byte-identical")
    _print_result(a, verdict, replay)
    return _exit_code(verdict)


def cmd_report(args: argparse.Namespace) -> int:
    """Run once and write a self-contained HTML report (summary + timeline + verdict)."""
    print(f"deterministic_raft report: nodes={args.nodes} seed={args.seed} "
          f"faults={args.faults} steps={args.steps}")
    try:
        result, verdict, replay = _execute(args.nodes, args.seed, args.faults, args.steps,
                                           args.membership, args.nemesis)
    except InvariantViolation as violation:
        print(f"INVARIANT VIOLATION: {violation}")
        return EXIT_VIOLATION
    svg = render_timeline(result.events, result.num_nodes, result.virtual_time,
                          title=(f"DeterministicRaft seed={result.seed} faults={result.faults} "
                                 f"nodes={result.num_nodes} steps={result.steps}"))
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(render_report(result, verdict, svg,
                              membership=args.membership, nemesis=args.nemesis))
    print(f"report written: {args.out}")
    print(_client_view(verdict, replay))
    return _exit_code(verdict)


def _nemesis_arg(text: str) -> NemesisSchedule:
    """argparse type for --nemesis: a serialized NemesisSchedule (bad ones exit 2)."""
    try:
        return NemesisSchedule.from_json(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _count(text: str) -> int:
    """argparse type for a count: with none of something, nothing would be checked."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deterministic_raft",
        description="Educational Raft verified by deterministic simulation testing.",
        epilog="exit codes: 0 ok, 1 violation, 2 usage error, 3 undetermined, "
               "4 nothing checked",
    )
    parser.add_argument("--version", action="version", version=f"deterministic_raft {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser, steps_default: int) -> None:
        p.add_argument("--nodes", type=_count, default=5, help="cluster size (default 5)")
        p.add_argument("--faults", choices=["none", "light", "chaos"], default="none",
                       help="fault profile (default none)")
        p.add_argument("--steps", type=_count, default=steps_default,
                       help=f"simulator steps (default {steps_default})")
        p.add_argument("--membership", action="store_true",
                       help="membership mode: start with one server outside the "
                            "configuration and run deterministic single-server churn")
        p.add_argument("--nemesis", metavar="JSON", type=_nemesis_arg, default=None,
                       help="declarative fault schedule to run (JSON list of named "
                            "patterns; see deterministic_raft/nemesis.py); composes with the "
                            "fault profile and replays byte-identically")

    p_run = sub.add_parser("run", help="run one seeded simulation and print a digest")
    p_run.add_argument("--seed", type=int, default=0)
    common(p_run, 20_000)
    p_run.add_argument("--timeline", metavar="OUT.SVG",
                       help="write an SVG timeline of the run")
    p_run.set_defaults(fn=cmd_run)

    p_check = sub.add_parser("check", help="sweep many seeds: invariants and client view")
    p_check.add_argument("--seeds", type=_count, default=300,
                         help="number of seeds to sweep, 0..N-1 (default 300)")
    common(p_check, 5_000)
    p_check.set_defaults(fn=cmd_check)

    p_replay = sub.add_parser("replay",
                              help="reproduce a run exactly (runs twice, compares traces)")
    p_replay.add_argument("--seed", type=int, required=True)
    common(p_replay, 20_000)
    p_replay.set_defaults(fn=cmd_replay)

    p_report = sub.add_parser("report",
                              help="write a self-contained HTML report of one run")
    p_report.add_argument("--seed", type=int, default=0)
    common(p_report, 20_000)
    p_report.add_argument("--out", metavar="OUT.HTML", default="deterministic_raft-report.html",
                          help="output path (default deterministic_raft-report.html)")
    p_report.set_defaults(fn=cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return cast(int, args.fn(args))
    except ValueError as exc:
        # bad argument combinations rejected past argparse (e.g. a schedule naming a
        # node the cluster does not have) are usage errors, not crashes
        print(f"deterministic_raft: error: {exc}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
