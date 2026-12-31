# Principles
Checked: 2026-12-31

One page for the next person who changes this code, and for anyone asked to explain it.

## Product principles
- It runs Raft in a pretend world, where clock, network and chance come from one seed. The same seed gives the same run,
  byte for byte, so every failure can be shown again.
- The safety rules of the paper are checked after every step, not at the end.
- It proves that it can fail: six known mistakes can be switched on, and each must be caught.
- A clean sweep means that no fault was found in those runs. It is not a proof that Raft, or this code, is right.
- It is for learning and testing. There is no network, no disk and no server; do not keep data in it.

## Design principles
- All chance comes from one generator, and a new draw goes at the end, so old seeds keep their meaning,
  `deterministic_raft/sim.py`; the digests in `tests/goldens.json` show at once when that is broken.
- The checkers only read. They draw nothing and change nothing, so watching a run cannot alter it,
  `deterministic_raft/invariants.py`, `deterministic_raft/linearizability.py`.
- Judge from two sides: rules about the logs inside, and what the clients saw outside. Each finds faults that the other
  cannot, `deterministic_raft/bugs.py`.
- A mistake that can be switched on is off by default, and a run with all of them off is the plain run,
  `deterministic_raft/bugs.py`.
- A fault that was injected has a number. The shrinker leaves out numbers, never draws, so what remains replays exactly,
  `deterministic_raft/shrink.py`.

## Threat model
Worth protecting: the sentence "no violations". Nobody attacks this program; the danger is a check that has gone blind
and still prints a zero. Left out on purpose: nodes that lie (Raft does not promise anything there), real disks and real
networks, and progress while the faults never stop.

| What could go wrong | What stops it | Proof |
| :-- | :-- | :-- |
| A checker no longer sees a fault | Known mistakes are switched on, and the right rule must catch each | `tests/test_bugs.py::test_vote_for_stale_candidate_breaks_leader_completeness`, `tests/test_membership.py::test_the_original_algorithm_loses_a_committed_entry` |
| The client check takes a shortcut that is wrong, and lets a stale read pass or blames a good run | 6,000 small histories judged again by trying every order | `tests/test_oracle_second_method.py::test_oracle_agrees_with_every_order` |
| Entries are committed and folded away in one step, before any rule sees them | An extra check just before each compaction | `tests/test_snapshots.py::test_every_commit_is_observed_even_when_it_triggers_compaction` |
| A snapshot forgets something, and every log is still right | The state of every node is compared with a replay of the committed log | `tests/test_state_images.py::test_a_wrong_snapshot_breaks_a_rule` |
| A node counts its majorities in an old configuration: after a restart, after a snapshot, or after the entry was cut from its log | It must be the one its own log and snapshot name. Three planted faults broke no rule before | `tests/test_state_images.py::test_a_wrong_configuration_breaks_a_rule` |
| The clients never get in each other's way, so the client check has nothing to find | The workload must make them meet on a key, and a swap must both succeed and fail | `tests/test_workload.py::test_clients_meet_on_a_key_and_a_swap_both_succeeds_and_fails` |
| A run cannot be repeated, so a failure cannot be studied | Digests and the number of draws are fixed for a set of runs, also in a new process | `tests/test_goldens.py::test_golden_digests_pinned`, `tests/test_cli.py::test_replay_subprocess_matches_run_digest` |
| A command prints "no violations" about what clients saw without asking | Every command runs the client check on every run, and ends with 1 when it fails | `tests/test_verdicts.py::TestClientViewIsAlwaysAsked` |
| A run of nothing (`--seeds 0`, `--steps 0`) ends with success | Counts below 1 are refused | `tests/test_verdicts.py::TestCountsBelowOneAreRefused` |
| A search that ran out of budget is shown as a violation, or as fine | "Undetermined" is a third verdict with its own exit code, and the shrinker leaves it alone | `tests/test_verdicts.py::TestUndeterminedIsAThirdVerdict` |
| The secret scanner in the build is replaced by another program | The version is fixed, and its SHA-256 is compared before it is unpacked | `.github/workflows/ci.yml` |
