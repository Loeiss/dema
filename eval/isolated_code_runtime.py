"""Fail-closed prototype for deterministic Python transformations.

This module is intentionally not wired into :mod:`execution_router`.  Seatbelt
(``sandbox-exec``) proves useful local controls on macOS, but the available
macOS runtime does not accept an enforceable address-space/data limit.  There
is no equivalent Linux CI backend in this repository either. Consequently the
full isolation proof fails, every audit reports ``router_certified=False`` and
the default backend executes no user expression.

The prototype accepts one Python *expression*, not an arbitrary program.  A
small AST allow-list removes imports, attributes, functions, loops, filesystem
access, clocks, randomness and process/network primitives.  That language
boundary is backed by an OS sandbox with:

* network denied by default;
* host filesystem read-only and writes limited to a fresh temporary directory;
* a fresh allow-listed environment (no inherited variables);
* attempted wall-clock, CPU, address-space, file-size and descriptor limits;
* bounded stdout and no surfaced stderr/exception text.

The host remains readable because the CPython framework and standard library
must be loaded. User expressions cannot access files under the AST policy.
A minimal read-only runtime image with a hard cgroup/VM memory ceiling is
required before local execution or cross-platform production certification.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from enum import Enum
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
from typing import Any, Mapping, Protocol

try:  # Package import in the app; flat import in legacy eval scripts.
    from .execution_router import sanitize_result
except ImportError:  # pragma: no cover - legacy flat imports
    from execution_router import sanitize_result


MAX_SOURCE_BYTES = 8 * 1024
MAX_INPUT_BYTES = 128 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
MAX_AST_NODES = 256
DEFAULT_WALL_SECONDS = 2.0
DEFAULT_CPU_SECONDS = 1
DEFAULT_MEMORY_BYTES = 256 * 1024 * 1024

_SANDBOX_EXEC = pathlib.Path("/usr/bin/sandbox-exec")
_SEATBELT_PROFILE = """(version 1)
(deny default)
(allow process-exec)
(allow process-info*)
(allow sysctl-read)
(allow file-read*)
(allow file-write* (subpath (param "TMP")))
"""
_ENVIRONMENT_KEYS = frozenset({
    "HOME",
    "TMPDIR",
    "PYTHONHASHSEED",
    "PYTHONDONTWRITEBYTECODE",
    "LANG",
    "LC_ALL",
    "TZ",
})
_ALLOWED_CALLS = frozenset({
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "float",
    "int",
    "len",
    "list",
    "max",
    "min",
    "round",
    "sorted",
    "str",
    "sum",
    "tuple",
})
_ALLOWED_NAMES = _ALLOWED_CALLS | {"input_data"}
_ALLOWED_NODE_TYPES = frozenset({
    ast.Expression,
    ast.Constant,
    ast.Name,
    ast.Load,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.BinOp,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.UnaryOp,
    ast.UAdd,
    ast.USub,
    ast.Not,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.Compare,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
    ast.Subscript,
    ast.Slice,
    ast.IfExp,
    ast.Call,
    ast.keyword,
})


class CodePolicyError(ValueError):
    """Raised when source is outside the deterministic expression language."""


class CodeRuntimeStatus(str, Enum):
    """Normalized local prototype outcome."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class ResourceLimits:
    """Hard limits applied before the expression is evaluated."""

    wall_seconds: float = DEFAULT_WALL_SECONDS
    cpu_seconds: int = DEFAULT_CPU_SECONDS
    memory_bytes: int = DEFAULT_MEMORY_BYTES
    output_bytes: int = MAX_OUTPUT_BYTES

    def __post_init__(self) -> None:
        if not 0.1 <= float(self.wall_seconds) <= 10.0:
            raise ValueError("wall_seconds must be between 0.1 and 10")
        if not 1 <= int(self.cpu_seconds) <= 5:
            raise ValueError("cpu_seconds must be between 1 and 5")
        if not 64 * 1024 * 1024 <= int(self.memory_bytes) <= 1024 * 1024 * 1024:
            raise ValueError("memory_bytes must be between 64 MiB and 1 GiB")
        if not 1024 <= int(self.output_bytes) <= MAX_OUTPUT_BYTES:
            raise ValueError("output_bytes must be between 1 KiB and 64 KiB")


@dataclass(frozen=True)
class IsolationVerdict:
    """Secret-free proof summary; never a production certificate by itself."""

    backend: str
    supported: bool
    environment_clean: bool
    network_blocked: bool
    host_write_blocked: bool
    temporary_write_allowed: bool
    wall_bounded: bool
    cpu_bounded: bool
    memory_bounded: bool
    local_isolation_proven: bool
    router_certified: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return only booleans and stable reason codes."""
        return {
            "backend": self.backend,
            "supported": self.supported,
            "environment_clean": self.environment_clean,
            "network_blocked": self.network_blocked,
            "host_write_blocked": self.host_write_blocked,
            "temporary_write_allowed": self.temporary_write_allowed,
            "wall_bounded": self.wall_bounded,
            "cpu_bounded": self.cpu_bounded,
            "memory_bounded": self.memory_bounded,
            "local_isolation_proven": self.local_isolation_proven,
            "router_certified": self.router_certified,
            "reasons": list(self.reasons),
        }


def _public_shape(value: Any) -> dict[str, str]:
    if value is None:
        kind = "null"
    elif isinstance(value, bool):
        kind = "boolean"
    elif isinstance(value, (int, float)):
        kind = "number"
    elif isinstance(value, str):
        kind = "string"
    elif isinstance(value, Mapping):
        kind = "object"
    elif isinstance(value, (list, tuple)):
        kind = "array"
    else:
        kind = "opaque"
    return {"type": kind}


@dataclass(frozen=True)
class CodeRuntimeResult:
    """Internal sanitized output with a metadata-only public serializer."""

    status: CodeRuntimeStatus
    error_category: str | None
    # Business output is intentionally absent from repr/equality so logs and
    # assertion diffs cannot accidentally surface customer PII.
    output: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", CodeRuntimeStatus(self.status))
        object.__setattr__(self, "output", sanitize_result(self.output))

    def to_dict(self) -> dict[str, Any]:
        """Never expose code output or its cardinality in public status."""
        return {
            "status": self.status.value,
            "error_category": self.error_category,
            "shape": _public_shape(self.output),
        }


def validate_expression(source: Any) -> str:
    """Validate and return one deterministic, side-effect-free expression."""
    if not isinstance(source, str) or not source.strip():
        raise CodePolicyError("source must be a non-empty expression")
    normalized = source.strip()
    if len(normalized.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise CodePolicyError("source exceeds the size limit")
    try:
        tree = ast.parse(normalized, mode="eval")
    except SyntaxError as exc:
        raise CodePolicyError("source must be a single expression") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_AST_NODES:
        raise CodePolicyError("source exceeds the AST complexity limit")
    for node in nodes:
        if type(node) not in _ALLOWED_NODE_TYPES:
            raise CodePolicyError(f"syntax {type(node).__name__} is not allowed")
        if isinstance(node, ast.Name) and node.id not in _ALLOWED_NAMES:
            raise CodePolicyError("source references an unknown name")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_CALLS:
                raise CodePolicyError("only direct deterministic calls are allowed")
            if any(keyword.arg is None for keyword in node.keywords):
                raise CodePolicyError("expanded keyword arguments are not allowed")
        if isinstance(node, ast.Dict) and any(key is None for key in node.keys):
            raise CodePolicyError("dictionary expansion is not allowed")
        if isinstance(node, ast.Constant):
            if not isinstance(node.value, (type(None), bool, int, float, str)):
                raise CodePolicyError("constant type is not allowed")
            if isinstance(node.value, str) and len(node.value.encode("utf-8")) > 4096:
                raise CodePolicyError("string constant is too large")
            if isinstance(node.value, int) and node.value.bit_length() > 256:
                raise CodePolicyError("integer constant is too large")
    return normalized


@dataclass(frozen=True)
class _BackendRun:
    returncode: int
    stdout: bytes
    timed_out: bool = False


class CodeSandboxBackend(Protocol):
    """Backend boundary injected into the fail-closed prototype."""

    def audit(self) -> IsolationVerdict:
        """Prove local controls without claiming production certification."""

    def execute(self, request: bytes, limits: ResourceLimits) -> _BackendRun:
        """Run the static worker in an isolated process."""


def _clean_environment(temp_dir: str) -> dict[str, str]:
    return {
        "HOME": temp_dir,
        "TMPDIR": temp_dir,
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "LANG": "C",
        "LC_ALL": "C",
        "TZ": "UTC",
    }


def _worker_source(limits: ResourceLimits) -> str:
    allowed_nodes = sorted(node.__name__ for node in _ALLOWED_NODE_TYPES)
    allowed_calls = sorted(_ALLOWED_CALLS)
    return f"""
import ast
import builtins
import json
import resource
import sys

ALLOWED_NODES = {allowed_nodes!r}
ALLOWED_CALLS = {allowed_calls!r}
ALLOWED_NAMES = set(ALLOWED_CALLS) | {{"input_data"}}
MAX_AST_NODES = {MAX_AST_NODES}
MAX_OUTPUT_BYTES = {int(limits.output_bytes)}

def fail(category):
    raw = json.dumps({{"ok": False, "category": category}}, separators=(",", ":"))
    sys.stdout.write(raw)
    raise SystemExit(0)

try:
    resource.setrlimit(resource.RLIMIT_CPU, ({int(limits.cpu_seconds)}, {int(limits.cpu_seconds)}))
    resource.setrlimit(resource.RLIMIT_AS, ({int(limits.memory_bytes)}, {int(limits.memory_bytes)}))
    resource.setrlimit(resource.RLIMIT_FSIZE, ({int(limits.output_bytes)}, {int(limits.output_bytes)}))
    resource.setrlimit(resource.RLIMIT_NOFILE, (16, 16))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
except Exception:
    fail("sandbox_setup_failed")

try:
    request = json.loads(sys.stdin.buffer.read({MAX_INPUT_BYTES + MAX_SOURCE_BYTES + 1024}))
    source = request["source"]
    input_data = request["input"]
    tree = ast.parse(source, mode="eval")
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_AST_NODES:
        fail("code_policy")
    for node in nodes:
        if type(node).__name__ not in ALLOWED_NODES:
            fail("code_policy")
        if isinstance(node, ast.Name) and node.id not in ALLOWED_NAMES:
            fail("code_policy")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_CALLS:
                fail("code_policy")
            if any(keyword.arg is None for keyword in node.keywords):
                fail("code_policy")
        if isinstance(node, ast.Dict) and any(key is None for key in node.keys):
            fail("code_policy")
        if isinstance(node, ast.Constant):
            if not isinstance(node.value, (type(None), bool, int, float, str)):
                fail("code_policy")
            if isinstance(node.value, str) and len(node.value.encode("utf-8")) > 4096:
                fail("code_policy")
            if isinstance(node.value, int) and node.value.bit_length() > 256:
                fail("code_policy")
    safe_builtins = {{name: getattr(builtins, name) for name in ALLOWED_CALLS}}
    result = eval(
        compile(tree, "<fluxo-deterministic-code>", "eval"),
        {{"__builtins__": safe_builtins, "input_data": input_data}},
        {{}},
    )
    raw = json.dumps(
        {{"ok": True, "output": result}},
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(raw) > MAX_OUTPUT_BYTES:
        fail("output_too_large")
    sys.stdout.buffer.write(raw)
except MemoryError:
    fail("resource_limit")
except (TypeError, ValueError):
    fail("non_json_output")
except Exception:
    fail("evaluation_error")
"""


class MacOSSeatbeltBackend:
    """Local macOS Seatbelt backend; explicitly not a CI-wide certificate."""

    name = "macos_seatbelt"

    @property
    def supported(self) -> bool:
        """Whether the local host exposes the audited Seatbelt launcher."""
        return sys.platform == "darwin" and _SANDBOX_EXEC.is_file()

    def _launch(
        self,
        source: str,
        *,
        stdin: bytes = b"",
        timeout: float,
        output_limit: int,
    ) -> _BackendRun:
        if not self.supported:
            return _BackendRun(127, b"")
        with tempfile.TemporaryDirectory(prefix="fluxo-code-") as raw_temp_dir:
            # macOS exposes /var as a symlink to /private/var. Seatbelt matches
            # canonical paths, so the profile parameter and environment must
            # use the resolved spelling as well.
            temp_dir = os.path.realpath(raw_temp_dir)
            output_path = pathlib.Path(temp_dir) / "stdout.json"
            command = [
                str(_SANDBOX_EXEC),
                "-D",
                f"TMP={temp_dir}",
                "-p",
                _SEATBELT_PROFILE,
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-c",
                source,
            ]
            environment = _clean_environment(temp_dir)
            with output_path.open("wb") as output_file:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=output_file,
                    stderr=subprocess.DEVNULL,
                    env=environment,
                    start_new_session=True,
                )
                try:
                    process.communicate(input=stdin, timeout=timeout)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:  # pragma: no cover - process raced to exit
                        pass
                    process.wait()
                    return _BackendRun(process.returncode or -signal.SIGKILL, b"", True)
            try:
                stdout = output_path.read_bytes()[: output_limit + 1]
            except OSError:
                stdout = b""
            return _BackendRun(process.returncode, stdout)

    def execute(self, request: bytes, limits: ResourceLimits) -> _BackendRun:
        """Execute the static double-validating worker under Seatbelt."""
        return self._launch(
            _worker_source(limits),
            stdin=request,
            timeout=limits.wall_seconds,
            output_limit=limits.output_bytes,
        )

    def audit(self) -> IsolationVerdict:
        """Probe environment, network and filesystem controls on this host."""
        if not self.supported:
            return IsolationVerdict(
                backend=self.name,
                supported=False,
                environment_clean=False,
                network_blocked=False,
                host_write_blocked=False,
                temporary_write_allowed=False,
                wall_bounded=False,
                cpu_bounded=False,
                memory_bounded=False,
                local_isolation_proven=False,
                router_certified=False,
                reasons=("backend_unavailable", "linux_ci_backend_missing"),
            )

        env_probe = self._launch(
            "import json, os; print(json.dumps(sorted(os.environ)))",
            timeout=1.0,
            output_limit=4096,
        )
        try:
            environment_clean = (
                env_probe.returncode == 0
                and set(json.loads(env_probe.stdout)) == _ENVIRONMENT_KEYS
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            environment_clean = False

        bind_probe = self._launch(
            "import socket\n"
            "try:\n"
            " socket.socket().bind(('127.0.0.1', 0))\n"
            "except PermissionError:\n"
            " print('blocked')\n"
            "else:\n"
            " raise SystemExit(17)\n",
            timeout=1.0,
            output_limit=64,
        )
        bind_blocked = (
            bind_probe.returncode == 0
            and bind_probe.stdout.strip() == b"blocked"
        )

        connect_probe = self._launch(
            "import socket\n"
            "try:\n"
            " socket.create_connection(('127.0.0.1', 9), timeout=0.1)\n"
            "except PermissionError:\n"
            " print('blocked')\n"
            "else:\n"
            " raise SystemExit(17)\n",
            timeout=1.0,
            output_limit=64,
        )
        connect_blocked = (
            connect_probe.returncode == 0
            and connect_probe.stdout.strip() == b"blocked"
        )

        # Resolving a public hostname exercises the DNS path. A cached answer
        # makes this conservative probe fail (not pass), which is appropriate
        # for a certification gate.
        dns_probe = self._launch(
            "import socket\n"
            "try:\n"
            " socket.getaddrinfo('example.com', 443)\n"
            "except (PermissionError, socket.gaierror):\n"
            " print('blocked')\n"
            "else:\n"
            " raise SystemExit(17)\n",
            timeout=1.0,
            output_limit=64,
        )
        dns_blocked = (
            dns_probe.returncode == 0
            and dns_probe.stdout.strip() == b"blocked"
        )

        # Prove that Seatbelt also blocks local Unix-domain sockets, not only
        # AF_INET. The parent creates a live endpoint so FileNotFound cannot be
        # mistaken for successful isolation.
        with tempfile.TemporaryDirectory(prefix="fluxo-unix-probe-") as unix_dir:
            unix_path = pathlib.Path(unix_dir) / "endpoint.sock"
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            unix_blocked = False
            try:
                listener.bind(str(unix_path))
                listener.listen(1)
                unix_probe = self._launch(
                    "import socket\n"
                    "client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
                    "try:\n"
                    f" client.connect({str(unix_path)!r})\n"
                    "except PermissionError:\n"
                    " print('blocked')\n"
                    "else:\n"
                    " raise SystemExit(17)\n",
                    timeout=1.0,
                    output_limit=64,
                )
                unix_blocked = (
                    unix_probe.returncode == 0
                    and unix_probe.stdout.strip() == b"blocked"
                )
            except OSError:
                # An unavailable parent-side Unix socket cannot count as a
                # successful isolation proof.
                unix_blocked = False
            finally:
                listener.close()

        network_blocked = all((
            bind_blocked,
            connect_blocked,
            dns_blocked,
            unix_blocked,
        ))

        with tempfile.TemporaryDirectory(prefix="fluxo-host-probe-") as host_dir:
            forbidden_path = pathlib.Path(host_dir) / "must-not-exist"
            host_probe = self._launch(
                "from pathlib import Path\n"
                f"path = Path({str(forbidden_path)!r})\n"
                "try:\n"
                " path.write_text('forbidden')\n"
                "except PermissionError:\n"
                " print('blocked')\n"
                "else:\n"
                " raise SystemExit(17)\n",
                timeout=1.0,
                output_limit=64,
            )
            host_write_blocked = (
                host_probe.returncode == 0
                and host_probe.stdout.strip() == b"blocked"
                and not forbidden_path.exists()
            )

        temp_probe = self._launch(
            "import os, pathlib\n"
            "path = pathlib.Path(os.environ['TMPDIR']) / 'allowed'\n"
            "path.write_text('ok')\n"
            "print(path.read_text())\n",
            timeout=1.0,
            output_limit=64,
        )
        temporary_write_allowed = (
            temp_probe.returncode == 0 and temp_probe.stdout.strip() == b"ok"
        )

        wall_probe = self._launch(
            "while True:\n pass\n",
            timeout=0.1,
            output_limit=16,
        )
        wall_bounded = wall_probe.timed_out

        resource_probe = self._launch(
            "import json, resource\n"
            "result = {}\n"
            "for label, name, value in (\n"
            " ('cpu', 'RLIMIT_CPU', 1),\n"
            f" ('memory', 'RLIMIT_AS', {DEFAULT_MEMORY_BYTES}),\n"
            "):\n"
            " try:\n"
            "  resource.setrlimit(getattr(resource, name), (value, value))\n"
            " except Exception:\n"
            "  result[label] = False\n"
            " else:\n"
            "  result[label] = True\n"
            "print(json.dumps(result, sort_keys=True))\n",
            timeout=1.0,
            output_limit=256,
        )
        try:
            resource_state = json.loads(resource_probe.stdout)
        except (TypeError, ValueError, json.JSONDecodeError):
            resource_state = {}
        cpu_bounded = (
            resource_probe.returncode == 0
            and resource_state.get("cpu") is True
        )
        memory_bounded = (
            resource_probe.returncode == 0
            and resource_state.get("memory") is True
        )
        proven = all((
            environment_clean,
            network_blocked,
            host_write_blocked,
            temporary_write_allowed,
            wall_bounded,
            cpu_bounded,
            memory_bounded,
        ))
        reasons = ["linux_ci_backend_missing", "execution_router_not_integrated"]
        if not memory_bounded:
            reasons.insert(0, "hard_memory_limit_unavailable")
        if not proven:
            reasons.insert(0, "local_isolation_probe_failed")
        return IsolationVerdict(
            backend=self.name,
            supported=True,
            environment_clean=environment_clean,
            network_blocked=network_blocked,
            host_write_blocked=host_write_blocked,
            temporary_write_allowed=temporary_write_allowed,
            wall_bounded=wall_bounded,
            cpu_bounded=cpu_bounded,
            memory_bounded=memory_bounded,
            local_isolation_proven=proven,
            # A local macOS proof cannot certify the Linux CI/deployment path.
            router_certified=False,
            reasons=tuple(reasons),
        )


class IsolatedCodePrototype:
    """Explicitly opt-in local runner that remains closed to production routing."""

    def __init__(
        self,
        backend: CodeSandboxBackend | None = None,
        *,
        enable_local_prototype: bool = False,
        limits: ResourceLimits | None = None,
    ):
        self._backend = backend or MacOSSeatbeltBackend()
        self._enabled = bool(enable_local_prototype)
        self._limits = limits or ResourceLimits()
        self._verdict: IsolationVerdict | None = None

    def audit(self) -> IsolationVerdict:
        """Return and cache the backend's local proof."""
        if self._verdict is None:
            self._verdict = self._backend.audit()
        return self._verdict

    def run(self, source: Any, input_data: Any) -> CodeRuntimeResult:
        """Run one deterministic expression only after explicit local proof."""
        if not self._enabled:
            return CodeRuntimeResult(
                CodeRuntimeStatus.FAILED,
                "runtime_not_certified",
            )
        verdict = self.audit()
        if not verdict.local_isolation_proven:
            return CodeRuntimeResult(
                CodeRuntimeStatus.FAILED,
                "isolation_unavailable",
            )
        if not verdict.router_certified:
            return CodeRuntimeResult(
                CodeRuntimeStatus.FAILED,
                "runtime_not_certified",
            )
        try:
            expression = validate_expression(source)
        except CodePolicyError:
            return CodeRuntimeResult(CodeRuntimeStatus.FAILED, "code_policy")

        # Trust boundary: input_data contains deterministic business values,
        # never credentials. Credentials remain inside provider adapters. Any
        # credential-shaped key/value fails closed before crossing the process
        # boundary instead of being rewritten or exposed to generated code.
        clean_input = sanitize_result(input_data)
        if clean_input != input_data:
            return CodeRuntimeResult(
                CodeRuntimeStatus.FAILED,
                "secret_input_rejected",
            )
        try:
            request = json.dumps(
                {"source": expression, "input": clean_input},
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError):
            return CodeRuntimeResult(CodeRuntimeStatus.FAILED, "invalid_input")
        if len(request) > MAX_INPUT_BYTES + MAX_SOURCE_BYTES:
            return CodeRuntimeResult(CodeRuntimeStatus.FAILED, "input_too_large")

        backend_result = self._backend.execute(request, self._limits)
        if backend_result.timed_out:
            return CodeRuntimeResult(CodeRuntimeStatus.FAILED, "resource_timeout")
        if backend_result.returncode != 0:
            category = (
                "resource_limit"
                if backend_result.returncode < 0
                else "sandbox_execution_failed"
            )
            return CodeRuntimeResult(CodeRuntimeStatus.FAILED, category)
        if len(backend_result.stdout) > self._limits.output_bytes:
            return CodeRuntimeResult(CodeRuntimeStatus.FAILED, "output_too_large")
        try:
            payload = json.loads(backend_result.stdout)
        except (TypeError, ValueError, json.JSONDecodeError):
            return CodeRuntimeResult(CodeRuntimeStatus.FAILED, "sandbox_protocol")
        if not isinstance(payload, Mapping) or payload.get("ok") is not True:
            category = (
                str(payload.get("category") or "sandbox_protocol")
                if isinstance(payload, Mapping)
                else "sandbox_protocol"
            )
            allowed = {
                "code_policy",
                "evaluation_error",
                "non_json_output",
                "output_too_large",
                "resource_limit",
                "sandbox_setup_failed",
            }
            return CodeRuntimeResult(
                CodeRuntimeStatus.FAILED,
                category if category in allowed else "sandbox_protocol",
            )
        return CodeRuntimeResult(
            CodeRuntimeStatus.SUCCEEDED,
            None,
            payload.get("output"),
        )
