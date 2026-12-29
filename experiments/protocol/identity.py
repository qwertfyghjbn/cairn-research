"""Validator 直接加载的 schema。这是 protocol identity，不是 solver 的 software_identity。"""

from __future__ import annotations

import hashlib

from experiments.config import ROOT, canonical_bytes
from experiments.protocol.validate import SCHEMA_FILES

VERSIONS = ("run-v1", "run-v2")


def schema_paths() -> tuple[str, ...]:
    names = [
        f"schemas/{version}/{filename}"
        for version in VERSIONS
        for filename in SCHEMA_FILES.values()
    ]
    return tuple(sorted(names))


def protocol_file_hashes() -> dict[str, str]:
    return {
        path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
        for path in schema_paths()
    }


def protocol_identity() -> str:
    return hashlib.sha256(canonical_bytes(protocol_file_hashes())).hexdigest()
