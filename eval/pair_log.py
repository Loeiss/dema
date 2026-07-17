"""CAPTURE DE PAIRES cassé->réparé : le banc gratuit devient un dataset (à 0 € API).
Chaque réparation déterministe qui change le workflow écrit {avant, après, classe}.
Carburant d'un futur fine-tuning ; à récolter maintenant, exploiter plus tard."""
from __future__ import annotations

import json
import pathlib

STORE = pathlib.Path(__file__).parent.parent / "data" / "repair_pairs.jsonl"


def record(before: dict, after: dict, cls: str) -> None:
    try:
        if before == after:
            return
        STORE.parent.mkdir(exist_ok=True)
        with open(STORE, "a") as f:
            f.write(json.dumps({"cls": cls,
                                "before": before, "after": after},
                               ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass
