"""Policy gate for the exceptional browser-agent runtime.

Browser automation is a last resort, not a default alternative to an API.  A
step is eligible only when API/native/HTTP paths have been documented as
insufficient, the customer explicitly authorized the target, and no CAPTCHA,
anti-bot bypass, payment or access-control circumvention is requested.

The production adapter remains closed until Browserbase credentials and a
separate target-specific certificate exist.  This module therefore improves
planning today without silently launching a browser.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
from typing import Mapping


_FORBIDDEN = re.compile(
    r"(?i)captcha|anti[- ]?bot|bypass|contourn|paywall|2fa|mfa|mot de passe|password|"
    r"credential|cookie|session token|access control"
)


@dataclass(frozen=True)
class BrowserEvidence:
    """Server-reviewed evidence required before browser planning."""

    api_available: bool
    public_http_sufficient: bool
    customer_authorized: bool
    terms_reviewed: bool
    target_domain: str
    instruction: str


@dataclass(frozen=True)
class BrowserDecision:
    eligible: bool
    reason: str
    configured: bool
    certified: bool

    @property
    def executable(self) -> bool:
        return self.eligible and self.configured and self.certified

    def to_dict(self) -> dict[str, object]:
        return {
            "eligible": self.eligible, "reason": self.reason,
            "configured": self.configured, "certified": self.certified,
            "executable": self.executable,
        }


def evaluate_browser_need(
    evidence: BrowserEvidence,
    *,
    env: Mapping[str, str] | None = None,
    certified_domains: set[str] | frozenset[str] = frozenset(),
) -> BrowserDecision:
    """Return a fail-closed browser decision without visiting the target."""
    values = dict(os.environ if env is None else env)
    domain = str(evidence.target_domain or "").strip().lower().rstrip(".")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", domain):
        return BrowserDecision(False, "invalid_target", False, False)
    configured = bool(values.get("BROWSERBASE_API_KEY") and values.get("BROWSERBASE_PROJECT_ID"))
    certified = domain in {item.lower().rstrip(".") for item in certified_domains}
    if evidence.api_available:
        return BrowserDecision(False, "api_preferred", configured, certified)
    if evidence.public_http_sufficient:
        return BrowserDecision(False, "http_or_scraper_preferred", configured, certified)
    if not evidence.customer_authorized or not evidence.terms_reviewed:
        return BrowserDecision(False, "authorization_required", configured, certified)
    if _FORBIDDEN.search(evidence.instruction):
        return BrowserDecision(False, "circumvention_forbidden", configured, certified)
    return BrowserDecision(True, "browser_last_resort", configured, certified)
