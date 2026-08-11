# Harness d’acceptation réel Pipedream Connect

Ce harness vérifie la partie la plus risquée du spike avant toute migration de
n8n : isolation de deux entreprises, version exacte d’un composant et
exécution d’une action réellement **en lecture seule**.

Il ne teste pas String, ne génère pas de workflow et ne permet aucune écriture.
Il utilise les classes déjà présentes : `PipedreamProvider`, `AutomationIR` et
`ExecutionRouter`.

## Ce que « créer un compte » signifie ici

L’API Pipedream ne permet pas à Fluxo de fabriquer silencieusement un compte
Google, HubSpot ou Notion. Avec `--connect`, le harness crée un lien Connect
court pour chaque workspace, l’ouvre directement dans le navigateur, puis la
personne autorise elle-même le compte sur l’écran OAuth officiel.

Le lien contient un jeton temporaire : il n’est jamais affiché, journalisé ou
enregistré dans le rapport. Une fois l’autorisation terminée, le harness
inspecte les comptes via `list_accounts(..., include_credentials=false)`.

## Prérequis

Exporter côté serveur les variables déjà documentées dans `.env.example` :

```dotenv
PIPEDREAM_CLIENT_ID=...
PIPEDREAM_CLIENT_SECRET=...
PIPEDREAM_PROJECT_ID=proj_...
PIPEDREAM_ENVIRONMENT=development
FLUXO_PUBLIC_BASE_URL=http://localhost:8800
```

Le premier candidat est `google_drive-search-files@0.0.2`. Dans le source
Pipedream au commit `6d4056af061018abb53eb5658667348e698d5c8c`, cette version porte
`readOnlyHint: true` et `destructiveHint: false`. C’est un indice côté source,
pas encore une certification Fluxo : elle ne sera certifiée qu’après une
exécution live réussie de ce harness. [Source exacte du composant](https://github.com/PipedreamHQ/pipedream/blob/6d4056af061018abb53eb5658667348e698d5c8c/components/google_drive/actions/search-files/search-files.mjs)

Pour configurer l'essai et épingler son composant :

```dotenv
PIPEDREAM_ACCEPTANCE_APP=google_drive
PIPEDREAM_ACCEPTANCE_COMPONENT=google_drive-search-files
PIPEDREAM_ACCEPTANCE_VERSION=0.0.2
PIPEDREAM_ACCEPTANCE_WORKSPACE_A=acceptance-company-a
PIPEDREAM_ACCEPTANCE_WORKSPACE_B=acceptance-company-b
```

Laisser `PIPEDREAM_READ_ACTIONS` vide pendant ce premier essai. Le harness
injecte le candidat uniquement dans son propre processus ; le serveur Fluxo
reste donc fermé. Après un rapport live `passed`, ajouter seulement alors :

```dotenv
PIPEDREAM_READ_ACTIONS=google_drive-search-files@0.0.2
```

Le harness vérifie encore que la définition retournée par l’API porte exactement
la version `0.0.2`. Une évolution ultérieure doit être auditée et testée comme un
nouveau composant. Ne jamais ajouter une action d’écriture à
`PIPEDREAM_READ_ACTIONS` pour « faire passer » le test.

## Première exécution : connecter deux comptes de test

Préparer deux fichiers de paramètres sous un répertoire non versionné. Ils
doivent contenir uniquement les paramètres métier nécessaires à la lecture,
jamais un token, mot de passe ou `authProvisionId` :

```json
{"query": "name = '__fluxo_acceptance_no_result_a__' and trashed = false"}
```

Utiliser deux chaînes sentinelles différentes et pratiquement impossibles à
rencontrer. Le test exerce alors réellement Google Drive sans chercher à
ramener un document existant. Même si un résultat revenait, le rapport ne
conserverait jamais son nom, son ID ni ses dossiers parents.

Puis lancer :

```bash
python3 eval/pipedream_acceptance.py \
  --connect \
  --inputs-a /tmp/pipedream-inputs-a.json \
  --inputs-b /tmp/pipedream-inputs-b.json \
  --report /tmp/pipedream-acceptance.json
```

Deux fenêtres OAuth sont ouvertes séquentiellement. Après chaque autorisation,
revenir dans le terminal et appuyer sur Entrée.

Si plusieurs comptes de la même application sont déjà associés à un
workspace, fournir explicitement leurs références opaques via les variables
`PIPEDREAM_ACCEPTANCE_ACCOUNT_A` et `PIPEDREAM_ACCEPTANCE_ACCOUNT_B`. Ces
références ne sont pas incluses dans le rapport.

## Exécutions suivantes

Les comptes sont déjà conservés dans le coffre Pipedream. Relancer sans
`--connect` :

```bash
python3 eval/pipedream_acceptance.py \
  --inputs-a /tmp/pipedream-inputs-a.json \
  --inputs-b /tmp/pipedream-inputs-b.json \
  --report /tmp/pipedream-acceptance.json
```

Le harness :

1. découvre le composant dans le registre public ;
2. récupère et compare sa version exacte, puis revalide ses annotations
   `readOnlyHint=true` et `destructiveHint=false` depuis l’API ;
3. inspecte séparément les comptes A et B ;
4. tente A avec le compte B puis B avec le compte A ; les deux appels doivent
   être refusés avant `/actions/run` ;
5. exécute une lecture autorisée pour chaque workspace via le sélecteur runtime,
   l'orchestrateur et le routeur sandbox ;
6. écrit un rapport JSON atomiquement avec les permissions `0600`.

## Contenu du rapport

Le rapport conserve uniquement :

- le composant, sa version et le statut du contrat `read` ;
- le nombre et l’état des comptes, sans leurs identifiants ni noms ;
- le résultat des contrôles d’isolation ;
- le statut et la forme générale du résultat (`object`, `array`, etc.), sans
  taille ni empreinte dérivée des données.

Il ne conserve jamais : workspace, compte, Connect URL, access token, entrées
de l’action ou sortie métier brute. Par défaut, sans `--report`, le même JSON
expurgé est seulement écrit sur la sortie standard. Les rapports réels doivent
rester sous `/tmp` ou dans un stockage d’audit privé, jamais dans Git.

## Critère de décision

Un statut `passed` prouve ce chemin précis, pour cette action et cette version.
Il ne certifie pas toutes les actions Pipedream. Toute nouvelle action ou toute
nouvelle version doit recevoir son propre contrat d’effet et repasser ce test.
