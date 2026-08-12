# Coffres OAuth managés de Fluxo

État vérifié le 12 août 2026.

Fluxo peut désormais présenter trois coffres interchangeables dans **Mon profil → Mes informations** :

| Coffre | Connexion OAuth | Liste des comptes | Révocation depuis Fluxo | Exécution générique |
|---|---:|---:|---:|---:|
| Composio Managed Auth | oui | oui | oui | oui, via manifeste exact certifié |
| OOMOL Hosted ProjectConnector | oui | oui, depuis les références Fluxo | non, endpoint public absent | oui, via manifeste exact certifié |
| Pipedream Connect | oui | oui | oui | uniquement les contrats déjà certifiés |

La préférence `FLUXO_MANAGED_AUTH_DEFAULT` choisit seulement l'option affichée par défaut. Le navigateur envoie toujours le fournisseur explicitement ; le serveur ne bascule jamais un compte vers un autre coffre en cas de panne.

## Frontière de sécurité

- l'identité fournisseur est dérivée du `workspace_id` authentifié, jamais du corps HTTP ;
- les jetons OAuth ne passent jamais dans Fluxo ;
- les réponses de compte sont réduites à `id`, application, libellé et santé ;
- les URL d'autorisation sont revalidées par hôte exact au niveau du fournisseur **et** de la route HTTP ;
- Composio et OOMOL exécutent l'IR générique seulement si l'action, sa version,
  ses paramètres, son effet et le compte du workspace sont tous certifiés ;
- OOMOL conserve localement seulement les identifiants opaques de requête/compte dans un SQLite `0600` ;
- l'absence d'API OOMOL de révocation est affichée honnêtement : supprimer la référence locale ne révoquerait pas l'autorisation réelle.

## Configuration

```env
COMPOSIO_API_KEY=
COMPOSIO_ENVIRONMENT=development
COMPOSIO_WEBHOOK_SECRET=
OOMOL_PROJECT_API_KEY=oo_proj_...
OOMOL_ENVIRONMENT=development
FLUXO_OOMOL_CONNECTION_DB=
FLUXO_MANAGED_AUTH_DEFAULT=composio
FLUXO_MANAGED_ACTION_CATALOG=/chemin/prive/managed-actions.json
FLUXO_MANAGED_RUNTIME_WORKER=0
```

Le manifeste doit être un fichier régulier en mode `0600`. Il contient les
contrats opérateur (`provider`, `operation`, `app`, `component_key`,
`component_version`, `provider_action`, `provider_version`, `effect`, arguments
autorisés/requis et sémantique de livraison). Une écriture peut être certifiée
`idempotent` (retry sûr) ou `at_most_once` (un seul appel fournisseur ; tout
résultat ambigu bloque définitivement le retry). La découverte fournisseur ne
certifie jamais automatiquement une action.

Un exemple sans secret est versionné dans
`config/managed-actions.composio.pilot.json.example`. Copiez-le hors du dépôt,
placez la copie en mode `0600`, puis pointez
`FLUXO_MANAGED_ACTION_CATALOG` vers cette copie privée.

## Tranche verticale certifiée

Le 12 août 2026, la tranche Composio suivante a été exécutée avec trois comptes
distincts rattachés au même workspace Fluxo :

- `HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA@20260721_00` : lecture réelle réussie ;
- `GOOGLESHEETS_UPSERT_ROWS@20260812_00` : deux appels avec la même clé ont
  produit exactement une ligne dans une feuille de certification ;
- `GMAIL_SEND_EMAIL@20260721_00` : un email réel vers le compte pilote, puis un
  second passage dédupliqué avant l'appel fournisseur.

Cette preuve certifie les trois contrats et la barrière `at_most_once`. Le
routeur reste volontairement progressif : il ne prétend pas encore couvrir les
milliers d'actions du catalogue.

Le manifeste pilote contient désormais plus de 50 contrats dont les slugs, versions et
schémas d'entrée ont été revérifiés en direct auprès de Composio : recherches et
lecture groupée HubSpot, mise à jour de contact, profil/liste/envoi Gmail,
lecture/recherche/upsert Sheets, liste/envoi Slack et recherche/lecture Notion.
Cela signifie « autorisé par le contrat Fluxo », pas « compte client disponible » :
Slack et Notion restent inactivables dans un workspace qui ne les a pas connectés,
et leurs écritures ne seront dites acceptées en production qu'après un test réel.

La sémantique métier « contacts appelés » a ensuite été corrigée et vérifiée le
même jour : HubSpot porte `hs_call_status` sur l'objet CRM `calls`, pas sur le
contact. Le graphe certifié fait donc désormais :

1. recherche des appels `COMPLETED` avec
   `HUBSPOT_SEARCH_CRM_OBJECTS_BY_CRITERIA@20260721_00` ;
2. lecture des associations appels → contacts ;
3. lecture groupée des contacts associés ;
4. trois transformations JSON pures dans le Sandbox Modal ;
5. upsert Sheets puis résumé Gmail uniquement s'il existe au moins un contact.

L'acceptance réelle a réussi avec les comptes du workspace pilote. Le compte
HubSpot utilisé ne contenait aucun appel `COMPLETED` : la lecture et les
transformations ont réussi, les étapes dépendantes ont été ignorées proprement,
et **zéro écriture** Sheets/Gmail n'a été envoyée. Ce scénario vide est un succès
métier attendu et non une livraison dégradée.

Une acceptance non vide a ensuite créé un contact et un appel HubSpot de test
associés, tous deux explicitement étiquetés « Fluxo Acceptance Test ». Les huit
étapes ont réussi en sandbox, puis en production : lecture de l'appel, résolution
de l'association et du contact, transformations Modal, upsert réel dans la
feuille pilote et envoi réel du récapitulatif au compte Gmail pilote. Cette
acceptance a également fermé deux écarts de contrat fournisseur observés en
réel : HubSpot renvoie `toObjectId` dans les associations v4, et l'upsert Sheets
attend un tableau bidimensionnel accompagné de ses en-têtes.

## Deuxième verticale acceptée

La verticale `gmail_journal_sheets.v1` est indépendante du CRM : elle liste les
messages correspondant à une requête Gmail explicite, extrait leurs identifiants
dans Modal, récupère chaque message avec un `foreach` borné à 100, normalise les
métadonnées puis les upsert dans Sheets par `message_id`. Une acceptance réelle
non vide a passé les cinq étapes en sandbox puis en production, avec une ligne
Sheets effectivement écrite. La requête Gmail et la destination Sheets doivent
être présentes textuellement dans la demande; le modèle ne peut inventer ni
l'une ni l'autre.

La couche générique gère maintenant les horaires, DAG, références de sorties,
conditions, boucles bornées, sandbox sans écriture, outbox idempotente, leases
et reprise après crash. Les sorties métier ne sont pas persistées en clair et
les actions destructrices restent bloquées.

Le build principal tente désormais cette voie avant n8n lorsque les applications
explicitement demandées sont toutes couvertes par le manifeste privé. Le modèle
produit seulement des opérations métier dans une `LogicalAutomation`. Il ne voit
ni action fournisseur, ni version, ni référence de compte. Le serveur résout ces
autorités, injecte les comptes du workspace, compile l'IR, exécute les lectures,
capture les écritures puis conserve le graphe chiffré en brouillon. Toute
couverture ou preuve manquante bloque honnêtement la voie directe, sans
exécution partielle. Le fallback n8n historique est désactivé par défaut et ne
peut être réactivé que par une option serveur explicite pendant une migration.

Depuis le routeur `managed-v2`, ce choix est effectué **par étape**. Le serveur
cherche, dans un ordre opérateur déterministe, un couple contrat exact + compte
sain du workspace pour chaque opération. Un même DAG peut ainsi lire Gmail via
Composio, appeler Notion via OOMOL et transformer le résultat dans Modal. La
compilation est atomique : si une seule étape n'a aucun runtime autorisé, aucun
provider n'est appelé et aucun brouillon partiel n'est enregistré. Le modèle ne
choisit toujours ni fournisseur, ni compte, ni version.

Le profil Fluxo recherche aussi le catalogue long-tail Composio. Une application
peut donc être connectée avant que ses actions ne soient certifiées. Connexion
OAuth et permission d'exécution restent deux frontières distinctes : une app
connectée n'autorise jamais automatiquement ses outils. OOMOL reste le coffre
alternatif et n'est sélectionné comme runtime que si le manifeste contient des
contrats OOMOL exacts.

API : `/api/automations/managed/create`, `/list` et `/state`. L'activation exige
le worker, un provider prêt et le manifeste privé ; sinon le brouillon reste
visible mais inexécutable.

## Déclencheurs événementiels durables

L'IR directe accepte désormais des événements Composio revus (Gmail, Slack,
Notion et Google Sheets). Un trigger fournisseur est lié à un seul graphe et un
seul workspace. Les livraisons arrivent sur `/api/webhooks/composio` et sont :

- vérifiées en HMAC-SHA256 sur le corps brut, avec une tolérance de 300 secondes ;
- refusées si le slug ou l'instance de trigger ne correspond pas au catalogue ;
- dédupliquées par l'identifiant de message fournisseur ;
- chiffrées au repos, louées atomiquement par le worker et reprises après crash ;
- injectées dans le DAG uniquement via une référence typée `$trigger` ;
- absentes des réponses publiques, des journaux et des métriques de run.

En production, créer une fois l'abonnement webhook Composio vers
`https://<domaine-fluxo>/api/webhooks/composio`, conserver le secret retourné
dans `COMPOSIO_WEBHOOK_SECRET`, puis seulement activer les graphes événementiels.
Une URL locale n'est volontairement pas acceptée par Composio. HubSpot reste
hors de cette première surface événementielle : ses triggers disponibles exigent
actuellement un `app_id` et une `developer_api_key` propres au client développeur.

En production, `FLUXO_PUBLIC_BASE_URL` doit être une origine HTTPS exacte. Les clés restent uniquement dans `.env`/le gestionnaire de secrets serveur.

## Pourquoi garder la possibilité d'un OAuth Fluxo natif

Un coffre managé est le meilleur compromis pour le long tail. Créer 500 apps OAuth Fluxo n'est pas rationnel. Pour les 3–5 intégrations les plus utilisées, une app native peut toutefois devenir utile pour :

- afficher **Fluxo** sur l'écran de consentement ;
- demander exactement les scopes nécessaires et obtenir des quotas dédiés ;
- éviter le coût, la latence et la panne d'un proxy tiers sur le gros volume ;
- maîtriser résidence des données, DPA, audit et révocation ;
- réduire le verrouillage fournisseur et le risque d'un changement de prix/conditions.

La cible est donc hybride : coffre managé pour la largeur du catalogue, OAuth Fluxo seulement pour les connecteurs qui justifient réellement l'investissement.

## Références de contrat

- Composio Managed Auth : https://docs.composio.dev/toolkits/managed-auth
- Composio Connect Links et comptes : https://docs.composio.dev/reference/v3/api-reference/connected-accounts
- OOMOL ProjectConnector : https://github.com/oomol-lab/connector-sdk
- OpenConnector (self-hosted, OAuth apps à fournir soi-même) : https://github.com/oomol-lab/open-connector
