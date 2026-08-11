# Spike Pipedream Connect — couche d'intégrations Fluxo

## Décision d'architecture

Pipedream n'est pas le nouveau cerveau de Fluxo. Il est un fournisseur de
comptes, d'actions et de déclencheurs authentifiés derrière un contrat interne
réversible.

DEMA conserve :

- la compréhension de la demande et le graphe d'automatisation ;
- le choix entre connecteur, code isolé et agent navigateur ;
- les tests sur données réelles et la capture des effets d'écriture ;
- les contrats métier, la classification des erreurs et les réparations ;
- le suivi du cycle de vie et, plus tard, la génération de petits logiciels.

Le code du registre public Pipedream n'est pas copié. Fluxo utilise uniquement
les API Connect officielles et des identifiants de comptes opaques.

## Mise en route locale

1. Créer un projet Pipedream Connect et un client OAuth d'API.
2. Copier `.env.example` vers `.env` et renseigner :

   ```dotenv
   PIPEDREAM_CLIENT_ID=...
   PIPEDREAM_CLIENT_SECRET=...
   PIPEDREAM_PROJECT_ID=proj_...
   PIPEDREAM_ENVIRONMENT=development
   FLUXO_PUBLIC_BASE_URL=http://localhost:8800
   # Vide par défaut : à remplir seulement après certification d'une lecture.
   PIPEDREAM_READ_ACTIONS=
   ```

3. Démarrer Fluxo normalement et ouvrir **Profil → Mes informations**.
4. Utiliser **Connecter une application**. Fluxo crée côté serveur un jeton
   Connect de dix minutes, limité aux opérations de connexion de comptes.

Le serveur limite ce pilote aux six applications affichées dans le profil :
Google Drive, Google Sheets, Gmail, HubSpot, Notion et Slack. Un slug valide
mais absent de cette liste est refusé avant tout appel Pipedream.

Le navigateur ne reçoit jamais le client secret Pipedream, un access token
serveur, un token OAuth Google/HubSpot/Notion, ni l'identifiant d'un autre
espace. Il reçoit seulement le lien de connexion court prévu par Pipedream.

## Isolation

L'identité externe Pipedream est dérivée côté serveur du `workspace_id` de la
session Fluxo. Elle n'est jamais acceptée depuis le corps HTTP. Toutes les
listes, suppressions, configurations et exécutions sont resserrées sur cette
identité.

Fluxo ne demande jamais `include_credentials=true`. Une action référence le
compte par `authProvisionId`; Pipedream injecte le credential au moment de
l'appel.

## Représentation indépendante du runtime

Une étape d'intégration est stockée dans l'IR DEMA, pas sous forme d'objet SDK :

```json
{
  "kind": "integration_action",
  "provider": "pipedream",
  "component_key": "google_sheets-add-single-row",
  "component_version": "1.2.3",
  "account_ref": "apn_xxx",
  "effect": "write",
  "inputs": {}
}
```

La version est obligatoire afin qu'un workflow testé ne bascule pas
silencieusement sur une nouvelle implémentation du composant.

## Règles de sandbox

- `read` : peut être exécuté sur une ressource de test autorisée ;
- `write` et `destructive` : capturés pendant le dry-run, jamais envoyés ;
- la production n'effectue un retry d'écriture que si le contrat Fluxo de
  l'action prouve son idempotence ;
- les annotations Pipedream aident le classement mais ne remplacent pas un
  contrat métier Fluxo.

Une étiquette `effect: read` produite par un modèle ne suffit jamais. L'action
et sa version exacte doivent également figurer dans `PIPEDREAM_READ_ACTIONS`,
après audit Fluxo. Sans ce contrat serveur, le routeur et l'adaptateur refusent
tous les deux l'exécution. Les étapes `code` et `browser` sont représentables
dans l'IR, mais restent non exécutables tant que leurs runtimes isolés avec
capture des effets ne sont pas branchés.

Une exception de production strictement bornée existe maintenant pour la
famille HubSpot « Appelé » → upsert Sheets → récapitulatif Gmail. Elle ne passe
pas par le routeur sandbox générique : elle possède son catalogue exact, son
worker durable, ses gates d'écriture et son outbox. Voir
`docs/PIPEDREAM_MANAGED_RUNTIME.md`.

## Limite de privilèges du spike

Le jeton serveur demande actuellement `connect:*` : les endpoints d'actions
Pipedream ont refusé le scope granulaire documenté `connect:actions:*` pendant
le test réel. Ce wildcard reste borné au projet Connect (jamais au workspace
Pipedream entier) et est toléré **uniquement pour le spike/pilote de
développement**. Ce n'est ni une autorisation générale donnée au moteur ni une
certification de production. Le Connect token remis au navigateur est
distinct, expire après dix minutes et reste limité à
`connect:accounts:read connect:accounts:write`.

Dans le routeur général, `/actions/run` reste fermé sauf si le plan sélectionne
Pipedream, si l'effet est `read` et si le couple composant/version figure dans
la liste serveur pré-auditée. Les écritures générales restent capturées. La
seule exception est la tranche gérée documentée ci-dessus ; son activation
réelle reste bloquée jusqu'au test avec trois comptes de pilote et au passage
Pipedream Production.

## Critères avant bascule depuis n8n

Le spike ne sera considéré comme validé qu'après un test réel démontrant :

1. deux espaces Fluxo ne peuvent pas voir ou utiliser leurs comptes respectifs ;
2. une action de lecture retourne des données réelles ;
3. une action d'écriture est capturée en sandbox puis exécutée une seule fois en
   validation contrôlée ;
4. une erreur volontaire revient avec assez de contexte expurgé pour alimenter
   le réparateur ;
5. un composant est exécuté avec la même version que celle testée ;
6. la suppression du compte empêche toute nouvelle exécution.

Le mode `development` permet de construire ce test. Une décision de production
nécessitera ensuite de confirmer par écrit les tarifs, limites, clients OAuth
gérés, résidence des données et conditions d'usage client-facing.
