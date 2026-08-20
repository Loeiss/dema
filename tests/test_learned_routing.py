from __future__ import annotations

import json

from eval.learned_routing import LearnedRouter, observed_utility, train_learned_router


def _prompt(tier: str, index: int) -> tuple[str, list[str]]:
    if tier == "simple":
        return (
            f"Quand un webhook arrive, ajoute la demande {index} dans Google Sheets et envoie Gmail.",
            ["Webhook", "Google Sheets", "Gmail"],
        )
    if tier == "medium":
        return (
            f"Tous les matins {index}, lis Gmail, fais classer par IA, selon la priorité poste sur Slack et archive.",
            ["Gmail", "OpenAI", "Slack"],
        )
    return (
        f"Synchronisation bidirectionnelle {index} HubSpot Salesforce, croise Stripe, sans doublon ni boucle, "
        "si conflit validation humaine, journalise dans Sheets et envoie Slack.",
        ["HubSpot", "Salesforce", "Stripe", "Google Sheets", "Slack"],
    )


def _runs(cases: int = 120) -> list[dict]:
    rows = []
    routes = ("fast", "balanced", "frontier")
    for i in range(cases):
        tier = ("simple", "medium", "hard")[i % 3]
        prompt, tools = _prompt(tier, i)
        winner = {"simple": "fast", "medium": "balanced", "hard": "frontier"}[tier]
        for route in routes:
            success = route == winner
            # Adjacent routes occasionally work so utility still matters.
            if i % 13 == 0 and route == "balanced":
                success = True
            rows.append({
                "case_id": f"case-{i}",
                "timestamp": f"2026-08-{1 + i // 8:02d}T{i % 24:02d}:00:00Z",
                "prompt": prompt,
                "tools": tools,
                "route_key": route,
                "strategy": route,
                "model": {"fast": "small", "balanced": "mid", "frontier": "large"}[route],
                "max_repairs": {"fast": 1, "balanced": 2, "frontier": 3}[route],
                "client_ready_success": success,
                "client_ready_label_source": "independent_validator",
                "cost_eur": {"fast": 0.05, "balanced": 0.15, "frontier": 0.5}[route],
                "latency_seconds": {"fast": 5, "balanced": 12, "frontier": 30}[route],
                "domain": "synthetic",
            })
    return rows


def test_observed_utility_prefers_success_over_cheap_failure() -> None:
    success = {"client_ready_success": True, "client_ready_label_source": "independent_validator",
               "cost_eur": 5, "latency_seconds": 100}
    failure = {"client_ready_success": False, "client_ready_label_source": "independent_validator",
               "cost_eur": 0.001, "latency_seconds": 1}
    assert observed_utility(success) > observed_utility(failure)


def test_learned_router_beats_or_matches_heuristic_regret_and_serializes() -> None:
    router, report = train_learned_router(_runs())
    metrics = report["validation"]
    assert metrics["learned_best_route_accuracy"] >= 0.75
    assert metrics["learned_mean_regret"] <= metrics["heuristic_mean_regret"] + 1e-9
    restored = LearnedRouter.from_dict(json.loads(json.dumps(router.as_dict())))
    simple_prompt, simple_tools = _prompt("simple", 999)
    result = restored.recommend({"prompt": simple_prompt, "tools": simple_tools}, mode="shadow")
    assert result["shadow_route"] == "fast"
    assert result["active_route"] == result["heuristic_route"]


def test_active_mode_cannot_bypass_trust_gate() -> None:
    router, _ = train_learned_router(_runs(60))
    hard_prompt, hard_tools = _prompt("hard", 999)
    result = router.recommend({"prompt": hard_prompt, "tools": hard_tools}, mode="active")
    if not router.trusted_for_active:
        assert result["active_route"] == result["heuristic_route"]


def test_unproven_client_ready_boolean_cannot_unlock_active_router() -> None:
    rows = _runs(140)
    for row in rows:
        row.pop("client_ready_label_source", None)
        row["engine_success"] = bool(row.get("client_ready_success"))
    router, report = train_learned_router(rows)
    assert report["training_client_ready_comparable"] == 0
    assert router.trusted_for_active is False
