"""双 Worker 判定回归，防止将串行或辅助进程残留误报为并发。"""

from pathlib import Path
import tempfile
import unittest

from scripts.smoke_multi_checks import concurrency_checks, result_checks


def traces():
    return [{"event": "started", "timestamp": 1, "invocation": "a", "worker": "codex-1", "intent_id": "i1", "phase": "explore_execute"},
            {"event": "child_started", "timestamp": 1.1, "invocation": "a", "worker": "codex-1", "child_pid": 100},
            {"event": "started", "timestamp": 2, "invocation": "b", "worker": "codex-2", "intent_id": "i2", "phase": "explore_execute"},
            {"event": "child_started", "timestamp": 2.1, "invocation": "b", "worker": "codex-2", "child_pid": 200},
            {"event": "finished", "timestamp": 4, "invocation": "a"},
            {"event": "finished", "timestamp": 5, "invocation": "b"}]


def samples():
    processes = [{"monotonic_ms": 3000, "groups": {"10": [{"pid": 100, "state": "S"}], "20": [{"pid": 200, "state": "S"}]}}]
    graphs = [{"graph": {"intents": [{"id": "i1", "worker": "codex-1", "to": None}, {"id": "i2", "worker": "codex-2", "to": None}]}}]
    return processes, graphs


class MultiWorkerChecksTests(unittest.TestCase):
    def test_distinct_workers_and_intents_have_real_overlap(self):
        result = concurrency_checks(traces(), *samples(), 6)
        self.assertTrue(result["concurrency_passed"])
        self.assertTrue(result["claim_uniqueness_passed"])
        self.assertEqual(result["explore_overlap_pairs"][0]["overlap_seconds"], 2)

    def test_serial_executions_are_not_parallel(self):
        records = traces()
        records[4]["timestamp"] = 1.5
        self.assertFalse(concurrency_checks(records, *samples(), 6)["concurrency_passed"])

    def test_auxiliary_groups_do_not_prove_two_native_workers(self):
        processes, graphs = samples()
        processes[0]["groups"]["20"] = [{"pid": 999, "state": "S"}]
        self.assertFalse(concurrency_checks(traces(), processes, graphs, 6)["concurrency_passed"])

    def test_same_intent_running_twice_fails_uniqueness(self):
        records = traces()
        records[2]["intent_id"] = "i1"
        self.assertFalse(concurrency_checks(records, *samples(), 6)["claim_uniqueness_passed"])

    def test_reason_plus_explore_does_not_prove_two_native_explores(self):
        records = traces() + [{"event": "started", "timestamp": 3, "invocation": "r", "worker": "codex-2",
                              "intent_id": None, "phase": "reason_or_bootstrap"},
                             {"event": "child_started", "timestamp": 3.1, "invocation": "r", "worker": "codex-2", "child_pid": 300}]
        processes, graphs = samples()
        processes[0]["groups"]["20"] = [{"pid": 300, "state": "S"}]
        self.assertFalse(concurrency_checks(records, processes, graphs, 6)["concurrency_passed"])

    def test_same_worker_running_twice_fails_uniqueness(self):
        records = traces()
        records[2]["worker"] = "codex-1"
        self.assertFalse(concurrency_checks(records, *samples(), 6)["claim_uniqueness_passed"])

    def test_each_fact_must_match_its_own_intent_and_output(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            fixtures = {"input_a.txt": b"VALUE_A\n", "input_b.txt": b"VALUE_B\n"}
            for side in ("a", "b"):
                (workspace / f"input_{side}.txt").write_bytes(fixtures[f"input_{side}.txt"])
                (workspace / f"copied_{side}.txt").write_bytes(fixtures[f"input_{side}.txt"])
            graph = {"project": {"status": "completed"}, "intents": [{"id": "i1", "to": "f1"}, {"id": "i2", "to": "f2"}],
                     "facts": [{"id": "f1", "description": "VALUE_A"}, {"id": "f2", "description": "VALUE_B"}]}
            args = ("M1", workspace, fixtures, graph, {"a": "i1", "b": "i2"}, traces(), *samples(), None, 6, [], "")
            self.assertTrue(result_checks(*args)["passed"])
            graph["intents"][0]["to"] = "f2"
            self.assertFalse(result_checks(*args)["passed"])
            self.assertEqual(result_checks(*args)["evaluator_status"], "UNSOLVED")

    def test_stop_needs_both_children_cancelled_and_no_done_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            graph = {"project": {"status": "stopped"}, "intents": [], "facts": []}
            children = [{"pid": 1}, {"pid": 2}]
            log = "explore cancelled project=p intent=i1 worker=codex-1\nexplore cancelled project=p intent=i2 worker=codex-2"
            args = ("M2", workspace, {}, graph, {}, traces(), *samples(), 5.5, 6, children, log)
            self.assertTrue(result_checks(*args)["passed"])
            self.assertFalse(result_checks(*args[:-1], log.splitlines()[0])["passed"])
            (workspace / "done_a.marker").write_bytes(b"completed\n")
            self.assertFalse(result_checks(*args)["passed"])


if __name__ == "__main__":
    unittest.main()
