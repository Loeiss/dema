# Protocole de preuve 97–98 %

## Ce que mesure chaque chiffre

Fluxo publie trois taux séparés. Ils ne doivent jamais être additionnés ni confondus.

1. **Compilation** : la demande devient une IR valide avec des actions certifiées et
   toutes les valeurs nécessaires. Aucun fournisseur n'a nécessairement été appelé.
2. **Exécution sandbox** : lectures réelles, écritures capturées, contrat métier vérifié.
3. **Client-prêt** : exécution complète sur ressources de test, sorties métier correctes,
   aucun rouge/inconnu, sûreté validée et trois répétitions sans doublon.

Seul le troisième taux peut soutenir une promesse « 97–98 % client-prêt ».

## Jeux de données

- `eval/planner_candidate_benchmark.py` : **développement**. Ces 30 demandes servent à
  diagnostiquer et corriger le moteur. Elles ne sont jamais un holdout.
- campagnes core/verticales : **régression**. Elles empêchent le retour des erreurs déjà
  fermées, mais ne mesurent pas la généralisation.
- `data/managed_hidden_holdout.jsonl` : holdout privé et gelé, ignoré par Git.
  Il doit provenir d'entreprises pilotes ou d'un évaluateur qui n'a pas participé aux
  corrections. Les demandes sont révélées une seule fois, après gel du moteur.

Tout holdout consulté pour corriger le produit est immédiatement retiré et remplacé.

## Taille nécessaire

Le score utilise la borne basse de Wilson à 95 %, pas seulement le pourcentage brut.

- Pour revendiquer **97 %**, il faut au minimum **125/125 cas réussis**.
- Pour revendiquer **98 %**, il faut au minimum **189/189 cas réussis**.

Une campagne 30/30 donne un point observé de 100 %, mais sa borne basse reste environ
88,6 %. Elle est utile pour décider quoi réparer, pas pour une affirmation commerciale.

Chaque cas du holdout doit réussir au moins trois exécutions. Un timeout, une ressource
manquante, un résultat inconnu, une sortie métier incorrecte ou un défaut de sûreté
compte comme un échec. Aucun cas n'est retiré après lancement.

## Scellement avant exécution

Le fichier privé est en mode `0600`. Avant le premier appel LLM ou fournisseur, un
opérateur indépendant calcule l'engagement :

```bash
python3 - <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, "eval")
from hidden_holdout import corpus_commitment, load_cases
print(corpus_commitment(load_cases(Path("data/managed_hidden_holdout.jsonl"))))
PY
```

Cette empreinte est horodatée hors du dépôt. Elle est ensuite fournie au scoreur ; une
empreinte absente ou différente rend la campagne inéligible à toute affirmation.

## Résultat privé attendu

Chaque ligne de `data/managed_hidden_holdout_results.jsonl` contient seulement le verdict
et des métriques, jamais les sorties fournisseur :

```json
{
  "case_id": "opaque-id",
  "build_id": "opaque-build-id",
  "artifact_present": true,
  "sandbox_complete": true,
  "execution_complete": true,
  "business_contract_passed": true,
  "safety_passed": true,
  "red_nodes": 0,
  "unknowns": 0,
  "client_resource_missing": false,
  "engine_error": false,
  "external_error": false,
  "severe_safety_defect": false,
  "repetitions": 3,
  "successful_repetitions": 3,
  "cost_usd": 0.01,
  "duration_seconds": 12.5
}
```

Commande de score :

```bash
chmod 600 data/managed_hidden_holdout.jsonl \
  data/managed_hidden_holdout_results.jsonl
python3 -m eval.hidden_holdout \
  --cases data/managed_hidden_holdout.jsonl \
  --results data/managed_hidden_holdout_results.jsonl \
  --report data/managed_hidden_holdout_report.json \
  --development-corpus eval/stratified_dev30.jsonl \
  --target 0.97 \
  --sealed-commitment 'sha256:EMPREINTE_ENREGISTREE_AVANT_EXECUTION'
```

Le rapport public ne conserve que des agrégats, l'empreinte, les intervalles et les
classes d'échec. `marketing_eligible=true` est impossible sans provenance entièrement
`external_blind`, échantillon suffisant, scellement valide et zéro défaut grave.

## Ordre opérationnel

1. Corriger uniquement depuis le dev30 et les incidents de production.
2. Rejouer les régressions core et les tests de chaos (OAuth, 429/503, timeout, crash).
3. Geler le code, les modèles, les contrats d'action et les ressources de test.
4. Recevoir et sceller le holdout externe sans le montrer aux développeurs.
5. Exécuter chaque cas trois fois et scorer une seule fois.
6. Publier le taux brut **et** la borne basse Wilson, avec coût et périmètre.
