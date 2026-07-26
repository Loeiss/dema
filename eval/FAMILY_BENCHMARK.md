# Benchmark des familles à forte valeur

Ce banc compare les générateurs sur des workflows qui sont volontairement trop
riches pour être réduits à « formulaire -> email ». Chaque cas demande 18 à 20
nœuds minimum, de l'interprétation IA, des intégrations, une trace d'audit et
un traitement sûr et autonome des exceptions.

## Familles et hypothèses

| Famille | Promesse client | Pourquoi elle est intéressante | Limite de sécurité |
|---|---|---|---|
| `document_ops` | Document financier contrôlé puis écrit en brouillon ou routé en exception | Valeur élevée et assertions numériques objectives | Jamais de paiement ou comptabilisation finale automatique |
| `revenue_ops` | Lead enrichi, dédoublonné et traité selon un score fiable | International, directement lié au revenu, usage réel d'agent IA | Contact automatique seulement si les critères sont vérifiés ; exception sinon |
| `ecommerce_ops` | Exception de commande résolue ou correctement escaladée | Mélange données structurées, politiques, support et actions | Jamais de remboursement, annulation ou geste commercial autonome |

Le corpus versionné est [`family_benchmark.jsonl`](family_benchmark.jsonl). Il
contient deux cas `dev` et deux cas `holdout` par famille. Le holdout ne doit
jamais influencer les prompts, squelettes ou réparateurs.

## Exécution

1. Générer ou exporter un workflow par identifiant dans un dossier :
   `doc_dev_01.json`, `doc_dev_02.json`, etc.
2. Exécuter ces workflows avec `executor.py`; son `_exec_results.json` reste
   dans le même dossier.
3. Noter le dossier :

```bash
python3 eval/family_benchmark.py --outputs eval/outputs/fluxo \
  --label Fluxo --report eval/results/family_fluxo.json
```

Le même corpus doit être passé à n8n Assistant/MCP et Zapier Copilot. Les
workflows d'une autre plateforme sont comparables seulement après adaptation
documentée des intégrations, jamais après réécriture manuelle de leur logique.

## Contrat de score

Un cas est `client_ready` seulement s'il a :

1. une structure importable et uniquement des nodes existants ;
2. le nombre minimal de nœuds requis ;
3. chaque rôle métier défini par le cas (dédoublonnage, rapprochement,
   escalade, audit, etc.) ;
4. une politique de sûreté adaptée au cas : validation, audit et, lorsque
   l'action dépend de données incertaines, routage vers une exception sûre ;
5. un verdict d'exécution réelle `RUNS-CLEAN`.

L'absence de résultat d'exécution est `not_run`, jamais un succès implicite.
Quatre holdouts sont suffisants pour éliminer rapidement une famille, pas pour
revendiquer un taux de 96 %. Le rapport affiche donc aussi la **borne basse de
Wilson à 95 %** : un petit échantillon vert reste volontairement incertain.
Après sélection, chaque famille gagnante doit être étendue à au moins 60 cas
holdout totalement inédits.

## Boucle d'entraînement

Le moteur ne s'entraîne jamais sur le holdout. La séquence est :

1. construire les cas `dev` ;
2. récupérer les défauts d'exécution et les convertir en détecteur, correcteur
   et test de régression ;
3. relancer uniquement `dev` jusqu'à stabilité ;
4. lancer **une seule fois** le holdout pour mesurer la généralisation ;
5. promouvoir les échecs du holdout vers une nouvelle version `dev` et créer un
   nouveau holdout, plutôt que de retester le même jeu contaminé.

Premier lot d'entraînement, avec un état et des résultats séparés du corpus
marché :

```bash
python3 eval/campaign.py --base-url http://127.0.0.1:8802 \
  --corpus eval/family_benchmark.jsonl --split dev --budget 1 \
  --state eval/results/families_dev_state.json \
  --results eval/results/families_dev.jsonl
```

`--split holdout` est réservé à la mesure. Il ne doit pas servir à ajouter des
recettes, exemples RAG, règles système ou réparateurs.
