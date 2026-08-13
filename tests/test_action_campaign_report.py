from __future__ import annotations

import pytest

from eval.action_campaign_report import (
    ActionCampaignReportError,
    summarize_connection_plan,
)


def _report():
    return {
        "schema_version": 2,
        "execution_authority": "none_candidate_selection_only",
        "evaluation_role": "authored_development_benchmark",
        "summary": {"cases": 2, "capabilities_valid": 1, "provider_usd": 0.001234},
        "results": [
            {"selected_actions": [
                {"app": "slack", "action": "SLACK_LIST", "effect": "read"},
                {"app": "slack", "action": "SLACK_SEND", "effect": "write"},
            ]},
            {"selected_actions": [
                {"app": "notion", "action": "NOTION_SEARCH", "effect": "read"},
            ]},
        ],
    }


def test_report_aggregates_connections_and_effects_without_case_values() -> None:
    report = _report()
    report["results"][0]["prompt"] = "private prompt must not escape"

    result = summarize_connection_plan(report, connected_apps=("Slack",))

    assert result["capability_valid_rate"] == 0.5
    assert result["provider_usd"] == 0.001234
    assert result["applications"] == [
        {"app": "slack", "selections": 2, "read": 1, "write": 1,
         "destructive": 0, "unknown": 0, "connected": True, "needs_oauth": False},
        {"app": "notion", "selections": 1, "read": 1, "write": 0,
         "destructive": 0, "unknown": 0, "connected": False, "needs_oauth": True},
    ]
    assert "private prompt" not in repr(result)


@pytest.mark.parametrize("mutation", [
    lambda row: row.update(schema_version=1),
    lambda row: row.update(execution_authority="execute"),
    lambda row: row["results"][0]["selected_actions"][0].update(effect="maybe"),
])
def test_report_fails_closed_on_untrusted_campaign_shapes(mutation) -> None:
    report = _report()
    mutation(report)
    with pytest.raises(ActionCampaignReportError):
        summarize_connection_plan(report)
