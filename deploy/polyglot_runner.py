"""Static stdin/stdout runner embedded in the private Fluxo sandbox image."""
from __future__ import annotations

import json
import os
import pathlib
import resource
import socket
import subprocess
import sys
import tempfile


MAX_PROTOCOL = 300_000
MAX_OUTPUT = 65_536
VERSIONS = {name: "1.0.0" for name in (
    "python", "javascript", "typescript", "rust", "go", "c", "cpp", "java",
)}


def _emit(payload: dict) -> None:
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    if len(data) > MAX_OUTPUT:
        data = b'{"ok":false,"error_category":"output_too_large"}'
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _limits() -> None:
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_NPROC, (128, 128))
    os.umask(0o077)


def _execution_limits() -> None:
    """Bound only user-program output, without breaking compiler artefacts."""
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))


def _commands(language: str, directory: pathlib.Path):
    table = {
        "python": (directory / "main.py", ["python3", str(directory / "main.py")], None),
        "javascript": (directory / "main.js", ["node", str(directory / "main.js")], None),
        "typescript": (
            directory / "main.ts", ["node", str(directory / "main.js")],
            ["tsc", "--target", "ES2022", "--module", "commonjs", "--outDir", str(directory), str(directory / "main.ts")],
        ),
        "rust": (directory / "main.rs", [str(directory / "program")], ["rustc", str(directory / "main.rs"), "-O", "-o", str(directory / "program")]),
        "go": (directory / "main.go", [str(directory / "program")], ["go", "build", "-p=1", "-o", str(directory / "program"), str(directory / "main.go")]),
        "c": (directory / "main.c", [str(directory / "program")], ["gcc", "-O2", str(directory / "main.c"), "-o", str(directory / "program")]),
        "cpp": (directory / "main.cpp", [str(directory / "program")], ["g++", "-O2", str(directory / "main.cpp"), "-o", str(directory / "program")]),
        "java": (directory / "Main.java", ["java", "-cp", str(directory), "Main"], ["javac", "-d", str(directory), str(directory / "Main.java")]),
    }
    return table[language]


def _probe() -> None:
    def bounded(path: str) -> bool:
        try:
            value = pathlib.Path(path).read_text().strip().split()[0]
            return value != "max" and int(value) > 0
        except (OSError, ValueError):
            return False

    network_blocked = False
    try:
        socket.create_connection(("1.1.1.1", 443), 1).close()
    except OSError:
        network_blocked = True
    _emit({
        "ok": True,
        "probe": {
            "identity_unprivileged": os.getuid() == 10001 and os.geteuid() == 10001,
            "network_blocked": network_blocked,
            "cpu_bounded": (
                bounded("/sys/fs/cgroup/cpu.max")
                or bounded("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
            ),
            "memory_bounded": (
                bounded("/sys/fs/cgroup/memory.max")
                or bounded("/sys/fs/cgroup/memory/memory.limit_in_bytes")
            ),
        },
    })


def main() -> int:
    _limits()
    raw = sys.stdin.buffer.read(MAX_PROTOCOL + 1)
    if len(raw) > MAX_PROTOCOL:
        _emit({"ok": False, "error_category": "protocol_too_large"})
        return 2
    try:
        request = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        _emit({"ok": False, "error_category": "invalid_protocol"})
        return 2
    if request == {"probe": True}:
        _probe()
        return 0
    if request == {"write_marker": True}:
        pathlib.Path("/tmp/fluxo-ephemeral-marker").write_text("private")
        _emit({"ok": True})
        return 0
    if request == {"check_marker_absent": True}:
        _emit({"ok": True, "absent": not pathlib.Path("/tmp/fluxo-ephemeral-marker").exists()})
        return 0
    language = request.get("language")
    if language not in VERSIONS or request.get("runtime_version") != VERSIONS[language]:
        _emit({"ok": False, "error_category": "runtime_not_reviewed"})
        return 2
    source = request.get("source")
    input_value = request.get("input")
    timeout = request.get("wall_seconds")
    if not isinstance(source, str) or not isinstance(timeout, int) or not 1 <= timeout <= 60:
        _emit({"ok": False, "error_category": "invalid_protocol"})
        return 2
    with tempfile.TemporaryDirectory(prefix="fluxo-") as temporary:
        directory = pathlib.Path(temporary)
        source_path, run_command, compile_command = _commands(language, directory)
        if language == "typescript":
            source = "declare const process: any;\n" + source
        source_path.write_text(source, encoding="utf-8")
        environment = {
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TZ": "UTC",
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(directory),
            "TMPDIR": str(directory),
            "GOCACHE": "/opt/fluxo/go-cache",
            "GOTOOLCHAIN": "local",
            "GOMAXPROCS": "1",
        }
        try:
            if compile_command:
                result = subprocess.run(compile_command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, env=environment)
                if result.returncode:
                    _emit({"ok": False, "error_category": "compile_error"})
                    return 3
            input_bytes = json.dumps(input_value, separators=(",", ":")).encode()
            output_path = directory / "output.json"
            with output_path.open("wb") as output:
                result = subprocess.run(
                    run_command,
                    input=input_bytes,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    env=environment,
                    preexec_fn=_execution_limits,
                )
            if result.returncode:
                _emit({"ok": False, "error_category": "execution_error"})
                return 4
            if output_path.stat().st_size > MAX_OUTPUT:
                _emit({"ok": False, "error_category": "output_too_large"})
                return 4
            value = json.loads(output_path.read_text(encoding="utf-8"))
        except subprocess.TimeoutExpired:
            _emit({"ok": False, "error_category": "timeout"})
            return 4
        except (OSError, UnicodeError, json.JSONDecodeError):
            _emit({"ok": False, "error_category": "invalid_output"})
            return 4
    _emit({"ok": True, "output": value})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
