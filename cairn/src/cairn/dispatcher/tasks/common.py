from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass

from cairn.dispatcher.config import DispatchConfig, WorkerConfig
from cairn.dispatcher.protocol.client import CairnClient
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.runtime.heartbeat import HeartbeatLease
from cairn.dispatcher.runtime.process import ProcessResult
from cairn.dispatcher.workers.failures import FAILURE_CLASS_NO_MODEL_OUTPUT, ModelOutputError

PROCESS_COMMUNICATE_GRACE_SECONDS = 15
LOG_PREVIEW_LIMIT = 1200
GRAPH_SNAPSHOT_ROOT = "/tmp/cairn-prompts"
LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class ConcludeWriteResult:
    status: str
    fact_id: str | None = None


def extract_model_output(driver, stdout: str, stderr: str) -> str:
    """adapter→parser 边界：只允许真实的模型文本进入 JSON parser。

    driver 在无模型输出时抛 ModelOutputError；对仍返回空文本的驱动
    （stdout 即模型输出的 mock 类）在此兜底为同一类型化错误。
    """
    text = driver.extract_response_text(stdout, stderr)
    if text is None or not text.strip():
        raise ModelOutputError(FAILURE_CLASS_NO_MODEL_OUTPUT, "adapter returned empty model output")
    return text


def preview(text: str, limit: int = LOG_PREVIEW_LIMIT) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "..."


def did_timeout(result: ProcessResult) -> bool:
    if result.injected_failure is not None:
        return False
    return not result.cancelled and (result.timed_out or result.returncode in (124, 137))


def cancel_reason(result: ProcessResult, cancellation: TaskCancellation | None = None) -> str | None:
    if result.cancelled:
        return result.cancel_reason or "cancelled"
    if cancellation is not None:
        return cancellation.reason
    return None


def communicate_timeout(timeout_seconds: int, grace_seconds: int = PROCESS_COMMUNICATE_GRACE_SECONDS) -> int:
    return timeout_seconds + grace_seconds


def task_healthcheck_enabled(config: DispatchConfig) -> bool:
    if config.runtime.execution == "local":
        return False
    return config.runtime.worker_healthcheck == "startup_and_task"


def write_graph_snapshot_reference(
    container_manager: ContainerManager,
    container_name: str,
    graph_yaml: str,
    *,
    phase: str,
) -> str:
    path = f"{GRAPH_SNAPSHOT_ROOT}/{phase}-{uuid.uuid4().hex[:12]}/graph.yaml"
    container_manager.write_text_file(container_name, path, graph_yaml)
    return (
        "The graph YAML snapshot is stored in this file inside the current container:\n\n"
        f"{path}\n\n"
        "Before using the graph, read the entire file and treat its contents as the YAML snapshot "
        "for this Graph section."
    )


def injected_outcome(result: ProcessResult) -> str | None:
    if result.injected_failure is None:
        return None
    return "failed:injected_session_failure"


def claim_unfired_kill(config) -> bool:
    """第 K 个工具边界已经数到、但这刀还没砍时占住闸门。未到 K 时允许交卷。"""
    recovery = config.runtime.recovery
    if recovery is None or recovery.tools_seen() < recovery.planned_index():
        return False
    return recovery.gate().claim()


def run_worker_process(
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    argv: list[str],
    *,
    phase: str,
    timeout_seconds: int,
    lease: HeartbeatLease | None = None,
    cancellation: TaskCancellation | None = None,
    recovery=None,
) -> ProcessResult:
    LOG.info(
        "starting container exec container=%s worker=%s phase=%s timeout=%ss",
        container_name,
        worker.name,
        phase,
        timeout_seconds,
    )
    holder: dict[str, object] = {}

    def on_stdout(text: str) -> None:
        process = holder.get("process")
        try:
            if recovery is not None and process is not None and recovery.feed_text(text):
                process.kill()
        except Exception:
            LOG.exception("recovery watch failed phase=%s worker=%s", phase, worker.name)

    process = container_manager.build_exec_process(
        container_name,
        dict(worker.env),
        argv,
        timeout_seconds=timeout_seconds,
        on_stdout=None if recovery is None else on_stdout,
    )
    holder["process"] = process
    process.start()
    if lease is not None:
        lease.attach_process(process)
    if cancellation is not None:
        cancellation.attach_process(process)
    try:
        result = process.communicate(timeout=communicate_timeout(timeout_seconds))
        if recovery is not None and recovery.failure is not None:
            result.injected_failure = recovery.failure
        return result
    finally:
        if lease is not None:
            lease.attach_process(None)
        if cancellation is not None:
            cancellation.attach_process(None)


def project_allows_conclude_fallback(client: CairnClient, project_id: str, *, worker_name: str, intent_id: str) -> bool:
    project = client.get_project(project_id)
    if project.project.status == "active":
        return True
    LOG.info(
        "skip conclude fallback because project is no longer active project=%s intent=%s worker=%s status=%s",
        project_id,
        intent_id,
        worker_name,
        project.project.status,
    )
    return False


def best_effort_release_reason(client: CairnClient, project_id: str, worker_name: str) -> None:
    response = client.release_reason(project_id, worker_name)
    if not response.ok and response.status_code not in (403, 409):
        LOG.warning(
            "reason release failed project=%s worker=%s status=%s",
            project_id,
            worker_name,
            response.status_code,
        )
    elif response.ok:
        LOG.info("released reason project=%s worker=%s", project_id, worker_name)
    else:
        LOG.info(
            "reason release skipped project=%s worker=%s status=%s",
            project_id,
            worker_name,
            response.status_code,
        )


def write_conclude_result(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    description: str,
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
) -> str:
    return write_conclude_result_with_fact_id(
        client,
        project_id,
        intent_id,
        worker_name,
        description,
        source=source,
        phase_ms=phase_ms,
        total_ms=total_ms,
    ).status


def _already_concluded_fact(client, project_id: str, intent_id: str) -> str | None:
    """409/403 后确认 Intent 是否已经由前一次请求提交完成。"""
    get_project = getattr(client, "get_project", None)
    if not callable(get_project):
        return None
    try:
        project = get_project(project_id)
    except Exception:
        LOG.debug("conclude idempotency lookup failed project=%s intent=%s", project_id, intent_id, exc_info=True)
        return None
    for intent in getattr(project, "intents", []) or []:
        if getattr(intent, "id", None) != intent_id:
            continue
        fact_id = getattr(intent, "to", None)
        if not (isinstance(fact_id, str) and fact_id and getattr(intent, "concluded_at", None)):
            return None
        # 不能只信 Intent.to：必须是当前 project 的 facts 表里真实存在的 Fact。
        fact = next(
            (row for row in (getattr(project, "facts", []) or [])
             if getattr(row, "id", None) == fact_id),
            None,
        )
        if fact is None:
            LOG.warning(
                "conclude idempotency rejected: intent=%s references missing fact=%s project=%s",
                intent_id,
                fact_id,
                project_id,
            )
            return None
        return fact_id
    return None


def write_conclude_result_with_fact_id(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    description: str,
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
) -> ConcludeWriteResult:
    response = client.conclude(project_id, intent_id, worker_name, description)
    if response.ok:
        fact_id: str | None = None
        if isinstance(response.data, dict):
            fact = response.data.get("fact")
            if isinstance(fact, dict):
                candidate = fact.get("id")
                if isinstance(candidate, str) and candidate:
                    fact_id = candidate
        if total_ms is None:
            LOG.info(
                "intent concluded project=%s intent=%s worker=%s source=%s phase_ms=%s",
                project_id,
                intent_id,
                worker_name,
                source,
                phase_ms,
            )
        else:
            LOG.info(
                "intent concluded project=%s intent=%s worker=%s source=%s phase_ms=%s total_ms=%s",
                project_id,
                intent_id,
                worker_name,
                source,
                phase_ms,
                total_ms,
            )
        return ConcludeWriteResult(status="success", fact_id=fact_id)
    if response.status_code in (403, 409):
        # 前一次请求可能已经提交成功，只是响应丢失/重复发送。服务端按 Intent
        # 的 to_fact_id 拒绝第二次 conclude；这里读取已存在的 Fact，按幂等成功
        # 返回，避免“Fact 已写、任务却失败”的假失败。
        fact_id = _already_concluded_fact(client, project_id, intent_id)
        if fact_id is not None:
            LOG.info(
                "conclude already committed project=%s intent=%s worker=%s fact=%s status=%s",
                project_id,
                intent_id,
                worker_name,
                fact_id,
                response.status_code,
            )
            return ConcludeWriteResult(status="success", fact_id=fact_id)
    if response.status_code == 403:
        LOG.info(
            "project became inactive during conclude project=%s intent=%s worker=%s",
            project_id,
            intent_id,
            worker_name,
        )
    else:
        LOG.warning(
            "conclude write failed project=%s intent=%s worker=%s status=%s body=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
            response.text,
        )
    best_effort_release(client, project_id, intent_id, worker_name)
    return ConcludeWriteResult(status="failed", fact_id=None)


def best_effort_release(client: CairnClient, project_id: str, intent_id: str, worker_name: str) -> None:
    response = client.release(project_id, intent_id, worker_name)
    if not response.ok and response.status_code not in (403, 409):
        LOG.warning(
            "release failed project=%s intent=%s worker=%s status=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
        )
    elif response.ok:
        LOG.info("released intent project=%s intent=%s worker=%s", project_id, intent_id, worker_name)
    else:
        LOG.info(
            "release skipped project=%s intent=%s worker=%s status=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
        )
