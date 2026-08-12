from __future__ import annotations

import pytest

from eval.browser_runtime import BrowserEvidence, evaluate_browser_need


def _evidence(**updates):
    values = dict(
        api_available=False, public_http_sufficient=False,
        customer_authorized=True, terms_reviewed=True,
        target_domain="portal.example.test", instruction="Lire le tableau autorisé",
    )
    values.update(updates)
    return BrowserEvidence(**values)


@pytest.mark.parametrize("updates,reason", [
    ({"api_available": True}, "api_preferred"),
    ({"public_http_sufficient": True}, "http_or_scraper_preferred"),
    ({"customer_authorized": False}, "authorization_required"),
    ({"instruction": "bypass CAPTCHA puis lire"}, "circumvention_forbidden"),
])
def test_browser_is_last_resort(updates, reason):
    decision = evaluate_browser_need(_evidence(**updates), env={})
    assert decision.eligible is False and decision.reason == reason


def test_browser_needs_credentials_and_target_certificate_even_when_eligible():
    eligible = evaluate_browser_need(_evidence(), env={})
    assert eligible.eligible is True and eligible.executable is False
    configured = evaluate_browser_need(
        _evidence(), env={"BROWSERBASE_API_KEY": "private", "BROWSERBASE_PROJECT_ID": "p"},
        certified_domains={"portal.example.test"},
    )
    assert configured.executable is True
