# Sélection et certification d'actions à la demande

Fluxo maintient deux autorités séparées :

1. `data/managed_action_candidates.json` est un index local reproductible de
   découverte. Il ne rend aucune action exécutable.
2. `FLUXO_MANAGED_ACTION_CATALOG` est le manifeste privé revu. Lui seul autorise
   la compilation et l'exécution.

Le planner travaille désormais en deux passes. La première sélectionne des
capacités sans demander leurs valeurs de configuration. Elle doit utiliser les
opérations certifiées existantes, puis nommer au besoin des `candidate_id`
exacts parmi une shortlist lexicale bornée. La seconde construit le graphe
uniquement si toutes les capacités sont déjà certifiées.

Les candidats demandés sont stockés par espace dans une file SQLite privée :

- `needs_read_fixture` : lecture à tester avec une fixture et un compte sain ;
- `needs_effect_review` : effet ambigu, aucun appel autorisé ;
- `needs_write_review` : écriture nécessitant destination de test, idempotence
  et sémantique de livraison ;
- `blocked_destructive` : aucune exécution automatique.

La commande `eval.action_certification` permet de promouvoir une lecture
explicitement approuvée après un vrai appel. Elle exige un catalogue candidat,
un manifeste et une fixture en mode `0600`. Elle n'affiche ni ne persiste la
réponse métier ; seul le type de sortie et le contrat métadonnées sont gardés.
Elle refuse toutes les écritures et actions destructives.

Le banc représentatif s'exécute avec :

```bash
python3 -m eval.planner_candidate_benchmark
```

Le rapport privé distingue couverture des capacités, certification demandée et
plan complètement compilé. Un manque de valeur client n'est jamais interprété
comme un manque de connecteur.

## Tableau client

`site/tableau.html` est un renderer générique sans code généré. Il liste les
mini-logiciels du workspace, récupère leur manifeste public via
`/api/mini-software/describe`, puis rend uniquement les vues déclaratives et
les champs autorisés par `/api/mini-software/view`. Les lignes restent chiffrées
dans le store et les recherches sont limitées au workspace de la session.
