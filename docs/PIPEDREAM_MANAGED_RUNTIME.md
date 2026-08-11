# Runtime Pipedream géré — première tranche

## Ce qui existe réellement

Fluxo sait désormais représenter, compiler, planifier et reprendre après un
redémarrage une seule famille bornée :

> toutes les 30 minutes, rechercher dans HubSpot les contacts dont un statut
> vaut « Appelé », faire un upsert dans Google Sheets par identifiant de contact,
> puis envoyer un récapitulatif Gmail uniquement si une ligne a changé.

Ce chemin n'utilise pas n8n. Il utilise trois composants Pipedream exacts :

| Opération | Composant certifié | Effet |
|---|---|---|
| Recherche HubSpot | `hubspot-search-crm@1.1.11` | lecture |
| Upsert Sheets | `google_sheets-upsert-row@0.1.20` | écriture idempotente |
| Récapitulatif Gmail | `gmail-send-email@0.3.2` | écriture non rejouée |

Le catalogue est possédé par le code Fluxo. La découverte du registre ne peut
jamais autoriser automatiquement une nouvelle action ou une nouvelle version.

## Isolation et reprise

- Pipedream conserve les credentials OAuth ; Fluxo ne possède que des
  références de comptes opaques.
- Chaque résolution de compte utilise le `workspace_id` issu de la session
  HttpOnly. Aucune identité d'entreprise fournie par le navigateur n'est prise
  en compte.
- La configuration métier est chiffrée dans SQLite avec une clé Fernet dédiée.
- Les identifiants HubSpot et clés d'outbox sont persistés uniquement sous forme
  de HMAC ; les noms, emails, téléphones et sorties d'actions ne sont pas
  journalisés.
- Le lease durable reprend le même run après un crash. L'upsert Sheets est
  rejouable ; un email `in_flight`, `sent` ou `unknown` n'est jamais renvoyé
  automatiquement.
- Une pause est vérifiée avant chaque écriture, y compris quand le run avait
  déjà été réclamé par le worker.

## Verrous de production

Le worker reste fermé tant que les conditions suivantes ne sont pas toutes
réunies :

```dotenv
PIPEDREAM_ENVIRONMENT=production
PIPEDREAM_READ_ACTIONS=hubspot-search-crm@1.1.11
PIPEDREAM_WRITE_ACTIONS=google_sheets-upsert-row@0.1.20,gmail-send-email@0.3.2
FLUXO_PIPEDREAM_WRITES_ENABLED=1
FLUXO_PIPEDREAM_WORKER=1
FLUXO_AUTOMATION_ENCRYPTION_KEY=<clé Fernet privée>
FLUXO_PIPEDREAM_MONTHLY_ACTION_LIMIT=9000
FLUXO_PIPEDREAM_WORKSPACE_ACTION_LIMIT=2000
```

Le mode développement peut exécuter la lecture certifiée et capturer toutes
les écritures. Il ne peut pas envoyer un email ni modifier une feuille.

Chaque appel `actions/run` réserve irréversiblement une unité dans un compteur
mensuel atomique. Le plafond global par défaut (9 000) garde une marge sous les
10 000 crédits inclus du plan Connect ; le plafond par entreprise évite qu'un
seul client consomme tout le pilote. À une fréquence de 30 minutes, la lecture
seule représente jusqu'à 1 440 actions par entreprise et par mois : cette
architecture convient donc à quelques pilotes, pas encore à 20 clients sans
mesure d'usage et tarification d'overage.

## Ce que cela ne prouve pas encore

Le code et les tests locaux prouvent l'isolation, l'idempotence et la reprise
avec un fournisseur simulé. La vérification en lecture seule du 11 août 2026 a
confirmé que les trois versions publiques existent toujours et conservent leurs
annotations attendues. En revanche, aucun compte Pipedream n'est actuellement
connecté à l'espace Fluxo local : aucune lecture HubSpot réelle, aucun upsert de
feuille test et aucun email test n'ont donc été exécutés.

Cette tranche n'est pas un routeur universel. Le moteur général doit encore
produire cette IR depuis une demande libre, disposer d'autres compilateurs
certifiés et arbitrer étape par étape entre Pipedream, n8n, code isolé et
navigateur. Le code et le navigateur restent volontairement non certifiés.
