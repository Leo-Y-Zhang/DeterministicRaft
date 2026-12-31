"""A configuration of one voter is its own majority, so its leader commits what it appends."""

from __future__ import annotations

import pytest

from deterministic_raft.cluster import Cluster
from deterministic_raft.linearizability import check


@pytest.mark.parametrize("read_index", [False, True])
def test_a_cluster_of_one_answers_its_clients(read_index: bool) -> None:
    cluster = Cluster(num_nodes=1, seed=0, read_index=read_index)
    cluster.run(500)
    done = [row for row in cluster.history if row.completed]
    assert len(done) >= 20
    assert cluster.nodes[0].commit_index == cluster.nodes[0].last_log_index()
    assert check(cluster.history)


def test_the_last_voter_left_commits_the_change_that_left_it_alone() -> None:
    cluster = Cluster(num_nodes=2, seed=3)
    assert cluster.run_until(lambda c: any(n._committed_this_term for n in c.leaders()))
    leader = cluster.leader()
    assert leader is not None
    assert leader.change_config((leader.id,))
    assert leader.commit_index == leader.last_log_index()


def test_a_restarted_single_voter_gets_its_old_entries_back() -> None:
    cluster = Cluster(num_nodes=1, seed=0)
    cluster.run(200)
    node = cluster.nodes[0]
    held = node.last_log_index()
    assert node.kv.store
    cluster.pause(0)
    assert node.kv.store == {}
    cluster.resume(0)
    assert cluster.run_until(lambda c: c.nodes[0].commit_index > held, max_steps=500)
    assert check(cluster.history)
