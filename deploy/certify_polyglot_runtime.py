"""Certify one exact Fluxo Modal image, then enable it locally.

The certificate contains no Modal identifier, secret, customer data or raw
provider output.  It is written only after the remote hard-boundary probes and
one execution through every reviewed language adapter have succeeded.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time
from typing import Any


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))

from polyglot_runtime import (  # noqa: E402
    ComputeLimits,
    ComputeProgram,
    Language,
    ModalSandboxBackend,
    REVIEWED_RUNTIMES,
)


SAMPLES: dict[Language, str] = {
    Language.PYTHON: "import json; print(json.dumps({'ok': True}))",
    Language.JAVASCRIPT: "console.log(JSON.stringify({ok: true}));",
    Language.TYPESCRIPT: "let s=''; process.stdin.on('data',(c:any)=>s+=c); process.stdin.on('end',()=>{JSON.parse(s); console.log(JSON.stringify({ok:true}));});",
    Language.RUST: 'fn main() { println!(r#"{{\"ok\":true}}"#); }',
    Language.GO: 'package main\nimport "fmt"\nfunc main(){fmt.Print("{\\\"ok\\\":true}")}',
    Language.C: '#include <stdio.h>\nint main(void){puts("{\\\"ok\\\":true}");return 0;}',
    Language.CPP: '#include <iostream>\nint main(){std::cout << "{\\\"ok\\\":true}";}',
    Language.JAVA: 'public class Main { public static void main(String[] a){System.out.print("{\\\"ok\\\":true}");}}',
}


def _private_atomic_json(path: pathlib.Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".polyglot-cert-", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        try:
            pathlib.Path(temporary).unlink()
        except FileNotFoundError:
            pass


def _run_protocol(modal: Any, app: Any, image: Any, request: dict[str, Any]) -> dict[str, Any]:
    sandbox = modal.Sandbox.create(
        *ModalSandboxBackend._as_runner(("python3", "/opt/fluxo/polyglot_runner.py")),
        app=app, image=image, timeout=25, cpu=(0.5, 0.5), memory=(256, 256),
        block_network=True,
    )
    try:
        sandbox.stdin.write(json.dumps(request, separators=(",", ":")))
        sandbox.stdin.write_eof()
        sandbox.stdin.drain()
        response = json.loads(sandbox.stdout.read())
        sandbox.wait()
        return response if isinstance(response, dict) else {}
    finally:
        try:
            sandbox.terminate(wait=False)
        finally:
            sandbox.detach()


def _boundary_probes(modal: Any, app: Any, image: Any) -> dict[str, bool]:
    response = _run_protocol(modal, app, image, {"probe": True})
    probe = response.get("probe") if response.get("ok") is True else {}
    _run_protocol(modal, app, image, {"write_marker": True})
    fresh = _run_protocol(modal, app, image, {"check_marker_absent": True})
    timeout_bounded = False
    sandbox = modal.Sandbox.create(
        *ModalSandboxBackend._as_runner(("sleep", "15")), app=app, image=image,
        timeout=10, cpu=(0.5, 0.5), memory=(256, 256), block_network=True,
    )
    try:
        try:
            sandbox.wait()
        except Exception:
            timeout_bounded = True
    finally:
        try:
            sandbox.terminate(wait=False)
        finally:
            sandbox.detach()
    return {
        "identity_unprivileged": probe.get("identity_unprivileged") is True,
        "network_blocked": probe.get("network_blocked") is True,
        "cpu_bounded": probe.get("cpu_bounded") is True,
        "memory_bounded": probe.get("memory_bounded") is True,
        "timeout_bounded": timeout_bounded,
        "filesystem_ephemeral": fresh.get("absent") is True,
    }


def main() -> int:
    image_name = str(os.environ.get("FLUXO_MODAL_IMAGE") or "").strip()
    if not image_name:
        raise SystemExit("FLUXO_MODAL_IMAGE absent")
    certificate_path = pathlib.Path(
        os.environ.get("FLUXO_MODAL_CERTIFICATE")
        or ROOT / "data" / "polyglot_runtime_certificate.json"
    )
    try:
        import modal
    except ImportError as exc:
        raise SystemExit("SDK Modal absent") from exc
    app = modal.App.lookup("fluxo-polyglot-runtime", create_if_missing=False)
    image = modal.Image.from_name(image_name)
    probes = _boundary_probes(modal, app, image)
    if not all(probes.values()):
        failed = ", ".join(sorted(key for key, value in probes.items() if not value))
        raise SystemExit(f"certification refusée : {failed}")

    payload = {
        "image": image_name,
        "issued_at": int(time.time()),
        "identity_unprivileged": True,
        "network_blocked": True,
        "memory_bounded": True,
        "cpu_bounded": True,
        "timeout_bounded": True,
        "filesystem_ephemeral": True,
        "languages": {language.value: version for language, version in REVIEWED_RUNTIMES.items()},
    }
    _private_atomic_json(certificate_path, payload)
    backend = ModalSandboxBackend(env={
        **os.environ,
        "FLUXO_MODAL_IMAGE": image_name,
        "FLUXO_MODAL_CERTIFICATE": str(certificate_path),
    }, root=ROOT)
    try:
        for language, source in SAMPLES.items():
            result = backend.execute(
                ComputeProgram(language, REVIEWED_RUNTIMES[language], source),
                b"{}", ComputeLimits(wall_seconds=20),
            )
            if not result.ok or result.output != {"ok": True}:
                category = result.error_category or "invalid_result"
                raise RuntimeError(f"adaptateur {language.value} non validé ({category})")
    except Exception as exc:
        certificate_path.unlink(missing_ok=True)
        raise SystemExit(f"certification refusée : {exc}") from exc
    print(f"Runtime certifié : {image_name} ({len(SAMPLES)} langages).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
