"""Strict logical planner boundary for certified managed automations.

An LLM may select portable operations and provide business values. It never
chooses a provider action, a version, an account reference or an effect. Those
authorities come exclusively from the reviewed server-side catalog.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Mapping

try:
    from .automation_ir import AutomationTrigger, Effect, TriggerKind
    from .managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
    from .runtime_orchestrator import LogicalAutomation, LogicalStep
    from .runtime_selector import TaskKind
    from .fluxo_primitives import PRIMITIVES, validate_primitive
    from .managed_trigger_catalog import ManagedTriggerCatalog, ManagedTriggerError
    from .mini_software import MiniSoftwareError, MiniSoftwareSpec
except ImportError:  # pragma: no cover
    from automation_ir import AutomationTrigger, Effect, TriggerKind
    from managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
    from runtime_orchestrator import LogicalAutomation, LogicalStep
    from runtime_selector import TaskKind
    from fluxo_primitives import PRIMITIVES, validate_primitive
    from managed_trigger_catalog import ManagedTriggerCatalog, ManagedTriggerError
    from mini_software import MiniSoftwareError, MiniSoftwareSpec


class ManagedPlannerError(ValueError):
    """Raised when a generated logical plan crosses the trust boundary."""


def parse_missing_values(payload: Mapping[str, Any]) -> tuple[dict[str, str], ...]:
    """Validate open client questions emitted instead of an invented value."""
    if not isinstance(payload, Mapping) or payload.get("applicable") is not False:
        raise ManagedPlannerError("valeurs manquantes invalides")
    rows = payload.get("missing_values")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
        raise ManagedPlannerError("valeurs manquantes invalides")
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping) or set(row) != {"key", "question"}:
            raise ManagedPlannerError("question métier invalide")
        key = str(row.get("key") or "").strip()
        question = str(row.get("question") or "").strip()
        if (not key or len(key) > 100 or not key.replace("_", "").isalnum()
                or key in seen or not question or len(question) > 240):
            raise ManagedPlannerError("question métier invalide")
        seen.add(key)
        result.append({"key": key, "question": question})
    return tuple(result)


@dataclass(frozen=True)
class ManagedLogicalPlan:
    name: str
    logical: LogicalAutomation
    trigger: AutomationTrigger
    mini_software: MiniSoftwareSpec | None = None


def planner_prompt(request: str, answers: str, catalog: ManagedActionCatalog,
                   provider: str, *, polyglot_runtimes: Mapping[str, str] | None = None,
                   candidate_actions: list[Mapping[str, Any]] | None = None,
                   validated_operations: list[str] | None = None,
                   validated_internal_capabilities: list[str] | None = None) -> str:
    """Describe only the reviewed portable operations to the planning model."""
    validated = tuple(dict.fromkeys(str(value) for value in (validated_operations or ())))
    available = {contract.operation for contract in catalog.contracts(provider)}
    if validated and not set(validated) <= available:
        raise ManagedPlannerError("capacité validée absente du catalogue")
    runtimes = dict(polyglot_runtimes or {})
    validated_internal = tuple(dict.fromkeys(
        str(value) for value in (validated_internal_capabilities or ())
    ))
    if (set(validated_internal) - {"compute.transform"}
            or (validated_internal and not runtimes)):
        raise ManagedPlannerError("capacité interne validée indisponible")
    operations = []
    for contract in catalog.contracts(provider):
        # The capability stage has already selected the exact external tools.
        # Re-sending the whole manifest makes the graph model reconsider that
        # decision and measurably increases invented or substituted operations.
        if (validated or validated_internal) and contract.operation not in validated:
            continue
        operations.append({
            "operation": contract.operation,
            "application": contract.app,
            "effect": contract.effect.value,
            "allowed_inputs": sorted(contract.allowed_inputs),
            "required_inputs": sorted(contract.required_inputs),
            "required_any_of": [sorted(group) for group in contract.required_any_of],
            "delivery": contract.write_delivery_semantics,
            # This is metadata-only (shape and field names), never a prior
            # customer response. It tells the planner what a certified read can
            # genuinely feed into later business steps.
            "read_semantics": contract.semantic_contract,
        })
    triggers = [{
        "operation": contract.operation,
        "application": contract.app,
        "provider": contract.provider,
        "allowed_config": sorted(contract.allowed_config),
        "required_config": sorted(contract.required_config),
    } for contract in ManagedTriggerCatalog().contracts()]
    return (
        "Tu planifies une automatisation Fluxo avec un catalogue FERME. Retourne "
        "uniquement un JSON brut. Si une valeur propre au client manque, ne l'invente "
        "jamais et retourne {\"applicable\":false,\"candidate_actions\":[],"
        "\"missing_values\":[{\"key\":\"identifiant_stable\","
        "\"question\":\"Question ouverte en français\"}]}. "
        "Une valeur optionnelle absente ne justifie jamais applicable=false lorsque "
        "l'opération autorisée peut satisfaire la demande sans cette valeur. "
        "Si toutes les étapes nécessaires ne peuvent pas être réalisées avec les "
        "opérations autorisées, retourne "
        "{\"applicable\":false,\"candidate_actions\":[\"candidate_id exact\"],"
        "\"missing_values\":[]}. "
        "candidate_actions doit contenir uniquement les actions CANDIDATES strictement "
        "nécessaires à la demande, jamais une alternative approximative. Ces actions "
        "seront seulement proposées à la certification et ne seront pas exécutées. "
        "S'il n'existe aucun candidat exact, retourne candidate_actions vide. Les questions "
        "sont toujours ouvertes, sans options et sans « je préciserai plus tard ». Sinon retourne: "
        "{\"applicable\":true,\"name\":\"...\",\"trigger\":{\"kind\":\"schedule\","
        "\"config\":{\"interval_seconds\":1800}},\"steps\":[{\"step_id\":\"s1\","
        "\"operation\":\"...\",\"inputs\":{},\"depends_on\":[]}],"
        "\"mini_software\":null} . "
        "Un tableau, une feuille, un classeur ou un suivi explicitement demandé dans "
        "Google Sheets, Airtable, Notion ou une autre application externe n'est PAS "
        "un mini-logiciel Fluxo: utilise seulement les opérations de cette application "
        "et ne crée pas data.project_table. Si et seulement si le client demande "
        "explicitement un tableau de bord Fluxo, une interface Fluxo ou un mini-logiciel "
        "interne de consultation, ajoute d'abord une étape control "
        "operation=data.project_table alimentée par "
        "la liste source. Ses inputs sont items, columns=[{key,path,type}] et max_rows. "
        "Chaque key de colonne est un identifiant snake_case en minuscules (par exemple "
        "mime_type ou created_time) ; path conserve exactement la casse du champ source "
        "fourni par l'API (par exemple [\"mimeType\"]). "
        "Pour filtrer une liste déjà lue sans nouvelle API, utilise operation=data.filter "
        "avec inputs={\"items\":référence,\"conditions\":[{\"path\":[\"champ\"],"
        "\"operator\":\"equals\",\"value\":valeur}],\"combinator\":\"and\","
        "\"max_items\":1000}. Les seuls opérateurs sont equals, not_equals, in, exists, "
        "lt, lte, gt et gte ; aucun regex, code ou expression. "
        "exists accepte value=true pour exiger la présence du champ ou value=false "
        "pour exiger son absence. "
        "path est toujours un tableau JSON de segments, par exemple "
        "[\"properties\",\"email\"], jamais une chaîne avec des points. "
        "Pour supprimer les doublons d'une liste déjà lue, utilise toujours "
        "operation=data.deduplicate avec inputs={\"items\":référence,"
        "\"key_paths\":[[\"email\"]],\"keep\":\"first\","
        "\"normalize\":\"casefold_trim\",\"max_items\":1000}. "
        "key_paths contient une à cinq clés métier scalaires; normalize vaut exact "
        "ou casefold_trim (uniquement pour des clés texte). N'utilise pas de code "
        "libre pour un simple dédoublonnage. "
        "Une date glissante ne doit JAMAIS devenir une année ou une date littérale. "
        "Pour « cette année », « aujourd'hui », « maintenant », le début de l'année, "
        "le début du mois ou N jours auparavant, utilise respectivement une valeur "
        "{\"$time\":{\"op\":\"current_year|today|now_iso|start_of_year|"
        "start_of_month|days_ago\",\"timezone\":\"Europe/Paris\",\"days\":N}}. "
        "Le champ days est présent uniquement pour days_ago. Une année explicitement "
        "historique demandée par le client reste au contraire une valeur fixe. Pour un "
        "tableau glissant, nomme la colonne « Année » ou « Date », jamais « 2025 ». "
        "Chaque table de mini_software doit référencer cette étape de projection avec "
        "source_path=[\"rows\"] et reprendre exactement ses clés et types. "
        "mini_software peut contenir uniquement {\"name\":\"...\",\"tables\":[{"
        "\"table_id\":\"...\",\"label\":\"...\",\"source_step\":\"s1\","
        "\"source_path\":[\"rows\"],\"primary_key\":\"id\",\"columns\":[{"
        "\"key\":\"id\",\"label\":\"Identifiant\",\"type\":\"string\"}]}],"
        "\"views\":[{\"view_id\":\"suivi\",\"label\":\"Suivi\","
        "\"type\":\"table\",\"table_id\":\"...\",\"fields\":[\"id\"]}]}. "
        "Types de colonne: string, number, boolean, datetime. Types de vue: table, "
        "metric, bar_chart, line_chart; une vue non-table exige aggregation parmi "
        "count, sum, average, minimum, maximum. N'ajoute jamais HTML, SQL, script, "
        "URL, route, secret ou expression dans ce manifeste. Sinon utilise null. "
        "Pour une demande réactive, utilise plutôt trigger.kind=event et exactement "
        "{\"provider\":\"composio\",\"operation\":\"...\",\"config\":{}} "
        "avec un déclencheur de la liste fermée. Si l'application demandée ne possède "
        "aucun déclencheur autorisé mais qu'une opération de lecture exacte permet de "
        "détecter les nouveaux éléments, utilise un schedule de polling et cette lecture; "
        "ne remplace jamais l'application et n'invente jamais un événement provider. "
        "Champs optionnels d'une étape: condition, foreach, idempotency_key. "
        "Les références de données utilisent seulement "
        "{\"$ref\":{\"step\":\"s1\",\"path\":[\"champ\"]}}. "
        "Toute écriture alimentée par une recherche doit avoir une condition qui "
        "la saute lorsque le total vaut 0 ou que la liste est vide. "
        "N'invente aucune opération, aucun compte, provider, action, version, secret "
        "ou credential. Une écriture doit avoir une idempotency_key métier stable. "
        "Si et seulement si une transformation pure est nécessaire et que RUNTIMES "
        "n'est pas vide, utilise operation=compute.transform, kind=code, runtime et "
        "runtime_version exactement fournis, plus source. Le programme lit un JSON "
        "sur stdin, écrit un seul JSON sur stdout, sans réseau, fichier, secret ni "
        "effet externe. Préfère Python/JS/TS; Rust/Go/C/C++/Java uniquement pour un "
        "calcul réellement intensif.\n\n"
        f"OPÉRATIONS AUTORISÉES:\n{json.dumps(operations, ensure_ascii=False)}\n\n"
        f"DÉCLENCHEURS AUTORISÉS:\n{json.dumps(triggers, ensure_ascii=False)}\n\n"
        f"CAPACITÉS REQUISES DÉJÀ VALIDÉES:\n{json.dumps(list(validated), ensure_ascii=False)}\n"
        f"CAPACITÉS INTERNES REQUISES DÉJÀ VALIDÉES:\n"
        f"{json.dumps(list(validated_internal), ensure_ascii=False)}\n"
        "Si l'une de ces listes n'est pas vide, les capacités correspondantes de la demande sont "
        "déjà couvertes: construis le plan avec ces opérations et ne retourne "
        "applicable=false que si une valeur métier indispensable manque réellement.\n\n"
        f"ACTIONS CANDIDATES NON EXÉCUTABLES:\n{json.dumps(list(candidate_actions or ()), ensure_ascii=False)}\n\n"
        f"PRIMITIVES FLUXO GRATUITES:\n{json.dumps(sorted(PRIMITIVES), ensure_ascii=False)}\n\n"
        f"RUNTIMES POLYGLOTTES CERTIFIÉS:\n{json.dumps(runtimes, ensure_ascii=False)}\n\n"
        f"DEMANDE:\n{str(request)[:5000]}\n\nRÉPONSES CLIENT:\n{str(answers)[:5000]}"
    )


def parse_logical_plan(payload: Mapping[str, Any], catalog: ManagedActionCatalog,
                       provider: str, *, build_id: str,
                       polyglot_runtimes: Mapping[str, str] | None = None) -> ManagedLogicalPlan | None:
    """Turn untrusted planner JSON into a catalog-certified logical graph."""
    if not isinstance(payload, Mapping):
        raise ManagedPlannerError("plan managé invalide")
    if payload.get("applicable") is not True:
        if set(payload) - {"applicable", "candidate_actions", "missing_values"}:
            raise ManagedPlannerError("plan managé invalide")
        return None
    if set(payload) - {"applicable", "name", "trigger", "steps", "mini_software"}:
        raise ManagedPlannerError("plan managé invalide")
    name = str(payload.get("name") or "").strip()
    if not name or len(name) > 160:
        raise ManagedPlannerError("nom managé invalide")
    try:
        trigger = AutomationTrigger.from_dict(payload.get("trigger") or {})
    except (TypeError, ValueError) as exc:
        raise ManagedPlannerError("déclencheur managé invalide") from exc
    if trigger.kind not in {TriggerKind.SCHEDULE, TriggerKind.EVENT}:
        raise ManagedPlannerError("déclencheur managé non durable")
    if trigger.kind is TriggerKind.EVENT:
        try:
            event_contract = ManagedTriggerCatalog().require_operation(
                str(trigger.config.get("operation") or "")
            )
            if trigger.config.get("provider") != event_contract.provider:
                raise ManagedTriggerError("provider de déclencheur non certifié")
            event_contract.validate_config(trigger.config.get("config") or {})
        except ManagedTriggerError as exc:
            raise ManagedPlannerError("déclencheur hors catalogue certifié") from exc
    rows = payload.get("steps")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30:
        raise ManagedPlannerError("étapes managées invalides")
    steps = []
    allowed = {"step_id", "operation", "inputs", "depends_on", "condition",
               "foreach", "idempotency_key", "kind", "runtime",
               "runtime_version", "source"}
    for row in rows:
        if not isinstance(row, Mapping) or set(row) - allowed:
            raise ManagedPlannerError("étape managée invalide")
        try:
            if str(row.get("operation") or "") in PRIMITIVES:
                if any(row.get(field) is not None for field in (
                    "kind", "runtime", "runtime_version", "source",
                )):
                    raise ManagedPlannerError("champs runtime sur une primitive")
                steps.append(LogicalStep(
                    step_id=row.get("step_id"), kind=TaskKind.CONTROL,
                    effect=Effect.READ, operation=str(row.get("operation")),
                    inputs=validate_primitive(
                        str(row.get("operation")), row.get("inputs") or {},
                    ),
                    depends_on=tuple(row.get("depends_on") or ()),
                    condition=row.get("condition"), foreach=row.get("foreach"),
                ))
                continue
            if row.get("operation") == "compute.transform":
                runtimes = dict(polyglot_runtimes or {})
                runtime = str(row.get("runtime") or "")
                version = str(row.get("runtime_version") or "")
                if row.get("kind") != "code" or runtimes.get(runtime) != version:
                    raise ManagedPlannerError("runtime polyglotte non certifié")
                steps.append(LogicalStep(
                    step_id=row.get("step_id"), kind=TaskKind.CODE,
                    effect=Effect.READ,
                    operation="compute.transform", inputs=row.get("inputs") or {},
                    depends_on=tuple(row.get("depends_on") or ()),
                    condition=row.get("condition"), foreach=row.get("foreach"),
                    runtime=runtime, runtime_version=version, source=row.get("source"),
                ))
                continue
            if any(row.get(field) is not None for field in (
                "kind", "runtime", "runtime_version", "source",
            )):
                raise ManagedPlannerError("champs runtime sur une intégration")
            contract = catalog.require_operation(provider, str(row.get("operation") or ""))
            inputs = contract.validate_inputs(row.get("inputs") or {})
            steps.append(LogicalStep(
                step_id=row.get("step_id"), kind=TaskKind.INTEGRATION_ACTION,
                effect=contract.effect, operation=contract.operation,
                service=contract.app, inputs=inputs,
                depends_on=tuple(row.get("depends_on") or ()),
                component_key=contract.component_key,
                component_version=contract.component_version,
                condition=row.get("condition"), foreach=row.get("foreach"),
                idempotency_key=row.get("idempotency_key"),
            ))
        except (ManagedCatalogError, TypeError, ValueError) as exc:
            raise ManagedPlannerError("étape hors catalogue certifié") from exc
    try:
        logical = LogicalAutomation(build_id=build_id, steps=tuple(steps))
    except ValueError as exc:
        raise ManagedPlannerError("graphe logique invalide") from exc
    mini_software = None
    raw_mini_software = payload.get("mini_software")
    if raw_mini_software is not None:
        try:
            mini_software = MiniSoftwareSpec.from_dict(raw_mini_software)
        except (MiniSoftwareError, TypeError, ValueError) as exc:
            raise ManagedPlannerError("mini-logiciel hors schéma fermé") from exc
    return ManagedLogicalPlan(
        name=name, logical=logical, trigger=trigger,
        mini_software=mini_software,
    )
