"""Customer-facing UI regressions for sessions, credits and managed OAuth."""

from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _read(name: str) -> str:
    return (ROOT / "site" / name).read_text(encoding="utf-8")


def test_shared_layout_uses_server_session_and_server_credit_ledger() -> None:
    layout = _read("layout.js")

    assert "/api/auth/me" in layout
    assert "/api/credits" in layout
    assert "r.status===401" in layout
    assert "fluxo_workspace" in layout
    assert "window.FluxoSession" in layout
    assert "'… crédits'" not in layout


def test_login_does_not_trust_stale_browser_identity() -> None:
    login = _read("connexion.html")

    assert "if(localStorage.fluxo_user){ location.replace('projets.html'); }" not in login
    assert "FluxoSession.ready" in login
    assert 'href="/api/auth/google/start"' in login
    assert "accounts.google.com/gsi/client" not in login
    assert "resp.credential" not in login


def test_profile_exposes_one_application_picker_not_provider_vaults() -> None:
    profile = _read("profil.html")

    assert "Applications connectées" in profile
    assert "integrationAppSearch" in profile
    assert "integrationAppSelect" in profile
    assert "integrationProviderSelect" not in profile
    assert "Google · connexion pilote" not in profile
    assert "data-s=\"platf\"" not in profile
    assert "Connecter votre n8n" not in profile
    assert "Connexion guidée" in profile
    assert "integrations/recommended" in profile
    assert "integrations/oauth-catalog" in profile
    assert "openGuidedIntegration" in profile
    assert "loadMoreGuidedOAuthApps" in profile
    assert "backGuidedIntegration" in profile
    assert "GUIDED_PAGES_KEY" in profile
    assert "GUIDED_CACHE_KEY" in profile
    assert "GUIDED_CACHE_MAX_AGE_MS" in profile
    assert "PROFILE_SECTION_KEY" in profile
    assert "aucune clé API n’est demandée ici" in profile
    assert "button.style.visibility='hidden'" in profile
    assert "guidedIntegrationSkipped.add(String(current.app||''));" not in profile


def test_automations_dashboard_hides_internal_runtime() -> None:
    projects = _read("projets.html")

    assert "Connecter mon n8n" not in projects
    assert "✓ n8n connecté" not in projects
    assert "Tourne sur&nbsp;<b>n8n</b>" not in projects
    assert "Gérée par Fluxo" in projects
    assert "Exécutée et surveillée par&nbsp;<b>Fluxo</b>" in projects
    assert "available.toLocaleString('fr-FR')+' crédits':'…'" not in projects


def test_studio_never_prompts_customer_for_runtime_credentials() -> None:
    studio = _read("app.html")

    assert 'id="n8nGate"' not in studio
    assert 'id="n8nUrl"' not in studio
    assert 'id="n8nKey"' not in studio
    assert "Depuis mon n8n" not in studio
    assert "L’installation gérée par Fluxo est momentanément indisponible" in studio


def test_managed_result_is_rendered_saved_and_reactivatable_without_n8n() -> None:
    studio = _read("app.html")
    projects = _read("projets.html")

    assert "function managedOperations(d)" in studio
    assert "function managedPreviewWorkflow(d)" in studio
    assert "function renderManagedConnectors(d)" in studio
    assert "function hydrateManagedResult(d)" in studio
    assert "api('automations/managed/detail'" in studio
    assert "Télécharger la définition Fluxo" in studio
    assert "automation_id:graphId, state:'active'" in studio
    assert "managed_graph_id:d.managed_graph_id" in studio
    assert "function runSteps(run)" in projects
    assert "runtime_plan" in projects
    assert "runtime:'fluxo-managed'" in projects


def test_creation_connects_apps_before_contextual_questions() -> None:
    studio = _read("app.html")

    assert "3. Connecter &amp; préciser" in studio
    assert 'id="intakeConnections"' in studio
    assert 'id="intakeQuestions" hidden' in studio
    assert "api('intake/preflight'" in studio
    assert "connectIntakeApp" in studio
    assert "loadClarificationQuestions" in studio
    assert "INTAKE_SCHEMA_VERSION=5" in studio
    assert "resources:(loadWizard()||{}).resources||[]" in studio
    assert studio.index("api('intake/preflight'") < studio.index("api('questions'")


def test_generated_dashboard_formats_values_without_html_injection() -> None:
    dashboard = _read("tableau.html")

    assert "table-scroll" in dashboard
    assert "grid-template-columns:repeat(12,minmax(0,1fr))" in dashboard
    assert "new Intl.DateTimeFormat('fr-FR'" in dashboard
    assert "new Intl.NumberFormat('fr-FR'" in dashboard
    assert "safeHttpUrl" in dashboard
    assert "['http:','https:'].includes(url.protocol)" in dashboard
    assert "link.rel='noopener noreferrer'" in dashboard
    assert "link.referrerPolicy='no-referrer'" in dashboard
    assert "td.append(cellContent(c,row[c.key]))" in dashboard
    assert "td.innerHTML" not in dashboard
