from __future__ import annotations

import logging
import shutil
import subprocess
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import requests

from cairn.dispatcher.config import DispatchConfig, LocalConfig, WorkerConfig
from cairn.dispatcher.models import ReasonCheckpoint, RunningTask
from cairn.dispatcher.protocol.client import CairnClient
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.runtime.local_backend import LocalBackend
from cairn.dispatcher.runtime.startup_healthcheck import format_failure_summary, run_startup_healthchecks
from cairn.dispatcher.scheduler.failure_policy import FailurePolicy, outcome_failure_class
from cairn.dispatcher.scheduler.ledger_shadow import observe_ledger, read_configured_ledger
from cairn.dispatcher.collaboration.phase import PhaseGate, bind_project_gate, unresolved_obligations
from cairn.dispatcher.collaboration.planning import evaluate_planning_opportunity
from cairn.dispatcher.tasks.intent_review import (
    ReviewBatch,
    advice_premise_status,
    merge_review_batch,
    record_review_event,
    review_dispatch_allowed,
)
from cairn.dispatcher.scheduler.worker_select import choose_worker
from cairn.dispatcher.workers.registry import get_driver
from cairn.dispatcher.tasks.bootstrap import run_bootstrap_task
from cairn.dispatcher.tasks.explore import run_explore_task
from cairn.dispatcher.tasks.reason import run_reason_task
from cairn.server.models import Intent, ProjectDetail, ProjectSummary, intent_is_open

LOG = logging.getLogger(__name__)
UNHEALTHY_RETRY_AFTER_SECONDS = 5
REJECTED_RETRY_AFTER_SECONDS = 5
BOOTSTRAP_INTENT_DESCRIPTION = "bootstrap"
BOOTSTRAP_INTENT_CREATOR = "dispatcher.bootstrap"


@dataclass(slots=True)
class WorkerSelection:
    worker: WorkerConfig | None
    blocked_busy: list[str]
    blocked_unhealthy: list[str]
    blocked_rejected: list[str]
    blocked_task_type: list[str]


class DispatcherLoop:
    def __init__(self, config_path: Path):
        self.config_path = config_path
        self.config = DispatchConfig.load(config_path)
        self.client = CairnClient(self.config.server)
        if self.config.runtime.execution == "local":
            self.container_manager = LocalBackend(self.config.local or LocalConfig())
        else:
            assert self.config.container is not None
            self.container_manager = ContainerManager(self.config.container)
        self.executor = ThreadPoolExecutor(max_workers=self.config.runtime.max_workers)
        self.cleanup_executor = ThreadPoolExecutor(max_workers=max(1, min(8, self.config.runtime.max_workers)))
        self.futures: dict[Future[str], RunningTask] = {}
        self.cleanup_futures: dict[Future[bool], tuple[str, str | None, str | None]] = {}
        self.reason_checkpoints: dict[str, ReasonCheckpoint] = {}
        self.runtime_project_ids: set[str] = set()
        self.worker_unhealthy_until: dict[str, float] = {}
        self.worker_rejected_until: dict[tuple[str, str, str], float] = {}
        self.hard_budget_exhausted_projects: set[str] = set()
        self.failure_policy = FailurePolicy()
        self._log_state: dict[str, tuple[int, str, tuple[object, ...]]] = {}
        self._cleanup_pending: set[str] = set()
        self._inactive_cleanup_done: dict[str, str] = {}
        self.project_cursor = 0
        self.ledger_shadow_records: list[dict] = []
        self._ledger_shadow_seen: dict[str, dict] = {}
        self.review_batches: dict[str, ReviewBatch] = {}
        self.phase_gates: dict[str, PhaseGate] = {}
        self.phase_signals: dict[str, dict] = {}
        self.phase_baselines: dict[str, dict] = {}
        self.planning_decisions: dict[str, dict] = {}
        self.advice_events: dict[str, list] = {}
        self._last_ledger_document: dict[str, dict] = {}
        self._ledger_revision: dict[str, int] = {}
        self._settings_checked = False
        self._startup_healthchecks_checked = False

    def close(self) -> None:
        if self.futures:
            LOG.info(
                "dispatcher shutting down waiting_for_tasks=%s running_projects=%s",
                len(self.futures),
                sorted({task.project_id for task in self.futures.values()}),
            )
        self.executor.shutdown(wait=True)
        self.cleanup_executor.shutdown(wait=True)
        self.container_manager.close()
        self.client.close()

    def run(self, once: bool = False) -> None:
        try:
            self.run_startup_healthchecks()
            while True:
                try:
                    if not self._settings_checked:
                        self._validate_server_settings()
                        self._settings_checked = True
                    self._reap_futures()
                    self._reap_cleanup_futures()
                    summaries = self.client.list_projects()
                    self._initialize_reason_checkpoints(summaries)
                    self._refresh_runtime_projects(summaries)
                    self._cancel_inactive_tasks(summaries)
                    self._queue_container_cleanups(summaries)
                    self._dispatch_available(summaries)
                except requests.RequestException as exc:
                    if once:
                        raise
                    LOG.warning(
                        "dispatcher server request failed error=%s retry_in=%ss",
                        exc,
                        self.config.runtime.interval,
                    )
                    time.sleep(self.config.runtime.interval)
                    continue
                if once:
                    break
                time.sleep(self.config.runtime.interval)
        finally:
            self.close()

    def run_startup_healthchecks_only(self) -> None:
        try:
            self.run_startup_healthchecks(show_commands=True, force=True)
        finally:
            self.close()

    def run_startup_healthchecks(self, *, show_commands: bool = False, force: bool = False) -> None:
        if self._startup_healthchecks_checked:
            return
        if self.config.runtime.execution == "local":
            self._run_local_binary_check()
            self._startup_healthchecks_checked = True
            return
        if not force and self.config.runtime.worker_healthcheck == "disabled":
            LOG.info("skip startup worker healthchecks because runtime.worker_healthcheck=disabled")
            self._startup_healthchecks_checked = True
            return
        self._run_startup_healthchecks(show_commands=show_commands)
        self._startup_healthchecks_checked = True

    def _run_local_binary_check(self) -> None:
        binaries: dict[str, list[str]] = {}
        for worker in self.config.workers:
            binary = get_driver(worker.type, "local").local_binary()
            if binary is None:
                continue
            binaries.setdefault(binary, []).append(worker.name)
        if not binaries:
            return

        LOG.info("[*] Local execution: checking %d worker CLI(s) on this host", len(binaries))
        available: list[str] = []
        missing: list[str] = []
        for binary in sorted(binaries):
            workers = ", ".join(sorted(binaries[binary]))
            path, runnable = self._probe_local_cli(binary)
            if path is None:
                missing.append(binary)
                LOG.error("[-] %-8s not found on PATH (workers: %s)", binary, workers)
            elif runnable:
                available.append(binary)
                LOG.info("[+] %-8s %s (workers: %s)", binary, path, workers)
            else:
                available.append(binary)
                LOG.warning("[!] %-8s %s found but `%s --help` failed (workers: %s)", binary, path, binary, workers)

        if not available:
            raise RuntimeError(
                "local execution: none of the configured worker CLIs are installed on PATH ("
                + ", ".join(sorted(binaries))
                + "). Install them and make sure each runs directly from your shell, then retry."
            )
        if missing:
            LOG.warning(
                "[!] Missing CLIs, their workers cannot run: %s. Install them or drop those workers.",
                ", ".join(sorted(missing)),
            )
        LOG.warning(
            "[!] Local mode uses each CLI's own host config: make sure %s already logged in / "
            "configured and usable directly (e.g. `claude -p ...` works) — Cairn injects no API keys.",
            ", ".join(sorted(available)),
        )

    @staticmethod
    def _probe_local_cli(binary: str) -> tuple[str | None, bool]:
        path = shutil.which(binary)
        if path is None:
            return None, False
        try:
            result = subprocess.run(
                [binary, "--help"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            return path, False
        return path, result.returncode == 0

    def _dispatch_available(self, summaries: list[ProjectSummary]) -> None:
        if len(self.futures) >= self.config.runtime.max_workers:
            self._log_changed(
                "dispatch/global",
                logging.INFO,
                "skip dispatch because max_workers reached running_tasks=%s",
                len(self.futures),
            )
            return
        active = [summary for summary in summaries if summary.status == "active"]
        if not active:
            self._log_changed("dispatch/global", logging.INFO, "skip dispatch because no active projects")
            return

        running_projects = self._ordered_projects(
            [summary for summary in active if summary.id in self.runtime_project_ids]
        )
        idle_projects = self._ordered_projects(
            [summary for summary in active if summary.id not in self.runtime_project_ids]
        )

        dispatched = True
        while dispatched and len(self.futures) < self.config.runtime.max_workers:
            dispatched = False
            for summary in running_projects:
                if self._try_dispatch_project(summary):
                    dispatched = True
                    if len(self.futures) >= self.config.runtime.max_workers:
                        return
            if dispatched:
                continue
            if self._running_project_count(active) >= self.config.runtime.max_running_projects:
                self._log_changed(
                    "dispatch/idle-limit",
                    logging.INFO,
                    "skip idle project dispatch because max_running_projects reached running_projects=%s",
                    self._running_project_count(active),
                )
                return
            for summary in idle_projects:
                if self._running_project_count(active) >= self.config.runtime.max_running_projects:
                    self._log_changed(
                        "dispatch/idle-limit",
                        logging.INFO,
                        "stop idle project dispatch because max_running_projects reached running_projects=%s",
                        self._running_project_count(active),
                    )
                    return
                if self._try_dispatch_project(summary):
                    dispatched = True
                    break

    def _ordered_projects(self, summaries: list[ProjectSummary]) -> list[ProjectSummary]:
        if not summaries:
            return []
        ids = [summary.id for summary in summaries]
        ids.sort()
        offset = self.project_cursor % len(ids)
        ordered_ids = ids[offset:] + ids[:offset]
        by_id = {summary.id: summary for summary in summaries}
        self.project_cursor += 1
        return [by_id[project_id] for project_id in ordered_ids]

    def _try_dispatch_project(self, summary: ProjectSummary) -> bool:
        skip_scope = f"project:{summary.id}:skip"
        if summary.id in self.hard_budget_exhausted_projects:
            # 网关预算账本已永久耗尽（预留制确定性拒绝）：任何模型请求都会被
            # 429 拒绝，重新 claim/bootstrap 只是空转放大（w2-s42：20 轮零产出）。
            # runner 会以 budget_exhausted 终态收敛该 run。
            self._log_changed(
                f"{skip_scope}:budget_exhausted",
                logging.INFO,
                "skip project=%s because hard budget is permanently exhausted terminal_reason=hard_budget_exhausted",
                summary.id,
            )
            return False
        container_name = self.container_manager.container_name(summary.id)
        if container_name in self._cleanup_pending:
            self._log_changed(
                f"{skip_scope}:cleanup_pending",
                logging.DEBUG,
                "skip project=%s because container cleanup is still pending container=%s",
                summary.id,
                container_name,
            )
            return False
        if self._project_running_task_count(summary.id) >= self.config.runtime.max_project_workers:
            self._log_changed(
                f"{skip_scope}:max_project_workers",
                logging.INFO,
                "skip project=%s because max_project_workers reached running_tasks=%s",
                summary.id,
                self._project_running_task_summary(summary.id),
            )
            return False

        project = self.client.get_project(summary.id)
        if project.project.status != "active":
            self._log_changed(
                f"{skip_scope}:status",
                logging.INFO,
                "skip project=%s because status=%s",
                summary.id,
                project.project.status,
            )
            return False
        if self._stop_if_permanently_stalled(project):
            return False
        self._observe_ledger_shadow(project)
        self._sync_review_ledger(project)
        self._accumulate_phase_signals(project)
        gate = self._phase_gate(project.project.id)
        if not self._reason_is_running(project):
            if self._is_initial_project(project):
                if project.project.reason is not None:
                    return False
                if self._project_requires_bootstrap(project):
                    return self._dispatch_initial_project(project)
            if self._finalize_worker_phase(project):
                return True
            if gate.phase != "worker":
                return False
        elif gate.phase != "worker":
            return False
        running_intent_ids = self._project_running_explore_intents(summary.id)
        blocked_intent_ids: set[str] = set()
        for intent in project.intents:
            if intent_is_open(intent) and intent.worker is None and not self._is_bootstrap_intent(intent):
                blocked = self._circuit_blocked((summary.id, "explore", intent.id))
                if blocked is not None:
                    blocked_intent_ids.add(intent.id)
                    self._log_circuit_skip(
                        f"project:{summary.id}:explore", summary.id, intent.id, blocked[0], blocked[1]
                    )
        unclaimed_intents = [
            intent
            for intent in project.intents
            if intent_is_open(intent)
            and intent.worker is None
            and intent.id not in running_intent_ids
            and intent.id not in blocked_intent_ids
            and not self._review_pending(summary.id, intent.id)
            and not self._is_bootstrap_intent(intent)
        ]
        if running_intent_ids and not unclaimed_intents:
            self._log_changed(
                f"{skip_scope}:explore_running",
                logging.DEBUG,
                "skip explore project=%s because all unclaimed intents are already running locally intents=%s",
                summary.id,
                sorted(running_intent_ids),
            )
        if unclaimed_intents:
            newest = max(unclaimed_intents, key=lambda i: i.created_at)
            export_yaml = self.client.export_project(summary.id)
            return self._dispatch_explore(project, export_yaml, newest)
        if project.project.reason is not None:
            self._log_changed(
                f"{skip_scope}:reason_claimed",
                logging.DEBUG,
                "skip reason project=%s because reason is already claimed by %s",
                summary.id,
                project.project.reason.worker,
            )
            return False
        self._log_changed(
            f"{skip_scope}:graph_unchanged",
            logging.DEBUG,
            "skip reason project=%s because reason state unchanged facts=%s hints=%s open_intents=%s intents=%s",
            summary.id,
            len(project.facts),
            len(project.hints),
            self._project_open_intent_count(project),
            len(project.intents),
        )
        return False

    def _circuit_disposition(self, key: tuple[str, str, str | None]) -> str:
        """open = 永久熔断；backoff = 仍可在窗口结束后重试；free = 当前可派发。"""
        if self.failure_policy.blocked_circuit(key) is not None:
            return "open"
        if self.failure_policy.in_backoff(key) is not None:
            return "backoff"
        return "free"

    def _permanently_stalled(self, project: ProjectDetail) -> bool:
        """没有任何正在执行的任务，且每条剩余候选都已永久熔断。

        退避中的键、尚未失败的 reason/explore/bootstrap、以及图无变化但熔断
        并未覆盖全部候选的空闲，都不是终态。后者继续交给墙钟预算。
        """
        project_id = project.project.id
        gate = (getattr(self, "phase_gates", None) or {}).get(project_id)
        if gate is not None and gate.phase == "reason" and gate.phase_id:
            recorded = (getattr(self, "planning_decisions", None) or {}).get(project_id, {}).get(gate.phase_id)
            if recorded and recorded.get("contract_pending"):
                return False
        if self._project_running_task_count(project_id) > 0:
            return False
        if project.project.reason is not None:
            return False
        if any(intent.worker is not None for intent in project.intents):
            return False
        if self._is_initial_project(project) and self._project_requires_bootstrap(project):
            intent = self._get_bootstrap_intent(project)
            if intent is None or intent.worker is not None:
                return False
            return self._circuit_disposition((project_id, "bootstrap", intent.id)) == "open"

        saw_open = False
        if self._reason_trigger(project) is not None:
            disposition = self._circuit_disposition((project_id, "reason", None))
            if disposition == "backoff":
                return False
            if disposition == "free":
                return False
            saw_open = True
        for intent in project.intents:
            if not intent_is_open(intent) or self._is_bootstrap_intent(intent):
                continue
            disposition = self._circuit_disposition((project_id, "explore", intent.id))
            if disposition == "backoff":
                return False
            if disposition == "free":
                return False
            saw_open = disposition == "open"
            if not saw_open:
                return False
        return saw_open

    def _stop_if_permanently_stalled(self, project: ProjectDetail) -> bool:
        if not self._permanently_stalled(project):
            return False
        self._log_changed(
            f"project:{project.project.id}:stalled",
            logging.WARNING,
            "stop project=%s because no runnable, in-flight, or recoverable work remains terminal_reason=circuit_open",
            project.project.id,
        )
        self.client.update_project_status(project.project.id, "stopped")
        return True

    def _circuit_blocked(self, key: tuple[str, str, str | None]) -> tuple[str, dict] | None:
        """该调度键是否被熔断/退避阻止；返回 (原因, circuit 描述) 或 None。"""
        circuit = self.failure_policy.blocked_circuit(key)
        if circuit is not None:
            return "circuit_open", {
                "failure_class": circuit.failure_class,
                "retry_count": circuit.consecutive_failures,
                "retry_limit": self.failure_policy.retry_limit(circuit.failure_class),
                "terminal_reason": f"circuit_open:{circuit.failure_class}",
            }
        backoff = self.failure_policy.in_backoff(key)
        if backoff is not None:
            return "backoff", {
                "failure_class": backoff.failure_class,
                "retry_count": backoff.consecutive_failures,
                "retry_limit": self.failure_policy.retry_limit(backoff.failure_class),
                "backoff": max(0.0, backoff.backoff_until - time.time()),
            }
        return None

    def _log_circuit_skip(self, scope: str, project_id: str, intent_id: str | None, reason: str, info: dict) -> None:
        self._log_changed(
            f"{scope}:failure_circuit",
            logging.INFO,
            "skip dispatch project=%s intent=%s because=%s failure_class=%s retry_count=%s "
            "retry_limit=%s backoff=%s terminal_reason=%s circuit_opened=%s",
            project_id,
            intent_id,
            reason,
            info.get("failure_class"),
            info.get("retry_count"),
            info.get("retry_limit"),
            info.get("backoff"),
            info.get("terminal_reason"),
            reason == "circuit_open",
        )

    def _dispatch_initial_project(self, project: ProjectDetail) -> bool:
        intent = self._get_bootstrap_intent(project)
        if intent is None:
            intent = self._create_bootstrap_intent(project.project.id)
            if intent is None:
                return False
        blocked = self._circuit_blocked((project.project.id, "bootstrap", intent.id))
        if blocked is not None:
            self._log_circuit_skip(
                f"project:{project.project.id}", project.project.id, intent.id, blocked[0], blocked[1]
            )
            return False
        if self._project_has_running_bootstrap(project.project.id):
            self._log_changed(
                f"project:{project.project.id}:skip:bootstrap_running",
                logging.DEBUG,
                "skip bootstrap project=%s because bootstrap task is already running locally",
                project.project.id,
            )
            return False
        if intent.worker is not None:
            self._log_changed(
                f"project:{project.project.id}:skip:bootstrap_claimed",
                logging.DEBUG,
                "skip bootstrap project=%s because bootstrap intent=%s is already claimed by %s",
                project.project.id,
                intent.id,
                intent.worker,
            )
            return False
        return self._dispatch_bootstrap(project, intent)

    def _dispatch_reason(
        self, project: ProjectDetail, export_yaml: str, trigger: str, review_report: dict | None = None,
    ) -> bool:
        selection = self._select_worker(project.project.id, "reason")
        worker = selection.worker
        if worker is None:
            self._log_changed(
                f"project:{project.project.id}:worker:reason",
                logging.INFO,
                "no worker available for reason project=%s blocked_busy=%s blocked_unhealthy=%s blocked_rejected=%s",
                project.project.id,
                selection.blocked_busy,
                selection.blocked_unhealthy,
                selection.blocked_rejected,
            )
            return False
        self._clear_log_state(f"project:{project.project.id}:worker:reason")
        claim = self.client.claim_reason(project.project.id, worker.name, trigger)
        if claim.status_code in (403, 409):
            level = logging.INFO if claim.status_code == 403 else logging.WARNING
            LOG.log(
                level,
                "reason claim failed project=%s worker=%s status=%s",
                project.project.id,
                worker.name,
                claim.status_code,
            )
            return False
        if not claim.ok:
            LOG.warning(
                "reason claim failed project=%s worker=%s status=%s",
                project.project.id,
                worker.name,
                claim.status_code,
            )
            return False
        try:
            future = self.executor.submit(
                run_reason_task,
                self.config,
                self.client,
                self.container_manager,
                project,
                export_yaml,
                worker,
                cancellation := TaskCancellation(),
                review_report,
            )
        except Exception:
            LOG.exception("failed to submit reason task project=%s worker=%s", project.project.id, worker.name)
            self._best_effort_release_reason(project.project.id, worker.name)
            return False
        self.futures[future] = RunningTask(
            project.project.id,
            "reason",
            worker.name,
            cancellation,
            intent_id=None,
            fact_count=len(project.facts),
            hint_count=len(project.hints),
            open_intent_count=self._project_open_intent_count(project),
            review_report=review_report,
        )
        self.runtime_project_ids.add(project.project.id)
        self._clear_project_log_state(project.project.id)
        LOG.info("dispatched reason project=%s worker=%s trigger=%s", project.project.id, worker.name, trigger)
        return True

    def _dispatch_bootstrap(self, project: ProjectDetail, intent: Intent) -> bool:
        selection = self._select_worker(project.project.id, "bootstrap")
        worker = selection.worker
        if worker is None:
            self._log_changed(
                f"project:{project.project.id}:worker:bootstrap",
                logging.INFO,
                "no worker available for bootstrap project=%s intent=%s blocked_busy=%s blocked_unhealthy=%s blocked_rejected=%s",
                project.project.id,
                intent.id,
                selection.blocked_busy,
                selection.blocked_unhealthy,
                selection.blocked_rejected,
            )
            return False
        self._clear_log_state(f"project:{project.project.id}:worker:bootstrap")
        claim = self.client.heartbeat(project.project.id, intent.id, worker.name)
        if claim.status_code in (403, 409):
            level = logging.INFO if claim.status_code == 403 else logging.WARNING
            LOG.log(
                level,
                "bootstrap claim failed project=%s intent=%s worker=%s status=%s",
                project.project.id,
                intent.id,
                worker.name,
                claim.status_code,
            )
            return False
        if not claim.ok:
            LOG.warning(
                "bootstrap claim failed project=%s intent=%s worker=%s status=%s",
                project.project.id,
                intent.id,
                worker.name,
                claim.status_code,
            )
            return False
        try:
            future = self.executor.submit(
                run_bootstrap_task,
                self.config,
                self.client,
                self.container_manager,
                project,
                intent,
                worker,
                cancellation := TaskCancellation(),
            )
        except Exception:
            LOG.exception("failed to submit bootstrap task project=%s intent=%s worker=%s", project.project.id, intent.id, worker.name)
            self._best_effort_release(project.project.id, intent.id, worker.name)
            return False
        self.futures[future] = RunningTask(project.project.id, "bootstrap", worker.name, cancellation, intent_id=intent.id)
        self.runtime_project_ids.add(project.project.id)
        self._clear_project_log_state(project.project.id)
        LOG.info("dispatched bootstrap project=%s intent=%s worker=%s", project.project.id, intent.id, worker.name)
        return True

    def _dispatch_explore(self, project: ProjectDetail, export_yaml: str, intent: Intent) -> bool:
        selection = self._select_worker(project.project.id, "explore")
        worker = selection.worker
        if worker is None:
            self._log_changed(
                f"project:{project.project.id}:worker:explore",
                logging.INFO,
                "no worker available for explore project=%s intent=%s blocked_busy=%s blocked_unhealthy=%s blocked_rejected=%s",
                project.project.id,
                intent.id,
                selection.blocked_busy,
                selection.blocked_unhealthy,
                selection.blocked_rejected,
            )
            return False
        self._clear_log_state(f"project:{project.project.id}:worker:explore")
        claim = self.client.heartbeat(project.project.id, intent.id, worker.name)
        if claim.status_code in (403, 409):
            level = logging.INFO if claim.status_code == 403 else logging.WARNING
            LOG.log(
                level,
                "explore claim failed project=%s intent=%s worker=%s status=%s",
                project.project.id,
                intent.id,
                worker.name,
                claim.status_code,
            )
            return False
        if not claim.ok:
            LOG.warning(
                "explore claim failed project=%s intent=%s worker=%s status=%s",
                project.project.id,
                intent.id,
                worker.name,
                claim.status_code,
            )
            return False
        try:
            future = self.executor.submit(
                run_explore_task,
                self.config,
                self.client,
                self.container_manager,
                project,
                export_yaml,
                intent,
                worker,
                cancellation := TaskCancellation(),
            )
        except Exception:
            LOG.exception("failed to submit explore task project=%s intent=%s worker=%s", project.project.id, intent.id, worker.name)
            self._best_effort_release(project.project.id, intent.id, worker.name)
            return False
        self.futures[future] = RunningTask(project.project.id, "explore", worker.name, cancellation, intent_id=intent.id)
        self.runtime_project_ids.add(project.project.id)
        self._clear_project_log_state(project.project.id)
        LOG.info("dispatched explore project=%s intent=%s worker=%s", project.project.id, intent.id, worker.name)
        return True

    def _select_worker(self, project_id: str, task_type: str) -> WorkerSelection:
        now = time.time()
        candidates: list[WorkerConfig] = []
        blocked_busy: list[str] = []
        blocked_unhealthy: list[str] = []
        blocked_rejected: list[str] = []
        blocked_task_type: list[str] = []
        running_counts = self._worker_counts()
        for worker in self.config.workers:
            if task_type not in worker.task_types:
                blocked_task_type.append(worker.name)
                continue
            running = running_counts.get(worker.name, 0)
            if running >= worker.max_running:
                blocked_busy.append(f"{worker.name}({running}/{worker.max_running})")
                continue
            unhealthy_until = self.worker_unhealthy_until.get(worker.name, 0)
            if unhealthy_until > now:
                blocked_unhealthy.append(f"{worker.name}({unhealthy_until - now:.1f}s)")
                continue
            rejected_until = self.worker_rejected_until.get((project_id, task_type, worker.name), 0)
            if rejected_until > now:
                blocked_rejected.append(f"{worker.name}({rejected_until - now:.1f}s)")
                continue
            candidates.append(worker)
        if not candidates:
            LOG.debug(
                "worker selection project=%s task=%s no candidates blocked_busy=%s blocked_unhealthy=%s blocked_rejected=%s blocked_task_type=%s",
                project_id,
                task_type,
                blocked_busy,
                blocked_unhealthy,
                blocked_rejected,
                blocked_task_type,
            )
            return WorkerSelection(
                worker=None,
                blocked_busy=blocked_busy,
                blocked_unhealthy=blocked_unhealthy,
                blocked_rejected=blocked_rejected,
                blocked_task_type=blocked_task_type,
            )
        ordered = choose_worker(candidates, running_counts)
        LOG.debug(
            "worker selection project=%s task=%s candidates=%s blocked_busy=%s blocked_unhealthy=%s blocked_rejected=%s blocked_task_type=%s chosen=%s",
            project_id,
            task_type,
            [f"{worker.name}({running_counts.get(worker.name, 0)}/{worker.max_running},p{worker.priority})" for worker in candidates],
            blocked_busy,
            blocked_unhealthy,
            blocked_rejected,
            blocked_task_type,
            ordered[0].name if ordered else None,
        )
        return WorkerSelection(
            worker=ordered[0] if ordered else None,
            blocked_busy=blocked_busy,
            blocked_unhealthy=blocked_unhealthy,
            blocked_rejected=blocked_rejected,
            blocked_task_type=blocked_task_type,
        )

    def _worker_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for task in self.futures.values():
            counts[task.worker_name] = counts.get(task.worker_name, 0) + 1
        return counts

    def _project_running_task_count(self, project_id: str) -> int:
        return sum(1 for task in self.futures.values() if task.project_id == project_id)

    def _project_running_task_summary(self, project_id: str) -> list[str]:
        summary: list[str] = []
        for task in self.futures.values():
            if task.project_id != project_id:
                continue
            if task.intent_id is None:
                summary.append(f"{task.task_type}:{task.worker_name}")
            else:
                summary.append(f"{task.task_type}:{task.worker_name}:{task.intent_id}")
        summary.sort()
        return summary

    def _project_has_running_bootstrap(self, project_id: str) -> bool:
        return any(task.project_id == project_id and task.task_type == "bootstrap" for task in self.futures.values())

    def _project_running_explore_intents(self, project_id: str) -> set[str]:
        return {
            task.intent_id
            for task in self.futures.values()
            if task.project_id == project_id and task.task_type == "explore" and task.intent_id is not None
        }

    def _running_project_count(self, summaries: list[ProjectSummary]) -> int:
        active_ids = {summary.id for summary in summaries if summary.status == "active"}
        return len(self.runtime_project_ids & active_ids)

    def _project_open_intent_count(self, project: ProjectDetail) -> int:
        return sum(1 for intent in project.intents if intent_is_open(intent))

    def _is_bootstrap_intent(self, intent: Intent) -> bool:
        return (
            intent.description == BOOTSTRAP_INTENT_DESCRIPTION
            and intent.creator == BOOTSTRAP_INTENT_CREATOR
            and intent.from_ == ["origin"]
            and intent_is_open(intent)
        )

    def _get_bootstrap_intent(self, project: ProjectDetail) -> Intent | None:
        intents = [intent for intent in project.intents if self._is_bootstrap_intent(intent)]
        if not intents:
            return None
        if len(intents) > 1:
            LOG.warning("project has multiple bootstrap intents project=%s intents=%s", project.project.id, [intent.id for intent in intents])
        intents.sort(key=lambda intent: (intent.worker is not None, intent.created_at, intent.id))
        return intents[0]

    def _is_initial_project(self, project: ProjectDetail) -> bool:
        fact_ids = {fact.id for fact in project.facts}
        if fact_ids != {"origin", "goal"} or len(project.facts) != 2:
            return False
        if not project.intents:
            return True
        return all(self._is_bootstrap_intent(intent) for intent in project.intents)

    def _project_requires_bootstrap(self, project: ProjectDetail) -> bool:
        if not project.project.bootstrap_enabled:
            return False
        if self._get_bootstrap_intent(project) is not None:
            return True
        return any("bootstrap" in worker.task_types for worker in self.config.workers)

    def _create_bootstrap_intent(self, project_id: str) -> Intent | None:
        response = self.client.create_intent(
            project_id,
            ["origin"],
            BOOTSTRAP_INTENT_DESCRIPTION,
            BOOTSTRAP_INTENT_CREATOR,
        )
        if response.status_code == 403:
            LOG.info("project became inactive before bootstrap intent create project=%s", project_id)
            return None
        if not response.ok:
            LOG.warning(
                "bootstrap intent write failed project=%s status=%s body=%s",
                project_id,
                response.status_code,
                response.text,
            )
            return None
        if not isinstance(response.data, dict):
            LOG.warning("bootstrap intent create returned empty body project=%s", project_id)
            return None
        intent = Intent.model_validate(response.data)
        LOG.info("created bootstrap intent project=%s intent=%s", project_id, intent.id)
        return intent

    def _phase_gate(self, project_id: str) -> PhaseGate:
        gates = getattr(self, "phase_gates", None)
        if gates is None:
            self.phase_gates = {}
            gates = self.phase_gates
        gate = gates.get(project_id)
        if gate is None:
            gate = PhaseGate()
            gates[project_id] = gate
            bind_project_gate(project_id, gate)
        return gate

    def _hold_review(self, project_id: str, intent_ids: list[str], phase_id: str) -> None:
        """维护后的关联工单先复核。决定落地前，旧计划不能再被领取。"""
        holds = getattr(self, "review_holds", None)
        if holds is None:
            self.review_holds = {}
            holds = self.review_holds
        holds[project_id] = {"phase_id": phase_id, "intent_ids": list(dict.fromkeys(intent_ids))}
        record_review_event(
            "review_hold",
            project_id=project_id,
            phase_id=phase_id,
            intent_ids=holds[project_id]["intent_ids"],
        )

    def _review_pending(self, project_id: str, intent_id: str) -> bool:
        held = (getattr(self, "review_holds", None) or {}).get(project_id) or {}
        return intent_id in (held.get("intent_ids") or [])

    def _release_review_hold(self, project_id: str, report: dict) -> None:
        holds = getattr(self, "review_holds", None)
        if holds is None or project_id not in holds:
            return
        held = set(holds[project_id].get("intent_ids") or [])
        settled = set(report.get("applied") or []) | set(report.get("deferred") or [])
        if report.get("decisions"):
            settled.update(held)
        remaining = [intent_id for intent_id in held if intent_id not in settled]
        if remaining and not report.get("decisions"):
            holds[project_id]["intent_ids"] = remaining
            record_review_event(
                "review_hold_retained",
                project_id=project_id,
                phase_id=holds[project_id].get("phase_id"),
                intent_ids=remaining,
            )
            return
        holds.pop(project_id, None)
        record_review_event(
            "review_hold_released",
            project_id=project_id,
            phase_id=report.get("phase_id"),
            applied=sorted(settled & held),
        )

    def _claimable_explore_intents(self, project: ProjectDetail) -> list[Intent]:
        running = self._project_running_explore_intents(project.project.id)
        claimable = []
        for intent in project.intents:
            if not intent_is_open(intent) or intent.worker is not None or intent.id in running:
                continue
            if self._is_bootstrap_intent(intent):
                continue
            if self._circuit_blocked((project.project.id, "explore", intent.id)) is not None:
                continue
            if self._review_pending(project.project.id, intent.id):
                continue
            claimable.append(intent)
        return claimable

    def _explores_outstanding(self, project: ProjectDetail) -> bool:
        if self._project_running_explore_intents(project.project.id):
            return True
        return any(
            intent_is_open(intent) and intent.worker is not None and not self._is_bootstrap_intent(intent)
            for intent in project.intents
        )

    def _reason_is_running(self, project: ProjectDetail) -> bool:
        if project.project.reason is not None:
            return True
        return any(
            task.project_id == project.project.id and task.task_type == "reason"
            for task in self.futures.values()
        )

    def _accumulate_phase_signals(self, project: ProjectDetail) -> None:
        signals = getattr(self, "phase_signals", None)
        if signals is None:
            self.phase_signals = {}
            signals = self.phase_signals
        slot = signals.setdefault(project.project.id, {})
        checkpoint = self.reason_checkpoints.get(project.project.id)
        facts = len(project.facts)
        hints = len(project.hints)
        opens = self._project_open_intent_count(project)
        if checkpoint is None:
            slot["initial"] = True
            slot["fact_delta"] = 0
            slot["hint_delta"] = 0
            slot["previous_open"] = opens
        else:
            slot["initial"] = False
            slot["fact_delta"] = max(int(slot.get("fact_delta") or 0), facts - checkpoint.fact_count)
            slot["hint_delta"] = max(int(slot.get("hint_delta") or 0), hints - checkpoint.hint_count)
            slot["previous_open"] = checkpoint.open_intent_count
            if checkpoint.open_intent_count > 0 and opens == 0:
                slot["open_hit_zero"] = True
        slot["open_count"] = opens

    def _phase_has_inputs(self, project_id: str) -> bool:
        slot = (getattr(self, "phase_signals", None) or {}).get(project_id) or {}
        batch = (getattr(self, "review_batches", None) or {}).get(project_id)
        candidates = batch.candidates if batch is not None else []
        advice = (getattr(self, "advice_events", None) or {}).get(project_id) or []
        document = (getattr(self, "_last_ledger_document", None) or {}).get(project_id) or {}
        pending = unresolved_obligations(document) if self._closure_obligations() else []
        gate = (getattr(self, "phase_gates", None) or {}).get(project_id)
        revision = document.get("revision") if isinstance(document, dict) else None
        needs_maintenance = bool(pending) and (gate is None or gate.planner_input_revision != revision)
        return bool(
            candidates or advice or slot.get("initial") or slot.get("fact_delta")
            or slot.get("hint_delta") or slot.get("open_hit_zero") or needs_maintenance
        )

    def _begin_phase_drain(self, project: ProjectDetail) -> None:
        gate = self._phase_gate(project.project.id)
        if gate.phase == "draining":
            return
        phase_id = gate.begin_drain()
        started = getattr(self, "_phase_started_ns", None)
        if started is None:
            self._phase_started_ns = {}
            started = self._phase_started_ns
        started[project.project.id] = time.time_ns()
        batch = (getattr(self, "review_batches", None) or {}).get(project.project.id)
        record_review_event(
            "phase_drain",
            project_id=project.project.id,
            phase_id=phase_id,
            epoch=gate.epoch,
            candidate_count=0 if batch is None else len(batch.candidates),
            open_intent_count=self._project_open_intent_count(project),
            inflight=gate.inflight_count(),
        )

    def _note_phase_open(self, project: ProjectDetail) -> None:
        """可执行工作还在时不结算。同一组阻塞大约一分钟记一次，用来看阶段会不会停住。"""
        holds = getattr(self, "_phase_hold", None)
        if holds is None:
            self._phase_hold = {}
            holds = self._phase_hold
        claimable = [intent.id for intent in self._claimable_explore_intents(project)]
        running = sorted(self._project_running_explore_intents(project.project.id))
        held = [
            intent.id for intent in project.intents
            if intent_is_open(intent) and intent.worker is not None and not self._is_bootstrap_intent(intent)
        ]
        signature = (tuple(claimable), tuple(running), tuple(held))
        slot = holds.setdefault(project.project.id, {})
        now = time.monotonic()
        if signature == slot.get("signature") and now - float(slot.get("logged_at") or 0) < 60:
            return
        if "since" not in slot:
            slot["since"] = now
        slot["signature"] = signature
        slot["logged_at"] = now
        batch = (getattr(self, "review_batches", None) or {}).get(project.project.id)
        record_review_event(
            "phase_open",
            project_id=project.project.id,
            claimable=claimable,
            running=running,
            held=held,
            candidate_count=0 if batch is None else len(batch.candidates),
            open_for_s=round(now - float(slot["since"]), 1),
        )

    def _note_phase_waiting(self, project: ProjectDetail) -> None:
        waits = getattr(self, "_phase_wait_log", None)
        if waits is None:
            self._phase_wait_log = {}
            waits = self._phase_wait_log
        gate = self._phase_gate(project.project.id)
        now = time.monotonic()
        if now - float(waits.get(project.project.id) or 0) < 60:
            return
        waits[project.project.id] = now
        record_review_event(
            "phase_wait",
            project_id=project.project.id,
            phase_id=gate.phase_id,
            inflight=gate.inflight_count(),
            running=sorted(self._project_running_explore_intents(project.project.id)),
        )

    def _finalize_worker_phase(self, project: ProjectDetail) -> bool:
        """阶段结束才判决一次。Worker 阶段和排空阶段都不派发 Reason。"""
        project_id = project.project.id
        gate = self._phase_gate(project_id)
        decisions = getattr(self, "planning_decisions", None)
        if decisions is None:
            self.planning_decisions = {}
            decisions = self.planning_decisions
        book = decisions.get(project_id) or {}
        if gate.phase == "reason" and gate.phase_id:
            recorded = book.get(gate.phase_id)
            if self._reason_is_running(project):
                return False
            if recorded and recorded.get("contract_pending"):
                return self._retry_failed_planning_contract(project, recorded)
            if recorded and recorded.get("dispatch") and not recorded.get("dispatched"):
                return self._dispatch_planning_reason(project, recorded)
            if recorded and recorded.get("dispatched"):
                self._resume_after_reason(project_id)
            return False
        if gate.phase == "worker":
            if self._claimable_explore_intents(project) or self._explores_outstanding(project):
                self._note_phase_open(project)
                return False
            if not self._phase_has_inputs(project_id):
                return False
            if self.failure_policy.in_backoff((project_id, "reason", None)) is not None:
                self._note_reason_backoff(project)
                return False
            self._begin_phase_drain(project)
        if gate.phase != "draining":
            return False
        if self._explores_outstanding(project) or gate.inflight_count():
            self._note_phase_waiting(project)
            return False
        if self._claimable_explore_intents(project):
            phase_id = gate.phase_id
            gate.abort_drain()
            record_review_event(
                "phase_abort",
                project_id=project_id,
                phase_id=phase_id,
                open_intent_count=self._project_open_intent_count(project),
            )
            return False
        document = (getattr(self, "_last_ledger_document", None) or {}).get(project_id) or {"revision": 0}
        batch = (getattr(self, "review_batches", None) or {}).get(project_id)
        frozen = gate.freeze(lambda: int(document.get("revision") or 0))
        started = (getattr(self, "_phase_started_ns", None) or {}).get(project_id)
        record_review_event(
            "phase_freeze",
            project_id=project_id,
            phase_id=gate.phase_id,
            epoch=gate.epoch,
            worker_input_revision=frozen,
            candidate_count=0 if batch is None else len(batch.candidates),
            open_intent_count=self._project_open_intent_count(project),
            drain_ms=int((time.time_ns() - started) / 1_000_000) if isinstance(started, int) else None,
        )
        planner = self._run_planner_closer(gate, document, project)
        documents = getattr(self, "_last_ledger_document", None)
        if documents is not None:
            documents[project_id] = planner["document"]
        revisions = getattr(self, "_ledger_revision", None)
        written = planner["document"].get("revision") if isinstance(planner["document"], dict) else None
        if revisions is not None and isinstance(written, int):
            revisions[project_id] = written
        slot = (getattr(self, "phase_signals", None) or {}).get(project_id) or {}
        batch = (getattr(self, "review_batches", None) or {}).get(project_id)
        decision = evaluate_planning_opportunity(
            phase_id=gate.phase_id or "",
            worker_candidates=list(batch.candidates) if batch is not None else [],
            fact_delta=int(slot.get("fact_delta") or 0),
            hint_delta=int(slot.get("hint_delta") or 0),
            intent_changes={"previous_open": int(slot.get("previous_open") or 0), "open_count": self._project_open_intent_count(project)},
            settled_snapshot=planner["document"],
            planner_result=planner,
            open_intents=[intent for intent in project.intents if intent_is_open(intent)],
            project=project,
            baseline=(getattr(self, "phase_baselines", None) or {}).get(project_id),
            initial=bool(slot.get("initial")),
            advice_events=list((getattr(self, "advice_events", None) or {}).get(project_id) or []),
        )
        decision["worker_input_revision"] = frozen
        decisions.setdefault(project_id, {})[decision["phase_id"]] = decision
        if planner.get("maintenance_skip"):
            decision["maintenance_skip"] = planner["maintenance_skip"]
        payload = {
            key: decision[key] for key in (
                "phase_id", "worker_input_revision", "planner_input_revision",
                "planner_output_revision", "reason_input_revision", "rules", "dispatch", "skip_reason",
            )
        }
        if decision.get("maintenance_skip"):
            payload["maintenance_skip"] = decision["maintenance_skip"]
        record_review_event(
            "planning_decision", project_id=project_id,
            candidate_count=len(decision.get("candidates") or []), **payload,
        )
        if batch is not None:
            batch.candidates = []
        if getattr(self, "advice_events", None) is not None:
            self.advice_events[project_id] = []
        if not decision["dispatch"]:
            gate.close_planner()
            self._resume_after_reason(project_id, planner["output_revision"])
            return False
        blocked = self._circuit_blocked((project_id, "reason", None))
        if blocked is not None:
            self._log_circuit_skip(f"project:{project_id}:reason", project_id, None, blocked[0], blocked[1])
            gate.close_planner()
            self._resume_after_reason(project_id, planner["output_revision"])
            return False
        return self._dispatch_planning_reason(project, decision)

    def _run_planner_closer(self, gate: PhaseGate, document: dict, project: ProjectDetail | None = None) -> dict:
        view = gate.planner_view(document)
        current = document
        changes: list[dict] = []
        closer = getattr(self, "planner_maintenance", None)
        maintenance_skip = None
        if not self._closure_obligations():
            maintenance_skip = "closure_obligations_off"
            self._record_planner_maintenance(
                "planner_maintenance_skipped", gate, document, reason=maintenance_skip,
            )
        elif closer is not None and not view["skipped"]:
            current, changes = closer(document)
        elif view["skipped"]:
            maintenance_skip = "no_unresolved_obligations"
            self._record_planner_maintenance(
                "planner_maintenance_skipped", gate, document, reason=maintenance_skip,
            )
        elif self._v4lite_gate() != "enforce":
            maintenance_skip = "v4lite_gate_off" if self._v4lite_gate() != "shadow" else "v4lite_gate_shadow"
            self._record_planner_maintenance(
                "planner_maintenance_skipped", gate, document, reason=maintenance_skip,
            )
        else:
            current, changes = self._perform_planner_maintenance(gate, document, project)
        output = current.get("revision") if isinstance(current, dict) else view["input_revision"]
        if not isinstance(output, int):
            output = view["input_revision"]
        if isinstance(current, dict):
            gate.note_planner_result(current)
        else:
            gate.note_planner_output(output)
        if not self._closure_obligations():
            gate.unresolved_obligations = []
        return {
            "skipped": view["skipped"],
            "worker_input_revision": gate.frozen_revision,
            "input_revision": view["input_revision"],
            "output_revision": output,
            "unresolved_obligations": list(gate.unresolved_obligations),
            "changes": changes,
            "document": current if isinstance(current, dict) else document,
            "maintenance_skip": maintenance_skip,
        }

    def _v4lite_gate(self) -> str:
        from cairn.dispatcher.ledger.runtime import ledger_settings

        settings = ledger_settings(getattr(self, "config", None))
        return getattr(settings, "v4lite_gate", "off") if settings is not None else "off"

    def _closure_obligations(self) -> bool:
        from cairn.dispatcher.ledger.runtime import ledger_settings

        settings = ledger_settings(getattr(self, "config", None))
        if settings is None:
            return True
        return bool(getattr(settings, "closure_obligations", True))

    def _record_planner_maintenance(self, kind: str, gate: PhaseGate, document: dict, **fields) -> None:
        record_review_event(
            kind,
            phase_id=gate.phase_id,
            input_revision=gate.frozen_revision,
            output_revision=document.get("revision") if isinstance(document, dict) else None,
            **fields,
        )

    def _perform_planner_maintenance(self, gate: PhaseGate, document: dict, project: ProjectDetail | None) -> tuple[dict, list]:
        from cairn.dispatcher.ledger.prompt import render_planner_section
        from cairn.dispatcher.ledger.propagate import bind_phase, ledger_update
        from cairn.dispatcher.ledger.runtime import ledger_settings, open_ledger
        from cairn.dispatcher.ledger.updates import iter_ledger_payloads

        settings = ledger_settings(getattr(self, "config", None))
        path = settings.path if settings is not None else "hypothesis-ledger.json"
        prompt = render_planner_section(
            document, path=path, closure_obligations=self._closure_obligations(),
        )
        pending = [
            ref
            for row in gate.unresolved_obligations
            for ref in (row.get("pending") or [])
        ]
        self._record_planner_maintenance(
            "planner_maintenance_started", gate, document, pending_count=len(pending),
        )
        text = ""
        session_id = None
        error = None
        caller = getattr(self, "planner_model", None)
        if caller is not None:
            text, session_id = caller(prompt)
        elif project is None or not hasattr(getattr(self, "container_manager", None), "build_exec_process"):
            error = "planner_runtime_unavailable"
        else:
            selection = self._select_worker(project.project.id, "reason")
            if selection.worker is None:
                error = "no_worker"
            else:
                from cairn.dispatcher.tasks.planner import run_planner_maintenance

                called = run_planner_maintenance(
                    self.config, self.container_manager, project, selection.worker, prompt,
                )
                text = called.get("text") or ""
                session_id = called.get("session_id")
                error = called.get("error")
        current = document
        accepted = 0
        rejected = 0
        changes: list[dict] = []
        if error is None:
            fences = [item for _index, item, _raw in iter_ledger_payloads(text) if isinstance(item, dict)]
            if not fences:
                error = "no_ledger_fence"
            else:
                store = getattr(self, "planner_store", None)
                if store is None and project is not None and settings is not None:
                    store = open_ledger(
                        settings, self.container_manager, self.container_manager.container_name(project.project.id),
                    )
                if store is None:
                    error = "planner_store_unavailable"
                else:
                    bind_phase(store, gate)
                    submitted = ledger_update(
                        store, fences[0], role="planner", base_revision=gate.frozen_revision, worker_id="planner",
                        v4lite_gate=self._v4lite_gate(),
                        closure_obligations=self._closure_obligations(),
                    )
                    accepted = int(submitted.get("accepted") or 0)
                    rejected = int(submitted.get("rejected") or 0)
                    changes = _accepted_maintenance_changes(submitted)
                    loaded = store.load()
                    if isinstance(loaded, dict):
                        current = loaded
        self._record_planner_maintenance(
            "planner_maintenance_completed",
            gate,
            current,
            session_id=session_id,
            accepted=accepted,
            rejected=rejected,
            error=error,
        )
        return current, changes

    def _hold_planning_contract(self, project_id: str) -> None:
        gate = self._phase_gate(project_id)
        book = (getattr(self, "planning_decisions", None) or {}).get(project_id) or {}
        decision = book.get(gate.phase_id) if gate.phase_id else None
        if decision is None:
            return
        decision["contract_pending"] = True
        decision["dispatched"] = False
        record_review_event(
            "planning_contract_invalid",
            project_id=project_id,
            phase_id=gate.phase_id,
        )

    def _retry_failed_planning_contract(self, project: ProjectDetail, recorded: dict) -> bool:
        project_id = project.project.id
        if self._project_open_intent_count(project) > 0:
            recorded["contract_pending"] = False
            self._resume_after_reason(project_id)
            return False
        blocked = self._circuit_blocked((project_id, "reason", None))
        if blocked is not None:
            if blocked[0] == "circuit_open":
                self._note_planning_contract_exhausted(project, recorded, blocked)
            else:
                self._note_reason_backoff(project)
            return False
        if not recorded.get("dispatched"):
            return self._dispatch_planning_reason(project, recorded)
        return False

    def _note_planning_contract_exhausted(self, project: ProjectDetail, recorded: dict, blocked) -> None:
        noted = getattr(self, "_contract_exhausted_noted", None)
        if noted is None:
            self._contract_exhausted_noted = set()
            noted = self._contract_exhausted_noted
        phase_id = recorded.get("phase_id")
        key = (project.project.id, phase_id)
        if key in noted:
            return
        noted.add(key)
        detail = blocked[1] if isinstance(blocked, tuple) and len(blocked) > 1 else {}
        record_review_event(
            "planning_contract_exhausted",
            project_id=project.project.id,
            phase_id=phase_id,
            failure_class=detail.get("failure_class"),
            retry_count=detail.get("retry_count"),
            retry_limit=detail.get("retry_limit"),
        )

    def _live_open_intent_count(self, project_id: str) -> int:
        client = getattr(self, "client", None)
        if client is None or not hasattr(client, "get_project"):
            return 0
        try:
            project = client.get_project(project_id)
        except Exception:
            return 0
        return self._project_open_intent_count(project)

    def _classification_armed(self) -> bool:
        from cairn.dispatcher.ledger.runtime import ledger_settings

        settings = ledger_settings(getattr(self, "config", None))
        gate = getattr(settings, "v4lite_gate", "off") if settings is not None else "off"
        return gate in ("shadow", "enforce")

    def _note_reason_backoff(self, project: ProjectDetail) -> None:
        noted = getattr(self, "_reason_backoff_noted", None)
        if noted is None:
            self._reason_backoff_noted = {}
            noted = self._reason_backoff_noted
        now = time.monotonic()
        if now - float(noted.get(project.project.id) or 0) < 60:
            return
        noted[project.project.id] = now
        blocked = self._circuit_blocked((project.project.id, "reason", None))
        detail = {} if blocked is None else blocked[1]
        record_review_event(
            "phase_reason_backoff",
            project_id=project.project.id,
            failure_class=detail.get("failure_class"),
            retry_count=detail.get("retry_count"),
            retry_limit=detail.get("retry_limit"),
        )

    def _dispatch_planning_reason(self, project: ProjectDetail, decision: dict) -> bool:
        gate = self._phase_gate(project.project.id)
        if gate.phase == "planner":
            gate.note_substantive(True)
            gate.close_planner()
        document = (getattr(self, "_last_ledger_document", None) or {}).get(project.project.id) or {}
        output = decision.get("planner_output_revision")
        if isinstance(output, int):
            document = {**document, "revision": output}
        gate.reason_view(document)
        export_yaml = self.client.export_project(project.project.id)
        report = {"basis_revision": output, "phase_id": decision["phase_id"], "retain": True, "deferred": [], "applied": []}
        review_ids = [
            intent_id for intent_id in (decision.get("review_intents") or []) if isinstance(intent_id, str)
        ]
        if review_ids:
            report["review_intents"] = review_ids
            self._hold_review(project.project.id, review_ids, decision["phase_id"])
        dispatched = self._dispatch_reason(project, export_yaml, f"planning:{decision['phase_id']}", report)
        decision["dispatched"] = bool(dispatched)
        return bool(dispatched)

    def _resume_after_reason(self, project_id: str, revision: int | None = None) -> None:
        gates = getattr(self, "phase_gates", None)
        gate = None if gates is None else gates.get(project_id)
        if gate is None or gate.phase not in ("planner", "reason"):
            return
        if revision is None:
            cached = (getattr(self, "_ledger_revision", None) or {}).get(project_id) or 0
            output = gate.planner_output_revision or 0
            revision = max(int(cached), int(output))
        recorded = (getattr(self, "planning_decisions", None) or {}).get(project_id, {}).get(gate.phase_id)
        if recorded is not None:
            recorded["contract_pending"] = False
        gate.resume(int(revision), int(revision))
        baselines = getattr(self, "phase_baselines", None)
        if baselines is not None:
            baselines.pop(project_id, None)
        started = (getattr(self, "_phase_started_ns", None) or {}).pop(project_id, None)
        record_review_event(
            "phase_resume",
            project_id=project_id,
            ledger_revision=int(revision),
            planner_input_revision=gate.planner_input_revision,
            planner_output_revision=gate.planner_output_revision,
            phase_ms=int((time.time_ns() - started) / 1_000_000) if isinstance(started, int) else None,
            unresolved=len(gate.unresolved_obligations),
        )

    def _note_review_candidates(self, project_id: str, revision: int, candidates: list[dict]) -> None:
        batches = getattr(self, "review_batches", None)
        if batches is None or not candidates:
            return
        batches[project_id] = merge_review_batch(batches.get(project_id), revision, candidates)

    def _dispatch_pending_review(self, project: ProjectDetail) -> bool:
        """Worker 阶段只积累。派发改由阶段结束时的那一次判决决定。"""
        return False

    def _settle_review_batch(self, project_id: str, report: dict, success: bool) -> None:
        batches = getattr(self, "review_batches", None)
        if batches is None:
            return
        batch = batches.get(project_id)
        if batch is None:
            return
        retain = (not success) or bool(report.get("retain")) or batch.dirty or batch.revision != batch.basis_revision
        batch.in_flight = False
        batch.basis_revision = None
        batch.dirty = False
        if not retain:
            batch.candidates = []

    def _sync_review_ledger(self, project: ProjectDetail) -> None:
        revisions = getattr(self, "_ledger_revision", None)
        sync = getattr(getattr(self, "client", None), "sync_review_ledger", None)
        if revisions is None or sync is None:
            return
        revision = revisions.get(project.project.id)
        if revision is None:
            return
        document = None
        try:
            reader = getattr(self, "ledger_shadow_reader", None)
            if reader is None:
                document = read_configured_ledger(
                    getattr(self, "config", None),
                    getattr(self, "container_manager", None),
                    project.project.id,
                )
            else:
                document = reader(project.project.id)
        except Exception:
            document = None
        if not isinstance(document, dict):
            document = None
        drop_ids = []
        events = getattr(self, "advice_events", None)
        if events is None:
            self.advice_events = {}
            events = self.advice_events
        noted = events.setdefault(project.project.id, [])
        for intent in project.intents:
            if not intent_is_open(intent) or intent.review_advice not in ("reuse", "revalidate", "adjust"):
                continue
            status = advice_premise_status(intent, document, revision)
            if status == "keep":
                continue
            noted.append({"intent_id": intent.id, "status": status})
            if status == "drop":
                drop_ids.append(intent.id)
        result = sync(project.project.id, revision, drop_ids)
        if not getattr(result, "ok", False) or not isinstance(getattr(result, "data", None), dict):
            return
        if result.data.get("advice_dropped"):
            record_review_event(
                "advice_dropped",
                project_id=project.project.id,
                ledger_revision=revision,
                count=result.data.get("advice_dropped"),
            )

    def _observe_ledger_shadow(self, project: ProjectDetail) -> None:
        """同一轮询里记录台账候选。不改变 _reason_trigger，也不派发 Reason。"""
        try:
            reader = getattr(self, "ledger_shadow_reader", None)
            if reader is None:
                document = read_configured_ledger(
                    getattr(self, "config", None),
                    getattr(self, "container_manager", None),
                    project.project.id,
                )
            else:
                document = reader(project.project.id)
            if not isinstance(document, dict):
                return
            seen = getattr(self, "_ledger_shadow_seen", None)
            records = getattr(self, "ledger_shadow_records", None)
            if seen is None or records is None:
                return
            open_intents = [intent.id for intent in project.intents if intent_is_open(intent)]
            record = observe_ledger(
                seen.get(project.project.id),
                document,
                open_intents=open_intents,
                observed_ns=time.time_ns(),
            )
            seen[project.project.id] = record["baseline"]
            baselines = getattr(self, "phase_baselines", None)
            if baselines is None:
                self.phase_baselines = {}
                baselines = self.phase_baselines
            if project.project.id not in baselines:
                baselines[project.project.id] = record["baseline"]
            revisions = getattr(self, "_ledger_revision", None)
            revision = document.get("revision")
            if revisions is not None and isinstance(revision, int):
                revisions[project.project.id] = revision
            documents = getattr(self, "_last_ledger_document", None)
            if documents is None:
                self._last_ledger_document = {}
                documents = self._last_ledger_document
            documents[project.project.id] = document
            gate = (getattr(self, "phase_gates", None) or {}).get(project.project.id)
            if (
                gate is not None
                and gate.phase not in ("worker", "draining")
                and isinstance(gate.frozen_revision, int)
                and isinstance(revision, int)
                and revision != gate.frozen_revision
            ):
                record_review_event(
                    "late_ledger_revision",
                    project_id=project.project.id,
                    phase=gate.phase,
                    phase_id=gate.phase_id,
                    frozen_revision=gate.frozen_revision,
                    ledger_revision=revision,
                )
            if record["candidate_count"] == 0:
                return
            revision = document.get("revision")
            self._note_review_candidates(
                project.project.id,
                revision if isinstance(revision, int) else 0,
                record["candidates"],
            )
            row = {
                "project_id": project.project.id,
                "observed_ns": record["observed_ns"],
                "candidate_count": record["candidate_count"],
                "open_intents": open_intents,
                "candidates": record["candidates"],
            }
            records.append(row)
            LOG.info(
                "ledger replan shadow project=%s candidates=%s open_intents=%s kinds=%s",
                project.project.id,
                row["candidate_count"],
                open_intents,
                [item["kind"] + ":" + item["hypothesis_id"] for item in row["candidates"]],
            )
        except Exception:
            LOG.debug("ledger replan shadow skipped project=%s", project.project.id, exc_info=True)

    def _reason_trigger(self, project: ProjectDetail) -> str | None:
        open_intent_count = self._project_open_intent_count(project)
        checkpoint = self.reason_checkpoints.get(project.project.id)
        if checkpoint is None:
            return "initial"
        changes: list[str] = []
        if len(project.facts) > checkpoint.fact_count:
            changes.append(f"facts:{checkpoint.fact_count}->{len(project.facts)}")
        if len(project.hints) > checkpoint.hint_count:
            changes.append(f"hints:{checkpoint.hint_count}->{len(project.hints)}")
        if checkpoint.open_intent_count > 0 and open_intent_count == 0:
            changes.append(f"open_intents:{checkpoint.open_intent_count}->0")
        if not changes:
            return None
        return ",".join(changes)

    def _reap_futures(self) -> None:
        done = [future for future in self.futures if future.done()]
        for future in done:
            task = self.futures.pop(future)
            try:
                outcome = future.result()
                failure_class = outcome_failure_class(outcome)
                circuit_key = (task.project_id, task.task_type, task.intent_id)
                if failure_class == "budget_exhausted":
                    # 项目级永久停派（stage-2 语义：runner 将以 budget_exhausted 终态收敛）。
                    self.hard_budget_exhausted_projects.add(task.project_id)
                if outcome == "success":
                    self.failure_policy.record_success(circuit_key)
                elif outcome not in ("cancelled", "unhealthy", "rejected"):
                    # unhealthy/rejected 已有 worker 级冷却/拉黑机制（含 failover 语义），
                    # 不计入 intent 级熔断；熔断只跟踪真实任务失败。
                    event = self.failure_policy.record_failure(circuit_key, failure_class, task.worker_name)
                    LOG.warning(
                        "task failure recorded project=%s task=%s intent=%s worker=%s outcome=%s "
                        "failure_class=%s retry_count=%s retry_limit=%s backoff=%.1fs "
                        "circuit_opened=%s terminal_reason=%s worker_switch=%s",
                        task.project_id,
                        task.task_type,
                        task.intent_id,
                        task.worker_name,
                        outcome,
                        event["failure_class"],
                        event["retry_count"],
                        event["retry_limit"],
                        event["backoff"],
                        event["circuit_opened"],
                        event["terminal_reason"],
                        event["worker_switch"],
                    )
                if outcome == "cancelled":
                    LOG.info(
                        "task cancelled project=%s task=%s worker=%s",
                        task.project_id,
                        task.task_type,
                        task.worker_name,
                    )
                elif outcome != "success":
                    LOG.warning(
                        "task finished project=%s task=%s worker=%s outcome=%s failure_class=%s",
                        task.project_id,
                        task.task_type,
                        task.worker_name,
                        outcome,
                        failure_class or "none",
                    )
                self._clear_project_log_state(task.project_id)
                if task.review_report is not None:
                    self._settle_review_batch(task.project_id, task.review_report, outcome == "success")
                    self._release_review_hold(task.project_id, task.review_report)
                if outcome == "unhealthy":
                    retry_after_seconds = UNHEALTHY_RETRY_AFTER_SECONDS
                    self.worker_unhealthy_until[task.worker_name] = time.time() + retry_after_seconds
                    LOG.info(
                        "worker marked unhealthy worker=%s retry_after=%.0fs",
                        task.worker_name,
                        retry_after_seconds,
                    )
                else:
                    self.worker_unhealthy_until.pop(task.worker_name, None)
                rejection_key = (task.project_id, task.task_type, task.worker_name)
                if outcome == "rejected":
                    retry_after_seconds = REJECTED_RETRY_AFTER_SECONDS
                    self.worker_rejected_until[rejection_key] = time.time() + retry_after_seconds
                    LOG.info(
                        "worker marked rejected project=%s task=%s worker=%s retry_after=%.0fs",
                        task.project_id,
                        task.task_type,
                        task.worker_name,
                        retry_after_seconds,
                    )
                else:
                    self.worker_rejected_until.pop(rejection_key, None)
                if outcome == "success" and task.task_type == "reason":
                    assert task.fact_count is not None
                    assert task.hint_count is not None
                    assert task.open_intent_count is not None
                    self.reason_checkpoints[task.project_id] = ReasonCheckpoint(
                        fact_count=task.fact_count,
                        hint_count=task.hint_count,
                        open_intent_count=task.open_intent_count,
                    )
                    signals = getattr(self, "phase_signals", None)
                    if signals is not None:
                        signals.pop(task.project_id, None)
                if task.task_type == "reason":
                    if outcome == "failed:contract_invalid" and self._live_open_intent_count(task.project_id) == 0:
                        self._hold_planning_contract(task.project_id)
                    else:
                        self._resume_after_reason(task.project_id)
                    LOG.debug(
                        "reason checkpoint updated project=%s facts=%s hints=%s open_intents=%s",
                        task.project_id,
                        task.fact_count,
                        task.hint_count,
                        task.open_intent_count,
                    )
            except Exception:
                LOG.exception("task crashed project=%s task=%s worker=%s", task.project_id, task.task_type, task.worker_name)
                if task.review_report is not None:
                    self._settle_review_batch(task.project_id, task.review_report, False)

    def _cleanup_completed_containers(self, summaries: list[ProjectSummary]) -> None:
        for summary in summaries:
            if summary.status != "completed":
                continue
            if self._inactive_cleanup_done.get(summary.id) == summary.status:
                continue
            container_name = self.container_manager.container_name(summary.id)
            if container_name in self._cleanup_pending:
                continue
            if not self.container_manager.needs_completed_cleanup(summary.id):
                self._inactive_cleanup_done[summary.id] = summary.status
                continue
            future = self.cleanup_executor.submit(self.container_manager.cleanup_completed, summary.id)
            self.cleanup_futures[future] = (container_name, summary.id, summary.status)
            self._cleanup_pending.add(container_name)

    def _cleanup_stopped_containers(self, summaries: list[ProjectSummary]) -> None:
        for summary in summaries:
            if summary.status != "stopped":
                continue
            if self._inactive_cleanup_done.get(summary.id) == summary.status:
                continue
            container_name = self.container_manager.container_name(summary.id)
            if container_name in self._cleanup_pending:
                continue
            if not self.container_manager.needs_stopped_cleanup(summary.id):
                self._inactive_cleanup_done[summary.id] = summary.status
                continue
            future = self.cleanup_executor.submit(self.container_manager.cleanup_stopped, summary.id)
            self.cleanup_futures[future] = (container_name, summary.id, summary.status)
            self._cleanup_pending.add(container_name)

    def _queue_container_cleanups(self, summaries: list[ProjectSummary]) -> None:
        self._cleanup_completed_containers(summaries)
        self._cleanup_stopped_containers(summaries)

    def _reap_cleanup_futures(self) -> None:
        done = [future for future in self.cleanup_futures if future.done()]
        for future in done:
            name, project_id, target_status = self.cleanup_futures.pop(future)
            self._cleanup_pending.discard(name)
            try:
                success = future.result()
                if success and project_id is not None and target_status in ("completed", "stopped"):
                    self._inactive_cleanup_done[project_id] = target_status
                elif project_id is not None:
                    self._inactive_cleanup_done.pop(project_id, None)
            except Exception:
                if project_id is not None:
                    self._inactive_cleanup_done.pop(project_id, None)
                LOG.exception("container cleanup failed container=%s", name)

    def _refresh_runtime_projects(self, summaries: list[ProjectSummary]) -> None:
        active_ids = {summary.id for summary in summaries if summary.status == "active"}
        self.runtime_project_ids.intersection_update(active_ids)
        inactive_status_by_id = {summary.id: summary.status for summary in summaries if summary.status != "active"}
        for project_id, status in list(self._inactive_cleanup_done.items()):
            current_status = inactive_status_by_id.get(project_id)
            if current_status != status:
                self._inactive_cleanup_done.pop(project_id, None)

    def _cancel_inactive_tasks(self, summaries: list[ProjectSummary]) -> None:
        status_by_project = {summary.id: summary.status for summary in summaries}
        for task in self.futures.values():
            status = status_by_project.get(task.project_id, "deleted")
            if status != "active" and task.cancellation.cancel(status):
                LOG.info(
                    "cancelling running task for inactive project project=%s task=%s worker=%s status=%s",
                    task.project_id,
                    task.task_type,
                    task.worker_name,
                    status,
                )

    def _initialize_reason_checkpoints(self, summaries: list[ProjectSummary]) -> None:
        for summary in summaries:
            if summary.status != "active":
                continue
            if summary.id in self.reason_checkpoints:
                continue
            open_intent_count = summary.working_intent_count + summary.unclaimed_intent_count
            if open_intent_count == 0:
                continue
            self.reason_checkpoints[summary.id] = ReasonCheckpoint(
                fact_count=summary.fact_count,
                hint_count=summary.hint_count,
                open_intent_count=open_intent_count,
            )
            LOG.debug(
                "reason checkpoint initialized project=%s facts=%s hints=%s open_intents=%s",
                summary.id,
                summary.fact_count,
                summary.hint_count,
                open_intent_count,
            )

    def _best_effort_release(self, project_id: str, intent_id: str, worker_name: str) -> None:
        response = self.client.release(project_id, intent_id, worker_name)
        if not response.ok and response.status_code not in (403, 409):
            LOG.warning("release failed project=%s intent=%s worker=%s status=%s", project_id, intent_id, worker_name, response.status_code)

    def _best_effort_release_reason(self, project_id: str, worker_name: str) -> None:
        response = self.client.release_reason(project_id, worker_name)
        if not response.ok and response.status_code not in (403, 409):
            LOG.warning("reason release failed project=%s worker=%s status=%s", project_id, worker_name, response.status_code)

    def _log_changed(self, scope: str, level: int, message: str, *args: object) -> None:
        state = (level, message, args)
        if self._log_state.get(scope) == state:
            return
        self._log_state[scope] = state
        LOG.log(level, message, *args)

    def _clear_log_state(self, scope: str) -> None:
        self._log_state.pop(scope, None)

    def _clear_project_log_state(self, project_id: str) -> None:
        prefix = f"project:{project_id}:"
        for scope in list(self._log_state):
            if scope.startswith(prefix):
                self._log_state.pop(scope, None)

    def _validate_server_settings(self) -> None:
        settings = self.client.get_settings()
        interval = self.config.runtime.interval
        for name, value in (("intent_timeout", settings.intent_timeout), ("reason_timeout", settings.reason_timeout)):
            if value <= interval:
                raise RuntimeError(
                    f"server {name}={value}s must be greater than dispatcher interval={interval}s"
                )
            if value < interval * 2:
                LOG.warning(
                    "server %s is tight %s=%ss interval=%ss; heartbeat slack is only %ss",
                    name,
                    name,
                    value,
                    interval,
                    value - interval,
                )
                continue
            LOG.info(
                "server setting validated %s=%ss interval=%ss",
                name,
                value,
                interval,
            )

    def _run_startup_healthchecks(self, *, show_commands: bool) -> None:
        results = run_startup_healthchecks(self.config, show_commands=show_commands)
        if any(result.ok for result in results):
            return
        raise RuntimeError(format_failure_summary(results))


def _accepted_maintenance_changes(submitted: dict) -> list[dict]:
    """一次维护提交里被接受的操作。判决用它对照冻结输入，不看被拒的分类。"""
    changes = []
    for row in submitted.get("receipts") or []:
        if not isinstance(row, dict) or not row.get("accepted") or int(row.get("op_index", -1)) < 0:
            continue
        changes.append({
            "op": row.get("op"),
            "hypothesis_id": row.get("hypothesis_id"),
            "attempt_id": row.get("attempt_id"),
            "ref": row.get("ref"),
            "id": row.get("id"),
            "accepted": True,
            "source": "planner_closer",
        })
    return changes
