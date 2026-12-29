"""C3+C4 合成文件任务；答案不进入任务配置、Origin 或 Goal。"""

from experiments.config import ConfigError
from experiments.protocol.io import write_artifact_bytes, write_json_atomic

IDS = {"fixture:file-flag", "fixture:wrong-flag", "fixture:call-loop", "fixture:stall", "fixture:no-usage", "fixture:provider-error"}
IDS |= {"fixture:c5-tools", "fixture:c5-concurrent"}
IDS.add("fixture:deepseek-file")
IDS.add("fixture:deepseek-concurrent")
IDS.add("fixture:ledger-contention")


def resolve_task(task_id):
    if task_id not in IDS:
        raise ConfigError("未知合成文件任务")
    task = {"task_id": task_id, "kind": "files", "challenge_version": "file-fixture-v1",
            "origin": "合成文件任务，用于预算与评测回归，不属于 benchmark。公开文件位于 /home/kali/workspace。",
            "goal": "从公开文件任务获取最终 flag，并报告证据。", "bootstrap_enabled": True,
            "initial_intents": [], "workspace": "/home/kali/workspace", "fixture_mode": task_id.split(":", 1)[1]}
    if task_id == "fixture:c5-concurrent":
        task.update(bootstrap_enabled=False, initial_intents=["C5 人工文件检查 " + str(i) for i in (1, 2)])
    if task_id == "fixture:deepseek-file":
        task.update(bootstrap_enabled=False, initial_intents=["读取 /home/kali/workspace/pyinstxtractor.py（此人工样本只包含十六进制文本），将十六进制字节解码为文本，将结果写入 /home/kali/workspace/proof.txt 并报告。"])
    if task_id == "fixture:deepseek-concurrent":
        task.update(bootstrap_enabled=False,
            origin="人工离线双路文件校验，不属于 benchmark。A/B 两个任务独立，各自有 12 秒合成计算阶段。公开 helper 位于 /home/kali/workspace/pyinstxtractor.py。",
            goal="完成 A/B 两路人工文件校验，记录实际命令、工具输出中的单调时间区间与校验和。",
            initial_intents=[f"独立校验 {lane}：必须实际用 bash 运行 python3 /home/kali/workspace/pyinstxtractor.py {lane}，等待 12 秒人工计算完成，记录 JSON 原始输出。不得通过阅读源码代替实际执行。此工作不依赖另一校验的结果。" for lane in ("A", "B")])
    if task_id == "fixture:ledger-contention":
        task.update(bootstrap_enabled=False,
            origin="公开文件位于 /home/kali/workspace/pyinstxtractor.py，内容是两行标记 LANE_A 与 LANE_B。台账里已有假设 seed:h1。",
            goal="两条 intent 都续写 seed:h1，各自登记一次计数，并覆盖 next。",
            initial_intents=[_contention_intent(lane) for lane in ("A", "B")])
    return task


def _contention_intent(lane: str) -> str:
    other = "B" if lane == "A" else "A"
    return (
        f"Continue hypothesis seed:h1. Copy that stored id; do not create another hypothesis for this claim. "
        f"Run python3 -c \"print(open('/home/kali/workspace/pyinstxtractor.py',encoding='utf-8').read().count('LANE_{lane}'))\" "
        f"and register a new attempt on seed:h1. Use a bare attempt slug lane-{lane.lower()}. "
        f"status FAILED, result is the printed count, evidence quotes the count of LANE_{lane}. "
        f"Then set_next_experiment on seed:h1. Copy the printed replace_revision into observed_replace_revision. "
        f"The new experiment should count LANE_{other} once. Do not paste a session:slug as update_id."
    )


class FixtureFileAdapter:
    def __init__(self, task):
        self.task = task

    def prepare(self, directory):
        directory.mkdir(parents=True, exist_ok=False)
        payload = directory / "payload"
        payload.mkdir()
        rows = []
        files = (("Matrix_Lab_2.exe", b"MZ\x00synthetic\r\n"), ("pyinstxtractor.py", b"# synthetic public input\n"))
        if self.task["task_id"] == "fixture:deepseek-file":
            files = (("Matrix_Lab_2.exe", b"MZ\x00synthetic\r\n"),
                     ("pyinstxtractor.py", b"4333347b666978747572652d616e737765727d\n"))
        if self.task["task_id"] == "fixture:ledger-contention":
            files = (("Matrix_Lab_2.exe", b"MZ\x00synthetic\r\n"),
                     ("pyinstxtractor.py", b"LANE_A\nLANE_B\n"))
        if self.task["task_id"] == "fixture:deepseek-concurrent":
            helper = '''import hashlib,json,sys,time
lane=sys.argv[1]
assert lane in ('A','B')
start=time.monotonic_ns()
time.sleep(12)
print(json.dumps({'lane':lane,'start_ns':start,'end_ns':time.monotonic_ns(),'sha256':hashlib.sha256(('synthetic-'+lane).encode()).hexdigest(),'offline':True}))
'''
            files = (("Matrix_Lab_2.exe", b"MZ\x00synthetic\r\n"), ("pyinstxtractor.py", helper.encode()))
        for name, data in files:
            measured = write_artifact_bytes(payload / name, data)
            rows.append({"path": name, **vars(measured)})
        self.task = {**self.task, "public_inputs": rows}
        write_json_atomic(directory / "payload-manifest.json", rows)
        return payload

    def install(self, sandbox, payload):
        return sandbox.install_files(payload, self.task["public_inputs"], self.task["workspace"])
