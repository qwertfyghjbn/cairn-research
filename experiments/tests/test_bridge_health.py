"""Bridge health detection（w2-s42 修复阶段四）。

验收：
- 正常 idle（无在途、心跳健康）→ 不报 unhealthy；
- 正常慢请求（在途未超阈值）→ 不误杀；
- pending 超过阈值且桥无 progress → 结构化 health failure；
- bridge thread exception → traceback 持久化（timestamp/type/message/
  pending ids/最后进度）；
- health failure → file_run.poll() 及时抛出并停止后续调度。
"""

import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from experiments.model_proxy.deepseek_bridge import (
    HEARTBEAT_STALE_SECONDS,
    DeepSeekBridge,
    freeze_request,
)
from experiments.runtime import file_run as file_run_module
from experiments.runtime.file_run import FileRun, FileRunError


def make_bridge(*, timeout=1) -> DeepSeekBridge:
    return DeepSeekBridge(None, "test-key-000000000000", call_limit=4, timeout=timeout)


class NotFoundError(Exception):
    status_code = 404


class HealthClassification(unittest.TestCase):
    def test_idle_bridge_is_healthy(self) -> None:
        bridge = make_bridge()
        bridge.telemetry.last_poll_tick = time.monotonic()
        health = bridge.health()
        self.assertFalse(health["unhealthy"])
        self.assertIsNone(health["reason"])
        self.assertEqual(health["pending_count"], 0)

    def test_normal_slow_request_is_not_killed(self) -> None:
        bridge = make_bridge(timeout=30)  # stale 阈值 = 60s
        now = time.monotonic()
        bridge.telemetry.last_poll_tick = now
        bridge.telemetry.last_request_received = now - 5
        bridge.telemetry.last_request_forwarded = now - 5
        bridge.pending_started["cafe0000" * 4] = now - 5
        health = bridge.health()
        self.assertFalse(health["unhealthy"])
        self.assertEqual(health["pending_count"], 1)
        self.assertLess(health["oldest_pending_age_s"], 60)

    def test_stale_pending_without_progress_is_unhealthy(self) -> None:
        bridge = make_bridge(timeout=1)  # stale 阈值 = 31s
        now = time.monotonic()
        bridge.telemetry.last_poll_tick = now  # 心跳健康
        bridge.telemetry.last_request_received = now - 32
        bridge.telemetry.last_request_forwarded = now - 32
        bridge.pending_started["cafe0000" * 4] = now - 32
        health = bridge.health()
        self.assertTrue(health["unhealthy"])
        self.assertEqual(health["reason"], "stale_pending_without_progress")
        self.assertEqual(health["pending_request_ids"], ["cafe0000" * 4])
        self.assertGreater(health["oldest_pending_age_s"], 31)
        self.assertIsNotNone(health["last_progress_age_s"])

    def test_stale_pending_with_recent_progress_stays_healthy(self) -> None:
        # 有其它请求持续结算 → 桥在推进，仅一个老在途不足以判死。
        bridge = make_bridge(timeout=1)
        now = time.monotonic()
        bridge.telemetry.last_poll_tick = now
        bridge.telemetry.last_request_received = now - 32
        bridge.telemetry.last_request_settled = now - 2  # 最近有结算
        bridge.pending_started["cafe0000" * 4] = now - 32
        self.assertFalse(bridge.health()["unhealthy"])

    def test_heartbeat_stale_is_unhealthy_even_when_idle(self) -> None:
        bridge = make_bridge()
        bridge.telemetry.last_poll_tick = time.monotonic() - (HEARTBEAT_STALE_SECONDS + 1)
        health = bridge.health()
        self.assertTrue(health["unhealthy"])
        self.assertEqual(health["reason"], "heartbeat_stale")

    def test_failed_thread_reported(self) -> None:
        bridge = make_bridge()
        bridge.telemetry.last_poll_tick = time.monotonic()
        bridge.failed = True
        health = bridge.health()
        self.assertTrue(health["unhealthy"])
        self.assertEqual(health["reason"], "thread_failed")


class ExceptionPersistence(unittest.TestCase):
    def test_thread_exception_records_full_traceback(self) -> None:
        bridge = make_bridge()
        bridge.telemetry.last_successful_settlement = time.monotonic() - 3
        bridge.pending_started["beef0000" * 4] = time.monotonic()
        try:
            raise RuntimeError("邮箱读取失败")
        except RuntimeError as exc:
            bridge.record_thread_exception("poll", exc)
        self.assertEqual(len(bridge.thread_exceptions), 1)
        entry = bridge.thread_exceptions[0]
        self.assertEqual(entry["exception_type"], "RuntimeError")
        self.assertEqual(entry["message"], "邮箱读取失败")
        self.assertIn("Traceback", entry["traceback"])
        self.assertIn("test_thread_exception_records_full_traceback", entry["traceback"])
        self.assertEqual(entry["pending_request_ids"], ["beef0000" * 4])
        self.assertIsNotNone(entry["timestamp"])
        self.assertIsNotNone(entry["last_successful_settlement_age_s"])

    def test_close_persists_health_and_exceptions(self) -> None:
        bridge = make_bridge()
        bridge.telemetry.last_poll_tick = time.monotonic()
        try:
            raise ValueError("邮箱身份重复")
        except ValueError as exc:
            bridge.record_thread_exception("poll", exc)
        result = bridge.close()
        self.assertIn("health", result)
        self.assertIn("thread_exceptions", result)
        self.assertEqual(result["thread_exceptions"][0]["exception_type"], "ValueError")
        self.assertFalse(result["health"]["unhealthy"] or bridge.thread_exceptions == [])

    def test_cancelled_forward_updates_telemetry_without_success(self) -> None:
        bridge = make_bridge()
        control = {"cancel": threading.Event(), "connection": None, "socket": None}
        control["cancel"].set()  # 预置取消：不触网、不 put_file
        row = {"id": "ab12cd34" * 4, "kind": "request", "body": ""}
        import base64

        payload = json.dumps(
            {"model": "deepseek-flash", "messages": [{"role": "user", "content": "x"}], "max_tokens": 16}
        ).encode()
        row["body"] = base64.b64encode(payload).decode()
        bridge.forward(row["id"], row, control)
        self.assertIsNotNone(bridge.telemetry.last_request_forwarded)
        self.assertIsNotNone(bridge.telemetry.last_request_settled)
        self.assertIsNone(bridge.telemetry.last_successful_settlement)
        self.assertEqual(bridge.pending_started, {})
        self.assertEqual(len(bridge.records), 1)


class RunnerStopsOnHealthFailure(unittest.TestCase):
    def _make_run(self, bridge) -> FileRun:
        run = FileRun.__new__(FileRun)
        run.bridge = bridge
        run.lease_failed = False
        run.sandbox = SimpleNamespace(gateway=None)
        run.state = None
        run.rows = []
        run.starts = {}
        run._permanent_denial = None
        run.fault_profile = None
        run.collector = None
        run.writer = None
        return run

    def test_unhealthy_bridge_raises_structured_error(self) -> None:
        class UnhealthyBridge:
            failed = False

            def health(self):
                return {
                    "unhealthy": True,
                    "reason": "heartbeat_stale",
                    "pending_count": 2,
                    "oldest_pending_age_s": 400.0,
                    "heartbeat_age_s": 121.0,
                    "last_progress_age_s": 400.0,
                    "thread_exceptions_recorded": 0,
                }

        run = self._make_run(UnhealthyBridge())
        with mock.patch.object(file_run_module, "read_live_state", lambda _gw: None), \
                mock.patch.object(file_run_module, "read_file", lambda *_a, **_k: (_ for _ in ()).throw(NotFoundError())):
            with self.assertRaises(FileRunError) as ctx:
                run.poll()
        self.assertEqual(ctx.exception.category, "provider_failure")
        message = str(ctx.exception)
        self.assertIn("受限 DeepSeek 出口健康失败", message)
        payload = json.loads(message.split(":", 1)[1])
        self.assertEqual(payload["reason"], "heartbeat_stale")
        self.assertEqual(payload["pending_count"], 2)

    def test_healthy_bridge_poll_proceeds(self) -> None:
        class HealthyBridge:
            failed = False

            def health(self):
                return {"unhealthy": False, "reason": None}

        run = self._make_run(HealthyBridge())
        with mock.patch.object(file_run_module, "read_live_state", lambda _gw: None), \
                mock.patch.object(file_run_module, "read_file", lambda *_a, **_k: (_ for _ in ()).throw(NotFoundError())):
            self.assertIsNone(run.poll())


class PollTransientTolerance(unittest.TestCase):
    """邮箱读取瞬态容忍（run-20261004-f8fce0131fd3：rc=0 空输出曾杀死 poll 线程）。"""

    @staticmethod
    def _scripted_bridge(outputs, *, limit=25):
        bridge = make_bridge()
        bridge.poll_transient_limit = limit
        remaining = iter(outputs)

        def exec_run(_cmd, **_kwargs):
            try:
                return next(remaining)
            except StopIteration:
                return SimpleNamespace(exit_code=0, output=b"[]")

        bridge.container = SimpleNamespace(exec_run=exec_run)
        return bridge

    def _run_poll_until(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def test_transient_empty_and_garbage_output_do_not_kill_poll(self) -> None:
        bridge = self._scripted_bridge([
            SimpleNamespace(exit_code=0, output=b""),            # run-20261004 的原始形态
            SimpleNamespace(exit_code=0, output=b"not-json"),
            SimpleNamespace(exit_code=1, output=b""),
        ])
        bridge.thread.start()
        self.assertTrue(self._run_poll_until(
            lambda: bridge.poll_transient_total >= 3 and bridge.poll_failures == 0))
        bridge.stop_event.set()
        bridge.thread.join(timeout=2)
        self.assertFalse(bridge.failed)
        self.assertEqual(bridge.thread_exceptions, [])
        health = bridge.health()
        self.assertFalse(health["unhealthy"])
        self.assertEqual(health["poll_transient_total"], 3)

    def test_consecutive_failures_beyond_limit_kill_poll(self) -> None:
        bridge = self._scripted_bridge(
            [SimpleNamespace(exit_code=0, output=b"")] * 3, limit=1)
        bridge.thread.start()
        self.assertTrue(self._run_poll_until(lambda: bridge.failed))
        bridge.stop_event.set()
        bridge.thread.join(timeout=2)
        self.assertTrue(bridge.failed)
        self.assertEqual(len(bridge.thread_exceptions), 1)
        self.assertEqual(bridge.thread_exceptions[0]["exception_type"], "RuntimeError")
        health = bridge.health()
        self.assertTrue(health["unhealthy"])
        self.assertEqual(health["reason"], "thread_failed")
        self.assertGreaterEqual(health["poll_failures"], 2)


if __name__ == "__main__":
    unittest.main()
