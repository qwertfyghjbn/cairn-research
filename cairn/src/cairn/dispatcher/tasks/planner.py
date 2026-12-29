"""维护阶段的一次模型调用。提示由调度器按冻结台账渲染，写入不在这个进程里提交。"""

from __future__ import annotations

import logging
import time

from cairn.dispatcher.config import DispatchConfig, WorkerConfig
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.tasks.common import extract_model_output
from cairn.dispatcher.workers.failures import ModelOutputError
from cairn.dispatcher.workers.registry import get_driver
from cairn.server.models import ProjectDetail

LOG = logging.getLogger(__name__)


def run_planner_maintenance(
    config: DispatchConfig,
    container_manager: ContainerManager,
    project: ProjectDetail,
    worker: WorkerConfig,
    prompt: str,
) -> dict:
    """在 Worker 容器里跑维护提示。返回模型文本和会话号，不提交台账。"""
    driver = get_driver(worker.type, config.runtime.execution)
    container_name = container_manager.container_name(project.project.id)
    session = driver.prepare_session()
    # 台账已经在 planner 提示里。--no-tools 且不加载扩展，避免 ledger_read_changes
    # 打出无文本工具轮（归档中 7 次 planner 调用有 4 次是 24 tokens 的工具轮）。
    previous_tools = worker.env.get("CAIRN_PI_TOOLS")
    disable_tools = "CAIRN_PI_NO_TOOLS"
    previous_no_tools = worker.env.get(disable_tools)
    worker.env["CAIRN_PI_TOOLS"] = ""
    worker.env[disable_tools] = "1"
    from cairn.dispatcher.tasks.common import run_worker_process

    started = time.perf_counter()
    try:
        command = driver.build_execute(worker, prompt, session)
        result = run_worker_process(
            container_manager,
            container_name,
            worker,
            command.argv,
            phase="planner_execute",
            timeout_seconds=config.tasks.reason.timeout,
        )
    finally:
        if previous_tools is None:
            worker.env.pop("CAIRN_PI_TOOLS", None)
        else:
            worker.env["CAIRN_PI_TOOLS"] = previous_tools
        if previous_no_tools is None:
            worker.env.pop(disable_tools, None)
        else:
            worker.env[disable_tools] = previous_no_tools
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    session_id = driver.extract_session(session, result.stdout, result.stderr)
    try:
        text = extract_model_output(driver, result.stdout, result.stderr)
    except ModelOutputError as exc:
        LOG.warning(
            "planner maintenance produced no model output project=%s worker=%s failure_class=%s elapsed_ms=%s",
            project.project.id,
            worker.name,
            exc.failure_class,
            elapsed_ms,
        )
        return {"ok": False, "text": "", "session_id": session_id, "error": exc.failure_class}
    return {"ok": True, "text": text, "session_id": session_id, "error": None}
