# Cycle de vie provider-neutre

`eval/lifecycle.py` transforme chaque résultat d'exécution normalisé en une
décision sans effet de bord :

- `engine` : contrôles déterministes, puis réparation ciblée et nouvelle passe
  complète ;
- `client_resource` : connexion OAuth ou sélection de la ressource demandée ;
- `external_dependency` : retry borné avec backoff uniquement si l'opération est
  une lecture ou possède une clé d'idempotence ;
- `unknown` : incident à investiguer, jamais livré silencieusement.

Les événements sont corrélés par des pseudonymes déterministes de
`workspace_id`, `automation_id`, `build_id` et `step_id`, ainsi que par
`provider`, dans `lifecycle_events.jsonl`. Les identifiants bruts ne sont jamais
persistés. Le fichier est créé ou resserré en mode `0600` et ne contient ni
sortie métier, ni message brut, ni référence de compte, ni clé d'idempotence.

Une erreur d'authentification du client API Fluxo/Pipedream (`provider_auth` ou
`platform_auth`) est un incident moteur. Seules les catégories explicites
`account_disconnected`, `oauth_required` ou `client_resource` déclenchent une
question de reconnexion à l'utilisateur.

Cette couche ne remplace pas le gate final. Une réparation n'est considérée
utile qu'après une exécution complète réussie et un `repair_outcome` lié au même
`build_id`.

Le verdict final du build n8n est désormais versé dans cette même boucle via
`_observe_build_lifecycle`. Comme l'effet exact d'un nœud n8n en échec n'est pas
toujours prouvé à ce stade, il est conservativement traité comme une écriture :
une panne externe est donc différée et signalée, jamais rejouée automatiquement.
Les exécutions IR Pipedream passent par `RuntimeOrchestrator`, qui relie le
sélecteur, le sandbox et ce moniteur avec les mêmes identifiants de build.
Lorsqu'un appelant ne fournit pas l'effet d'une étape, le moniteur suppose une
écriture possible : seul un effet `read` explicite peut autoriser un retry.

## Worker de réparation durable

Les défauts moteur classés `repair` entrent dans `managed_graph_repairs`. Le
worker générique peut désormais réclamer atomiquement une tâche, récupérer l'IR
chiffrée du bon workspace, appeler un correcteur injecté, puis exiger une
validation indépendante avant de publier une nouvelle version. Une réparation
rejetée est marquée `failed`; une tâche `processing` abandonnée redevient
réclamable après expiration du lease. Aucun texte d'erreur, output fournisseur
ou secret n'est persisté dans la queue.

Le worker ne transforme jamais une erreur client/externe en modification du
graphe. Les correcteurs réellement activés doivent rester des classes fermées
et testées ; l'infrastructure de queue n'est pas, à elle seule, une preuve que
la classe a été réparée.
