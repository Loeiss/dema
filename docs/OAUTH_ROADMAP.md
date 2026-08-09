# OAuth embarqué Fluxo — prérequis et plan de mise en service

Objectif : le client autorise Google, Microsoft, Slack ou Notion depuis Fluxo,
dans la fenêtre officielle du fournisseur. Il ne reçoit ni URL n8n, ni clé API
n8n, ni éditeur n8n.

## Ce qui est déjà prêt dans le code

`site/oauth.py` est le registre unique des fournisseurs. Les valeurs sensibles
restent dans l'environnement du serveur : aucune clé ne passe dans le navigateur,
le JSON d'un workflow ou Git.

Par défaut l'état est `n8n_credential`, qui est le comportement réellement
disponible aujourd'hui. Un fournisseur ne devient `fluxo_direct` que si le
serveur a un domaine HTTPS et ses deux variables secrètes. Ce statut seul ne
déclenche pas encore une autorisation : il évite précisément d'afficher un faux
bouton « Connecter ».

## Pilote Google local déjà implémenté

Une fois les variables ci-dessous présentes, `GET
/api/oauth/google/start` lance la fenêtre officielle Google et le callback
`/api/oauth/google/callback` échange le code côté serveur. Le token est chiffré
avec Fernet puis écrit dans `data/oauth_google_local_pilot.json`; il n'est jamais
renvoyé au navigateur.

```dotenv
FLUXO_OAUTH_GOOGLE_CLIENT_ID=...
FLUXO_OAUTH_GOOGLE_CLIENT_SECRET=...
FLUXO_OAUTH_GOOGLE_REDIRECT_URI=http://localhost:8800/api/oauth/google/callback
FLUXO_OAUTH_TOKEN_ENCRYPTION_KEY=...
```

Le premier flux était volontairement limité à **un pilote local**. Fluxo dispose
maintenant de sessions serveur opaques (`HttpOnly`) et chaque nouvelle connexion
Google est chiffrée puis rattachée à l'espace serveur de l'utilisateur ; aucun
`user_id` issu de localStorage n'est accepté. Le bridge Google crée désormais
les quatre credentials n8n natifs (Gmail, Sheets, Drive, Agenda) à partir du
coffre du bon espace Fluxo. Chaque mapping porte un identifiant d'espace à sens
unique, les nœuds Google sont réécrits vers ce mapping au déploiement, et un
workflow ne peut être mis à jour que depuis son espace propriétaire.

Cela protège la frontière Fluxo, mais ne transforme pas une instance n8n
partagée en produit multi-tenant prêt à vendre : l'isolation d'infrastructure
et la licence embedded restent à résoudre avec n8n avant d'accueillir des
entreprises externes.

## Décision commerciale à obtenir avant implémentation

La réponse d'n8n sur la licence d'embedded/white-label et l'isolation par client.
Elle déterminera s'il faut :

1. une instance n8n isolée par entreprise ;
2. une instance multi-tenant avec séparation stricte des credentials ; ou
3. garder temporairement le n8n du client.

Sans cette réponse, démarrer un SaaS cachant n8n serait juridiquement et
opérationnellement prématuré.

## Pré-requis techniques, sans paiement obligatoire

1. Déployer Fluxo sur un domaine HTTPS stable, par exemple
   `https://app.fluxo.fr`.
2. Créer une application OAuth *Fluxo* chez chaque fournisseur. Les inscriptions
   développeur Google, Microsoft, Slack et Notion sont généralement gratuites ;
   certaines vérifications et quotas arrivent ensuite selon les scopes et le
   volume.
3. Déclarer une redirection par fournisseur, par exemple
   `https://app.fluxo.fr/api/oauth/google/callback`.
4. Ajouter seulement sur le serveur (jamais dans Git) :

   ```dotenv
   FLUXO_PUBLIC_BASE_URL=https://app.fluxo.fr
   FLUXO_OAUTH_GOOGLE_CLIENT_ID=...
   FLUXO_OAUTH_GOOGLE_CLIENT_SECRET=...
   ```

   Les noms existent aussi pour Microsoft, Slack et Notion.
5. Chiffrer les tokens par tenant, limiter les scopes, permettre la révocation,
   puis créer/rattacher le credential dans l'espace n8n du bon client côté
   serveur.

## Ordre d'implémentation recommandé

1. Google Gmail + Drive + Sheets (un même consentement, les plus demandés).
2. Notion : connexion puis découverte des bases et des propriétés, pour
   supprimer les mappings inventés.
3. HubSpot et Slack.
4. Tableau de bord Fluxo : statut de connexion, dernière exécution, consommation
   et désactivation, sans lien vers n8n.

Chaque fournisseur devra avoir : callback anti-CSRF (`state`), PKCE lorsque
supporté, tokens chiffrés, test d'intégration sandbox et révocation testée.
