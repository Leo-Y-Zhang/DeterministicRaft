"""The client workload decides what the client check can see. Until 31 December 2026 the key
and the client were the same number, so every key belonged to one client, no two clients ever
met on a key, and no compare-and-swap ever succeeded, in any run. These tests keep the workload
hard enough for the check to mean something."""

from __future__ import annotations

from collections import Counter

import pytest

from deterministic_raft import kv
from deterministic_raft.cluster import WORKLOAD_CLIENTS, WORKLOAD_KEYS, Cluster, client_workload
from deterministic_raft.kv import CAS, GET, PUT, HistoryEntry
from deterministic_raft.linearizability import check


def completed(seeds: range) -> list[list[HistoryEntry]]:
    runs = []
    for seed in seeds:
        cluster = Cluster(num_nodes=5, seed=seed, faults="chaos")
        cluster.run(4000)
        assert check(cluster.history)
        runs.append([row for row in cluster.history if row.completed])
    return runs


def test_every_client_uses_every_key_with_every_operation() -> None:
    seen = {(c, cmd.key, cmd.op) for c in range(WORKLOAD_CLIENTS) for r in range(60)
            for cmd in [client_workload(c, r)]}
    assert seen == {(c, k, op) for c in range(WORKLOAD_CLIENTS) for k in WORKLOAD_KEYS
                    for op in (PUT, GET, CAS)}


def test_clients_meet_on_a_key_and_a_swap_both_succeeds_and_fails() -> None:
    swaps: Counter[str] = Counter()
    met = 0
    for rows in completed(range(6)):
        swaps.update(row.observed for row in rows if row.op == CAS and row.observed)
        met += sum(1 for a in rows for b in rows
                   if a.client_id < b.client_id and a.key == b.key
                   and a.invoke_step <= (b.return_step or 0)
                   and b.invoke_step <= (a.return_step or 0))
    assert swaps["ok"] >= 5
    assert swaps["fail"] >= 5
    assert met >= 50


def test_a_store_whose_swap_never_succeeds_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fault the old workload could not see at all: 0 of 150 chaos seeds."""
    real = kv.KVStateMachine.apply

    def never_swaps(self: kv.KVStateMachine, cmd: kv.Command) -> str:
        if cmd.op != CAS:
            return real(self, cmd)
        before = dict(self.store)
        real(self, cmd)
        self.store = before
        self.sessions[cmd.client_id] = (cmd.req_id, "fail")
        return "fail"

    monkeypatch.setattr(kv.KVStateMachine, "apply", never_swaps)
    cluster = Cluster(num_nodes=5, seed=0, faults="chaos")
    cluster.run(4000)
    result = check(cluster.history)
    assert not result.linearizable
    assert not result.undetermined
