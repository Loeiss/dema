# Politique de coût par rôle

Mesures locales du 27 juillet 2026 (`eval/results/cost_*_2026-07-27.json`).
Elles guident la cascade, mais ne constituent pas une promesse marketing : seul un
jeu holdout exécuté dans n8n peut promouvoir une politique en production.

| Rôle | Premier choix | Repli | Motif mesuré |
|---|---|---|---|
| Gros workflow sans intégration nommée | Laguna S 2.1 (expérimental) | GLM → Sonnet → K3 | 85/100 sur l'épreuve gros workflow, $0,0022 sur le screen complet ; sortie limitée à 8k tokens. Une demande Shopify/Zendesk/Slack repasse directement sur la cascade robuste : Laguna a omis ces services lors du test live. |
| Architecture | DeepSeek Flash | Nemotron Nano | Flash 100/100 en 13,4s ; Nemotron 98/100 en 19,2s. |
| Patch JSON | DeepSeek Flash | GPT-OSS 120B | Même score code (73/100) que GPT-OSS, avec une latence plus faible. |
| Réparation Code | DeepSeek Pro | Flash / réparation déterministe | Pro est déjà le meilleur sur le banc historique ; pas de promotion sans test n8n. |
| Juge et questions | DeepSeek Flash | modèle séparé seulement si le banc se dégrade | Flash a fait 100/100 dans la comparaison directe ; il reste le choix le plus simple. |

Le candidat Laguna n'est pas la politique par défaut tant qu'un cas complexe
exécuté dans n8n n'est pas vert. Les modèles ne sont jamais promus sur un seul
score de génération JSON.

## Politique adaptative v1 (banc du 8 août 2026)

`adaptive_v1` est une politique **expérimentale**. Elle ne remplace pas encore
`current`. Elle évite la moyenne globale : la demande est d'abord classée par
signaux structurels (`simple`, `medium`, `hard`), puis chaque rôle choisit son
spécialiste. Le score et ses raisons sont exposés dans `job.difficulty`.

| Difficulté / rôle | Premier choix | Replis | Preuve locale |
|---|---|---|---|
| Graphe simple | GPT-5.6 Luna, medium | DeepSeek 0731 → Sonnet → Opus | Luna 85/100, 16,9 s. DeepSeek a fait 54 sur le même passage. |
| Graphe moyen | GPT-5.6 Luna, medium | Terra medium → Sonnet → K3 | Luna 85/100. Muse a rendu un JSON illisible sur cette cellule. |
| Graphe difficile | GPT-5.6 Terra, medium | Sonnet → K3 | Terra 85/100 sur les trois tailles. Luna est tombé à 54 sur le gros ; Sonnet a rendu un JSON illisible sur le gros. |
| Plan simple/moyen | GPT-5.6 Luna, medium | Nemotron si réponse vide | 94/100, environ 0,003 $ sur le contrat difficile. |
| Plan difficile | Muse OpenRouter | Nemotron si réponse vide | 94/100 en 17,6 s, assez rapide pour le plafond interactif de 45 s. |
| Code, configuration, critique | GPT-5.6 Luna, medium | route historique de la boucle | 100/100 au code et au juge ; Terra/Sol n'apportent aucun gain mesuré. |

Sol n'est pas dans la cascade : à qualité de graphe égale à Terra (85), il a pris
284,2 s et 0,545 $ contre 148,1 s et 0,105 $ pour Terra. Les niveaux `high` et
`max` ne sont pas utilisés non plus : ils n'ont amélioré aucune cellule et ont
produit des réponses vides sur les rôles plan/génération. Les appels GPT-5.6 de
production expérimentale fixent donc explicitement `reasoning.effort=medium`.

Les micro-tâches de sélection/remplissage de fragments restent sur DeepSeek 0731 ;
elles ne consomment pas Luna/Terra. La génération Luna est bornée à 90 s et Terra
à 180 s dans `adaptive_v1` (la fermeture réseau peut ajouter jusqu'à 65 s). Une
absence d'artefact déclenche le modèle suivant au lieu de laisser un fournisseur
monopoliser le budget de campagne.

Fichiers de preuve :

- `eval/results/gpt56_generation_full_2026-08-08.json`
- `eval/results/gpt56_reasoning_roles_2026-08-08.json`
- `eval/results/routing_generation_incumbents_2026-08-08.json`
- `eval/results/routing_policy_smoke_2026-08-08.json`

Avant promotion : comparer `adaptive_v1` à `current` sur le corpus dev, par
difficulté, puis faire une seule passe holdout gelée. La métrique de décision est
`client_ready`/tout-vert et le coût par difficulté, jamais le score moyen seul.

## Politique adaptative v2 — candidate qualité

`adaptive_v2` retire Sonnet et Opus de la cascade candidate, mais conserve
`current` intact comme groupe de contrôle. Elle privilégie la stabilité mesurée :

| Difficulté | Cascade de génération |
|---|---|
| Simple | Luna medium → Muse → Terra medium |
| Moyenne | Terra medium → Luna medium → DeepSeek 0731 |
| Difficile | Terra medium → Muse → Kimi K3 |

Terra ouvre les strates moyenne et difficile parce qu'il est le seul nouveau
modèle à avoir livré un JSON propre sur les trois tailles. Muse est un spécialiste
simple/difficile (85/100 sur ces cellules, mais JSON illisible sur la moyenne),
pas un générateur universel. Les replis utilisent des familles différentes pour
limiter les erreurs corrélées. Le routage des rôles reste : Muse au plan difficile,
Luna au plan simple/moyen et aux réparations, DeepSeek à l'assemblage.

Cette politique ne devient la valeur par défaut qu'après un passage dev réellement
exécuté dans n8n. Le critère principal est le taux `client_ready` tout-vert ; coût
et latence servent seulement à départager deux politiques de fiabilité comparable.
