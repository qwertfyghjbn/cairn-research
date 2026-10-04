"""原有 PiDriver 的冻结模型参数注入；不修改 prompt、工具或 session 行为。"""

import json

from cairn.dispatcher.workers.adapters.pi import PiDriver


class BudgetPiDriver(PiDriver):
    @staticmethod
    def _models_json(worker):
        value = json.loads(PiDriver._models_json(worker))
        value["providers"]["cairn"]["models"][0]["maxTokens"] = int(worker.env["EXPERIMENT_MAX_OUTPUT_TOKENS"])
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))
