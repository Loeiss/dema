# DEMA Reliability Benchmark v1

## Rôle

Cette couche ne modifie **aucun** comportement du moteur. Elle normalise les sorties des
harness historiques et actuels afin qu'une campagne réponde toujours aux mêmes questions :

- le moteur a-t-il réussi ?
- a-t-il seulement besoin d'une information client ?
- la capacité est-elle non certifiée/expérimentale ?
- si le moteur a réellement échoué, **à quelle classe appartient l'échec** ?
- combien la tentative a-t-elle coûté et duré ?
- la campagne mesure-t-elle réellement `client_ready`, ou seulement une étape intermédiaire ?

## États terminaux

1. `engine_success`
2. `needs_user_input`
3. `unsupported_or_experimental`
4. `engine_failure`

`needs_user_input` n'est pas compté comme une panne interne opaque. Il reste visible
séparément : le produit pourra plus tard mesurer combien de demandes nécessitent un aller-retour
client.

## Taxonomie v1

`PLANNING_ERROR`, `CAPABILITY_DISCOVERY`, `WRONG_ACTION`, `WRONG_PARAMETERS`, `AUTH`,
`SCHEMA`, `CODE_GENERATION`, `EXECUTION`, `REPAIR_FAILED`, `INSUFFICIENT_CONTEXT`,
`API_BEHAVIOR`, `TIMEOUT`, `SECURITY_BLOCK`, `USER_INPUT`, `UNKNOWN`.

Le gate Phase 0 exige que `UNKNOWN` soit nul ou explicitement inspecté avant une décision
d'architecture.

## Jeux de données

- `eval/stratified_dev30.jsonl` : développement, visible, modifiable.
- `eval/stratified_holdout30.jsonl` : **holdout interne**. Utile pour contrôler l'overfit,
  mais non recevable pour une promesse commerciale car il est présent dans le dépôt.
- `data/managed_hidden_holdout.jsonl` : futur holdout externe aveugle, privé et scellé ; seul
  ce jeu peut soutenir le protocole 97–98 % défini dans `docs/EVALUATION_97_98.md`.

## Générer le manifeste v1

```bash
python3 -m eval.reliability_benchmark \
  --manifest \
  --dev eval/stratified_dev30.jsonl \
  --internal-holdout eval/stratified_holdout30.jsonl \
  --output data/reliability_benchmark_v1_manifest.json
```

Le manifeste enregistre les hashes des corpus, distributions et vérifie qu'aucun `case_id`
ou prompt normalisé n'est partagé entre dev et holdout interne.

## Normaliser une campagne existante

```bash
python3 -m eval.reliability_benchmark \
  --results eval/results/managed_dev30_campaign_2026-08-14.json \
  --source managed_dev30 \
  --output data/reliability_baseline_managed_dev30.json
```

Si le fichier de résultats utilise les mêmes `case_id` qu'un corpus contenant les métadonnées,
ajouter `--cases CORPUS.jsonl`.

## Règle importante : ne pas inventer `client_ready`

Un `passed` d'une campagne sandbox ou `captured_writes` signifie seulement que **ce harness** a
réussi. `client_ready_success` reste `null` tant que les observables nécessaires (contrat métier,
sûreté, répétitions, absence de rouges/inconnus...) ne sont pas présents.

Cela empêche un taux de sandbox élevé d'être accidentellement présenté comme « 97–98 % client-prêt ».

## Gate Phase 0

- tests déterministes verts sur le snapshot choisi ;
- manifeste v1 généré ;
- dev et holdout interne sans fuite exacte ;
- chaque run possède un état terminal ;
- chaque panne possède une classe ;
- `UNKNOWN` inspecté ;
- coût/latence/tokens/repairs conservés lorsqu'ils sont disponibles ;
- baseline enregistrée avant toute modification de fiabilité du moteur.
