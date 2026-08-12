"""Build and publish the exact private Modal image used by Fluxo.

This operator command never prints Modal tokens.  Publishing an image does not
authorize customer code: the server additionally requires a private acceptance
certificate for the exact same image tag.
"""
from __future__ import annotations

import os
import pathlib
import re


IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}:v[0-9]+(?:\.[0-9]+){0,2}$")
HERE = pathlib.Path(__file__).resolve().parent


def main() -> int:
    image_name = str(os.environ.get("FLUXO_MODAL_IMAGE") or "").strip()
    if not IMAGE_RE.fullmatch(image_name):
        raise SystemExit("FLUXO_MODAL_IMAGE doit être un tag exact, ex. fluxo-polyglot:v5")
    try:
        import modal
    except ImportError as exc:
        raise SystemExit(
            "Installez deploy/requirements-polyglot.txt dans un environnement privé"
        ) from exc
    has_environment_token = bool(
        os.environ.get("MODAL_TOKEN_ID") and os.environ.get("MODAL_TOKEN_SECRET")
    )
    try:
        config = modal.config.Config()
        has_local_profile = bool(config.get("token_id") and config.get("token_secret"))
    except Exception:
        has_local_profile = False
    if not (has_environment_token or has_local_profile):
        raise SystemExit("authentification Modal absente ; lancez `modal token new --verify`")
    certificate = pathlib.Path(
        os.environ.get("FLUXO_MODAL_CERTIFICATE")
        or HERE.parent / "data" / "polyglot_runtime_certificate.json"
    )
    certificate.unlink(missing_ok=True)
    app = modal.App.lookup("fluxo-polyglot-runtime", create_if_missing=True)
    image = modal.Image.from_dockerfile(
        HERE / "Dockerfile.polyglot", context_dir=HERE.parent, add_python="3.12",
    )
    with modal.enable_output():
        image.build(app=app).publish(image_name)
    print(f"Image publiée : {image_name}. Elle reste bloquée jusqu'à certification.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
