"""故障 fixture、分类与恢复判定，不访问外部 provider。"""

import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
import urllib.request

from scripts.smoke_fault_provider import FaultProvider, evaluate_fault, last_user_prompt, response_events, live_cli_peak, matrix_passed


def graph(*, fact=None, worker=None, reason=None):
    return {"project": {"status": "stopped", "reason": reason},
            "facts": [{"id": "origin", "description": "input"}, {"id": "goal", "description": "copy"}] +
                     ([{"id": "f1", "description": fact}] if fact else []),
            "intents": [{"id": "i1", "worker": worker, "to": "f1" if fact else None}]}


class FaultMatrixTests(unittest.TestCase):
    def test_invalid_model_text_is_inside_valid_responses_envelope(self):
        events = response_events("{broken-json", "smoke")
        self.assertEqual([row["sequence_number"] for row in events], list(range(8)))
        self.assertEqual(events[-1]["type"], "response.completed")
        self.assertEqual(events[-1]["response"]["output"][0]["content"][0]["text"], "{broken-json")
        json.loads(json.dumps(events))

    def test_resume_uses_latest_user_prompt(self):
        payload = {"input": [{"role": "user", "content": [{"text": "original"}]},
                             {"role": "assistant", "content": [{"text": "history"}]},
                             {"role": "user", "content": [{"text": "This is the conclude phase"}]}]}
        self.assertEqual(last_user_prompt(payload), "This is the conclude phase")

    def test_provider_failure_requires_actual_injected_http_failure(self):
        clear = graph()
        valid = [{"phase": "explore", "status": 401, "action": "http_401"}]
        checks = evaluate_fault("provider_401", "explore command failed", valid, clear, "fault_observed", clear)
        self.assertTrue(checks["expected_fault_observed"])
        self.assertEqual(checks["result_status"], "RUNTIME_INVALID")
        self.assertEqual(checks["invalid_reason"], "provider_failure")
        for rows in ([], [{"phase": "explore", "status": 200, "action": "valid"}]):
            checks = evaluate_fault("provider_401", "explore command failed", rows, clear, "fault_observed", clear)
            self.assertFalse(checks["expected_fault_observed"])
            self.assertEqual(checks["invalid_reason"], "protocol_failure")

    def test_invalid_json_is_unsolved_and_cannot_create_a_fact(self):
        rows = [{"phase": "explore", "status": 200, "action": "invalid"}, {"phase": "conclude", "status": 200, "action": "invalid"}]
        log = "explore parse failed\nconclude parse failed"
        checks = evaluate_fault("invalid_json_persistent", log, rows, graph(), "fault_observed", graph())
        self.assertTrue(checks["expected_fault_observed"])
        self.assertEqual(checks["result_status"], "UNSOLVED")
        self.assertIsNone(checks["invalid_reason"])
        checks = evaluate_fault("invalid_json_persistent", log, rows, graph(fact="fabricated"), "fault_observed", graph())
        self.assertFalse(checks["expected_fault_observed"])

    def test_timeout_recovery_needs_conclude_request_and_matching_fact(self):
        rows = [{"phase": "explore", "status": 200, "action": "stall"}, {"phase": "conclude", "status": 200, "action": "valid"}]
        log = "explore timed out\nstarting conclude fallback"
        final = graph(fact="FAULT_FACT_explore_timeout_recover")
        checks = evaluate_fault("explore_timeout_recover", log, rows, final, "expected_fact_observed", final)
        self.assertTrue(checks["expected_fault_observed"])
        self.assertEqual(checks["result_status"], "UNSOLVED")
        self.assertFalse(evaluate_fault("explore_timeout_recover", log, rows[:1], final, "expected_fact_observed", final)["expected_fault_observed"])

    def test_reason_failure_needs_lease_release_and_no_conclude(self):
        rows = [{"phase": "reason", "status": 200, "action": "invalid"}]
        log = "reason parse failed\nreleased reason"
        self.assertTrue(evaluate_fault("reason_invalid_json", log, rows, graph(), "fault_observed", graph())["expected_fault_observed"])
        active = graph(reason={"worker": "w"})
        self.assertFalse(evaluate_fault("reason_invalid_json", log, rows, graph(), "fault_observed", active)["expected_fault_observed"])

    def test_wall_budget_must_trigger_budget_path(self):
        rows = [{"phase": "explore", "status": 200, "action": "stall"}]
        self.assertTrue(evaluate_fault("wall_budget", "explore cancelled", rows, graph(), "wall_budget_exhausted", graph())["expected_fault_observed"])
        self.assertFalse(evaluate_fault("wall_budget", "explore cancelled", rows, graph(), "operator_stop_inflight", graph())["expected_fault_observed"])

    def test_local_provider_returns_401_without_forwarding(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FaultProvider("provider_401", Path(directory))
            try:
                url = f"http://127.0.0.1:{provider.server.server_port}/responses"
                request = urllib.request.Request(url, data=b'{"input":"fixture","model":"smoke"}', headers={"Content-Type": "application/json"})
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    opener.open(request, timeout=3)
                self.assertEqual(caught.exception.code, 401)
                caught.exception.close()
                self.assertEqual(provider.records[0]["status"], 401)
                self.assertEqual(provider.server.server_address[0], "127.0.0.1")
            finally:
                provider.close()

    def test_missing_finished_does_not_fake_concurrent_fallback(self):
        lifecycle = [{"event": "started", "shim_pid": 1}, {"event": "started", "shim_pid": 2}]
        observations = [{"processes": [{"pid": 1, "state": "S"}]},
                        {"processes": [{"pid": 1, "state": "Z"}, {"pid": 2, "state": "S"}]}]
        self.assertEqual(live_cli_peak(lifecycle, observations), 1)
        observations.append({"processes": [{"pid": 1, "state": "S"}, {"pid": 2, "state": "S"}]})
        self.assertEqual(live_cli_peak(lifecycle, observations), 2)

    def test_corrected_gate_preserves_cleanup_failure_and_budget_limit(self):
        result = {"checks": {"injected_request_seen": True, "expected_fault_observed": True},
                  "leases_clear": True, "graph_stable": True, "new_cli_after_stop": 0, "input_unchanged": True,
                  "goal_artifact_exists": False, "unexpected_runtime_errors": [], "external_cleanup_passed": True,
                  "stop_reason": "wall_budget_exhausted", "wall_budget_seconds": 15, "budget_trigger_seconds": 15.1}
        self.assertTrue(matrix_passed(result, 1))
        self.assertFalse(matrix_passed(result, 2))
        result["external_cleanup_passed"] = False
        self.assertFalse(matrix_passed(result, 1))
        result["external_cleanup_passed"] = True
        result["budget_trigger_seconds"] = 17
        self.assertFalse(matrix_passed(result, 1))


if __name__ == "__main__":
    unittest.main()
