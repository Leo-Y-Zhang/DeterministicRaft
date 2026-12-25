"""No command says "fine" about something it did not look at.

Every command asks two oracles: the invariants inside the nodes, and the history the
clients saw. These tests plant a fault that only the second one can see, and a search
that gives up before it knows, and ask the command line for each verdict.
"""

from functools import partial

import pytest

from deterministic_raft import cli
from deterministic_raft.bugs import Bugs
from deterministic_raft.cluster import Cluster
from deterministic_raft.kv import PUT, HistoryEntry
from deterministic_raft.linearizability import LinearizabilityResult, check
from deterministic_raft.shrink import UNDETERMINED, Scenario, failure_signature, shrink

# Seed 2 reads stale data under this bug, and no invariant inside the nodes notices.
STALE = ["--nodes", "3", "--faults", "chaos", "--steps", "3000"]
STALE_SCENARIO = Scenario(nodes=3, seed=2, faults="chaos", steps=3000,
                          bugs=Bugs(stale_local_reads=True))


@pytest.fixture
def stale_reads(monkeypatch):
    monkeypatch.setattr(cli, "Cluster", partial(Cluster, bugs=Bugs(stale_local_reads=True)))


@pytest.fixture
def tiny_budget(monkeypatch):
    monkeypatch.setattr(cli, "check", partial(check, budget=1))


class TestClientViewIsAlwaysAsked:
    @pytest.mark.parametrize("command", ["run", "replay"])
    def test_a_stale_read_is_a_violation(self, stale_reads, command, capsys):
        assert cli.main([command, "--seed", "2", *STALE]) == cli.EXIT_VIOLATION
        out = capsys.readouterr().out
        assert "client view: NOT LINEARIZABLE" in out
        assert "deterministic_raft replay --nodes 3 --seed 2" in out

    def test_check_counts_it_and_prints_the_replay(self, stale_reads, capsys):
        assert cli.main(["check", "--seeds", "3", *STALE]) == cli.EXIT_VIOLATION
        out = capsys.readouterr().out
        assert "seed 2: VIOLATION" in out
        assert "violations=1 undetermined=0" in out
        assert "deterministic_raft replay --nodes 3 --seed 2" in out

    def test_report_is_written_and_ends_with_1(self, stale_reads, tmp_path):
        page = tmp_path / "r.html"
        assert cli.main(["report", "--seed", "2", *STALE,
                         "--out", str(page)]) == cli.EXIT_VIOLATION
        assert ">NOT LINEARIZABLE<" in page.read_text(encoding="utf-8")

    def test_the_same_runs_without_the_bug_are_clean(self, capsys):
        assert cli.main(["check", "--seeds", "3", *STALE]) == cli.EXIT_OK
        out = capsys.readouterr().out
        assert "violations=0 undetermined=0" in out
        assert int(out.split("client_ops_checked=")[1].split()[0]) > 0
        assert "nothing checked" not in out

    def test_a_run_too_short_for_any_answer_says_so(self, capsys):
        assert cli.main(["run", "--nodes", "3", "--steps", "5"]) == cli.EXIT_OK
        assert "client view: nothing to check" in capsys.readouterr().out


class TestNothingCheckedIsNoSuccess:
    @pytest.mark.parametrize("argv", [["--nodes", "7", "--steps", "100"],
                                      ["--nodes", "1", "--steps", "1000"]])
    def test_a_sweep_without_one_client_answer(self, argv, capsys):
        assert cli.main(["check", "--seeds", "3", *argv]) == cli.EXIT_NOTHING_CHECKED != 0
        out = capsys.readouterr().out
        assert "client_ops_checked=0 violations=0" in out
        assert "nothing checked in 3 of 3 runs: no client got an answer" in out

    def test_a_sweep_says_in_how_many_runs(self, capsys):
        assert cli.main(["check", "--seeds", "8", "--faults", "chaos",
                         "--steps", "200"]) == cli.EXIT_OK
        assert "nothing checked in 3 of 8 runs" in capsys.readouterr().out

    def test_a_violation_comes_first(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "check", lambda history: LinearizabilityResult(False, "planted"))
        assert cli.main(["check", "--seeds", "2", "--steps", "5"]) == cli.EXIT_VIOLATION
        assert "nothing checked" not in capsys.readouterr().out

    def test_the_report_does_not_call_it_linearizable(self, tmp_path):
        page = tmp_path / "r.html"
        assert cli.main(["report", "--steps", "5", "--out", str(page)]) == cli.EXIT_OK
        text = page.read_text(encoding="utf-8")
        assert ">NOTHING CHECKED<" in text
        assert "linearizable" not in text.lower()


class TestUndeterminedIsAThirdVerdict:
    def test_the_result_carries_it(self):
        history = [HistoryEntry(client_id=1, req_id=i, op=PUT, key="k", value=str(i), expected="",
                                invoke_step=i, return_step=i, observed="ok")
                   for i in range(4)]
        unsure = check(history, budget=1)
        assert (unsure.linearizable, unsure.undetermined) == (False, True)
        assert not check(history).undetermined
        history[3].observed = "never"
        wrong = check(history)
        assert (wrong.linearizable, wrong.undetermined) == (False, False)

    @pytest.mark.parametrize("command", ["run", "replay"])
    def test_neither_fine_nor_a_violation(self, tiny_budget, command, capsys):
        assert cli.main([command, "--seed", "2", *STALE]) == cli.EXIT_UNDETERMINED
        out = capsys.readouterr().out
        assert "client view: UNDETERMINED" in out
        assert "NOT LINEARIZABLE" not in out and "VIOLATION" not in out

    def test_check_counts_it_apart(self, tiny_budget, capsys):
        assert cli.main(["check", "--seeds", "2", *STALE]) == cli.EXIT_UNDETERMINED
        assert "violations=0 undetermined=2" in capsys.readouterr().out

    def test_report_shows_it_as_itself(self, tiny_budget, tmp_path):
        page = tmp_path / "r.html"
        assert cli.main(["report", "--seed", "2", *STALE,
                         "--out", str(page)]) == cli.EXIT_UNDETERMINED
        text = page.read_text(encoding="utf-8")
        assert ">UNDETERMINED<" in text
        assert "LINEARIZABLE<" not in text

    def test_the_shrinker_does_not_shrink_it(self, monkeypatch):
        assert failure_signature(STALE_SCENARIO) == "nonlinearizable"
        monkeypatch.setattr("deterministic_raft.shrink.check", partial(check, budget=1))
        assert failure_signature(STALE_SCENARIO) == UNDETERMINED
        assert shrink(STALE_SCENARIO) is None


class TestCountsBelowOneAreRefused:
    @pytest.mark.parametrize("argv", [
        ["check", "--seeds", "0"], ["check", "--seeds", "-5"], ["check", "--steps", "0"],
        ["run", "--steps", "0"], ["run", "--steps", "-1"], ["run", "--nodes", "0"],
        ["replay", "--seed", "1", "--steps", "0"], ["report", "--steps", "0"],
    ])
    def test_usage_error(self, argv, capsys, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)  # `report` would write its page here
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code == cli.EXIT_USAGE
        assert "at least 1" in capsys.readouterr().err
