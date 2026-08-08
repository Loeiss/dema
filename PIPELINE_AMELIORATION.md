# Pipeline d’amélioration du moteur Fluxo

## Décision

Fluxo ne doit pas être optimisé comme « un prompt + un modèle ». Le produit est un
système composé : retrouvage de squelettes et fragments, génération par rôles,
réparations déterministes, lints, exécution n8n réelle, juge de substance et mémoire.
Un modèle plus cher ne doit être promu que si toute cette chaîne gagne sur les mêmes cas.

L’ordre recommandé est donc : **mesurer → fermer une classe → comparer les cascades →
geler → holdout → canary**, puis recommencer.

## Ce qui existe déjà et doit être conservé

- `campaign.py` : campagnes budgetées, reprenables, séparées dev/holdout ;
- `family_benchmark.py` : contrats métier observables et borne de Wilson ;
- `model_bench.py` : concours par rôle sans juge LLM ;
- `prod_lint.py`, `dataflow_lint.py`, `validator.py`, `idem_fix.py` : portes et réparations ;
- `live_verify.py`, `output_judge.py` : exécution réelle et substance ;
- `recipe_library.py`, `skeleton_lib.py`, `composer.py` : réutilisation de graphes prouvés ;
- `lessons_queue.jsonl`, `coverage.py`, `repair_pairs.jsonl` : mémoire des échecs.

## Faiblesses mesurées aujourd’hui

1. Le corpus famille contient seulement 6 cas dev et 6 holdout. Il sélectionne une
   direction, mais ne permet pas de revendiquer 96–97 %.
2. 219 des 395 erreurs enregistrées concernent le flux de données. Cette classe est
   encore fréquente alors qu’elle est déclarée « couverte » : présence d’un lint ne veut
   donc pas dire convergence.
3. Les 193 paires de réparation n’ont ni `build_id` ni résultat final. Elles montrent ce
   qui a changé, pas si cela a réellement aidé.
4. La télémétrie de livraison ne contient que quatre builds : trop peu pour piloter une
   promotion.
5. Les tests Muse/Flash/Sonnet par rôle sont prometteurs, mais plusieurs concours de
   workflows complets ont fini en timeout/erreur fournisseur. Muse peut rester candidat
   pour plan/réparation ; il n’a pas encore prouvé qu’il remplace Sonnet dans la cascade.

## Corpus représentatif : l’entonnoir

On entraîne sur des workflows complexes mais composés de primitives réutilisables :

| Axe | Valeurs à croiser |
|---|---|
| Entrée | horaire, webhook, email/document, polling API |
| Données | liste vide, pagination, doublons, données partielles, plusieurs sources |
| Logique | filtre, merge, score, IA structurée, exception, reprise |
| Sortie | CRM, Notion/Sheets, fichier, email/chat, brouillon métier |
| Exploitation | idempotence, audit, retry, credentials, dry-run sans effet externe |

Chaque cas dev doit combiner au moins trois axes et une vraie valeur métier. On évite
ainsi les templates triviaux tout en apprenant des briques qui généralisent à de nombreux
secteurs. Première cible : 30 cas par archétype dominant, puis 60+ holdout inédits par
famille retenue. Pour une affirmation mondiale à 96–97 %, il faudra ensuite plusieurs
centaines de cas holdout stratifiés, pas douze.

## Boucle hebdomadaire

1. Générer l’état gratuit :

   ```bash
   python3 eval/improvement_pipeline.py \
     --report eval/results/improvement_pipeline_status.md
   ```

2. Choisir **une seule classe** selon fréquence × impact × absence de convergence.
3. Ajouter le triplet détecteur + correcteur + test, puis vérifier zéro faux positif sur
   les squelettes certifiés.
4. Rejouer uniquement le dev gelé, trois fois, avec la cascade courante.
5. Lancer les candidats modèles sur les mêmes cas et les mêmes ressources n8n :
   d’abord par rôle, puis de bout en bout.
6. Promouvoir seulement si le taux client-prêt ne baisse pas et si le coût médian baisse
   d’au moins 30 %, ou si la qualité gagne au moins 10 points à coût acceptable.
7. Quand dev ≥90 % et stable : figer code, prompts, modèles, corpus et credentials de test.
8. Exécuter le holdout une fois. Les échecs deviennent le dev de la version suivante ;
   créer un nouveau holdout avant de retenter.
9. Canary à 10 % des builds réels, retour immédiat à la cascade courante en cas de baisse
   de qualité ou de hausse du coût p95.

## Priorité immédiate

Ne pas lancer une nouvelle grande campagne LLM tout de suite. D’abord relier chaque
réparation à son résultat final, puis fermer la classe `flux_donnees` avec des contrats de
champs produits/consommés et des fixtures couvrant chaque branche. C’est actuellement le
levier qui peut gagner le plus de points de livraison, bien devant un remplacement aveugle
de Sonnet.
