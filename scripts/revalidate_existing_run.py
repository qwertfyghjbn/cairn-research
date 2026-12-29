"""对一次已经结束的运行重新做协议验证，并在通过后完成归档。不调用模型。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from experiments.protocol.io import write_json_atomic
from experiments.recording.writer import utc_now
from experiments.protocol.validate import ProtocolValidationError, validate_run
from experiments.runtime.lifecycle import RunLifecycle
from experiments.runtime.storage import RunStorage, archive_finalized


def main() -> int:
    run_dir = Path(sys.argv[1])
    report_path = Path(sys.argv[2])
    try:
        validate_run(run_dir, mode="fast")
    except ProtocolValidationError as exc:
        report_path.write_text(json.dumps({"protocol_valid": False, "errors": exc.errors}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"protocol_valid": False, "errors": exc.errors}, ensure_ascii=False))
        return 1
    checkpoint = json.loads((run_dir / "writer-finalized.json").read_bytes())
    if not checkpoint.get("closed"):
        print(json.dumps({"protocol_valid": True, "archived": False, "error": "writer-finalized is not closed"}))
        return 1
    write_json_atomic(run_dir / "validation.json", {
        "protocol_valid": True, "errors": [], "mode": "fast", "artifact_hash_readback": False,
    })
    write_json_atomic(run_dir / "publication.json", {
        "published": True, "published_at": utc_now(),
        "publication_scope": "immutable ext4 trace; Windows archive has independent lifecycle",
    })
    storage_doc = json.loads((run_dir / "storage.json").read_bytes())
    storage = RunStorage(Path(storage_doc["runtime_root"]))
    finalized = storage.finalize(run_dir)
    lifecycle = RunLifecycle(storage.root, storage_doc["run_id"])
    receipt = archive_finalized(finalized)
    report = {
        "protocol_valid": True,
        "directory": str(finalized),
        "lifecycle": lifecycle.read().get("state"),
        "archive_complete": receipt.get("archive_complete"),
        "archive_target": receipt.get("target"),
        "archive_error": receipt.get("error"),
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if receipt.get("archive_complete") else 1


if __name__ == "__main__":
    raise SystemExit(main())
