# Brief Léo — front Fluxo (à donner tel quel à ton Claude)

Contexte : Fluxo, générateur d'automatisations n8n vérifiées. Le front vit dans
`site/app.html` (et pages sœurs) sur le VPS `72.60.88.134`, dossier `/opt/fluxo/site/`,
servi derrière basic-auth sur https://72-60-88-134.sslip.io. Le back (`site/server.py`)
est le périmètre de Loeis/son Claude : **ne pas le modifier** — toutes les API dont tu
as besoin existent déjà. Déploiement : `rsync` de tes fichiers vers `/opt/fluxo/site/`
(pas de restart nécessaire pour le statique). Jamais de secret dans git ni dans le code.

## Tâche 1 — Bouton « Arrêter » réel
Aujourd'hui le bouton abandonne seulement le suivi ; le build continue de brûler des
tokens. Nouvel endpoint disponible :
- `POST /api/cancel` body `{"job": "<id du job en cours>"}` → `{"ok": true, "message": ...}`
  (ou `{"ok": false, "error": "job inconnu"}`).
Le front doit l'appeler en plus d'arrêter le polling, et afficher « Construction
annulée » dans le fil.

## Tâche 2 — Bouton « Tester à blanc chez moi » (le gros morceau)
Nouveau mode sandbox : le workflow est testé sur le n8n DU client (ses comptes, ses
vraies données en lecture) mais AUCUN envoi ne part — les nœuds d'envoi sont capturés.
- `POST /api/dry-run` body :
  `{"workflow": <json du workflow livré>, "n8n_url": "<url n8n du client>",
    "api_key": "<clé API n8n du client>", "ask": "<la demande d'origine, optionnel>"}`
- Réponse : `{"ok": true, "statut": "success|error", "captures": [{"noeud", "cible",
  "contenu"}], "envois_neutralises": [...], "verdict_client": {...} | null, "message"}`
UI attendue : après livraison (si le client a connecté son n8n), proposer « Tester à
blanc » → afficher chaque capture comme une carte « Ce qui serait parti » (destinataire
+ contenu), et le `verdict_client` (client_pret / conditionnel / echec avec la liste
`exigences`). Le workflow de test est auto-supprimé côté n8n : rien à nettoyer.

## Tâche 3 — Scan du n8n client dans le parcours questions
(Chantier que tu as pris : pré-remplir/supprimer des questions grâce à ce que le client
possède déjà.) La donnée existe côté back : quand `client_n8n {url, key}` est fourni au
build, le moteur lit l'inventaire des comptes (étiquettes seulement, jamais de secret).
Côté front : stocker url+clé n8n du client au moment de la connexion (localStorage
actuel), les passer dans les appels `/api/build` (`client_n8n`) ET `/api/dry-run`, et
dans l'étape questions, masquer les questions de type « quel canal ? » quand
l'inventaire n'offre qu'une seule option évidente.

## Garde-fous
- Léo ne touche que `site/*.html|css|js` — pas `server.py`, pas `eval/`.
- Tester après chaque déploiement sur le site réel (basic-auth), en navigation privée.
- La clé OpenRouter n'est JAMAIS nécessaire côté front : toute l'IA passe par le back.
  Pour tes tests locaux d'IA, ta clé perso dédiée (plafonnée) — jamais celle de prod.
