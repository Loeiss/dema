from __future__ import annotations

import ast
import pathlib


ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_publisher_requires_pinned_image_and_never_embeds_tokens():
    source = (ROOT / "deploy" / "publish_polyglot_image.py").read_text(encoding="utf-8")
    ast.parse(source)
    assert "MODAL_TOKEN_ID" in source and "MODAL_TOKEN_SECRET" in source
    assert "modal.config.Config" in source
    assert 'add_python="3.12"' in source
    assert "certificate.unlink(missing_ok=True)" in source
    assert "print(os.environ" not in source
    requirements = (ROOT / "deploy" / "requirements-polyglot.txt").read_text()
    assert requirements.strip().endswith("modal==1.5.3")
