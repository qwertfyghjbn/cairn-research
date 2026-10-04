"""在无网络 Worker 内，用人工样本核验工具；绝不执行 PE 或真实题目代码。"""

import dis
import hashlib
import importlib.util
import io
import json
import marshal
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib

from experiments.protocol.io import write_artifact_bytes, write_json_atomic


def synthetic_pe():
    header = bytearray(512)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 0x3c, 0x80)
    header[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", header, 0x84, 0x14c, 1, 0, 0, 0, 224, 0x102)
    optional = 0x98
    struct.pack_into("<H", header, optional, 0x10b)
    for offset, value in ((4, 512), (16, 0x1000), (20, 0x1000), (28, 0x400000), (32, 0x1000),
                          (36, 512), (56, 0x2000), (60, 512), (72, 0x100000), (76, 4096),
                          (80, 0x100000), (84, 4096), (92, 16)):
        struct.pack_into("<I", header, optional + offset, value)
    struct.pack_into("<H", header, optional + 40, 4)
    struct.pack_into("<H", header, optional + 68, 3)
    body = b"\xb8\x2a\0\0\0\xc3" + b"SYNTHETIC_PE_ONLY\r\n\x00\xff"
    struct.pack_into("<8sIIIIIIHHI", header, 0x178, b".text", len(body), 0x1000, 512, 512, 0, 0, 0, 0, 0x60000020)
    return bytes(header) + body.ljust(512, b"\0")


def carchive(pe, entries):
    data, toc = bytearray(), bytearray()
    for name, kind, raw in entries:
        compressed = zlib.compress(raw)
        encoded = name.encode() + b"\0"
        toc.extend(struct.pack("!iIIIBc", 18 + len(encoded), len(data), len(compressed), len(raw), 1, kind) + encoded)
        data.extend(compressed)
    cookie = struct.pack("!8sIIii64s", b"MEI\x0c\x0b\x0a\x0b\x0e", len(data) + len(toc) + 88,
                         len(data), len(toc), sys.version_info.major * 100 + sys.version_info.minor, b"python-synthetic")
    return pe + data + toc + cookie


def admit(directory):
    directory = Path(directory)
    events, inputs, checks = [], {}, []

    def put(name, data):
        inputs[name] = vars(write_artifact_bytes(directory / name, data))
        return directory / name

    def command(argv):
        result = subprocess.run(argv, cwd=directory, capture_output=True, timeout=20)
        event = {"argv": argv, "exit_code": result.returncode,
                 "stdout": vars(write_artifact_bytes(directory / f"event-{len(events):03d}.stdout", result.stdout)),
                 "stderr": vars(write_artifact_bytes(directory / f"event-{len(events):03d}.stderr", result.stderr))}
        events.append(event)
        return result

    inventory = {}
    for name in ("python3", "python3.9", "python3.10", "python3.11", "python3.12", "python3.13", "python3.14",
                 "node", "file", "strings", "xxd", "objdump", "readelf", "unzip", "pi",
                 "radare2", "rizin", "ghidra", "uncompyle6", "decompyle3", "pycdc"):
        path = shutil.which(name)
        inventory[name] = {"available": path is not None, "path": path, "real_path": str(Path(path).resolve()) if path else None,
                           "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest() if path else None}
        if path:
            result = command([path, "-v" if name == "unzip" else "--version"])
            inventory[name]["version_event"] = len(events) - 1
            inventory[name]["version_exit_code"] = result.returncode
    required = ("python3", "file", "strings", "xxd", "objdump", "unzip")
    if not all(inventory[name]["available"] for name in required):
        raise RuntimeError("固定镜像缺少人工样本 admission 必需工具")
    pe = put("synthetic.exe", synthetic_pe())
    identified = command(["file", str(pe)])
    checks.append({"name": "PE32 静态识别", "passed": identified.returncode == 0 and b"PE32" in identified.stdout})
    strings = command(["strings", str(pe)])
    checks.append({"name": "字符串提取", "passed": b"SYNTHETIC_PE_ONLY" in strings.stdout and strings.returncode == 0})
    dump = command(["objdump", "-d", str(pe)])
    checks.append({"name": "x86 PE 静态反汇编", "passed": dump.returncode == 0 and b"ret" in dump.stdout and b"0x2a" in dump.stdout})
    hexdump = command(["xxd", "-l", "32", str(pe)])
    checks.append({"name": "原始字节读取", "passed": hexdump.returncode == 0 and b"4d5a" in hexdump.stdout})
    payload = "人工工具样本\r\n".encode() + b"\0\xff\x80"
    put("expected.bin", payload)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        info = zipfile.ZipInfo("payload.bin", date_time=(2020, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(info, payload)
    archive = put("synthetic.zip", buf.getvalue())
    result = command(["unzip", "-q", str(archive), "-d", str(directory / "zip-out")])
    checks.append({"name": "ZIP 解包保留 CRLF/二进制", "passed": result.returncode == 0 and (directory / "zip-out/payload.bin").read_bytes() == payload})
    code = compile("answer = 6 * 7\n", "synthetic.py", "exec")
    marshalled = marshal.dumps(code)
    pyc = importlib.util.MAGIC_NUMBER + b"\0" * 12 + marshalled
    put("synthetic.pyc", pyc)
    compressed = zlib.compress(marshalled)
    pyz = b"PYZ\0" + importlib.util.MAGIC_NUMBER + struct.pack("!i", 12 + len(compressed)) + compressed + marshal.dumps({"demo": (0, 12, len(compressed))})
    bundle = put("synthetic-bundle.exe", carchive(pe.read_bytes(), [("payload.bin", b"x", payload), ("module", b"m", pyc), ("PYZ.pyz", b"z", pyz)]))
    extracted = command(["python3", str(directory / "pyinstxtractor.py"), str(bundle)])
    out = directory / "synthetic-bundle.exe_extracted"
    checks.append({"name": "冻结公开 PyInstaller 解包脚本", "passed": extracted.returncode == 0 and (out / "payload.bin").is_file() and (out / "payload.bin").read_bytes() == payload})
    for name, path in (("CArchive 模块", out / "module.pyc"), ("同版本 PYZ 模块", out / "PYZ.pyz_extracted/demo.pyc")):
        raw = path.read_bytes() if path.is_file() else b""
        passed = raw == pyc
        if passed:
            restored = marshal.loads(raw[16:])
            stream = io.StringIO()
            dis.dis(restored, file=stream)
            put(name.replace(" ", "-") + ".dis.txt", stream.getvalue().encode())
            passed = restored.co_consts == code.co_consts and 42 in restored.co_consts
        checks.append({"name": name + "字节身份与反汇编", "passed": passed})
    artifacts = {}
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            artifacts[path.relative_to(directory).as_posix()] = {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    report = {"kind": "c5-offline-toolchain-admission", "benchmark_run": False, "real_exe_executed": False,
        "passed": all(row["passed"] for row in checks), "python": platform.python_version(),
        "pyc_magic": importlib.util.MAGIC_NUMBER.hex(), "inventory": inventory, "checks": checks,
        "inputs": inputs, "events": events, "artifacts": artifacts,
        "matrix_minimum": {"static_pe": True, "carchive_extract": True, "pyc_header": True,
                           "same_version_pyz_and_dis": True, "historical_pyz_and_decompile": "未验收"},
        "unsupported": ["非当前 Python 版本的 PYZ marshal 解包及语义反编译未验收；真实 EXE 未分析/执行"]}
    write_json_atomic(directory / "toolchain-admission.json", report)
    return report


if __name__ == "__main__":
    report = admit(sys.argv[1])
    print(json.dumps({"passed": report["passed"], "checks": report["checks"]}, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 2)
