from __future__ import annotations

import logging
import time

from cairn.dispatcher.config import DispatchConfig, WorkerConfig
from cairn.dispatcher.contracts import parse_json_output, validate_reason_payload
from cairn.dispatcher.prompting import format_fact_ids, format_open_intents
from cairn.dispatcher.recovery.runtime import fact_committer, render_recovery_prompt, start_watch
from cairn.dispatcher.protocol.client import CairnClient
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.runtime.heartbeat import HeartbeatLease
from cairn.dispatcher.scheduler.ledger_shadow import read_configured_ledger
from cairn.dispatcher.tasks.intent_review import handle_review_output, review_prompt_addon
from cairn.dispatcher.tasks.common import (
    best_effort_release_reason,
    cancel_reason,
    claim_unfired_kill,
    did_timeout,
    extract_model_output,
    injected_outcome,
    preview,
    run_worker_process,
    task_healthcheck_enabled,
    write_graph_snapshot_reference,
)
from cairn.dispatcher.workers.failures import ModelOutputError
from cairn.dispatcher.workers.registry import get_driver
from cairn.server.models import ProjectDetail, intent_is_open

LOG = logging.getLogger(__name__)


def _settle_reason_watch(watch, contract_valid: bool) -> None:
    if watch is not None and hasattr(watch, "settle_reason_writes"):
        watch.settle_reason_writes(contract_valid=contract_valid)


def run_reason_task(
    config: DispatchConfig,
    client: CairnClient,
    container_manager: ContainerManager,
    project: ProjectDetail,
    export_yaml: str,
    worker: WorkerConfig,
    cancellation: TaskCancellation,
    review_report: dict | None = None,
) -> str:
    driver = get_driver(worker.type, config.runtime.execution)
    task_started = time.perf_counter()
    healthcheck_timeout = config.runtime.healthcheck_timeout
    lease = HeartbeatLease.for_reason(client, project.project.id, worker.name, config.runtime.interval)
    lease.start()
    try:
        container_name = container_manager.ensure_running(project.project.id)

        if task_healthcheck_enabled(config):
            LOG.info(
                "checking worker health project=%s worker=%s timeout=%ss",
                project.project.id,
                worker.name,
                healthcheck_timeout,
            )
            health = driver.check_health(worker, timeout=healthcheck_timeout)
            if cancellation.is_cancelled:
                LOG.info(
                    "reason cancelled during healthcheck project=%s worker=%s reason=%s",
                    project.project.id,
                    worker.name,
                    cancellation.reason,
                )
                return "cancelled"
            if lease.failure is not None:
                LOG.warning(
                    "heartbeat lost during reason healthcheck project=%s worker=%s status=%s",
                    project.project.id,
                    worker.name,
                    lease.failure.status_code,
                )
                return "failed"
            if not health.ok:
                LOG.warning(
                    "worker unhealthy project=%s worker=%s status=%s detail=%s",
                    project.project.id,
                    worker.name,
                    health.status,
                    health.detail,
                )
                return "unhealthy"
        open_intents = [
            {
                "id": intent.id,
                "from": intent.from_,
                "description": intent.description,
                "worker": intent.worker,
                "source_next": intent.source_next,
            }
            for intent in project.intents
            if intent_is_open(intent)
        ]
        allowed_fact_ids = [fact.id for fact in project.facts if fact.id != "goal"]
        LOG.debug(
            "reason context prepared project=%s worker=%s facts=%s allowed_fact_ids=%s hints=%s open_intents=%s",
            project.project.id,
            worker.name,
            len(project.facts),
            len(allowed_fact_ids),
            len(project.hints),
            len(open_intents),
        )
        ledger_snapshot = {"task_id": project.project.id, "worker_id": worker.name, "phase": "reason.md"}
        prompt = render_recovery_prompt(
            config,
            "reason.md",
            {
                "graph_yaml": write_graph_snapshot_reference(
                    container_manager,
                    container_name,
                    export_yaml.strip(),
                    phase="reason_execute",
                ),
                "fact_ids": format_fact_ids(allowed_fact_ids),
                "open_intents": format_open_intents(open_intents),
                "max_intents": str(config.tasks.reason.max_intents),
            },
            project,
            container_manager,
            container_name,
            ledger_snapshot=ledger_snapshot,
        )
        if review_report is not None:
            ledger_settings = config.runtime.hypothesis_ledger
            prompt += "\n\n" + review_prompt_addon(
                read_configured_ledger(config, container_manager, project.project.id),
                closure_obligations=True if ledger_settings is None else ledger_settings.closure_obligations,
            )

        session = driver.prepare_session()
        watch = None
        # 图和台账已经在提示里。reason 只交出 intent；读文件和执行留在 explore。
        # 无工具用 --no-tools，并且不加载台账扩展。省略 --tools 仍会留下
        # ledger_read_changes（归档中 PPS off 59 次 reason 调用里 35 次、Palo r2
        # 12 次里 8 次是 24 tokens 的无文本工具轮）。工具调用本身不是模型失败。
        previous_tools = worker.env.get("CAIRN_PI_TOOLS")
        disable_tools = "CAIRN_PI_NO_TOOLS"
        previous_no_tools = worker.env.get(disable_tools)
        worker.env["CAIRN_PI_TOOLS"] = ""
        worker.env[disable_tools] = "1"
        try:
            command = driver.build_execute(worker, prompt, session)
        finally:
            if previous_tools is None:
                worker.env.pop("CAIRN_PI_TOOLS", None)
            else:
                worker.env["CAIRN_PI_TOOLS"] = previous_tools
            if previous_no_tools is None:
                worker.env.pop(disable_tools, None)
            else:
                worker.env[disable_tools] = previous_no_tools
        execute_started = time.perf_counter()
        watch = start_watch(
            config,
            container_manager,
            container_name,
            fact_committer(client, project.project.id, worker.name),
            worker_id=worker.name,
            prompt_snapshot=ledger_snapshot,
        )
        result = run_worker_process(
            container_manager,
            container_name,
            worker,
            command.argv,
            phase="reason_execute",
            timeout_seconds=config.tasks.reason.timeout,
            lease=lease,
            cancellation=cancellation,
            recovery=watch,
        )
        execute_ms = int((time.perf_counter() - execute_started) * 1000)
        total_ms = int((time.perf_counter() - task_started) * 1000)
        session = driver.extract_session(session, result.stdout, result.stderr)
        cancelled = cancel_reason(result, cancellation)
        if cancelled is not None:
            LOG.info(
                "reason cancelled project=%s worker=%s reason=%s execute_ms=%s",
                project.project.id,
                worker.name,
                cancelled,
                execute_ms,
            )
            return "cancelled"
        injected = injected_outcome(result)
        if injected is not None:
            return injected
        if lease.failure is not None:
            LOG.warning(
                "heartbeat lost during reason project=%s worker=%s status=%s execute_ms=%s",
                project.project.id,
                worker.name,
                lease.failure.status_code,
                execute_ms,
            )
            return "failed"
        if did_timeout(result):
            LOG.warning(
                "reason timed out project=%s worker=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                project.project.id,
                worker.name,
                execute_ms,
                total_ms,
                preview(result.stdout),
                preview(result.stderr),
            )
            return "failed"
        if result.returncode != 0:
            LOG.warning(
                "reason command failed project=%s worker=%s code=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                project.project.id,
                worker.name,
                result.returncode,
                execute_ms,
                total_ms,
                preview(result.stdout),
                preview(result.stderr),
            )
            _settle_reason_watch(watch, False)
            return "failed"
        try:
            model_output = extract_model_output(driver, result.stdout, result.stderr)
            payload = parse_json_output(model_output)
            kind, data = validate_reason_payload(
                payload, open_intents_empty=not open_intents, max_intents=config.tasks.reason.max_intents,
            )
        except ModelOutputError as exc:
            LOG.warning(
                "reason produced no model output project=%s worker=%s failure_class=%s detail=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                project.project.id,
                worker.name,
                exc.failure_class,
                exc.detail,
                execute_ms,
                total_ms,
                preview(result.stdout),
                preview(result.stderr),
            )
            _settle_reason_watch(watch, False)
            return f"failed:{exc.failure_class}"
        except Exception as exc:
            LOG.warning(
                "reason parse failed project=%s worker=%s failure_class=contract_invalid error=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                project.project.id,
                worker.name,
                exc,
                execute_ms,
                total_ms,
                preview(result.stdout),
                preview(result.stderr),
            )
            _settle_reason_watch(watch, False)
            return "failed:contract_invalid"
        _settle_reason_watch(watch, True)
        if review_report is not None and kind != "rejected":
            _apply_attached_review(
                review_report, config, client, container_manager, project, model_output,
            )
        if kind == "rejected":
            LOG.warning(
                "reason rejected project=%s worker=%s execute_ms=%s total_ms=%s stdout_preview=%s",
                project.project.id,
                worker.name,
                execute_ms,
                total_ms,
                preview(result.stdout),
            )
            return "rejected"
        if kind == "complete":
            if claim_unfired_kill(config):
                LOG.info(
                    "injected session failure before complete project=%s worker=%s",
                    project.project.id,
                    worker.name,
                )
                return "failed:injected_session_failure"
            response = client.complete(project.project.id, data["from"], data["description"], worker.name)
            if response.status_code == 403:
                LOG.info("project became inactive during reason complete project=%s worker=%s", project.project.id, worker.name)
                return "success"
            if not response.ok:
                LOG.warning(
                    "reason complete write failed project=%s worker=%s status=%s body=%s",
                    project.project.id,
                    worker.name,
                    response.status_code,
                    response.text,
                )
                return "failed"
            LOG.info(
                "project completed project=%s worker=%s from=%s execute_ms=%s total_ms=%s",
                project.project.id,
                worker.name,
                data["from"],
                execute_ms,
                total_ms,
            )
            return "success"
        if kind == "intents":
            created = 0
            for intent_data in data:
                response = client.create_intent(
                    project.project.id,
                    intent_data["from"],
                    intent_data["description"],
                    worker.name,
                    source_next=intent_data.get("source_next"),
                )
                if response.status_code == 403:
                    LOG.info("project became inactive during reason intent create project=%s worker=%s created=%s", project.project.id, worker.name, created)
                    return "success"
                if response.status_code == 409:
                    LOG.info("reason intent lost race project=%s worker=%s from=%s", project.project.id, worker.name, intent_data["from"])
                    continue
                if not response.ok:
                    LOG.warning(
                        "reason intent write failed project=%s worker=%s status=%s body=%s",
                        project.project.id,
                        worker.name,
                        response.status_code,
                        response.text,
                    )
                    continue
                created += 1
                LOG.info(
                    "reason created intent project=%s worker=%s from=%s source_next=%s description=%s",
                    project.project.id,
                    worker.name,
                    intent_data["from"],
                    intent_data.get("source_next") or "-",
                    intent_data["description"],
                )
            LOG.info(
                "reason finished project=%s worker=%s created_intents=%s/%s execute_ms=%s total_ms=%s",
                project.project.id,
                worker.name,
                created,
                len(data),
                execute_ms,
                total_ms,
            )
            if created == 0:
                LOG.warning(
                    "reason created no intents project=%s worker=%s attempted=%s execute_ms=%s total_ms=%s",
                    project.project.id,
                    worker.name,
                    len(data),
                    execute_ms,
                    total_ms,
                )
                return "failed"
            return "success"
        LOG.info(
            "reason finished without graph change project=%s worker=%s execute_ms=%s total_ms=%s",
            project.project.id,
            worker.name,
            execute_ms,
            total_ms,
        )
        return "success"
    finally:
        lease.stop()
        best_effort_release_reason(client, project.project.id, worker.name)


def _apply_attached_review(review_report, config, client, container_manager, project, model_output) -> None:
    try:
        fresh = client.get_project(project.project.id)
        current = read_configured_ledger(config, container_manager, project.project.id)
        report = handle_review_output(
            model_output,
            client=client,
            project=fresh,
            basis_revision=int(review_report["basis_revision"]),
            current_document=current,
        )
        review_report.update(report)
    except Exception:
        LOG.warning("intent review apply failed project=%s", project.project.id, exc_info=True)
        review_report["retain"] = True
