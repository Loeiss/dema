# Guide : brancher toutes les connexions dans ton n8n

Objectif : connecter une fois pour toutes les comptes de TEST dans ton n8n
(VPS `72.60.88.134`), pour que les workflows livrés s'exécutent en vrai
(mode « comptes dorés ») et que la campagne vérifie les vrais outputs.

Règle d'or : **comptes de test dédiés uniquement** (jamais ton Gmail perso —
les workflows envoient de vrais emails et créent de vrais fichiers), et les
clés se collent **directement dans n8n**, jamais dans un chat ou un fichier.

---

## Étape 0 — Mettre ton n8n en HTTPS (prérequis Google, ~15 min)

Google refuse les redirections OAuth vers du HTTP sur une IP publique.
Ton VPS utilise déjà sslip.io (comme paris.72-60-88-134.sslip.io) : on fait pareil.

Sur le VPS (SSH) :

```bash
# 1. un domaine gratuit qui pointe déjà sur ton IP :
#    n8n.72-60-88-134.sslip.io  (rien à configurer, sslip.io résout tout seul)

# 2. nginx en façade (si pas déjà installé : apt install nginx certbot python3-certbot-nginx)
cat > /etc/nginx/sites-available/n8n <<'EOF'
server {
    server_name n8n.72-60-88-134.sslip.io;
    location / {
        proxy_pass http://127.0.0.1:5678;      # port n8n par défaut
        proxy_set_header Host $host;
        proxy_set_header Upgrade $http_upgrade; # websockets éditeur
        proxy_set_header Connection "upgrade";
        proxy_http_version 1.1;
    }
    listen 80;
}
EOF
ln -sf /etc/nginx/sites-available/n8n /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx

# 3. certificat HTTPS automatique
certbot --nginx -d n8n.72-60-88-134.sslip.io

# 4. dire à n8n sa nouvelle adresse (selon ton installation) :
# - si Docker : ajouter aux variables d'environnement du conteneur :
#     N8N_EDITOR_BASE_URL=https://n8n.72-60-88-134.sslip.io
#     WEBHOOK_URL=https://n8n.72-60-88-134.sslip.io
#   puis recréer le conteneur.
# - si npm/pm2 : exporter ces deux variables puis redémarrer n8n.
```

Vérification : ouvre https://n8n.72-60-88-134.sslip.io — cadenas vert, éditeur OK.

---

## Étape 1 — Compte Google de test + OAuth (Gmail, Sheets, Drive, Calendar, Docs)

1. Crée un compte Google **de test** (ex. `fluxo.test.xxx@gmail.com`).
2. Va sur https://console.cloud.google.com **connecté avec ce compte de test** :
   - « Créer un projet » → nom `fluxo-test`.
   - Menu « API et services » → « Bibliothèque » → active UNE PAR UNE :
     **Gmail API, Google Drive API, Google Sheets API, Google Calendar API, Google Docs API**.
   - « Écran de consentement OAuth » → External → renseigne le nom `fluxo-test`
     et ton email → dans « Utilisateurs de test », ajoute l'adresse du compte de test.
   - « Identifiants » → « Créer des identifiants » → « ID client OAuth » →
     type **Application Web**.
3. Dans n8n : « Credentials » → « Add credential » → cherche **Gmail OAuth2**.
   La fenêtre affiche une **OAuth Redirect URL** (…/rest/oauth2-credential/callback) :
   copie-la, retourne dans Google Cloud → ton ID client OAuth → « URI de
   redirection autorisés » → colle-la → Enregistrer.
4. Copie le **Client ID** et le **Client Secret** de Google dans le credential
   n8n → « Sign in with Google » → connecte le **compte de test** → Autoriser.
5. Répète l'opération 3-4 pour : **Google Sheets OAuth2, Google Drive OAuth2,
   Google Calendar OAuth2, Google Docs OAuth2** — même Client ID/Secret,
   juste un credential n8n par service (2 min chacun).

---

## Étape 2 — Slack (sans HTTPS requis, 5 min)

1. Connecté à ton espace Slack de test : https://api.slack.com/apps →
   « Create New App » → « From scratch » → nom `Fluxo`, ton workspace.
2. Menu « OAuth & Permissions » → section **Bot Token Scopes** → ajoute :
   `chat:write`, `chat:write.public`, `channels:read`, `channels:join`, `files:write`.
3. En haut de la même page : « Install to Workspace » → Autoriser.
4. Copie le **Bot User OAuth Token** (commence par `xoxb-`).
5. Dans n8n : Credentials → « Slack API » → colle le token (type Access Token).
6. Dans Slack, crée les canaux de test (`#veille`, `#analyses`) et invite le
   bot : dans le canal, tape `/invite @Fluxo`.

---

## Étape 3 — OpenAI (pour les nœuds LLM des workflows)

1. https://platform.openai.com → API keys → « Create new secret key »
   (mets 5-10 $ de crédit, largement assez pour les tests).
2. n8n : Credentials → « OpenAI » → colle la clé.

---

## Étape 4 — Podio (pour tes workflows Collecticity)

1. Dans Podio, ouvre l'app « Projets Obligataire » → clé à molette →
   « Développeur » : note l'**app ID** et l'**app token** (idem pour
   « Institutionnels » et « Structures »).
2. Ces tokens se donnent au déploiement Fluxo quand il les demande
   (ou en credential « Header Auth » dans n8n si tu préfères).

---

## Étape 5 — Me prévenir

Quand les étapes 0-2 sont faites (Google + Slack suffisent pour commencer),
dis-le moi : je câble le mode « comptes dorés » — la campagne déploiera
chaque build dans ton n8n de test, l'exécutera pour de vrai, et notera les
VRAIS outputs (email parti, ligne écrite, fichier créé) au lieu de seulement
vérifier la configuration.
