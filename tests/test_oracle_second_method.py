"""The linearizability oracle against a second method: try every order.

The oracle prunes its search (only minimal operations, dead ends remembered), and a
wrong prune is silent: it calls a legal history illegal, or lets a stale read through.
For histories of up to five operations there are at most 120 orders, so here every one
is tried, with a real-time rule and a store written again from the definition. The two
must give the same verdict on thousands of small histories.
"""

import itertools
import random

from deterministic_raft.kv import CAS, GET, PUT, HistoryEntry
from deterministic_raft.linearizability import check

HISTORIES = 6_000


def replays(order: tuple[HistoryEntry, ...]) -> bool:
    """Does running the operations in this order give every client what it saw?"""
    store: dict[str, str] = {}
    for op in order:
        now = store.get(op.key, "")
        if op.op == GET:
            result = now
        elif op.op == PUT or now == op.expected:
            result, store[op.key] = "ok", op.value
        else:
            result = "fail"
        if result != op.observed:
            return False
    return True


def keeps_real_time(order: tuple[HistoryEntry, ...]) -> bool:
    """Nothing may be placed after an operation that began once it had returned."""
    return not any(
        later.return_step < earlier.invoke_step  # type: ignore[operator]
        for earlier, later in itertools.combinations(order, 2))


def every_order(history: list[HistoryEntry]) -> bool:
    done = [op for op in history if op.completed]
    return any(keeps_real_time(o) and replays(o) for o in itertools.permutations(done))


def small_history(rng: random.Random) -> list[HistoryEntry]:
    """Overlapping operations on two keys with results that are often, not always, legal."""
    store: dict[str, str] = {}
    history = []
    for n in range(rng.randint(1, 5)):
        op, key = rng.choice([PUT, GET, GET, CAS]), rng.choice("xxxy")
        value, expected = rng.choice("ab"), rng.choice(["", "a", "b"])
        now = store.get(key, "")
        if op == GET:
            observed = now
        else:
            observed = "ok" if op == PUT or now == expected else "fail"
            if observed == "ok":
                store[key] = value
        if rng.random() < 0.15:
            observed = rng.choice(["", "a", "b"] if op == GET else ["ok", "fail"])
        invoke = rng.randint(2 * n, 2 * n + 3)
        returned = None if rng.random() < 0.05 else invoke + rng.randint(0, 5)
        history.append(HistoryEntry(n, 1, op, key, value if op != GET else "",
                                    expected if op == CAS else "", invoke, returned,
                                    None if returned is None else observed))
    rng.shuffle(history)
    return history


def test_oracle_agrees_with_every_order():
    rng = random.Random(20261224)
    verdicts = {True: 0, False: 0}
    for case in range(HISTORIES):
        history = small_history(rng)
        truth = every_order(history)
        found = check(history)
        assert found.linearizable == truth, (case, history, found.message)
        if found:
            witness = tuple(found.linearization or ())
            assert keeps_real_time(witness) and replays(witness), (case, witness)
        verdicts[truth] += 1
    # The comparison proves nothing if one kind of history hardly ever comes up.
    assert min(verdicts.values()) > HISTORIES // 10, verdicts
