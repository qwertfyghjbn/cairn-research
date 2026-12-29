from __future__ import annotations

import logging
import time

from cairn.dispatcher.config import DispatchConfig, WorkerConfig
from cairn.dispatcher.contracts import parse_json_output, validate_explore_payload
from cairn.dispatcher.recovery.runtime import fact_committer, render_recovery_prompt, start_watch
from cairn.dispatcher.protocol.client import CairnClient
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.runtime.heartbeat import HeartbeatLease
from cairn.dispatcher.collaboration.phase import project_gate, watermark_note
from cairn.dispatcher.scheduler.ledger_shadow import read_configured_ledger
from cairn.dispatcher.tasks.intent_review import record_review_event, task_context_for_revision
from cairn.dispatcher.tasks.common import (
    best_effort_release,
    cancel_reason,
    did_timeout,
    extract_model_output,
    injected_outcome,
    project_allows_conclude_fallback,
    preview,
    run_worker_process,
    task_healthcheck_enabled,
    write_conclude_result,
    write_graph_snapshot_reference,
)
from cairn.dispatcher.workers.failures import (
    FAILURE_CLASS_CONTRACT_INVALID,
    FAILURE_CLASS_OUTPUT_TRUNCATED,
    FAILURE_CLASS_PROVIDER_ERROR,
    FAILURE_CLASS_SETTLEMENT_FAILURE,
    FAILURE_CLASS_SETTLEMENT_UNAVAILABLE,
    FAILURE_CLASS_UPSTREAM_TIMEOUT,
    FAILURE_CLASS_NO_MODEL_OUTPUT,
    FAILURE_CLASS_CLIENT_DISCONNECTED,
    ModelOutputError,
    classify_upstream_error,
)
from cairn.dispatcher.workers.registry import get_driver
from cairn.server.models import Intent, ProjectDetail

LOG = logging.getLogger(__name__)


def _review_task_text(config, client, container_manager, project_id: str, intent) -> str:
    document = read_configured_ledger(config, container_manager, project_id)
    revision = document.get("revision") if isinstance(document, dict) else None
    if not isinstance(revision, int):
        revision = None
    ledger = document if isinstance(document, dict) else None
    text, event = task_context_for_revision(intent, revision, ledger)
    if event == "advice_dropped":
        drop = getattr(client, "sync_review_ledger", None)
        if drop is not None and revision is not None:
            drop(project_id, revision, [intent.id])
        record_review_event(
            "advice_dropped",
            project_id=project_id,
            intent_id=intent.id,
            ledger_revision=revision,
            advice_revision=intent.review_ledger_revision,
        )
    elif event == "advice_uncertain":
        record_review_event(
            "advice_uncertain",
            project_id=project_id,
            intent_id=intent.id,
            ledger_revision=revision,
        )
    elif event == "advice_entered_prompt":
        record_review_event(
            "advice_entered_prompt",
            project_id=project_id,
            intent_id=intent.id,
            advice=intent.review_advice,
            ledger_revision=revision,
        )
    gate = project_gate(project_id)
    if gate is not None and gate.last_watermark:
        text = watermark_note(gate.last_watermark) + "\n" + text
    return text


def run_explore_task(
    config: DispatchConfig,
    client: CairnClient,
    container_manager: ContainerManager,
    project: ProjectDetail,
    export_yaml: str,
    intent: Intent,
    worker: WorkerConfig,
    cancellation: TaskCancellation,
) -> str:
    driver = get_driver(worker.type, config.runtime.execution)
    task_started = time.perf_counter()
    healthcheck_timeout = config.runtime.healthcheck_timeout
    lease = HeartbeatLease.for_intent(client, project.project.id, intent.id, worker.name, config.runtime.interval)
    lease.start()
    try:
        container_name = container_manager.ensure_running(project.project.id)

        if task_healthcheck_enabled(config):
            LOG.info(
                "checking worker health project=%s intent=%s worker=%s timeout=%ss",
                project.project.id,
                intent.id,
                worker.name,
                healthcheck_timeout,
            )
            health = driver.check_health(worker, timeout=healthcheck_timeout)
            if cancellation.is_cancelled:
                LOG.info(
                    "explore cancelled during healthcheck project=%s intent=%s worker=%s reason=%s",
                    project.project.id,
                    intent.id,
                    worker.name,
                    cancellation.reason,
                )
                best_effort_release(client, project.project.id, intent.id, worker.name)
                return "cancelled"
            if lease.failure is not None:
                LOG.warning(
                    "heartbeat lost during explore healthcheck project=%s intent=%s worker=%s status=%s",
                    project.project.id,
                    intent.id,
                    worker.name,
                    lease.failure.status_code,
                )
                best_effort_release(client, project.project.id, intent.id, worker.name)
                return "failed"
            if not health.ok:
                LOG.warning(
                    "worker unhealthy project=%s intent=%s worker=%s status=%s detail=%s",
                    project.project.id,
                    intent.id,
                    worker.name,
                    health.status,
                    health.detail,
                )
                best_effort_release(client, project.project.id, intent.id, worker.name)
                return "unhealthy"

        ledger_snapshot = {
            "task_id": project.project.id,
            "worker_id": worker.name,
            "intent_id": intent.id,
            "phase": "explore.md",
        }
        prompt = render_recovery_prompt(
            config,
            "explore.md",
            {
                "graph_yaml": write_graph_snapshot_reference(
                    container_manager,
                    container_name,
                    export_yaml.strip(),
                    phase="explore_execute",
                ),
                "intent_id": intent.id,
                "intent_description": _review_task_text(
                    config, client, container_manager, project.project.id, intent,
                ),
            },
            project,
            container_manager,
            container_name,
            ledger_snapshot=ledger_snapshot,
        )

        session = driver.prepare_session()
        execute = driver.build_execute(worker, prompt, session)
        session = execute.session
        execute_started = time.perf_counter()
        first = _run_process(
            container_manager,
            container_name,
            worker,
            execute.argv,
            phase="explore_execute",
            timeout=config.tasks.explore.timeout,
            lease=lease,
            cancellation=cancellation,
            recovery=start_watch(
                config,
                container_manager,
                container_name,
                fact_committer(client, project.project.id, worker.name),
                worker_id=worker.name,
                prompt_snapshot=ledger_snapshot,
            ),
        )
        execute_ms = int((time.perf_counter() - execute_started) * 1000)
        session = driver.extract_session(session, first.stdout, first.stderr)
        cancelled = cancel_reason(first, cancellation)
        if cancelled is not None:
            LOG.info(
                "explore cancelled project=%s intent=%s worker=%s reason=%s execute_ms=%s",
                project.project.id,
                intent.id,
                worker.name,
                cancelled,
                execute_ms,
            )
            best_effort_release(client, project.project.id, intent.id, worker.name)
            return "cancelled"
        injected = injected_outcome(first)
        if injected is not None:
            best_effort_release(client, project.project.id, intent.id, worker.name)
            return injected
        if lease.failure is not None:
            LOG.warning(
                "heartbeat lost during explore project=%s intent=%s worker=%s status=%s execute_ms=%s",
                project.project.id,
                intent.id,
                worker.name,
                lease.failure.status_code,
                execute_ms,
            )
            best_effort_release(client, project.project.id, intent.id, worker.name)
            return "failed"
        if not did_timeout(first) and first.returncode == 0:
            try:
                model_output = extract_model_output(driver, first.stdout, first.stderr)
                payload = parse_json_output(model_output)
                kind, description = validate_explore_payload(payload)
            except ModelOutputError as exc:
                # 无模型输出不是格式错误：不进 parser、不触发 conclude fallback。
                LOG.warning(
                    "explore produced no model output project=%s intent=%s worker=%s failure_class=%s detail=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                    project.project.id,
                    intent.id,
                    worker.name,
                    exc.failure_class,
                    exc.detail,
                    execute_ms,
                    int((time.perf_counter() - task_started) * 1000),
                    preview(first.stdout),
                    preview(first.stderr),
                )
                best_effort_release(client, project.project.id, intent.id, worker.name)
                return f"failed:{exc.failure_class}"
            except Exception as exc:
                LOG.warning(
                    "explore parse failed project=%s intent=%s worker=%s failure_class=contract_invalid error=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                    project.project.id,
                    intent.id,
                    worker.name,
                    exc,
                    execute_ms,
                    int((time.perf_counter() - task_started) * 1000),
                    preview(first.stdout),
                    preview(first.stderr),
                )
                return _try_conclude_fallback(
                    config,
                    client,
                    container_manager,
                    container_name,
                    worker,
                    driver,
                    project.project.id,
                    intent,
                    export_yaml,
                    session,
                    lease,
                    cancellation,
                )
            if kind == "rejected":
                LOG.warning(
                    "explore rejected project=%s intent=%s worker=%s execute_ms=%s total_ms=%s stdout_preview=%s",
                    project.project.id,
                    intent.id,
                    worker.name,
                    execute_ms,
                    int((time.perf_counter() - task_started) * 1000),
                    preview(first.stdout),
                )
                best_effort_release(client, project.project.id, intent.id, worker.name)
                return "rejected"
            return write_conclude_result(
                client,
                project.project.id,
                intent.id,
                worker.name,
                description,
                source="explore_execute",
                phase_ms=execute_ms,
                total_ms=int((time.perf_counter() - task_started) * 1000),
            )
        if did_timeout(first):
            LOG.warning(
                "explore timed out project=%s intent=%s worker=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                project.project.id,
                intent.id,
                worker.name,
                execute_ms,
                int((time.perf_counter() - task_started) * 1000),
                preview(first.stdout),
                preview(first.stderr),
            )
            return _try_conclude_fallback(
                config,
                client,
                container_manager,
                container_name,
                worker,
                driver,
                project.project.id,
                intent,
                export_yaml,
                session,
                lease,
                cancellation,
            )
        LOG.warning(
            "explore command failed project=%s intent=%s worker=%s code=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
            project.project.id,
            intent.id,
            worker.name,
            first.returncode,
            execute_ms,
            int((time.perf_counter() - task_started) * 1000),
            preview(first.stdout),
            preview(first.stderr),
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    except Exception:
        LOG.exception("explore task crashed project=%s intent=%s worker=%s", project.project.id, intent.id, worker.name)
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    finally:
        lease.stop()


def _process_failure_class(result) -> str:
    if result.timed_out or result.returncode == 124:
        return FAILURE_CLASS_UPSTREAM_TIMEOUT
    if result.returncode == 137:
        # 只有 result.timed_out=True 的 137 才是我们自己的超时 KILL；否则是
        # 外部 SIGKILL（OOM/容器终止/人工 kill），不能伪装成 Provider 超时。
        return FAILURE_CLASS_SETTLEMENT_UNAVAILABLE
    return classify_upstream_error(result.stderr or result.stdout or "")


def _conclude_failure_class(driver, result) -> str:
    truncated = getattr(driver, "output_truncated", None)
    if callable(truncated):
        try:
            if truncated(result.stdout, result.stderr):
                return FAILURE_CLASS_OUTPUT_TRUNCATED
        except Exception:
            LOG.debug("output_truncated check failed", exc_info=True)
    return FAILURE_CLASS_CONTRACT_INVALID


_SETTLEMENT_RETRY_CLASSES = frozenset({
    FAILURE_CLASS_OUTPUT_TRUNCATED,
    FAILURE_CLASS_CONTRACT_INVALID,
    FAILURE_CLASS_NO_MODEL_OUTPUT,
    FAILURE_CLASS_UPSTREAM_TIMEOUT,
    FAILURE_CLASS_CLIENT_DISCONNECTED,
    FAILURE_CLASS_PROVIDER_ERROR,
})

_SETTLEMENT_RETRY_PROMPT = """# Conclude retry
The previous conclude response was truncated or could not be parsed.
Return only one raw JSON object now. The JSON must be valid.

{"accepted": true, "data": {"description": "..."}}

Do not run tools. Do not wait. Do not redo exploration. Do not emit a ledger fence.
Intent: {intent_id}
"""


def _record_settlement_failure(
    config,
    container_manager,
    project_id: str,
    intent: Intent,
    worker: WorkerConfig,
    session: str | None,
    attempts: int,
    failure_classes: list[str],
) -> str:
    revision = None
    try:
        document = read_configured_ledger(config, container_manager, project_id)
        if isinstance(document, dict):
            revision = document.get("revision")
    except Exception:
        LOG.debug("settlement failure ledger read failed project=%s", project_id, exc_info=True)
    record_review_event(
        "settlement_failure",
        project_id=project_id,
        intent_id=intent.id,
        worker_id=worker.name,
        session_id=session,
        attempts=attempts,
        failure_classes=failure_classes,
        ledger_revision=revision,
    )
    LOG.warning(
        "settlement failure project=%s intent=%s worker=%s session=%s attempts=%s failures=%s ledger_revision=%s",
        project_id,
        intent.id,
        worker.name,
        session,
        attempts,
        failure_classes,
        revision,
    )
    return f"failed:{FAILURE_CLASS_SETTLEMENT_FAILURE}"


def _try_conclude_fallback(
    config: DispatchConfig,
    client: CairnClient,
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    driver,
    project_id: str,
    intent: Intent,
    export_yaml: str,
    session: str | None,
    lease: HeartbeatLease,
    cancellation: TaskCancellation,
) -> str:
    if not driver.supports_conclude() or not session:
        LOG.info(
            "conclude fallback unavailable project=%s intent=%s worker=%s supports_conclude=%s has_session=%s",
            project_id,
            intent.id,
            worker.name,
            driver.supports_conclude(),
            bool(session),
        )
        best_effort_release(client, project_id, intent.id, worker.name)
        return f"failed:{FAILURE_CLASS_SETTLEMENT_UNAVAILABLE}"
    if lease.failure is not None:
        LOG.warning("conclude fallback skipped because heartbeat already lost project=%s intent=%s worker=%s", project_id, intent.id, worker.name)
        best_effort_release(client, project_id, intent.id, worker.name)
        return f"failed:{FAILURE_CLASS_SETTLEMENT_UNAVAILABLE}"
    if cancellation.is_cancelled:
        LOG.info(
            "conclude fallback skipped because task was cancelled project=%s intent=%s worker=%s reason=%s",
            project_id,
            intent.id,
            worker.name,
            cancellation.reason,
        )
        best_effort_release(client, project_id, intent.id, worker.name)
        return "cancelled"

    if not project_allows_conclude_fallback(
        client,
        project_id,
        worker_name=worker.name,
        intent_id=intent.id,
    ):
        best_effort_release(client, project_id, intent.id, worker.name)
        return f"failed:{FAILURE_CLASS_SETTLEMENT_UNAVAILABLE}"

    container_name = container_manager.ensure_running(project_id)

    ledger_snapshot = {
        "task_id": project_id,
        "worker_id": worker.name,
        "intent_id": intent.id,
        "phase": "explore_conclude.md",
    }
    prompt = render_recovery_prompt(
        config,
        "explore_conclude.md",
        {
            "graph_yaml": write_graph_snapshot_reference(
                container_manager,
                container_name,
                export_yaml.strip(),
                phase="explore_conclude",
            ),
            "intent_id": intent.id,
            "intent_description": intent.description,
        },
        None,
        container_manager,
        container_name,
        ledger_snapshot=ledger_snapshot,
    )
    failures: list[str] = []
    attempts = 0
    timeout = config.tasks.explore.settlement_timeout

    for attempt in range(2):
        attempts = attempt + 1
        current_prompt = (
            prompt if attempt == 0
            else _SETTLEMENT_RETRY_PROMPT.replace("{intent_id}", intent.id)
        )
        phase = "explore_conclude" if attempt == 0 else "explore_settlement_retry"
        recovery = (
            start_watch(
                config,
                container_manager,
                container_name,
                fact_committer(client, project_id, worker.name),
                worker_id=worker.name,
                prompt_snapshot=ledger_snapshot,
            )
            if attempt == 0
            else None
        )
        LOG.info(
            "starting settlement project=%s intent=%s worker=%s attempt=%s phase=%s",
            project_id,
            intent.id,
            worker.name,
            attempt + 1,
            phase,
        )
        started = time.perf_counter()
        argv = driver.build_conclude(worker, current_prompt, session)
        result = _run_process(
            container_manager,
            container_name,
            worker,
            argv,
            phase=phase,
            timeout=timeout,
            recovery=recovery,
            lease=lease,
            cancellation=cancellation,
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        cancelled = cancel_reason(result, cancellation)
        if cancelled is not None:
            LOG.info(
                "settlement cancelled project=%s intent=%s worker=%s attempt=%s reason=%s elapsed_ms=%s",
                project_id,
                intent.id,
                worker.name,
                attempt + 1,
                cancelled,
                elapsed_ms,
            )
            best_effort_release(client, project_id, intent.id, worker.name)
            return "cancelled"
        injected = injected_outcome(result)
        if injected is not None:
            best_effort_release(client, project_id, intent.id, worker.name)
            return injected
        if lease.failure is not None:
            best_effort_release(client, project_id, intent.id, worker.name)
            return f"failed:{FAILURE_CLASS_SETTLEMENT_UNAVAILABLE}"
        if result.timed_out or result.returncode != 0:
            failure_class = _process_failure_class(result)
            LOG.warning(
                "settlement failed project=%s intent=%s worker=%s attempt=%s failure_class=%s code=%s timed_out=%s elapsed_ms=%s stdout_preview=%s stderr_preview=%s",
                project_id,
                intent.id,
                worker.name,
                attempt + 1,
                failure_class,
                result.returncode,
                result.timed_out,
                elapsed_ms,
                preview(result.stdout),
                preview(result.stderr),
            )
            failures.append(failure_class)
            if failure_class not in _SETTLEMENT_RETRY_CLASSES:
                break
            continue
        try:
            model_output = extract_model_output(driver, result.stdout, result.stderr)
            payload = parse_json_output(model_output)
            kind, description = validate_explore_payload(payload)
        except ModelOutputError as exc:
            LOG.warning(
                "settlement produced no model output project=%s intent=%s worker=%s attempt=%s failure_class=%s detail=%s elapsed_ms=%s stdout_preview=%s stderr_preview=%s",
                project_id,
                intent.id,
                worker.name,
                attempt + 1,
                exc.failure_class,
                exc.detail,
                elapsed_ms,
                preview(result.stdout),
                preview(result.stderr),
            )
            failures.append(exc.failure_class)
            if exc.failure_class not in _SETTLEMENT_RETRY_CLASSES:
                break
            continue
        except Exception as exc:
            failure_class = _conclude_failure_class(driver, result)
            LOG.warning(
                "settlement parse failed project=%s intent=%s worker=%s attempt=%s failure_class=%s error=%s elapsed_ms=%s stdout_preview=%s stderr_preview=%s",
                project_id,
                intent.id,
                worker.name,
                attempt + 1,
                failure_class,
                exc,
                elapsed_ms,
                preview(result.stdout),
                preview(result.stderr),
            )
            failures.append(failure_class)
            if failure_class not in _SETTLEMENT_RETRY_CLASSES:
                break
            continue
        if kind == "rejected":
            LOG.warning(
                "settlement rejected project=%s intent=%s worker=%s attempt=%s elapsed_ms=%s stdout_preview=%s",
                project_id,
                intent.id,
                worker.name,
                attempt + 1,
                elapsed_ms,
                preview(result.stdout),
            )
            best_effort_release(client, project_id, intent.id, worker.name)
            return "rejected"
        status = write_conclude_result(
            client,
            project_id,
            intent.id,
            worker.name,
            description,
            source="explore_settlement_retry" if attempt == 1 else "explore_conclude",
            phase_ms=elapsed_ms,
        )
        if status == "success":
            return "success"
        failures.append(FAILURE_CLASS_SETTLEMENT_FAILURE)
        break

    record_review_event(
        "settlement_retry" if len(failures) > 1 else "settlement_stopped",
        project_id=project_id,
        intent_id=intent.id,
        worker_id=worker.name,
        session_id=session,
        attempts=attempts,
        failure_classes=failures,
    )
    outcome = _record_settlement_failure(
        config, container_manager, project_id, intent, worker, session, attempts, failures,
    )
    best_effort_release(client, project_id, intent.id, worker.name)
    return outcome


def _run_process(
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    argv: list[str],
    *,
    phase: str,
    timeout: int,
    lease: HeartbeatLease,
    cancellation: TaskCancellation,
    recovery=None,
):
    return run_worker_process(
        container_manager,
        container_name,
        worker,
        argv,
        phase=phase,
        timeout_seconds=timeout,
        lease=lease,
        cancellation=cancellation,
        recovery=recovery,
    )
