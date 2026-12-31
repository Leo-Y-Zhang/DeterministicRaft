"""A snapshot replaces log entries by the state they led to, so a wrong snapshot loses committed
data without a single wrong log entry. Every rule of the paper is about logs: before the state
itself was compared with a replay of the committed log, no rule caught any of these five faults
in 40 chaos seeds, and the client check missed three of them as well."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from deterministic_raft.cluster import Cluster
from deterministic_raft.invariants import InvariantViolation
from deterministic_raft.kv import KVStateMachine
from deterministic_raft.node import InstallSnapshot, RaftConfig, RaftNode

SNAPSHOTS = RaftConfig(snapshot_threshold=8)
real_capture = KVStateMachine.capture
real_restore = KVStateMachine.restore
real_install = RaftNode._on_install_snapshot
real_rebuild = RaftNode._rebuild_config


def loses_a_key(self: KVStateMachine) -> Any:
    store, sessions = real_capture(self)
    return dict(list(store.items())[:-1]), sessions


def loses_the_sessions(self: KVStateMachine) -> Any:
    return real_capture(self)[0], {}


def restores_no_sessions(self: KVStateMachine, store: Any, sessions: Any) -> None:
    real_restore(self, store, {})


def installs_nothing(self: RaftNode, msg: InstallSnapshot) -> None:
    real_install(self, replace(msg, store={}))


def keeps_the_first_configuration(self: RaftNode, upto: int) -> tuple[int, ...]:
    return self._initial_voters


@pytest.mark.parametrize(("owner", "name", "fault"), [
    (KVStateMachine, "capture", loses_a_key),
    (KVStateMachine, "capture", loses_the_sessions),
    (KVStateMachine, "restore", restores_no_sessions),
    (RaftNode, "_on_install_snapshot", installs_nothing),
    (RaftNode, "_config_at", keeps_the_first_configuration),
])
def test_a_wrong_snapshot_breaks_a_rule(monkeypatch: pytest.MonkeyPatch, owner: type, name: str,
                                        fault: Callable[..., Any]) -> None:
    monkeypatch.setattr(owner, name, fault)
    with pytest.raises(InvariantViolation, match="StateImage"):
        for seed in range(10):
            Cluster(num_nodes=5, seed=seed, faults="chaos", config=SNAPSHOTS,
                    membership=name == "_config_at").run(5000)


def starts_again_with_the_first_configuration(self: RaftNode) -> None:
    self._adopt_config(self._initial_voters, 0)


def forgets_the_snapshots_configuration(self: RaftNode) -> None:
    snapshot, self.snapshot = self.snapshot, None
    real_rebuild(self)
    self.snapshot = snapshot


def never_looks_again(self: RaftNode) -> None:
    """An entry that is cut from the log keeps its configuration in force."""


@pytest.mark.parametrize("fault", [starts_again_with_the_first_configuration,
                                   forgets_the_snapshots_configuration, never_looks_again])
def test_a_wrong_configuration_breaks_a_rule(monkeypatch: pytest.MonkeyPatch,
                                             fault: Callable[..., None]) -> None:
    monkeypatch.setattr(RaftNode, "_rebuild_config", fault)
    with pytest.raises(InvariantViolation, match="Configuration"):
        for seed in range(10):
            Cluster(num_nodes=5, seed=seed, faults="chaos", config=SNAPSHOTS,
                    membership=True).run(5000)


def test_a_snapshot_of_something_never_committed_breaks_a_rule() -> None:
    cluster = Cluster(num_nodes=3, seed=1, config=SNAPSHOTS)
    cluster.run(2500)
    node = cluster.nodes[0]
    assert node.snapshot is not None
    node.snapshot = replace(node.snapshot, last_index=node.snapshot.last_index + 500)
    node.incarnation += 1  # something changed: look at this node again
    with pytest.raises(InvariantViolation, match="never committed"):
        cluster.checker.check(cluster.nodes, cluster.sim.steps)


@pytest.mark.parametrize("membership", [False, True])
def test_honest_snapshots_and_restarts_pass(membership: bool) -> None:
    for seed in range(4):
        cluster = Cluster(num_nodes=5, seed=seed, faults="chaos", config=SNAPSHOTS,
                          membership=membership)
        cluster.run(4000)
        assert any(node.snapshot is not None for node in cluster.nodes.values())
