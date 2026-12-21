"""The bug-injection harness: proof the checker and oracle catch real consensus bugs.

Each injected bug, when armed, must be caught by the property it targets within a bounded
seed search (five by an internal safety invariant, one -- stale local reads -- ONLY by the
linearizability oracle). With every bug off the system is byte-identical to an un-armed
run, so the harness is invisible until deliberately enabled. The sixth bug (the historical
May-2015 single-server membership bug) is exercised in tests/test_membership.py and
tests/test_shrink.py; only its registry membership is asserted here.
"""

import pytest

from deterministic_raft.bugs import NO_BUGS, Bugs
from deterministic_raft.cluster import Cluster
from deterministic_raft.invariants import InvariantChecker, InvariantViolation
from deterministic_raft.linearizability import check
from deterministic_raft.node import (
    LEADER,
    AppendEntries,
    AppendReply,
    Entry,
    RaftNode,
    RequestVote,
    VoteReply,
)
from deterministic_raft.sim import Simulator


def _leader(log, bugs):
    """A 3-node leader (term 2) preloaded with ``log``, wired to swallow I/O."""
    sim = Simulator(1)
    node = RaftNode(0, [1, 2], sim, lambda a, b, c: None, lambda k, d: None, bugs=bugs)
    node.term = 2
    node.log = [Entry(t, c) for t, c in log]
    node._become_leader()
    return node


def first_violation(bugs, nodes, seeds, steps, faults="chaos"):
    """Return (seed, invariant_name) for the first run that trips a safety invariant."""
    for seed in seeds:
        try:
            Cluster(num_nodes=nodes, seed=seed, faults=faults, bugs=bugs).run(steps)
        except InvariantViolation as v:
            return seed, v.invariant
    return None, None


def first_nonlinearizable(bugs, nodes, seeds, steps, faults="chaos"):
    """Return the first seed whose history the oracle rejects (no internal violation)."""
    for seed in seeds:
        try:
            c = Cluster(num_nodes=nodes, seed=seed, faults=faults, bugs=bugs)
            c.run(steps)
        except InvariantViolation:
            continue
        if not check(c.history).linearizable:
            return seed
    return None


class TestInvariantCatchesInjectedBugs:
    def test_vote_for_stale_candidate_breaks_leader_completeness(self):
        seed, inv = first_violation(Bugs(vote_for_stale_candidate=True), 5, range(25), 4000)
        assert inv == "LeaderCompleteness", f"got {inv} @ {seed}"

    def test_skip_log_consistency_breaks_safety(self):
        # ignoring the term check lets divergent entries in -> Log Matching or, once such
        # entries are applied, State Machine Safety.
        seed, inv = first_violation(Bugs(skip_log_consistency=True), 5, range(40), 4000)
        assert inv in ("LogMatching", "StateMachineSafety"), f"got {inv} @ {seed}"

    def test_allow_commit_regression_breaks_commit_monotonicity(self):
        seed, inv = first_violation(Bugs(allow_commit_regression=True), 5, range(25), 4000)
        assert inv == "CommitIndexMonotonic", f"got {inv} @ {seed}"

    def test_drop_commit_term_guard_commits_a_prior_term_entry_by_count(self):
        # The Figure 8 bug: without the 5.4.2 guard, a leader commits an entry from an
        # EARLIER term purely on replica count -- the exact unsafety Raft forbids, because
        # such an entry can still be overwritten by a future leader. This pins the
        # mechanism; TestFigure8 replays the overwrite and lets the checker catch it.
        guarded = _leader([(1, "old")], NO_BUGS)
        guarded.handle(1, AppendReply(term=2, follower=1, success=True, match_index=1))
        guarded.handle(2, AppendReply(term=2, follower=2, success=True, match_index=1))
        assert guarded.commit_index == 0  # guard refuses the prior-term commit

        buggy = _leader([(1, "old")], Bugs(drop_commit_term_guard=True))
        buggy.handle(1, AppendReply(term=2, follower=1, success=True, match_index=1))
        buggy.handle(2, AppendReply(term=2, follower=2, success=True, match_index=1))
        assert buggy.commit_index == 1  # BUG: unsafe prior-term entry committed by count


class TestFigure8:
    """Figure 8 of the paper on five servers, replayed exactly. Random search does not
    find it, so the messages are delivered by hand, with everything else lost.

    n0 (term 1) leaves "old" on n1 only. n4 wins term 2 without it and takes "new". n0
    returns in term 3 and copies "old" to n2, so three of five hold it. Counting those
    copies as a commit is the bug: n4's last entry is newer, so n1, n2 and n3 may still
    elect it, and it holds no "old"."""

    def _replay(self, bugs):
        out = []
        sim = Simulator(1)
        nodes = {
            i: RaftNode(i, [p for p in range(5) if p != i], sim,
                        lambda src, dst, msg: out.append((src, dst, msg)),
                        lambda kind, detail: None, bugs=bugs)
            for i in range(5)
        }
        checker = InvariantChecker(seed=0)

        def deliver(dst, kind):
            for item in [m for m in out if m[1] == dst and isinstance(m[2], kind)]:
                out.remove(item)
                nodes[dst].handle(item[0], item[2])

        def elect(candidate, voters):
            nodes[candidate].start_election()
            for v in voters:
                deliver(v, RequestVote)
            deliver(candidate, VoteReply)
            assert nodes[candidate].role == LEADER
            out.clear()  # its first heartbeats are lost

        elect(0, [1, 2, 4])
        assert nodes[0].client_command("old")
        deliver(1, AppendEntries)
        out.clear()
        elect(4, [2, 3])
        assert nodes[4].client_command("new")
        out.clear()
        checker.check(nodes, 1)

        nodes[0].start_election()  # term 2 is spent: its voters chose n4
        out.clear()
        elect(0, [1, 2])
        nodes[0]._broadcast_heartbeats()
        for _ in range(2):  # n2 refuses once, then n0 backs up and sends "old"
            deliver(1, AppendEntries)
            deliver(2, AppendEntries)
            deliver(0, AppendReply)
        out.clear()
        assert [e.command for e in nodes[2].log] == ["old"]
        checker.check(nodes, 2)  # nothing is broken yet, commit or no commit

        nodes[4].start_election()  # term 3 is spent as well
        out.clear()
        elect(4, [1, 2, 3])
        return nodes, checker

    def test_counting_replicas_of_an_old_entry_is_caught(self):
        nodes, checker = self._replay(Bugs(drop_commit_term_guard=True))
        assert nodes[0].commit_index == 1
        with pytest.raises(InvariantViolation, match="LeaderCompleteness"):
            checker.check(nodes, 3)

    def test_the_term_guard_makes_the_same_script_safe(self):
        nodes, checker = self._replay(NO_BUGS)
        assert nodes[0].commit_index == 0
        checker.check(nodes, 3)


class TestOracleCatchesStaleReads:
    def test_stale_local_reads_are_only_caught_by_the_oracle(self):
        # internal invariants stay happy across the whole search (no InvariantViolation);
        # the linearizability oracle is what flags the client-visible staleness.
        seed = first_nonlinearizable(Bugs(stale_local_reads=True), 3, range(40), 6000)
        assert seed is not None, "oracle failed to catch a stale read in 40 seeds"

    def test_stale_reads_do_not_trip_internal_invariants(self):
        # a whole sweep with the bug armed completes without any invariant firing
        for seed in range(20):
            Cluster(num_nodes=3, seed=seed, faults="chaos",
                    bugs=Bugs(stale_local_reads=True)).run(4000)  # no InvariantViolation


class TestHarnessIsInvisibleWhenOff:
    def test_default_bugs_are_all_off(self):
        assert not NO_BUGS.any_enabled
        assert not Bugs().any_enabled
        assert set(Bugs.names()) == {
            "drop_commit_term_guard", "vote_for_stale_candidate", "skip_log_consistency",
            "allow_commit_regression", "stale_local_reads", "drop_config_commit_guard",
        }

    @pytest.mark.parametrize("faults", ["none", "light", "chaos"])
    def test_arming_no_bugs_is_byte_identical(self, faults):
        plain = Cluster(num_nodes=5, seed=9, faults=faults).run(4000)
        armed = Cluster(num_nodes=5, seed=9, faults=faults, bugs=NO_BUGS).run(4000)
        assert plain.digest == armed.digest

    def test_no_bugs_sweep_stays_linearizable(self):
        for seed in range(15):
            c = Cluster(num_nodes=5, seed=seed, faults="chaos", bugs=NO_BUGS)
            c.run(4000)
            assert check(c.history).linearizable
