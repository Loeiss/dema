# Coffres OAuth managés de Fluxo

État vérifié le 11 août 2026.

Fluxo peut désormais présenter trois coffres interchangeables dans **Mon profil → Mes informations** :

| Coffre | Connexion OAuth | Liste des comptes | Révocation depuis Fluxo | Exécution générique |
|---|---:|---:|---:|---:|
| Composio Managed Auth | oui | oui | oui | bloquée tant que les actions ne sont pas certifiées |
| OOMOL Hosted ProjectConnector | oui | oui, depuis les références Fluxo | non, endpoint public absent | bloquée tant que les actions ne sont pas certifiées |
| Pipedream Connect | oui | oui | oui | uniquement les contrats déjà certifiés |

La préférence `FLUXO_MANAGED_AUTH_DEFAULT` choisit seulement l'option affichée par défaut. Le navigateur envoie toujours le fournisseur explicitement ; le serveur ne bascule jamais un compte vers un autre coffre en cas de panne.

## Frontière de sécurité

- l'identité fournisseur est dérivée du `workspace_id` authentifié, jamais du corps HTTP ;
- les jetons OAuth ne passent jamais dans Fluxo ;
- les réponses de compte sont réduites à `id`, application, libellé et santé ;
- les URL d'autorisation sont revalidées par hôte exact au niveau du fournisseur **et** de la route HTTP ;
- Composio et OOMOL n'exécutent encore aucune action depuis l'IR générique ;
- OOMOL conserve localement seulement les identifiants opaques de requête/compte dans un SQLite `0600` ;
- l'absence d'API OOMOL de révocation est affichée honnêtement : supprimer la référence locale ne révoquerait pas l'autorisation réelle.

## Configuration

```env
COMPOSIO_API_KEY=
COMPOSIO_ENVIRONMENT=development
OOMOL_PROJECT_API_KEY=oo_proj_...
OOMOL_ENVIRONMENT=development
FLUXO_OOMOL_CONNECTION_DB=
FLUXO_MANAGED_AUTH_DEFAULT=composio
```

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
