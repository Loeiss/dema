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

Quand la lecture provient de la file tenant créée par le planner, passer aussi
`--certification-db data/fluxo_action_certification.sqlite3`. La commande vérifie
que la demande appartient bien au workspace avant l'appel, puis ferme la ligne
avec l'opération certifiée, la forme de sortie et la date. Aucune fixture ni
sortie fournisseur n'entre dans cette base.

Le banc représentatif s'exécute avec :

```bash
python3 -m eval.planner_candidate_benchmark
```

Le rapport privé distingue couverture des capacités, certification demandée et
plan complètement compilé. Un manque de valeur client n'est jamais interprété
comme un manque de connecteur.

Le banc de développement contient cinq familles couvertes par le manifeste
(HubSpot → Sheets → Gmail, recherche Slack, veille Notion → Slack, journal Gmail
→ Sheets et rapport HubSpot) et cinq demandes long-tail (Airtable, GitHub,
Dropbox, Trello et Stripe). Il utilise la même frontière de compilation que le
serveur. Les cinq premières doivent compiler ; les cinq autres doivent soit
nommer des candidates exactes, soit déclarer honnêtement une capacité absente.
Ce résultat est un banc de développement, pas un holdout et encore moins une
preuve du taux client-prêt global.

Sur le dernier passage du 12 août 2026, les dix sélections de capacités ont été
valides : les cinq plans couverts ont compilé, et les cinq demandes long-tail
ont nommé six actions exactes à certifier. Quatre de ces cinq cas
conservaient aussi une capacité manquante ; Fluxo les expose désormais comme
`certification_and_capability_gap` au lieu de laisser croire que la seule
certification suffira.

Les familles recherche Slack, veille Notion et rapport HubSpot possèdent
désormais une recette serveur revue : le modèle ne génère ni leur dataflow ni
leur code. Slack et Notion résolvent un nom humain de canal par une lecture
certifiée au lieu de demander un identifiant technique. Une acceptation réelle
sur le workspace pilote a validé les lectures Slack, Notion et HubSpot et les
transformations Modal ; les écritures Slack sont restées capturées en sandbox.

## Tableau client

`site/tableau.html` est un renderer générique sans code généré. Il liste les
mini-logiciels du workspace, récupère leur manifeste public via
`/api/mini-software/describe`, puis rend uniquement les vues déclaratives et
les champs autorisés par `/api/mini-software/view`. Les lignes restent chiffrées
dans le store et les recherches sont limitées au workspace de la session.

La recette de rapport HubSpot publie automatiquement son manifeste de tableau.
À l'activation, le worker projette uniquement la sortie de lecture
`build_report` vers la table chiffrée ; le navigateur ne reçoit jamais les
sorties intermédiaires brutes ni un schéma exécutable.
