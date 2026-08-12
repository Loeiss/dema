"""Fail-closed polyglot compute boundary for provider-neutral automations.

Programs consume one JSON value on stdin and must emit one JSON value on
stdout.  They never inherit customer credentials and the production backend
blocks all network traffic.  Python, JavaScript/TypeScript, Rust, Go, C, C++
and Java share the same contract; the planner chooses a language only from the
operator-certified image manifest, never from an unbounded model suggestion.

The local host is deliberately not an execution backend.  Production execution
uses a pre-built, versioned Modal Sandbox image with hard CPU/memory/time limits.
Until a private acceptance certificate proves that exact image, ``execute``
fails before any remote sandbox is created.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import os
import pathlib
import re
import stat
import time
from typing import Any, Mapping, Protocol

try:
    from .execution_router import sanitize_result
except ImportError:  # pragma: no cover - legacy flat imports
    from execution_router import sanitize_result


MAX_SOURCE_BYTES = 64 * 1024
MAX_INPUT_BYTES = 256 * 1024
MAX_OUTPUT_BYTES = 128 * 1024
CERTIFICATE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
_PINNED_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}:v[0-9]+(?:\.[0-9]+){0,2}$")
_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}$")
_SECRET_SOURCE_RE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|authorization)\s*[:=]|\b(?:sk-[A-Za-z0-9_-]{12,}|xox[baprs]-)"
)
_SENSITIVE_KEYS = {
    "apikey", "accesstoken", "refreshtoken", "clientsecret", "password",
    "authorization", "cookie", "privatekey", "credential", "secret",
}


class PolyglotPolicyError(ValueError):
    """Raised when code or data violates the isolated compute contract."""


class Language(str, Enum):
    """Languages available in the reviewed polyglot image."""

    PYTHON = "python"
    JAVASCRIPT = "javascript"
    TYPESCRIPT = "typescript"
    RUST = "rust"
    GO = "go"
    C = "c"
    CPP = "cpp"
    JAVA = "java"


# These are versions of Fluxo's language adapter ABI, not compiler marketing
# versions. Exact compiler binaries are pinned by the separately certified
# image. Changing an adapter or compiler requires a new ABI and image version.
REVIEWED_RUNTIMES: Mapping[Language, str] = {
    language: "1.0.0" for language in Language
}


@dataclass(frozen=True)
class ComputeLimits:
    """Hard upper bounds applied by the remote sandbox."""

    wall_seconds: int = 10
    cpu: float = 0.5
    memory_mib: int = 256
    output_bytes: int = MAX_OUTPUT_BYTES

    def __post_init__(self) -> None:
        if not 1 <= int(self.wall_seconds) <= 60:
            raise PolyglotPolicyError("wall_seconds hors limites")
        if not 0.125 <= float(self.cpu) <= 2.0:
            raise PolyglotPolicyError("cpu hors limites")
        if not 64 <= int(self.memory_mib) <= 1024:
            raise PolyglotPolicyError("memory_mib hors limites")
        if not 1024 <= int(self.output_bytes) <= MAX_OUTPUT_BYTES:
            raise PolyglotPolicyError("output_bytes hors limites")


def _json_bytes(value: Any, maximum: int, path: str) -> bytes:
    try:
        raw = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise PolyglotPolicyError(f"{path} doit être du JSON portable") from exc
    if len(raw) > maximum:
        raise PolyglotPolicyError(f"{path} dépasse la limite")
    return raw


def _contains_secret(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if normalized in _SENSITIVE_KEYS or any(
                normalized.endswith(part) for part in _SENSITIVE_KEYS
            ):
                return True
            if _contains_secret(item):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_secret(item) for item in value)
    elif isinstance(value, str):
        return bool(_SECRET_SOURCE_RE.search(value))
    return False


@dataclass(frozen=True)
class ComputeProgram:
    """One pure JSON transformation compiled for an exact runtime version."""

    language: Language
    runtime_version: str
    source: str = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        try:
            language = Language(self.language)
        except (TypeError, ValueError) as exc:
            raise PolyglotPolicyError("langage non supporté") from exc
        object.__setattr__(self, "language", language)
        version = str(self.runtime_version or "").strip()
        if not _VERSION_RE.fullmatch(version) or REVIEWED_RUNTIMES[language] != version:
            raise PolyglotPolicyError("version runtime non certifiée")
        object.__setattr__(self, "runtime_version", version)
        if not isinstance(self.source, str) or not self.source.strip():
            raise PolyglotPolicyError("source vide")
        source = self.source.strip()
        if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise PolyglotPolicyError("source trop longue")
        if "\x00" in source or _SECRET_SOURCE_RE.search(source):
            raise PolyglotPolicyError("secret ou donnée interdite dans le source")
        object.__setattr__(self, "source", source)


@dataclass(frozen=True)
class PolyglotCertificate:
    """Private acceptance proof for one exact, pre-built sandbox image."""

    image: str
    issued_at: int
    identity_unprivileged: bool
    network_blocked: bool
    memory_bounded: bool
    cpu_bounded: bool
    timeout_bounded: bool
    filesystem_ephemeral: bool
    languages: Mapping[str, str]

    @property
    def certified(self) -> bool:
        return (
            bool(_PINNED_IMAGE_RE.fullmatch(self.image))
            and 0 <= int(time.time()) - self.issued_at <= CERTIFICATE_MAX_AGE_SECONDS
            and all((self.identity_unprivileged, self.network_blocked,
                     self.memory_bounded, self.cpu_bounded,
                     self.timeout_bounded, self.filesystem_ephemeral))
            and dict(self.languages) == {key.value: value for key, value in REVIEWED_RUNTIMES.items()}
        )

    @classmethod
    def load(cls, path: pathlib.Path, image: str) -> "PolyglotCertificate | None":
        """Load a non-symlink, owner-private certificate matching the image."""
        try:
            if path.is_symlink() or not path.is_file():
                return None
            if stat.S_IMODE(path.stat().st_mode) & 0o077:
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
            certificate = cls(
                image=str(payload.get("image") or ""),
                issued_at=int(payload.get("issued_at") or 0),
                identity_unprivileged=payload.get("identity_unprivileged") is True,
                network_blocked=payload.get("network_blocked") is True,
                memory_bounded=payload.get("memory_bounded") is True,
                cpu_bounded=payload.get("cpu_bounded") is True,
                timeout_bounded=payload.get("timeout_bounded") is True,
                filesystem_ephemeral=payload.get("filesystem_ephemeral") is True,
                languages=dict(payload.get("languages") or {}),
            )
            return certificate if certificate.image == image and certificate.certified else None
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return None


@dataclass(frozen=True)
class BackendResult:
    """Internal backend response; raw output is never part of public metadata."""

    ok: bool
    output: Any = field(default=None, repr=False, compare=False)
    error_category: str | None = None


class PolyglotBackend(Protocol):
    """Injectable production sandbox boundary."""

    def certified(self) -> bool:
        """Whether an exact image currently has a valid acceptance proof."""

    def execute(self, program: ComputeProgram, input_json: bytes, limits: ComputeLimits) -> BackendResult:
        """Execute a pure JSON transformation in a remote hard sandbox."""


class ModalSandboxBackend:
    """Remote Modal Sandbox adapter with networking disabled by construction."""

    def __init__(self, *, env: Mapping[str, str] | None = None, root: pathlib.Path | None = None):
        self._env = dict(env or os.environ)
        self._root = pathlib.Path(root or pathlib.Path(__file__).parent.parent)
        self._image = str(self._env.get("FLUXO_MODAL_IMAGE") or "").strip()
        self._certificate_path = pathlib.Path(
            self._env.get("FLUXO_MODAL_CERTIFICATE")
            or self._root / "data" / "polyglot_runtime_certificate.json"
        )

    def certified(self) -> bool:
        if not _PINNED_IMAGE_RE.fullmatch(self._image):
            return False
        try:
            import modal
        except ImportError:
            return False
        has_environment_token = bool(
            self._env.get("MODAL_TOKEN_ID") and self._env.get("MODAL_TOKEN_SECRET")
        )
        environment = str(self._env.get("FLUXO_ENV") or "development").strip().lower()
        has_local_profile = False
        if environment != "production":
            try:
                config = modal.config.Config()
                has_local_profile = bool(config.get("token_id") and config.get("token_secret"))
            except Exception:
                has_local_profile = False
        if not (has_environment_token or has_local_profile):
            return False
        return PolyglotCertificate.load(self._certificate_path, self._image) is not None

    @staticmethod
    def _paths(language: Language) -> tuple[str, tuple[str, ...], tuple[str, ...] | None]:
        table = {
            Language.PYTHON: ("/tmp/main.py", ("python3", "/tmp/main.py"), None),
            Language.JAVASCRIPT: ("/tmp/main.js", ("node", "/tmp/main.js"), None),
            Language.TYPESCRIPT: (
                "/tmp/main.ts", ("node", "/tmp/main.js"),
                ("tsc", "--target", "ES2022", "--module", "commonjs", "--outDir", "/tmp", "/tmp/main.ts"),
            ),
            Language.RUST: ("/tmp/main.rs", ("/tmp/program",), ("rustc", "/tmp/main.rs", "-O", "-o", "/tmp/program")),
            Language.GO: ("/tmp/main.go", ("/tmp/program",), ("go", "build", "-o", "/tmp/program", "/tmp/main.go")),
            Language.C: ("/tmp/main.c", ("/tmp/program",), ("gcc", "-O2", "/tmp/main.c", "-o", "/tmp/program")),
            Language.CPP: ("/tmp/main.cpp", ("/tmp/program",), ("g++", "-O2", "/tmp/main.cpp", "-o", "/tmp/program")),
            Language.JAVA: ("/tmp/Main.java", ("java", "-cp", "/tmp", "Main"), ("javac", "-d", "/tmp", "/tmp/Main.java")),
        }
        return table[language]

    @staticmethod
    def _as_runner(command: tuple[str, ...]) -> tuple[str, ...]:
        """Drop root before every compiler or customer-code process."""
        return (
            "setpriv", "--reuid=10001", "--regid=10001", "--init-groups", "--",
            *command,
        )

    def execute(self, program: ComputeProgram, input_json: bytes, limits: ComputeLimits) -> BackendResult:
        if not self.certified():
            return BackendResult(False, error_category="runtime_not_certified")
        try:
            import modal

            app = modal.App.lookup("fluxo-polyglot-runtime", create_if_missing=False)
            image = modal.Image.from_name(self._image)
            sandbox = modal.Sandbox.create(
                *self._as_runner(("python3", "/opt/fluxo/polyglot_runner.py")),
                app=app,
                image=image,
                timeout=int(limits.wall_seconds) + 20,
                # Modal interprets a scalar as a request. A (request, limit)
                # tuple is required for an actual cgroup ceiling.
                cpu=(float(limits.cpu), float(limits.cpu)),
                memory=(int(limits.memory_mib), int(limits.memory_mib)),
                block_network=True,
                env={"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC"},
            )
            try:
                request = json.dumps({
                    "language": program.language.value,
                    "runtime_version": program.runtime_version,
                    "source": program.source,
                    "input": json.loads(input_json),
                    "wall_seconds": int(limits.wall_seconds),
                }, separators=(",", ":"))
                sandbox.stdin.write(request)
                sandbox.stdin.write_eof()
                sandbox.stdin.drain()
                raw = sandbox.stdout.read()
                sandbox.wait()
                response = json.loads(raw)
                if response.get("ok") is not True:
                    category = str(response.get("error_category") or "execution_error")
                    return BackendResult(False, error_category=category)
                return BackendResult(True, output=sanitize_result(response.get("output")))
            finally:
                sandbox.terminate(wait=True)
                sandbox.detach()
        except Exception:  # SDK/provider details may contain secrets; never surface them
            return BackendResult(False, error_category="sandbox_provider_error")


@dataclass(frozen=True)
class PolyglotResult:
    """Secret-free public result plus internal business output."""

    status: str
    error_category: str | None
    output: Any = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        value = self.output
        shape = (
            "null" if value is None else "boolean" if isinstance(value, bool)
            else "number" if isinstance(value, (int, float)) else "string"
            if isinstance(value, str) else "object" if isinstance(value, Mapping)
            else "array" if isinstance(value, (list, tuple)) else "opaque"
        )
        return {"status": self.status, "error_category": self.error_category, "shape": {"type": shape}}


class PolyglotRuntime:
    """Validate, meter and execute one network-free JSON transformation."""

    def __init__(self, backend: PolyglotBackend | None = None, *, limits: ComputeLimits | None = None):
        self._backend = backend or ModalSandboxBackend()
        self._limits = limits or ComputeLimits()

    def execute(self, program: ComputeProgram, input_data: Any) -> PolyglotResult:
        if not isinstance(program, ComputeProgram):
            return PolyglotResult("failed", "code_contract")
        if _contains_secret(input_data):
            return PolyglotResult("failed", "secret_input_rejected")
        try:
            raw = _json_bytes(input_data, MAX_INPUT_BYTES, "input")
        except PolyglotPolicyError:
            return PolyglotResult("failed", "input_contract")
        if not self._backend.certified():
            return PolyglotResult("failed", "runtime_not_certified")
        result = self._backend.execute(program, raw, self._limits)
        if not result.ok:
            return PolyglotResult("failed", result.error_category or "sandbox_error")
        return PolyglotResult("succeeded", None, sanitize_result(result.output))


class PolyglotExecutionProvider:
    """Adapter consumed by :class:`execution_router.ExecutionRouter`."""

    def __init__(self, runtime: PolyglotRuntime | None = None):
        self._runtime = runtime or PolyglotRuntime()

    def execute_code(
        self,
        workspace_id: str,
        runtime: str,
        runtime_version: str,
        source: str,
        inputs: Mapping[str, Any],
    ) -> Any:
        if not workspace_id:
            raise PolyglotPolicyError("workspace absent")
        program = ComputeProgram(Language(runtime), runtime_version, source)
        result = self._runtime.execute(program, dict(inputs))
        if result.status != "succeeded":
            raise PolyglotPolicyError(result.error_category or "sandbox_error")
        return result.output

    def effect_for_code(self, runtime: str, runtime_version: str) -> str | None:
        try:
            return "read" if REVIEWED_RUNTIMES[Language(runtime)] == runtime_version else None
        except (KeyError, TypeError, ValueError):
            return None


def source_digest(program: ComputeProgram) -> str:
    """Return an opaque digest suitable for telemetry; never log source code."""
    return hashlib.sha256(program.source.encode("utf-8")).hexdigest()
