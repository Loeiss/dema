# Fluxo — Documentation technique complète

> Pour le partenaire technique : ce document couvre l'INTÉGRALITÉ du projet,
> fichier par fichier, mécanisme par mécanisme. Il a été généré par lecture
> ligne à ligne du code réel (juillet 2026), puis assemblé sans résumé.

## 1. Vue d'ensemble

**Fluxo** génère des automatisations n8n *vérifiées* : l'utilisateur décrit son
besoin en français, Fluxo pose les questions de cadrage, construit le workflow
n8n complet, **l'exécute réellement** (les sources sans clé sont appelées sur de
vraies données), répare ce qui casse, et ne livre que du prouvé — le reste est
signalé honnêtement (« compte à connecter », « à choisir au déploiement »).

### Architecture en un schéma

```
Navigateur (site/app.html — le studio)
   │  POST /api/questions /plan /build /status /modify /repair ...
   ▼
site/server.py (HTTP, port 8800)                ← LE CŒUR (~4000 lignes)
   ├─ intake (eval/intake.py)      questions + plan en français
   ├─ génération LLM (_or_call → OpenRouter : DeepSeek Flash / Sonnet / Opus)
   ├─ règles (_BUILD_SYS) + réparations déterministes (_fix_*)
   ├─ vérification sandbox (_ce_execute : exécute le graphe sur vraies données)
   ├─ contrôles de complétude (_config_gaps) + remplissage (_fill_config_gaps)
   ├─ crédits réels (BuildMeter) + recettes/leçons (auto-apprentissage)
   ▼
n8n de l'utilisateur (déploiement 1 clic, credentials OAuth côté n8n)

Machine de durcissement (eval/) — tourne hors produit :
  campaign.py (corpus marché) → live_verify.py (exécution réelle, comptes dorés)
  → output_judge.py (substance des livrables) → lessons_queue → selftest.py
  (batterie anti-régression) → règles dans _BUILD_SYS
```

### Lancer le projet

```bash
cd n8n-verified
nohup python3 site/server.py > /tmp/fluxo_server.log 2>&1 &   # port 8800
# variable optionnelle : FLUXO_CAMPAIGN=1 (désactive le rate-limit en local)
# la clé OpenRouter est lue depuis .env (OPENROUTER_API_KEY=...)
open http://127.0.0.1:8800/index.html
```

### Métriques actuelles (14 juillet 2026)

- Corpus de 78 prompts issus de la vraie demande marché (Upwork/Fiverr/Codeur) :
  **92 % tout-vert au premier coup** (simple 93 %, moyen 100 %, complexe 75 %)
- Exécution réelle dans le n8n de test : 7-10 complexes/12 exécutés selon les
  passages, emails/feuilles/docs réellement produits
- Coût de génération : ~0,01-0,35 € par workflow selon complexité
- 4 juges empilés : sandbox → activation n8n → exécution réelle → substance

---


## 2. Le serveur — site/server.py

# Documentation Fluxo — pages du site (`/Users/loeismaire/Desktop/n8n-verified/site/`)

Documentation destinée à un partenaire technique qui modifie le code sans contexte préalable. Tout ce qui suit a été lu dans les fichiers réels, rien n'est deviné.

---

## 0. Vue d'ensemble : comment le site fonctionne

**Architecture.** Site statique multi-pages en HTML/CSS/JS vanilla, sans framework, sans build. Chaque page est autonome (HTML + `<script>` embarqué en bas de page) et charge :
- `style.css` — feuille de style unique partagée (~55 Ko), contient tous les styles (landing « prime », app shell, cartes, chooser, etc.) ;
- `layout.js` — script partagé chargé sur **toutes** les pages, qui reconstruit le nav et le footer selon l'état de connexion (voir §1).

**Serveur.** `server.py` (Python stdlib, `ThreadingHTTPServer`, aucun framework) sert à la fois les fichiers statiques (`do_GET`, ligne 4018 : `/` → `index.html`, content-type déduit du suffixe — attention, `.json` est servi en `text/plain`, ce qui marche quand même avec `fetch().json()`) et l'API (`do_POST`, ligne 4030, chaîne de `elif` sur `/api/...`). Lancement : `python3 site/server.py`, écoute sur `http://127.0.0.1:8800` (variables d'env `FLUXO_PORT`, `FLUXO_HOST`, ligne 4245-4251). **Les pages qui appellent `/api/...` (projets.html, profil.html, app.html) ne fonctionnent que servies par server.py** — en `file://` ou via un autre serveur statique, les fetch API échouent.

**« Backend » de session : localStorage.** Il n'y a **aucune base de données ni session serveur**. Tout l'état utilisateur vit dans le `localStorage` du navigateur. C'est le point central à comprendre avant toute modification. Inventaire complet des clés :

| Clé | Contenu | Écrite par | Lue par |
|---|---|---|---|
| `fluxo_user` | email = marqueur de session | connexion.html `done()` | toutes les pages (garde de connexion) |
| `fluxo_name` | nom affiché | profil.html `saveAccount()` | index, projets, profil, layout.js |
| `fluxo_org` | nom d'organisation | profil.html `saveOrg()` | profil.html |
| `fluxo_tz` | fuseau horaire | profil.html `savePrefs()` | profil.html |
| `credits` | solde numérique, défaut 8000 | connexion.html (init), app.html `spend()`, credits/profil (`reset`) | index, projets, credits, profil, app, layout.js |
| `fluxo_runs` | tableau JSON des automatisations (max 30, `slice(0,30)`) | app.html `saveRun()`, projets.html `importN8n()`/`del()` | projets.html, app.html |
| `fluxo_seed_ask` | texte tapé sur l'accueil projets | projets.html `startFromHome()` | app.html (consommé puis supprimé) |
| `fluxo_resumeId` | id du run à rouvrir dans le studio | projets.html `open_()` | app.html (consommé puis supprimé) |
| `fluxo_n8n_url` / `fluxo_n8n_key` | connexion n8n de l'utilisateur | projets.html `listN8n()`, profil.html `verifyPlatform('n8n')`, app.html | projets, profil, app |
| `fluxo_platforms` | objet `{n8n:{url,key,detail,verifiedAt}, make:{...}}` | profil.html `verifyPlatform()` | profil.html |
| `fluxo_members` | membres d'équipe invités | profil.html `inviteMember()` | profil.html |
| `fluxo_apikeys` | clés API Fluxo `[{name,key,date}]` | profil.html `genApiKey()` | profil.html |
| `fluxo_ref_pending` | code parrain capté via `?ref=` | layout.js (IIFE affiliation) | connexion.html `done()` |
| `fluxo_refs` | filleuls `[{who,ref,date}]` | connexion.html `done()` | profil.html `initAffil()` |
| `fluxo_accounts` | comptes mémorisés du chooser | chooser.js `rememberAccount()` | chooser.js |
| `fluxo_email`, `fluxo_keyvault`, `fluxo_credvault` | « coffre » email de livraison + clés API sources | app.html (capture pendant la construction) | profil.html `renderVault()` |
| `fluxo_profile` | réponses au profil métier | app.html | app.html |

**Garde de connexion.** Modèle uniforme : `if(!localStorage.fluxo_user){ location.href='connexion.html'; }` en tête de script sur projets.html (l.67), credits.html (l.78), profil.html (l.166) et app.html (l.231). connexion.html fait l'inverse **dans le `<head>`** (avant tout rendu, `location.replace('projets.html')`) pour éviter le flash.

**Convention de style (imposée par le propriétaire du projet)** : ton sobre, zéro emoji dans l'UI, pas de tirets cadratins, textes en français. Le design de la landing est un clone fidèle de primeui.com (tokens et structure extraits de leur source). Ne pas « moderniser » le style sans accord.

---

## 1. Dépendances partagées (à connaître avant de toucher aux pages)

### 1.1 `layout.js` (154 lignes) — chargé par TOUTES les pages
Quatre responsabilités :

1. **`initNav()`** (l.6-39) : trouve `nav .links` et **remplace entièrement son innerHTML**. Connecté → liens « Mes automatisations / Sécurité / X crédits » + avatar avec menu déroulant `.acct-menu` (Mon profil, Crédits, Affiliation, Se déconnecter — le logout supprime `fluxo_user` et renvoie à index.html). Non connecté → « Créer / Sécurité / Crédits / Se connecter ». Conséquence : **tout lien mis en dur dans `nav .links` d'une page est écrasé au chargement** (sauf sur index.html et projets.html qui n'ont pas de `nav .links` standard — index utilise `.p-header #pRight` avec son propre script, projets utilise l'app shell). La classe `navactive` marque la page courante.
2. **`initFooter()`** (l.41-82) : remplace le contenu de `<footer>` (même vide) par le footer riche 5 colonnes (Produit / Sécurité / Légal / Aide) + baseline « © 2026 Fluxo... Hébergé dans l'Union européenne ». C'est pour ça que securite.html, conditions.html, profil.html, index.html ont un `<footer></footer>` vide ou minimal : layout.js le remplit. Les liens du footer pointent vers conditions.html avec ancres `#confidentialite`, `#cookies`, `#mentions` — **ne pas renommer ces ids dans conditions.html**.
3. **`initSmartLinks()`** (l.86-93) : si connecté, réécrit tous les `a[href="connexion.html"]` (vers app.html si le texte contient « commencer », sinon projets.html).
4. **Capture d'affiliation** (l.101-106) : IIFE qui lit `?ref=` dans l'URL de n'importe quelle page et le stocke dans `fluxo_ref_pending` si non connecté.
5. **`window.toast(msg)`** (l.109-115) : feedback global non bloquant, utilisé partout à la place d'`alert()`. Crée/réutilise un div `.toast` (style dans style.css).
6. **`window.fluxoAttachVoice(btn, target)`** (l.120-145) : dictée vocale via `SpeechRecognition` natif (fr-FR), aucun appel externe ; le bouton se cache si le navigateur ne supporte pas ; nécessite HTTPS ou localhost. Auto-branché sur tout `[data-voice="idDuChamp"]` au DOMContentLoaded (l.148-153) — projets.html rebranche à la main car son champ est rendu dynamiquement.

### 1.2 `config.js`
`window.FLUXO_CONFIG` avec **un vrai `GOOGLE_CLIENT_ID` renseigné** (`1012686584232-...apps.googleusercontent.com`), plus `FACEBOOK_APP_ID` et `APPLE_CLIENT_ID` vides. Utilisé uniquement par connexion.html. Si l'ID est vidé, la page retombe automatiquement sur le sélecteur de démonstration.

### 1.3 `chooser.js`
Sélecteur de compte **façon Google, entièrement factice** (plein écran sombre, imitation visuelle du chooser Google : logo coloré, « Sélectionnez un compte »). API : `openChooser({provider, appName, onPick:(email)=>{}})`. Comptes proposés = `localStorage.fluxo_accounts` (mémorisés, max 5 via `rememberAccount()`), sinon le compte courant + `demo@fluxo.fr`. « Utiliser un autre compte » révèle un input email. Injecte son propre CSS (`CHOOSER_CSS`) dans `<head>`. C'est le repli de connexion quand Google Identity n'est pas chargé. Attention : les emails y sont injectés en innerHTML sans échappement (risque XSS théorique limité, valeurs locales).

### 1.4 `app.html` (hors zone mais lié)
Le « studio » de création (1468 lignes). Interactions avec la zone : garde de connexion (l.231) ; consomme `fluxo_seed_ask` (l.1445-1449) et `fluxo_resumeId` (l.1425-1432) posés par projets.html ; écrit `fluxo_runs` via `saveRun()` (l.837) ; décrémente `credits` via `spend()` (l.294) ; **mode démo** `?demo=1` (l.1435-1442) : `fetch('demo.json')` puis `showResult(d)` directement, sans réseau ni construction.

### 1.5 `server.py` — endpoints utilisés par la zone
- **`POST /api/n8n-list`** `{n8n_url, api_key}` — proxy vers l'API publique n8n du client (`GET /api/v1/workflows?limit=100`), nécessaire à cause du CORS ; la clé transite mais n'est jamais stockée côté serveur. **PIÈGE MAJEUR : le handler est défini DEUX FOIS** dans la chaîne elif (l.4109 et l.4176). Le premier gagne et renvoie `{workflows:[{id,name,active}], status}` — **sans champ `ok` ni compteur `nodes`**. Le second (l.4176, code mort) renvoie `{ok, workflows:[{id,name,active,nodes}]}` — c'est CE format qu'attend `listN8n()` de projets.html (`if(!d.ok)` + affichage `w.nodes`). Résultat actuel : le bouton « Voir mes workflows » de projets.html affiche toujours « Impossible : vérifiez l'adresse et la clé » même quand la connexion marche, alors que `importFromN8n()` d'app.html (qui lit `d.workflows` sans tester `ok`) fonctionne. **Correctif attendu : supprimer le premier bloc (l.4109-4118) ou fusionner les deux formats.** Vérifier qu'aucun autre appelant ne dépend du premier format (app.html n'en dépend pas : `d.workflows||[]`).
- **`POST /api/n8n-get`** `{n8n_url, api_key, id}` (l.4192) → `{ok:true, workflow:{name,nodes,connections,settings}}` ou `{ok:false,error}`. Utilisé par projets.html `importN8n()`.
- **`POST /api/platform-verify`** `{kind, config}` (l.4153 → fonction `platform_verify()` l.2223) : validation **réelle** contre l'API du service. `kind='n8n'` → `GET /workflows?limit=1` avec l'URL/clé fournies ; `kind='make'` → `GET /users/me` sur `https://{zone}.make.com/api/v2` avec le jeton ; `kind='zapier'` → renvoie `ok:null` (tri-état !) avec un message honnête « pas d'API publique de création de Zap ». Retour : `{ok:true,label,detail}` / `{ok:false,error}` / `{ok:null,detail}`. profil.html gère les trois cas — **ne pas casser le tri-état `ok===null`**.
- Endpoints coûteux (`/api/build`, `/api/plan`...) protégés par un contrôle (`_EXPENSIVE`, l.519) ; ne concernent qu'app.html.

---

## 2. `index.html` (357 lignes) — landing page marketing

**Rôle.** Page d'accueil publique. Classe `body.prime` (thème landing clonée de primeui.com dans style.css). Fonts Google (Inter, Geist Mono, Caveat) chargées par `<link>` — seule page avec fonts externes.

**Structure (sections dans l'ordre) :**
1. **Nav propriétaire** `.p-header` (l.13-19) : logo + zone `#pRight` contenant « Démo en direct » (→ `app.html?demo=1`) et « Commencer » (→ connexion.html). Ce nav n'est PAS géré par layout.js (pas de `nav .links`) mais par le premier script embarqué (voir plus bas).
2. **Héro** `.p-hero` (l.24-32) : titre « Des automatisations qui marchent. Pas qui ont l'air de marcher. », deux CTA.
3. **Film explicatif** `.p-video > #movie` (l.35-83) : « vidéo » maison en pur CSS/JS, 4 scènes `.mv-scene` (mv-s1 saisie tapée au clavier, mv-s2 graphe de nœuds, mv-s3 rapport d'exécution avec réparation, mv-s4 livraison), barre de progression `#mvCap` + 4 points `.mv-dots`.
4. **Section 01** `.p-step` + `.p-canvas#pCanvas` (l.86-105) : plan en nœuds reliés par des `<path>` SVG (viewBox 1000x560), 5 `.p-node` positionnés en absolu avec délais `--d` (CRON, Météo Chartres/open-meteo, Actus IA/Google News, Crypto/CoinGecko, Email/Gmail) + 2 bulles de conversation.
5. **Section 02** `.p-step` + `#runAnim` (l.108-124) : simulation d'exécution 4 nœuds (`run-node`) avec footer `#runFoot`.
6. **Section 03** (l.127-140) : maquette d'email reçu `.mailcard` (« Briefing quotidien », valeurs en dur : 9°/17°, Bitcoin 58 240 € +1,2 %).
7. **Trio de cartes** `.p-trio` (l.143-158) : carte sombre avec orbe, carte claire avec onglets Gmail/Sheets/Slack/Telegram/Drive, carte verte « 9/9 étapes ».
8. **Stickers** `.p-stick` (l.161-173) : post-its positionnés en absolu (Reporting/Veille/Briefing/Docs) + badges n8n/Gmail/Sheets, animés à l'apparition (classe `play`).
9. **Comparaison** `.p-compare` (l.176-195) : tableau `.cmp` Fluxo vs « Générateurs IA (n8n, Zapier, Make) » vs « Agences ». 5 lignes (exécution réelle, réparation auto, **229 sources sans clé**, workflow chez vous, prêt en une minute) avec cellules `<i class="y|n|p">`. Note de bas : « aucun générateur grand public ne teste sur données réelles » — c'est le moat affiché.
10. **Pricing** `.p-pricing` (l.198-228) : DEUX plans. **Découverte : 0 €**, 400 crédits offerts (~3 automatisations). **Pro : 29 €/mois**, 8 000 crédits/mois (~50 automatisations), dépassement **5 € les 1 000 crédits**, réparation continue, support prioritaire. Ces chiffres sont la référence produit (calculés sur les COGS réels ~1-2 ¢/automatisation) — **cohérence à maintenir avec credits.html et la FAQ ; profil.html est déjà incohérent (voir §6)**.
11. **FAQ** `.p-faq` (l.231-243) : 8 `<details>` natifs (cible, définition de « vérifié », clés API, où tournent les automatisations, modification par message, différence avec l'IA n8n, **fonctionnement des crédits** — « ~60 à 200 cr simple, ~250 à 700 cr difficile, 8 000 cr/mois en Pro », support).
12. **CTA final** `.p-ctafinal` (l.247-256) : marquee « automatisez · » répété 8 fois + « Sans carte bancaire ».
13. `<footer></footer>` vide → rempli par layout.js.

**Scripts embarqués (5 IIFE, l.260-355) :**
1. **Header connecté** (l.262-284) : si `fluxo_user` existe, remplace `#pRight` par « Mes automatisations / X crédits / avatar+menu » (solde formaté `fr-FR`, défaut 8000). Le logout (`#pLogout`) supprime `fluxo_user` et `location.reload()`. Puis **réécrit les CTA** : tout `a.pill/.pill-white/.pill-sm` dont le texte matche `/commencer/i` devient « Créer une automatisation » → app.html ; tout `a.p-demo` « Démo en direct » devient « Mes automatisations » → projets.html. Échappement minimal (`replace(/</g,'')`) sur nom/email.
2. **Film** (l.286-309) : timeline auto-jouée en boucle. `caps` = 4 légendes, `durs=[5200,5200,6200,4200]` ms, `typewrite()` tape le PROMPT caractère par caractère (42 ms) dans `#mvType`. Démarre via `IntersectionObserver` (threshold .35) sur `#movie`, puis boucle infinie par `setTimeout` chaîné. Le `void s.offsetWidth` force le reflow pour relancer les animations CSS.
3. **Exécution 02** (l.311-336) : `cycle()` = tableau `T` de `[délai, action]` qui simule exécution → **échec « champ vide : title » → réparation automatique → succès**, dernier nœud en statut `wait` (« à connecter, un clic chez vous »), reboucle à 9200 ms. Le storytelling (panne puis réparation) est voulu : c'est la démonstration du moat, ne pas le « simplifier » en tout-vert.
4. **Stickers** (l.338-342) : ajoute `.play` à `.p-stickzone` à l'apparition.
5. **Canvas 01** (l.344-354) : ajoute `.play` à `#pCanvas` puis anime le `stroke-dashoffset` des `<path>` avec délais synchronisés sur les `--d` des nœuds (3 premiers paths à 2000+k*300 ms, dernier à 3100 ms).

**Réel vs maquette :** tout le contenu visuel des animations (météo, prix Bitcoin, 9/9) est en dur, purement démonstratif. Le header connecté, le solde de crédits et la redirection des CTA sont réels (localStorage). Le tableau comparatif et le pricing sont du contenu éditorial réel (chiffres validés produit).

**À ne pas casser :** les ids `#pRight, #movie, #mvType, #mvCap, #pCanvas, #runAnim, #runFoot` sont requis par les scripts ; les classes `.mv-scene .mv-s1..s4`, `.run-node`, `.p-stickzone` aussi. Les positions absolues des `.p-node` (`left/top` en %) sont accordées aux `<path>` SVG dessinés en coordonnées fixes : si vous déplacez un nœud, il faut redessiner le path correspondant.

---

## 3. `connexion.html` (113 lignes) — connexion / inscription

**Rôle.** Unique porte d'entrée du compte. Pas de distinction inscription/connexion : donner un email = créer la session.

**Garde inversée** dans le `<head>` (l.6-7) : si `fluxo_user` existe, `location.replace('projets.html')` **avant tout rendu** (zéro flash). Ne pas déplacer ce script en bas de page.

**Trois chemins de connexion, dans l'ordre :**
1. **Vrai Google Identity Services** : `<div id="gbtn">` (l.27) rendu par la librairie `https://accounts.google.com/gsi/client` (chargée async, l.63). `initGoogle()` (l.96-104) lit `FLUXO_CONFIG.GOOGLE_CLIENT_ID` (config.js — actuellement renseigné, donc **le vrai Google est actif**), cache le bouton de repli `#gfallback`, initialise `google.accounts.id` avec callback `onGoogleCredential(resp)` qui décode le JWT (`decodeJwt`, l.91 : simple `atob` du payload — les claims email/name sont signés par Google mais **non vérifiés côté serveur**, acceptable car il n'y a pas de serveur de session) et appelle `done(info.email)`. Rendu bouton `renderButton` (theme outline, width 340, locale fr) + One Tap (`prompt()`). Un poller `setInterval` 100 ms x40 (l.106-108) attend le chargement de la lib.
2. **Repli « Continuer avec Google »** `#gfallback` (l.29-30) : visible tant que Google n'a pas chargé ou si l'ID client est vide ; appelle `social('Google')` → `openChooser()` de chooser.js (sélecteur factice) → `done(email)`.
3. **Email + mot de passe** (l.34-36) : `mailLogin()` valide juste la présence d'un `@` puis `done(email)`. **Le mot de passe n'est ni vérifié ni stocké** — champ purement cosmétique.

**`done(who)` (l.65-79) — le cœur :** pose `fluxo_user = who` ; initialise `credits = 8000` si absent (c'est ici que naît le solde — noter que la landing promet 400 crédits au plan Découverte, mais le code en donne 8000 : maquette) ; consomme `fluxo_ref_pending` (affiliation) en poussant `{who, ref, date}` dans `fluxo_refs` ; redirige vers projets.html.

**Style local** `<style>` (l.47-59) pour les boutons sociaux et le séparateur « ou ».

**Piège UX connu :** un visiteur non connecté qui clique « Démo en direct » sur index.html arrive sur `app.html?demo=1`, dont la garde (app.html l.231) le renvoie ici — le paramètre `?demo=1` est perdu et après connexion il atterrit sur projets.html, pas sur la démo.

**À ne pas casser :** l'ordre de chargement `config.js` → `chooser.js` → lib Google → script inline ; la clé `credits` initialisée dans `done()` ; le mécanisme `fluxo_ref_pending` → `fluxo_refs`.

---

## 4. `projets.html` (269 lignes) — espace « Mes automatisations » (app shell)

**Rôle.** Tableau de bord principal après connexion. Layout « app » (`body.app-body`, `.appshell#shell`) : sidebar repliable à gauche (sessions) + panneau principal. C'est aussi la cible des redirections post-connexion.

**HTML statique :** sidebar `#aside` (logo, bouton replier, « Nouvelle automatisation » → app.html, recherche `#search`, filtre plateformes `#platFilter`, liste `#sessList`, pied de compte `#acctMenu`/`.aside-acct` avec `#avaInit/#whoName/#whoCredits`) ; panneau `.mainpane` (top bar avec `#topTitle`, `#navCredits`, bouton « Connecter mon n8n » → `openN8n()`, « + Créer » → app.html ; corps `#mainBody` rendu en JS).

**Mécanique interne (tout le script, l.66-266) :**
- Garde de connexion (l.67), initialisation avatar/nom/crédits (l.69-74), logout (l.75).
- **Modèle de données :** `runs()` / `saveRuns()` (l.77-78) lisent/écrivent `fluxo_runs` (JSON, **tronqué à 30 entrées**). Un run = `{id:'r'+Date.now(), name, date, workflow:{name,nodes,connections,settings}, modules, guide, exec?, source?:{n8n_url,api_key,id}, platform?}`. `tsOf(run)` (l.80) extrait le timestamp de l'id (regex `^r(\d{10,})`) — **le format d'id `r<epoch_ms>` est porteur de sens, ne pas le changer** (tri et groupes de récence en dépendent). `esc()` (l.79) = échappement HTML systématique avant toute injection innerHTML.
- **Filtre plateformes** (l.83-101) : `PLATS` = all/n8n/make/zapier ; `runPlatform(r)` défaut `'n8n'` ; `renderPlatFilter()` affiche des chips avec compteurs ; `setRunPlatform(id,plat)` (appelé par le `<select>` du détail) persiste `r.platform`.
- **`renderSessions()`** (l.104-129) : filtre par recherche (`#search`, oninput) et plateforme, trie par `tsOf` décroissant, groupe en « Aujourd'hui / 7 derniers jours / 30 derniers jours / Plus anciennes » (les runs sans timestamp — ex. import — tombent dans « Plus anciennes »), rend chaque session avec nom, méta (plateforme + nb de modules) et bouton supprimer `×` (stopPropagation + `del(id)`).
- **`renderMain()`** (l.132-195), piloté par `_sel` (id sélectionné ou null) :
  - **Détail d'un run** : titre + chip (`r.source` présent → « Lié à votre n8n », sinon « Vérifiée »), sélecteur de plateforme, boutons « Ouvrir dans le studio » (`open_()` → pose `fluxo_resumeId` puis va sur app.html qui reprend au résultat), « **Télécharger le fichier** » (Blob JSON du `r.workflow`, nom de fichier assaini `[^\w\-]+→_`, **fonctionnel : c'est le vrai export n8n importable**), « Supprimer » ; chips des 14 premiers modules.
  - **Accueil** : `#n8nHost` (conteneur du panneau n8n), « Bonjour {nom} », **zone de saisie `#homeAsk`** (textarea ; Entrée sans Shift → `startFromHome()` qui pose `fluxo_seed_ask` et va sur app.html, lequel pré-remplit et saute à l'étape « Décrire ») + bouton micro `[data-voice="homeAsk"]` rebranché manuellement (l.193-194, car rendu dynamique) ; grille des 6 runs récents.
- **`del(id)`** (l.205-210) : `confirm()` natif puis filtre et re-rend tout.
- **Sidebar** : `toggleAside()` bascule `.collapsed` sur `#shell` et révèle `#openAside` ; `toggleAcct(e)` ouvre le menu compte, fermé par tout clic document.
- **Connexion n8n** (l.220-262) — **fonctionnalité réelle** :
  - `api(path,body)` (l.221) : helper `fetch('/api/'+path, POST JSON)`.
  - `openN8n()` : injecte dans `#n8nHost` un formulaire URL (`#n8nUrl`) + clé API (`#n8nKey`), pré-rempli depuis `fluxo_n8n_url/key`.
  - `listN8n()` : persiste URL/clé, appelle **`/api/n8n-list`** et attend `{ok, workflows:[{id,name,active,nodes}]}`. **BUG ACTUEL : le serveur renvoie le format de l'ancien handler dupliqué (sans `ok`), donc cette liste affiche toujours l'erreur « Impossible : vérifiez l'adresse et la clé » — voir §1.5, correctif côté server.py l.4109-4118.**
  - `importN8n(id,name)` : appelle **`/api/n8n-get`**, crée un run local avec `source:{n8n_url, api_key, id}` (⚠️ **la clé API n8n est stockée en clair dans `fluxo_runs`**) et ouvre le studio dessus.
- Boot final (l.264-266) : `renderPlatFilter(); renderSessions(); renderMain();`.

**Réel vs maquette :** tout est fonctionnel (persistance locale, export JSON, import n8n modulo le bug serveur). Rien de purement décoratif ici.

**À ne pas casser :** le trio de clés partagées avec app.html (`fluxo_runs`, `fluxo_seed_ask`, `fluxo_resumeId`) ; le format d'id `r<timestamp>` ; l'échappement `esc()` sur tout contenu utilisateur ; la limite de 30 runs (quota localStorage).

---

## 5. `credits.html` (92 lignes) — solde et grille tarifaire

**Rôle.** Page de suivi des crédits + explication publique du modèle de comptage. Accessible connecté uniquement (garde l.78).

**Sections :**
1. **Solde** : `#balance` (gros chiffre), barre de progression `#fill`, `#ofTotal` (« X sur 8 000 crédits ce mois »).
2. **Votre abonnement** (valeurs en dur, cohérentes avec la landing) : Formule **Pro**, **29 €/mois**, **8 000 crédits/mois**, dépassement **5 € les 1 000 crédits**, renouvellement le 1er du mois.
3. **Comment se comptent les crédits** — la grille de référence du produit (reflète le vrai modèle de coût : jetons réels pondérés par moteur, cascade Flash→Sonnet→Opus) :
   - Analyse et plan : **20 cr**
   - Génération moteur rapide : **8 cr / 1 000 jetons**
   - Génération moteur renforcé : **34 cr / 1 000 jetons**
   - Génération moteur maximal : **70 cr / 1 000 jetons**
   - Vérification sur données réelles : **3 cr / étape**
4. **En pratique (mesuré)** : simple ≈ 60-200 cr, difficile ≈ 250-700 cr, Pro ≈ 50 automatisations/mois. Ces fourchettes viennent de mesures réelles (BuildMeter : simple 58 cr, hard escaladé 275 cr) — **ne pas les modifier sans re-mesurer**.
5. Boutons : `topup()` → `alert('Le paiement sera disponible au lancement...')` (**pas de Stripe branché, maquette assumée**) ; `reset()` → remet `credits=8000` et recharge (**outil de démo, à retirer avant prod**).

**Script (l.77-88) :** `TOTAL=8000` en dur ; `bal = max(0, +localStorage.credits || 8000)` ; formate en `fr-FR` ; met à jour `#balance`, `#navCredits`, largeur de `#fill` (pourcentage de TOTAL), `#ofTotal`. Style local pour `.bar/.fill`.

**Interactions :** le solde est décrémenté ailleurs (app.html `spend()`), cette page ne fait que l'afficher. Le nav est reconstruit par layout.js (le `#navCredits` en dur dans le HTML est écrasé, layout.js met son propre lien crédits).

**À ne pas casser :** la constante `TOTAL=8000` est dupliquée dans profil.html — changer le forfait = changer les deux + index.html (pricing + FAQ). La clé `credits` est un nombre brut, sans namespace : ne pas la renommer sans migrer app.html, index.html, layout.js, projets.html, profil.html, connexion.html.

---

## 6. `profil.html` (415 lignes) — profil, équipe, plateformes, clés API, affiliation

**Rôle.** Page de compte à 8 sections, navigation par onglets latéraux. La plus riche fonctionnellement. Garde de connexion l.166.

**Navigation interne (l.180-184) :** `#profNav a[data-s]` ↔ `section[data-p]` ; le clic masque toutes les sections sauf celle dont `data-p === data-s`. **L'ancre `#affil` référencée partout (layout.js, index.html : « Programme d'affiliation » → `profil.html#affil`) n'est PAS gérée : aucun code ne lit `location.hash`, donc arriver avec `#affil` affiche quand même l'onglet Compte.** Piège connu ; si vous corrigez, ajoutez un handler de hash au chargement.

**Sections et mécanique :**
1. **Compte** : `#fName` (→ `fluxo_name` via `saveAccount()`, toast + reload), `#fMail` (affiché mais **jamais sauvegardé** — l'email EST l'identifiant de session, le modifier casserait tout).
2. **Organisation** : `#fOrg` → `fluxo_org` (`saveOrg()`). **Membres d'équipe** (l.200-229) : `members()`/`saveMembers()` sur `fluxo_members` ; `renderMembers()` affiche le propriétaire (vous) + les invités avec statut « invitation en attente » ; `inviteMember()` valide l'email (regex `.+@.+\..+`), déduplique, génère un `token` (btoa email+timestamp, 18 chars alphanumériques) et affiche un **lien d'invitation `location.origin+'/?invite='+token`** à envoyer manuellement (« l'email automatique part au lancement »). **PIÈGE : aucun code sur aucune page ne consomme `?invite=` — le lien ne fait rien à l'arrivée.** `removeMember(i)` avec confirm (attention : l'index passé est `idx-1` car le propriétaire est en tête de liste).
3. **Plateformes** (l.231-308) — **fonctionnalité réelle, la plus importante de la page** : constante `PLATFORMS` décrit n8n (champs url+key), Make (token+zone eu1/eu2/us1/us2) et Zapier (aucun champ, texte honnête « pas d'API publique »). `renderPlatforms()` génère les cartes (état lu dans `fluxo_platforms`) ; pré-remplit n8n depuis `fluxo_n8n_url/key` (rétro-compat avec projets.html). `verifyPlatform(kind)` collecte les champs `#pf_{kind}_{k}`, appelle **`POST /api/platform-verify`** et gère le **tri-état** : `ok===true` → persiste `{...cfg, detail, verifiedAt}` dans `fluxo_platforms` (+ recopie url/key n8n dans `fluxo_n8n_url/key`), pill « Connecté » ; `ok===null` (Zapier) → message neutre ; sinon → erreur rouge. `disconnectPlatform(kind)` supprime l'entrée (et les clés n8n legacy). ⚠️ **Les clés/jetons sont stockés en clair dans localStorage** — assumé (« Tout reste dans votre navigateur ») mais à savoir.
4. **Préférences** : langue/fuseau (`fluxo_tz` seul persisté via `savePrefs()`), case notifications non persistée.
5. **Sécurité** : bouton mot de passe → `alert('...disponible au lancement.')` (**maquette**) ; toggle 2FA → révèle juste un encart QR fictif (`toggle2fa()`, **maquette explicitement étiquetée**).
6. **Abonnement et crédits** : solde + barre (mêmes ids `#balance/#fill` que credits.html, `TOTAL=8000` dupliqué l.187). **INCOHÉRENCE À CORRIGER : affiche « Pro · 50 € / mois » (l.123) alors que la landing, credits.html et le modèle produit disent 29 €.** `resetCredits()` = outil démo. Bouton Recharger → alert maquette.
7. **Accès API** (l.350-380) : gestion de clés `flx_...` — `apiKeys()`/`saveKeys()` sur `fluxo_apikeys` ; `genApiKey()` exige un nom, génère `'flx_'+32 chars` via `Math.random().toString(36)` (**non cryptographique — à remplacer par `crypto.getRandomValues` si l'API devient réelle**), affiche la valeur une seule fois dans `#newKeyBox` ; `renderApiKeys()` masque (`maskKey` : 7 premiers + 4 derniers) ; `copyKey`/`delKey` (révocation avec confirm). Texte honnête : « L'API publique sera activée au lancement ». **Aucune de ces clés n'est acceptée par server.py aujourd'hui.**
8. **Affiliation** (l.382-388) : lien réel `location.origin+'/?ref='+btoa(user)` tronqué à 10 chars (l.177), copiable (`copyRef()`). Compteurs `[data-affil]` : filleuls = `fluxo_refs.length`, gains = **n × 10 €** (arbitraire ; le texte promet « 20 % de commission », soit 5,80 €/mois sur du 29 € — incohérence de maquette). **Limite structurelle : `fluxo_refs` est écrit dans le navigateur du FILLEUL à son inscription (connexion.html), donc le compteur du parrain ne bouge que si l'inscription a lieu dans le même navigateur.** Fonctionne pour une démo, pas comme vrai programme.

**Style local** `<style>` en fin de fichier (l.391-413) : layout `.profwrap` (sidebar sticky 250 px), `.member`, `.switch`, `.bar/.fill`, responsive < 760 px.

**À ne pas casser :** le tri-état de `platform-verify` ; la rétro-compat `fluxo_n8n_url/key` (partagée avec projets.html et app.html) ; les ids générés `pf_{kind}_{champ}` (contrat entre `renderPlatforms` et `verifyPlatform`) ; `esc()` sur toute donnée utilisateur ; le coffre (`renderVault`/`vaultForget`) qui lit `fluxo_email`, `fluxo_keyvault` (host → {apiKey}), `fluxo_credvault` (type → champs) — ces clés sont **écrites par app.html** pendant les constructions, profil.html ne fait que les afficher/masquer (`_maskVal`) et les oublier.

---

## 7. `securite.html` (60 lignes) — page sécurité et RGPD

**Rôle.** Page éditoriale statique, aucun script propre (seulement layout.js). Sert aussi de page « conditions » liée depuis connexion.html et chooser.js.

**Contenu :** trois « garanties d'architecture » en cartes : (1) les accès/identifiants tiers restent chiffrés dans le n8n de l'utilisateur, jamais chez Fluxo ; (2) les tests s'exécutent en environnement isolé avec **données factices** ; (3) pas d'entraînement d'IA sur les contenus (+ option modèle hébergé en interne « prévue »). Puis bloc **Conformité RGPD** (base légale : exécution du contrat ; données traitées : email, descriptions, journaux ; suppression sous 30 jours ; hébergement UE ; sous-traitants sur demande). Encart contact `securite@fluxo.fr` (**adresse non vérifiée comme active — le domaine fluxo.fr n'est pas confirmé détenu**).

**Point de vigilance éditorial :** la garantie 2 dit « données factices », alors que la landing (index.html) martèle « exécuté sur VOS vraies données ». Les deux se concilient (les sources publiques sans clé sont réellement appelées ; les comptes personnels type Gmail ne sont pas exécutés — cf. `exec` du demo.json où Gmail est en `skip`), mais toute réécriture de l'une des deux pages doit préserver cette nuance pour ne pas créer de contradiction juridique.

**À ne pas casser :** cette page est la cible de nombreux liens (footer layout.js x4, connexion.html, chooser.js, credits.html, conditions.html). Ne pas la renommer.

---

## 8. `conditions.html` (48 lignes) — conditions et mentions légales

**Rôle.** Page légale statique, aucun script propre. « Dernière mise à jour : 7 juillet 2026 ».

**Quatre cartes, dont trois avec ids servant d'ancres au footer (layout.js l.67-69) — ids À NE PAS RENOMMER :**
- Conditions d'utilisation (sans id) : service sur abonnement à consommation de crédits, l'utilisateur reste responsable de l'usage des automatisations et services tiers connectés.
- `#confidentialite` : données traitées minimales, pas de stockage d'identifiants tiers, pas d'entraînement d'IA, renvoi vers securite.html.
- `#cookies` : uniquement du stockage local (session + automatisations sur l'appareil), aucun cookie publicitaire ni traceur — **c'est exact techniquement** (tout est en localStorage) ; si vous ajoutez un analytics un jour, cette page devient fausse.
- `#mentions` : « Fluxo (société en cours de constitution) », contact@fluxo.fr, hébergement UE, et la phrase clé d'honnêteté : « **Ce site est en phase de test ; certaines fonctions sont des démonstrations.** » — c'est la couverture légale des parties maquette, ne pas la supprimer tant que le paiement/2FA/API restent factices.

---

## 9. `demo.json` (1 ligne compacte, ~7,5 Ko) — automatisation de démonstration

**Rôle.** Charge utile de la « Démo en direct ». Consommé exclusivement par app.html : `?demo=1` → `fetch('demo.json')` → `showResult(d)` (app.html l.1435-1442) qui affiche l'écran de résultat final (workflow au vert) **instantanément, sans réseau ni construction** — conçu pour pitcher. Le `catch(()=>{})` avale silencieusement toute erreur : si le JSON devient invalide, la démo ne montre rien, sans message.

**Structure exacte (contrat avec `showResult` d'app.html — les mêmes clés que `saveRun` produit) :**
- `id: "demo"`, `name: "Briefing quotidien (météo, actus, crypto)"`, `date: "exemple"`, `demo: true` (le flag empêche notamment la persistance comme un vrai run).
- `workflow` : **un vrai workflow n8n importable** (`name`, `nodes[6]`, `connections`, `settings.timezone: Europe/Paris`). Les 6 nœuds, avec ids UUID factices `1111...` à `6666...` : `scheduleTrigger` 8h00 (typeVersion 1.3) → en parallèle `httpRequest` open-meteo (Paris 48.8566/2.3522, typeVersion 4.4), `rssFeedRead` Google News tech FR (1.1), `httpRequest` CoinGecko bitcoin/eur (4.4) → `code` « Assembler le briefing » (jsCode réel, mode runOnceForAllItems, lit `$input.all()[0..2]`, optional chaining + valeurs par défaut) → `gmail` « Envoyer email Gmail » (sendTo `vous@entreprise.fr`, sujet et message en expressions n8n `={{ ... }}`). Ce JSON est téléchargeable tel quel via « Télécharger le fichier » et s'importe réellement dans n8n.
- `modules[6]` : libellés grand public par nœud (affichés comme chips/descriptions).
- `guide` : markdown du guide de mise en route (connecter le credential `googleApi` sur le node Gmail, puis Activate). Notez qu'il passe de « ## 1 » à « ## 3 » (numérotation trouée, cosmétique).
- `exec[6]` : le **rapport d'exécution réel capturé le 12/07/2026** — un objet par nœud `{node, status: "ok"|"skip", msg, sample (JSON stringifié tronqué), count}`. Météo : vraie réponse open-meteo (35.8 °C max) ; Actus : 20 items, vrai article Google News avec URL encodée ; Bitcoin : `{"bitcoin":{"eur":56095}}` ; « Assembler le briefing » : ok mais **le sample contient « Aucune actualité trouvée » et « ₿ N/A € »** (le code node lit `actus.items` et `bitcoin.bitcoin` sur des items séparés, artefact de la capture) — si vous re-capturez une démo, vérifiez que le briefing assemblé est complet, c'est visible dans l'UI ; Gmail : `status:"skip"`, « gmail non exécuté » — **cohérent avec la promesse sécurité (on n'exécute pas les nœuds à credentials personnels)**.

**Pour régénérer :** faire tourner une vraie construction dans le studio puis recopier l'objet run (même forme que `fluxo_runs[0]`) en ajoutant `"demo": true`. Garder le fichier en JSON strict une seule ligne ou indenté, peu importe, mais **les clés `workflow/modules/guide/exec` doivent toutes exister** sinon `showResult` affichera des sections vides.

---

## 10. Synthèse « réel vs maquette » (à jour au 14/07/2026)

**RÉEL (fonctionne vraiment) :**
- Connexion Google (vrai Google Identity Services, client ID configuré dans config.js) ; session localStorage.
- Persistance des automatisations (`fluxo_runs`), recherche/filtres/groupes de récence, export JSON n8n importable, reprise dans le studio.
- Connexion/validation n8n et Make (`/api/platform-verify` appelle les vraies API), import de workflows n8n (`/api/n8n-get` ; la liste via projets.html est cassée par le bug du handler dupliqué, §1.5).
- Dictée vocale (SpeechRecognition natif), toasts, liens intelligents du nav/footer.
- Lien d'affiliation `?ref=` (capté par layout.js, consommé à l'inscription) — mais suivi mono-navigateur seulement.
- Le contenu de demo.json (workflow + rapport d'exécution capturé sur vraies API publiques).
- Décompte de crédits pendant une vraie construction (app.html, sur jetons réels).

**MAQUETTE (assumée, souvent étiquetée « au lancement ») :**
- Paiement/recharge (alert), boutons « Réinitialiser (démo) ».
- Mot de passe (non vérifié à la connexion, non modifiable), 2FA (encart fictif).
- Clés API Fluxo (générées et gérées localement, acceptées par aucun endpoint).
- Email automatique d'invitation d'équipe ; le lien `?invite=` n'est consommé nulle part.
- Gains d'affiliation (n × 10 €, formule arbitraire vs « 20 % » annoncé).
- Chooser de compte façon Google (repli visuellement mimétique, purement local).
- Toutes les animations de la landing (météo, 9/9, prix Bitcoin en dur).

**INCOHÉRENCES CONNUES À CORRIGER (par priorité) :**
1. `server.py` l.4109-4118 : premier handler `/api/n8n-list` sans `ok` ni `nodes` → casse `listN8n()` de projets.html (le second handler l.4176-4187, au bon format, est du code mort). Supprimer le premier.
2. `profil.html` l.123 : « Pro · 50 € / mois » ≠ 29 € partout ailleurs.
3. `profil.html` : le hash `#affil` (linké depuis layout.js et index.html) n'ouvre pas l'onglet Affiliation.
4. Landing : plan Découverte promet 400 crédits, `connexion.html done()` en crédite 8000.
5. `app.html?demo=1` inaccessible aux non-connectés (garde → connexion.html, `?demo=1` perdu).

**RÈGLES DE PRUDENCE GLOBALES :**
- Ne jamais renommer les clés localStorage ni le format d'id `r<timestamp>` sans migrer TOUTES les pages listées au §0.
- Toute donnée utilisateur injectée en innerHTML doit passer par `esc()` (modèle en place dans projets/profil ; index et chooser sont plus laxistes).
- Les clés API n8n/Make transitent par le serveur local mais sont stockées en clair dans localStorage (`fluxo_n8n_key`, `fluxo_platforms`, et dans `source` des runs importés) : ne pas les logger, ne pas les envoyer ailleurs.
- `layout.js` écrase nav (`nav .links`) et footer : ne pas coder de contenu définitif dedans côté HTML.
- Conserver la mention « certaines fonctions sont des démonstrations » (conditions.html) tant que les maquettes ci-dessus existent.
- Style : zéro emoji dans l'UI, ton sobre, français ; le design landing est un clone primeui.com voulu.


## 3. Le studio — site/app.html et dépendances

# Documentation technique — Studio Fluxo (site/)

Zone couverte : `/Users/loeismaire/Desktop/n8n-verified/site/app.html` (1468 lignes, le studio), `layout.js` (153 l.), `chooser.js` (108 l.), `style.css` (759 l.). Tout est du front statique servi par `server.py` (même dossier), qui expose aussi toutes les routes `/api/*`. Aucun framework, aucun bundler : HTML + JS vanilla + CSS. Tout l'état persistant côté client vit dans `localStorage`.

---

## 1. Vue d'ensemble

`app.html` est une application mono-page à 6 écrans (`#p1` à `#p6`) pilotée par la fonction `show(n)`. Le flux nominal :

1. **p1 Activité** : profil métier (4 questions), sauvé dans `localStorage.fluxo_profile`, sauté au démarrage si déjà connu.
2. **p2 Décrire** : textarea `#ask` (description libre, dictée vocale possible) + import de workflow existant (fichier JSON ou depuis un n8n).
3. **p3 Préciser** : questions de clarification générées par le serveur (`/api/questions`).
4. **p4 Plan** : plan en clair (`/api/plan`) + vérification réelle des sources de données (`/api/source-check`), en parallèle.
5. **p5 Construction** : studio type chat (gauche) + Progression/Aperçu (droite). Un job serveur (`/api/build`) est pollé (`poll()`), coûts réels affichés en direct, graphe dessiné dès que la structure existe, clés demandées dans le chat pendant la vérification.
6. **p6 Résultat** : graphe du workflow réel avec statuts d'exécution, comptes à connecter, déploiement n8n, export Make/Zapier, livraison client, réparation, modification.

Le tout est protégé par un garde d'authentification en tête du script inline : `if(!localStorage.fluxo_user){ location.href='connexion.html'; }` (ligne 231). Ne jamais mettre de code avant ce garde qui dépendrait d'un utilisateur connecté.

Scripts chargés dans l'ordre : `chooser.js` (ligne 229, chargé mais **non utilisé** dans app.html, il sert à connexion.html), puis le gros script inline (lignes 230–1464), puis `layout.js` (ligne 1466, en dernier : il reconstruit le nav et le footer).

---

## 2. app.html — le studio

### 2.1 Structure HTML

- `<nav>` (lignes 10–17) : logo + liens + pastille `#credits`. **Attention** : `layout.js` remplace entièrement `nav .links` au DOMContentLoaded (voir section 3). Le markup statique du nav n'est qu'un placeholder.
- `.steps #steps` (21–28) : fil d'étapes, chaque `.step` porte `data-s="1..6"`. Les étapes passées (`class done`) sont cliquables pour revenir en arrière, jamais en avant (listener lignes 306–312).
- `#p1` : carte profil, `#profileForm` rempli par `loadProfile()`, bouton `saveProfile()`.
- `#p2` : textarea `#ask`, bouton `askQuestions()`, bouton micro `data-voice="ask"` (branché par layout.js), et bloc import : `#wfFile` (input file caché → `importWorkflowFile(this)`), bouton `importFromN8n()`, conteneur `#n8nPickList`.
- `#p3` : `#questions` (rempli dynamiquement), bouton `makePlan()`.
- `#p4` : `#plan` (texte du plan), carte `#sourcesCard` (`#sourcesIntro`, `#sourcesList`), boutons `build()` et `show(3)`.
- `#p5` (91–134) : le studio de construction.
  - `.studio-top` : titre `#buildTitle` + spinner `#buildSpin` + chrono `#timer` + bouton `#buildDeploy` (caché, `finishToStudio()`).
  - `.studio-left` : chat `#buildChat` + barre `#buildMsg` (Enter sans Shift = `buildChatSend()`), micro `data-voice="buildMsg"`.
  - `.studio-right` : onglets `.pv-tabs` (`pvTab('progress'|'preview')`), panneau `#pvProgress` (barre `#progfill`, label `#progLabel`, journal `#buildlog`, bloc coûts `.pv-cost` avec les lignes `#kPlan/#cPlan`, `#kGen/#cGen`, `#kVerif/#cVerif`, `#kFix/#cFix`, `#cTotal`, `#cMeta`), panneau `#pvPreview` contenant `#buildGraph`.
- `#p6` (136–199) : résultat.
  - `.studio-top` : fil d'Ariane `#crumbName`, boutons : `#dl` (téléchargement JSON via blob), `#dlClient` (`exportClient(event)`), `toggleGuide()`, `backToChat()`, `repairReal()`, Déployer (scroll vers `#deployTitle`).
  - Gauche : carte statut `#resTitle`/`#resDesc`/`#modBanner`, panneau `#modifyPanel` (textarea `#modifyText`, `#modifyQuestions`, bouton `#modifyBtn` → `applyModify()`, diagnostic `#modifyDiag`), `#substancePanel` (rapports de vérification/réparation), `#guide` (aide au branchement, repliée).
  - Droite : `#modules` (le graphe).
  - Cartes basses : `#connTitle`/`#connList` (comptes à connecter), déploiement n8n (`#n8nUrl`, `#n8nKey`, `#deployBtn` → `deploy()`, `#deployResult`), export Make/Zapier (`makeDeploy()`, `exportMake()`, `exportZapier()`, sortie `#exportOut`).
- `#nodePanel` (204–212) : inspecteur de nœud global (construction ET résultat), onglets `npTab('out'|'st'|'cfg')`, corps `#npBody`. Fermeture par bouton inline.
- Un bloc `<style>` inline (219–227) définit `.overlay`, `.oauth-box`, `.opt` : **héritage d'une ancienne modale OAuth simulée**. Ce `.opt` inline (padding 8px 14px) surcharge partiellement le `.opt` de style.css (chargé avant, donc perdant à spécificité égale). Ne pas le supprimer sans vérifier le rendu des puces : le masquage de la checkbox (`opacity:0`) vient lui de style.css ligne 472 et reste actif.

### 2.2 État global (variables JS)

Déclarées dans le script inline :
- `credits` : solde local, initialisé `+(localStorage.credits || 8000)`.
- `_creditsBefore` : solde capturé au début d'un build, sert à l'affichage live (`showLiveTotal`).
- `profile`, `answers` : objets profil / réponses (le `answers` global est en pratique inutilisé, les fonctions déclarent des locaux du même nom).
- `profileDefs`, `qDefs`, `modQDefs` : définitions de questions (profil, précisions, modification).
- `window._sources` : résultat de `/api/source-check`, enrichi par `verifySourceKey` (clé, authStyle), transmis au build et au deploy.
- `window._job` : id du job serveur en cours.
- `window._buildResult` : dernier résultat de build (avant ouverture du studio résultat).
- `window._result` : résultat courant affiché en p6 (porte un `id` de run).
- `window._source` : `{n8n_url, api_key, id}` si le workflow vient d'un n8n importé → active le mode « mise à jour en place ».
- `window._isModify` : true pendant un job de modification (change le comportement de `poll` à la fin).
- `window._runName` : nom affiché/enregistré.
- `window._previewShown`, `window._keysAsked`, `window._realCosts` : verrous one-shot du poll.
- `window._chatKeys` : clés API saisies dans le chat, par type de credential.
- `window._credPlan` : réponse de `/api/cred-plan` (sections `apikey`, `oauth`, `other`).
- `_timer`, `_t0` : chrono de build ; `_logLines`, `_buildDone`, `_queuedChange` : état du chat de build ; `_pollFails` : compteur d'échecs réseau du poll ; `_npData` : données par nœud pour l'inspecteur.

### 2.3 Clés localStorage (contrat de données client)

| Clé | Contenu | Écrite par | Lue par |
|---|---|---|---|
| `fluxo_user` | email de connexion | connexion.html | garde app.html, layout.js, chooser.js |
| `fluxo_name` | nom affiché | profil | layout.js |
| `credits` | solde numérique | `refreshCredits()` | app.html, layout.js |
| `fluxo_profile` | JSON profil métier | `saveProfile()` | boot app.html |
| `fluxo_keyvault` | `{host: {apiKey, authStyle}}` | `vaultSaveKey()` | `vaultGetKey()` via `autoApplyVaultKeys()` |
| `fluxo_credvault` | `{credType: {champ: valeur}}` | `vaultSaveCred()` (chatKeySave) | `vaultGetCred()` (askKeysInChat) |
| `fluxo_email` | premier email détecté dans le texte | `saveEmailFrom()` | `build()` (réinjecté dans answers si absent) |
| `fluxo_n8n_url`, `fluxo_n8n_key` | connexion n8n de l'utilisateur | `deploy()`, `importFromN8n()` | prérempli dans `showResult`, `paintRealRun`, `verifyOnN8n` |
| `fluxo_runs` | tableau des 30 derniers runs `{id,name,date,workflow,modules,guide,changes,source,modified}` | `saveRun()` | reprise (`allRuns`, `resumeId`), projets.html |
| `fluxo_resumeId` | id du run à rouvrir | projets.html | boot app.html (consommé puis supprimé) |
| `fluxo_seed_ask` | idée tapée sur la landing | index.html | boot app.html (consommé) |
| `fluxo_platforms` | `{make:{zone,token}}` | profil.html | `exportMake()`, `makeDeploy()` |
| `fluxo_accounts` | comptes du chooser (max 5) | chooser.js | chooser.js |
| `fluxo_ref_pending` | code parrain `?ref=` | layout.js | inscription |

Le « coffre de connexions » = `fluxo_keyvault` + `fluxo_credvault` + `fluxo_email` + `fluxo_n8n_url/key`. Principe : tout reste dans le navigateur, envoyé au serveur uniquement le temps de vérifier une source ou de créer un credential n8n au déploiement.

### 2.4 Fonctions, une par une

#### Utilitaires
- `$ (id)` : `document.getElementById`.
- `fmt(n)` : `n.toLocaleString('fr-FR') + ' crédits'`.
- `_fmtInt(n)` : entier localisé.
- `esc(x)` (l. 1033) : échappe `& < >` seulement. **Pas les guillemets ni apostrophes** : ne jamais l'utiliser pour construire une valeur d'attribut HTML entre quotes (piège réel : `askKeysInChat` injecte `esc(c.label)` dans un `onclick='...'`, un label avec apostrophe casserait le handler).
- `cleanName(t)` (l. 1034) : nettoie markdown/espaces, capitalise, tronque à 60 car.
- `mdLite(t)` (l. 1039) : mini-rendu markdown (gras `**`, liens http, titres `#`, puces) pour le guide.
- `autoGrow(el)` : agrandit le textarea du chat jusqu'à 160px.
- `toast(msg)` : défini par layout.js (global).
- `runName()` (l. 528) : dérive un nom depuis `#ask` (44 car max).

#### Crédits et coûts temps réel
- `refreshCredits()` : peint `#credits` et persiste `localStorage.credits`.
- `spend(n)` : décrémente (plancher 0) + refresh.
- `showLiveTotal(total)` : écrit `#cTotal` et affiche le solde live `_creditsBefore - total` dans le nav. C'est l'affichage pendant le build ; la dépense réelle n'est faite qu'à la fin.
- `liveCredits(spent)` : compat, estimation `20 + spent`.
- `markPhase(id, done)` : coche une ligne de coût (○ → ✓), le libellé vient de `data-lbl`.
- `renderCosts(c)` (l. 251) : cœur de l'affichage temps réel. Pose `window._realCosts=true` (ce qui coupe la progression estimée du timer), coche `kPlan` (toujours), `kGen/kVerif/kFix` selon `c.gen_done/verif_done/fix_done`, écrit `cPlan/cGen/cVerif/cFix` (ou `…` si pas encore), calcule le total (`c.total` sinon somme), appelle `showLiveTotal`, remplit `#cMeta` (moteur `c.model`, jetons `c.gen_tok+c.fix_tok`, nombre de réparations `c.fix_n`), et pilote la barre : 25% Génération, 58% après `gen_done`, 88% après `verif_done`, 100% après `fix_done`. **Champs attendus de l'objet costs** : `plan, gen, verif, fix, total, gen_done, verif_done, fix_done, model, gen_tok, fix_tok, fix_n`. Toute modification du pipeline serveur doit préserver ces noms.

**Piège crédits connu (comportement actuel, à connaître avant de toucher)** : `askQuestions()` fait `spend(20)` immédiatement ; puis à la fin du build, `poll` fait `spend(total)` où total inclut `plan=20`. Les 20 crédits du plan sont donc déduits deux fois du solde local. De plus `_creditsBefore` est capturé dans `build()` (donc après le premier `spend(20)`), si bien que l'affichage live re-déduit aussi ces 20. Si tu refactores la logique crédits, traite ce point globalement.

#### Navigation d'écrans
- `show(n)` (l. 297) : masque tous les `#p1..#p6` sauf n, met à jour les classes des `.step` (`done`/`active`), scroll en haut. Le listener global sur `.step` (l. 306) n'autorise le clic que sur `done`.
- `api(path, body)` (l. 313) : `fetch('/api/'+path, POST JSON)` → `r.json()`. Toutes les interactions serveur passent par là.

#### Questions à options (partagé profil / précisions / modification)
- `optionBlock(q, i, withOther)` (l. 319) : rend un bloc question. Question sans `opts` → simple input `.otherField`. Sinon puces `.opt` avec checkboxes ; `q.multi` absent → `data-single="1"` (choix unique décochable). Filtre l'option « Autre » venue du serveur pour ne pas la doubler ; ajoute une puce « Autre » + champ caché si `withOther`.
- `optChanged(inp)` : en mode single, décoche les autres du même `name` ; puis `styleOpts()`.
- `styleOpts()` : synchronise la classe `.sel` sur `.opt` (la checkbox native est invisible en CSS, c'est `.sel` qui rend l'état visible : **si tu ajoutes des options dynamiquement, appelle styleOpts()**).
- `collect(container, defs)` (l. 354) : lit les cases cochées `input[name="qI"]:checked` + `.otherField[data-i]` non caché → `{clé: 'v1, v2'}` (clé = `q.key || q.q`).
- `fillProfile(container, defs, saved)` (l. 372) : pré-coche depuis des valeurs sauvées. Subtilité : les réponses sont jointes par « , » mais une option peut contenir une virgule, donc le match est fait sur la valeur ENTIÈRE (regex délimitée début/virgule/fin) ; le reste non matché va dans « Autre ».

#### Étape 1 — profil
- `loadProfile()` : `POST /api/profile` → `d.questions` → rend dans `#profileForm`.
- `saveProfile()` : `collect()`, persiste `fluxo_profile`, affiche `#profSaved`, `show(2)`.
- `editProfile()` : recharge le formulaire, re-coche avec `fillProfile`, `show(1)`.
- Boot (l. 1452–1463) : fetch `/api/profile` pour `profileDefs`, puis si un profil sauvé existe : pré-remplit, et **saute directement à p2** sauf si `resumeId` ou `_seed` sont présents.

#### Étape 2 → 3 — questions
- `askQuestions()` (l. 403) : exige 12 caractères min dans `#ask`, `spend(20)`, `show(3)`, `POST /api/questions {ask, profile}`. Si `d.questions` → `qDefs` + rendu optionBlock ; sinon fallback texte + textarea `#answersText`.
- `answersString()` : sérialise `collect('#questions', qDefs)` en `"clé: val | clé: val"`, ou le contenu de `#answersText`.

#### Étape 4 — plan + sources
- `makePlan()` (l. 423) : `show(4)`, lance EN PARALLÈLE `POST /api/plan {ask, answers, profile}` et `POST /api/source-check {ask, answers}` (le second avec `.catch(()=>({sources:[]}))` : l'échec du reality-check ne bloque jamais le plan). Écrit `#plan`, stocke `window._sources`, appelle `renderSources`.
- `renderSources(sources)` (l. 437) : rend chaque source dans `#sourcesList`. Objet source : `{need, status: 'ok'|'auth'|'unverified'|'none', url, fields, note, sample, count, scrape:{viable:'maybe'|'hard', why, page_url}}`. Pour `status='auth'` : champ clé `input[data-keyidx]` + bouton `verifySourceKey(idx)` + message `[data-keymsg]`. Pour `scrape` : bloc explicatif (fragile / impossible → API dédiée ou service de scraping). En fin de rendu : `autoApplyVaultKeys(sources)`.
- `autoApplyVaultKeys(sources)` (l. 472) : pour chaque source `auth` non encore tentée (`s._vaultTried`), si `vaultGetKey(s.url)` a une clé → la colle dans l'input et lance `verifySourceKey(idx)` automatiquement. Une seule tentative auto par source (clé périmée = on n'insiste pas).
- `verifySourceKey(idx)` (l. 486) : `POST /api/verify-source-key {url, key}`. Si `d.ok` : la source passe en `ok`, récupère `fields/sample/count`, stocke `apiKey` + `authStyle` + éventuel `tested_url`, sauve au coffre (`vaultSaveKey`), re-rend tout (`renderSources(window._sources)`). Sinon message d'erreur. Ces `apiKey/authStyle` sur les sources sont réutilisés par `attachSourceKeys` au déploiement.

#### Coffre de connexions (localStorage)
- `_vault(k)` / `_vaultSet(k,o)` : lecture/écriture JSON défensive.
- `_hostOf(u)` : **DÉFINI DEUX FOIS** (l. 287 et l. 747). Les deux sont des déclarations de fonction dans le même script : c'est la **seconde** (l. 747, `new URL(u).hostname`, retourne `''` en cas d'URL invalide) qui gagne partout, y compris pour le coffre. Ne supprime pas « le doublon » sans savoir lequel : retirer celle de la ligne 747 changerait la clé du coffre (host avec port + fallback par split) et invaliderait les entrées existantes.
- `vaultSaveKey(url, key, authStyle)` / `vaultGetKey(url)` : coffre par hostname (`fluxo_keyvault`).
- `vaultSaveCred(type, data)` / `vaultGetCred(type)` : coffre par type de credential n8n (`fluxo_credvault`).
- `saveEmailFrom(txt)` : regex email → `fluxo_email`. Appelé dans `build()` sur `ask + answers` ; si aucun email dans answers mais un email en coffre, il est réinjecté : `answers += ' | email: '+localStorage.fluxo_email`.

#### Étape 5 — construction (studio)
- `startTimer()` (l. 506) : chrono `#timer` toutes les 500ms. Tant que `window._realCosts` est false, barre indéterminée douce plafonnée à 22% (`1-exp(-s/15)`) avec libellés par paliers (Recherche d'exemples / Génération / Vérification structurelle / Finalisation). Dès que `renderCosts` a tourné, le timer ne touche plus la barre.
- `stopTimer(done)` : coupe l'intervalle ; si done, barre à 100% + `✓ m:ss`.
- `resetBuildStudio(first)` (l. 534) : remet à zéro tout l'écran p5 (verrous `_previewShown/_keysAsked/_realCosts`, chat, log, graphe, lignes de coûts à `…`, `cPlan` à `20 cr`, onglet progress). Si `first` : bulle user = contenu de `#ask` ; puis bulle ai = plan courant.
- `addBubble(kind, text)` / `addBubbleHTML(kind, html)` : bulle chat (`.bubble.user` / `.bubble.ai` avec badge « Fluxo »). Version texte échappée, version HTML brute (pour les formulaires de clés).
- `pvTab(t)` : bascule Progression/Aperçu. **Invariant : l'onglet preview doit être visible AVANT `renderGraph`** (un pane `hidden` a offsetWidth 0, le graphe se calculerait à 0 ; d'où les `setTimeout(...,40)` après `pvTab('preview')`).
- `renderProgress(log)` : découpe le log serveur par lignes, peint `#buildlog`, et pousse chaque NOUVELLE ligne comme bulle ai dans le chat (diff via `_logLines`).
- `buildChatSend()` (l. 564) : message utilisateur pendant le build → si `!_buildDone`, empilé dans `_queuedChange` (« Note. Je l'applique dès la fin ») ; sinon injecté dans `#modifyText` + `applyModify()` (le chat devient l'interface de modification).
- `finishToStudio()` : bouton « Ouvrir le déploiement » → `showResult(window._buildResult)`.
- `backToChat()` (l. 643) : depuis p6, repasse en p5 mode « Conversation » (spinner masqué, `#buildDeploy` visible, `_buildDone=true`) ; si le chat est vide (run repris), amorce une bulle de contexte. Chaque message envoyé ensuite = modification re-vérifiée. C'est le chemin « tu n'as pas demandé ma clé API » sans repartir de zéro.

#### Clés demandées dans le chat
- `askKeysInChat(wf)` (l. 660) : `POST /api/cred-plan {workflow}` → `window._credPlan`. Pour chaque credential `apikey` : si déjà fourni ce build (`window._chatKeys`) on saute ; si présent au coffre (`vaultGetCred`) on le réutilise avec bulle de confirmation ; sinon bulle HTML avec inputs `type=password` (`data-k` aléatoire, `data-field`) + bouton `chatKeySave(id, type, label)` + lien « obtenir la clé ». Pour chaque `oauth` : bulle informative (l'autorisation se fera dans n8n). Appelé une seule fois par build (verrou `window._keysAsked`), dès l'aperçu live ou à la fin.
- `chatKeySave(id, type, label)` : collecte les inputs `data-k`, stocke dans `window._chatKeys[type]`, sauve au coffre (`vaultSaveCred`), désactive les champs, confirme en bulle.

#### build() et poll() — le cœur temps réel
- `build()` (l. 697) : reset des flags (`_isModify=false`, `_buildResult=null`, `_creditsBefore=credits`), `show(5)`, `resetBuildStudio(true)`, `startTimer()`, `window._runName=cleanName(runName())`, capture email, puis `POST /api/build {ask, answers, plan, profile, sources: window._sources||[]}` → `window._job=d.job` → `poll(d.job)`.
- `poll(job)` (l. 794) : boucle de polling sur `POST /api/status {job}`. Réponse : `{log, done, costs, workflow, modules, exec, guide, error, changes, live}`.
  - **Résilience réseau** : un échec fetch incrémente `_pollFails` et re-tente à 2000ms ; au-delà de 20 échecs consécutifs on arrête proprement (spinner off, bulle « connexion perdue »). Une réponse sans `error` ni `log` → simple retry.
  - `renderProgress(d.log)` à chaque tour.
  - **Aperçu en direct** (l. 807) : si pas fini, pas une modification, et `d.workflow.nodes` non vide, une seule fois (`_previewShown`) : titre « Aperçu en direct », bascule `pvTab('preview')`, `renderGraph(wf, [], modules, 'buildGraph')` dans un setTimeout 40ms (structure seule, statuts plus tard), et déclenche `askKeysInChat` (verrou `_keysAsked`) pendant que la vérification tourne.
  - `renderCosts(d.costs)` à chaque tour si présent.
  - **Fin (`d.done`)** : `stopTimer(true)`, `_buildDone=true`, dépense réelle `spend(total)`.
    - Si modification (`window._isModify`) : `showResult(d, {modified:true[, failed:true]})` + `saveRun(d,{update:true})`, retour immédiat à p6.
    - Si erreur de build : bulle ai avec `d.error`, titre « À revoir », on reste en p5.
    - Sinon : `window._buildResult=d`, `saveRun(d,{})`, titre « Prête », re-rendu du graphe AVEC `d.exec` (statuts), `#buildDeploy` visible, bulle de confirmation, `askKeysInChat` si pas déjà fait, et si `_queuedChange` non vide → `#modifyText` + `applyModify()` après 400ms. **On ne quitte PAS p5 automatiquement** : le passage à p6 est un clic utilisateur (`finishToStudio`).
  - Sinon retry à 1500ms. Tout le corps est dans un try/catch : une erreur de RENDU ne fige plus le poll (retry sauf si done).

**Piège connu du chat-modification depuis p5** : `applyModify()` peut renvoyer des questions de précision qui se rendent dans `#modifyQuestions`, lequel est sur p6. Si l'utilisateur est resté sur p5 (chat), ces questions sont invisibles et le flux paraît muet. À garder en tête si tu retravailles la modification par chat.

#### Persistance des runs
- `saveRun(d, opts)` (l. 837) : liste `fluxo_runs` (30 max). Deux modes :
  - `opts.update` + `keepId` (id du `window._result` ou `'src'+source.id`) : remplace l'entrée existante (`modified:true`), **pas de doublon** lors des modifications.
  - Sinon création : `id:'r'+Date.now()`, `unshift`.
  - Dans les deux cas, `window._result = {...d, id}`.
- `allRuns()` : parse défensif de `fluxo_runs`.
- `resumeLast()` / `dismissResume()` : reliquats (resumeLast rouvre le run 0 ; dismissResume est vide). Pas branchés à l'UI actuelle.

#### Modules, connecteurs, tags
- `MOD_LABELS` (l. 861) : dictionnaire type de nœud → description français (webhook, scheduletrigger, httprequest, code, if, switch, set, agent, lmchat, gmail, slack, googlesheets, telegram, rssfeedread, noop, merge...).
- `describeMods(wf)` : fabrique `[{name, desc}]` par matching de sous-chaîne sur `n.type` minuscule. Fallback quand le serveur ne renvoie pas `modules`.
- `SVC`, `connectorsOf(wf)`, `SVC_STEPS` (l. 870–888) : **code hérité non appelé actuellement** (l'affichage des comptes passe par `renderConnectors`/`cred-plan`). Ne pas s'appuyer dessus, mais ne pas les supprimer aveuglément sans grep.
- `renderConnectors(wf)` (l. 889) : `POST /api/cred-plan {workflow}` → `window._credPlan`. Rend `#connList` : section clés API (inputs `data-cred="type"` / `data-field="name"`, `type=password` si `f.secret`, lien « obtenir la clé ») que Fluxo installera lui-même au déploiement ; section OAuth (notice « 1 clic dans n8n ») ; section `other`. Si rien : « Aucun compte à connecter ». **Les attributs `data-cred`/`data-field` sont le contrat lu par `attachApiKeys` au déploiement.**
- `nodeTag(t)` (l. 917) : étiquette courte du type de nœud (CRON, HOOK, RSS, API, JS, MAIL, SHEET, SLACK, TG, IF, MERGE, NODE) affichée dans le graphe.

#### renderGraph — le graphe du vrai workflow
`renderGraph(wf, exec, mods, boxId)` (l. 933). Dessine le workflow n8n réel (par défaut dans `#modules`, ou `#buildGraph` en construction).

Mécanique :
1. Cible : `box.classList.add('g-wrap','gcanvas')` (fond pointillé + scroll, style.css).
2. Construit `kids` (adjacence) et `indeg` depuis `wf.connections` (format n8n : `{src:{main:[[{node:...}]]}}`).
3. Calcule la **profondeur** de chaque nœud par un parcours plus-long-chemin depuis les racines (indeg 0 ; fallback premier nœud).
4. **GARDE ANTI-CYCLE (critique, ne pas retirer)** : un workflow n8n peut boucler (SplitInBatches, IF qui revient). Sans borne le plus-long-chemin part en boucle infinie et FIGE l'onglet. Deux protections : profondeur plafonnée à N (nb de nœuds) et compteur `_guard < N*N+200`.
5. Répartit les nœuds en rangées par profondeur. Constantes de layout : `ROW=200, PAD=40, COLW=248, NODEW=214`. Largeur interne = max(largeur visible-28, maxRow*COLW+40) : le canevas interne `.g-inner` peut être plus large que le panneau, qui SCROLLE au lieu d'entasser.
6. Chaque nœud : div `.g-node` positionnée en absolu, classe d'état + coin selon `exec` : `config` → `.g-wait` + « à compléter : msg » ; `crash/empty/undefined/empty_field/error` (tableau `BAD`) → `.g-bad` + message d'erreur ; `ok` → `.g-ok` ✓ ; `ratelimit` → ✓ + « débit atteint pendant le test » ; `auth` ou nœud avec `credentials` → `.g-wait` « à connecter ». Variable CSS `--d` = délai d'apparition en cascade. Clic → `showNodePanel(name)` ; les données du nœud (status, msg, sample, count, params tronqués à 900 car) sont stockées dans `_npData[name]`.
7. Les liaisons : un SVG `.g-svg` prepend, rempli dans un `requestAnimationFrame` (il faut que le layout soit calculé pour lire `offsetLeft/offsetTop`) avec des courbes de Bézier `pathLength="1"` ; l'animation de tracé vient du couple CSS `stroke-dasharray:1; stroke-dashoffset:1` + transition JS vers 0, échelonnée 120ms par path. `box.classList.add('play')` déclenche l'apparition CSS des nœuds.
8. `addGraphZoom(box, inner)` : barre `−` / `Ajuster` / `+` insérée AVANT le box (supprime l'ancienne `.g-zoom` du parent pour éviter les doublons au re-render). Zoom par `transform:scale` sur `.g-inner`, bornes 0.4–1.4, « Ajuster » = fit largeur.

**Invariants renderGraph** : le conteneur doit être visible au moment de l'appel (sinon dimensions nulles) ; toujours appelé via `pvTab('preview')` + `setTimeout(40)` en construction. Le re-render complet est la stratégie normale (pas de diff).

#### Inspecteur de nœud
- `showNodePanel(name)` : remplit `#npName`, montre `#nodePanel`, ouvre l'onglet `out`.
- `npTab(t)` : `out` → `d.sample` (sortie réelle) ; `st` → statut + msg + count ; `cfg` → paramètres JSON tronqués. Les données viennent de `_npData` rempli par `renderGraph`.

#### showResult — écran 6
`showResult(d, opts)` (l. 1053). Toujours appelé pour entrer en p6.
- Fixe `#crumbName` (`window._runName`), `show(6)`, **cache `#modifyPanel`** (la modification passe désormais par le chat via `backToChat` ; le panneau ne se rouvre que par `openModify()` qui n'est plus branché à un bouton).
- Conserve l'`id` du run (`keepId`) dans `window._result` ; propage `d.source` vers `window._source` si présent.
- Si `opts.modified` : titre « ✓ Modification appliquée » (ou « ⚠ non appliquée » si `failed`), bannière `#modBanner` avec la liste `d.changes` + lien vers projets.html.
- Sinon, **logique d'honnêteté** : si `d.exec` contient des statuts mauvais (`crash, empty, undefined, empty_field, error, config`) → titre « ⚠ Automatisation construite, N étape(s) à revoir » + bannière orange listant chaque étape en échec avec son message. Tout-OK → « ✓ Prête, exécutée et vérifiée sur vos vraies données ». Pas d'exec du tout → « ✓ prête » simple. **Ne jamais court-circuiter cette logique : c'est la promesse produit (« vérifié » = vrai).**
- Préremplit `#n8nUrl`/`#n8nKey` depuis `window._source` sinon localStorage.
- Si `window._source.id` existe : mode « mise à jour en place » (titre « Mettre à jour dans votre n8n », bouton « Mettre à jour », description adaptée).
- `renderConnectors(d.workflow)`, `renderGraph(d.workflow, d.exec||[], mods)` (mods = `d.modules` sinon `describeMods`), lien `#dl` = blob JSON du workflow, `#guide` = `mdLite(d.guide)` replié.
- `toggleGuide()` : montre/cache `#guide`.

#### Déploiement n8n
- `authStyleToCred(style, key)` (l. 731) : mappe le style d'auth détecté par `/api/verify-source-key` vers un credential n8n générique : `headerBearer`→`httpHeaderAuth` Authorization Bearer, `headerApiKey`→X-API-Key, `headerApikey`→apikey, `headerAuthorization`→Authorization brut, `queryApikey/queryApiKey/queryKey/queryToken/queryAccessKey`→`httpQueryAuth` avec le bon nom de paramètre. Défaut : Bearer.
- `attachApiKeys(url, key, wf, box)` (l. 710) : pour chaque credential de `window._credPlan.apikey`, collecte les valeurs (inputs `data-cred`/`data-field` de `#connList` OU `window._chatKeys[type]`), saute si incomplet, `POST /api/n8n-create-credential {n8n_url, api_key, type, name:'Fluxo '+label, data}`, puis rattache `{id, name}` dans `node.credentials[type]` des nœuds listés par `c.nodes`. Renvoie les messages ✓/⚠.
- `attachSourceKeys(n8nUrl, n8nKey, wf)` (l. 750) : pour chaque source de `window._sources` ayant `apiKey+authStyle+url`, trouve les nœuds dont `parameters.url` contient le hostname, crée le credential générique via `authStyleToCred`, et configure le nœud : `parameters.authentication='genericCredentialType'`, `parameters.nodeCredentialType=type`, `credentials[type]={id,name}`.
- `deploy()` (l. 766) : valide `#n8nUrl` (doit commencer par http) et `#n8nKey`, persiste dans localStorage, prend `window._result.workflow`, exécute `attachApiKeys` puis `attachSourceKeys` (le workflow est MUTÉ avant envoi), puis :
  - workflow importé (`window._source.id`) → `POST /api/n8n-update {n8n_url, api_key, id, workflow}` (mise à jour du MÊME workflow) ;
  - sinon → `POST /api/deploy {job: window._job, workflow, n8n_url, api_key}`.
  - Succès : bannière avec messages clés, liste OAuth restants (« Dernière étape : autoriser X, 1 clic ») ou « Tout est connecté », lien `d.editor` vers n8n. Échec : message + rappel Réglages → API.

#### Import de workflow existant
- `openImported(wf, sourceName)` (l. 579) : valide `wf.nodes`, fabrique un pseudo-résultat `{workflow, modules: describeMods(wf), exec:[], guide:'', log:'', costs: tous à 0}`, l'assigne à `_buildResult`/`_result`, nomme le crumb, `saveRun`, `showResult`, toast invitant à « Vérifier et réparer ».
- `importWorkflowFile(inp)` : FileReader → JSON.parse → `openImported` ; reset `inp.value` pour permettre le ré-import du même fichier.
- `importFromN8n()` (l. 596) : url + clé (localStorage sinon `prompt()`), persiste, `POST /api/n8n-list {n8n_url, api_key}` → liste cliquable dans `#n8nPickList` (nom + actif/inactif) → `pullFromN8n(id)`.
- `pullFromN8n(id)` : `POST /api/n8n-pull {n8n_url, api_key, id}`, pose `window._source={n8n_url, api_key, id}` (déclenche partout le mode « mise à jour en place »), puis `openImported`.

#### Livraison client
- `exportClient(ev)` (l. 623) : `POST /api/export-client {workflow}`. Le serveur renvoie `r.workflow` (workflow SANS les credentials de test du prestataire), `r.guide` (checklist de mise en service) et `r.stripped_nodes`. Le front slugifie le nom du crumb et télécharge DEUX fichiers via blobs : `<base>-livraison.json` et `<base>-mise-en-service.txt`, puis toast récapitulatif (« N credential(s) retiré(s) »). Cas d'usage : l'agence teste avec SES comptes, le client branche les siens.

#### Export Make / Zapier
- `exportMake()` : `POST /api/export-make {workflow, zone, goal}` (zone lue depuis `fluxo_platforms.make.zone`, défaut `eu2`) → blueprint téléchargeable + instructions d'import + `d.mode` ('native' ou traduction) + `d.caveats`.
- `makeDeploy()` : exige `fluxo_platforms.make.token` (configuré dans profil.html), `POST /api/make-deploy {workflow, goal, config:{zone, token}}` → scénario créé INACTIF dans le Make de l'utilisateur, lien `d.editor`, caveats.
- `exportZapier()` : `POST /api/export-zapier {workflow}` → guide pas à pas (steps avec `order/app/event/role/name/config`, le champ `code` rendu en `<pre>`), honnête sur le fait que Zapier n'a pas d'installation automatique.
- `_esc(s)` : échappement local (& < >) utilisé par ces trois fonctions.

#### Vérification et réparation
- `checkSubstance()` (l. 1188) : `POST /api/substance-check {workflow}` → teste RÉELLEMENT les sources (statuts `ok/empty/auth/dynamic` + échantillon) et l'exécution du code (`d.exec`), avertissements de champs (`d.field_warnings`). Si le workflow vient d'un n8n : enchaîne `POST /api/n8n-verify` pour lire la dernière exécution réelle. **Actuellement non branché à un bouton** (fonction conservée, l'entrée UI est `repairReal`).
- `paintRealRun()` (l. 1242) : lit url/clé/id depuis `window._source` puis champs puis localStorage ; `POST /api/n8n-verify {n8n_url, api_key, id}` ; si un run existe, repeint le graphe `#modules` avec les VRAIS statuts de TOUS les nœuds (comptes Google/Sheets inclus, ce que le test local ne couvre pas). Renvoie la réponse ou null.
- `repairReal()` (l. 1259) — bouton « Vérifier et réparer » de p6 : `POST /api/repair {workflow, sources, [n8n_url, api_key, id]}` → job. **Boucle de polling propre** (indépendante de `poll()`) : toutes les 1500ms, `POST /api/status {job}` ; tolère 20 échecs réseau consécutifs ; borne dure `tries>200` (~5 min, jamais de boucle infinie). Pendant le run : affiche la dernière ligne de log + chrono + phrase d'explication. À la fin :
  1. si `st.workflow` : `showResult` complet en préservant l'id du run (met à jour graphe, téléchargement, guide) ;
  2. rapport dans `#substancePanel` : lignes de log matchant `/réparée|complétée|rétablie/`, statuts `st.exec` re-testés, et `st.live` (erreurs de la dernière exécution réelle n8n, routées avec statuts `proposed` 🔧 / `needs_account` clé / `todo`) ;
  3. `paintRealRun()` repeint le graphe et préfixe le rapport avec le bilan du dernier run réel (N étapes en échec ou tout vert).
- `verifyOnN8n()` (l. 1322) : lecture seule du dernier run réel n8n et re-peinture du graphe, sans réparation. **Non branché à un bouton actuellement** (couvert par repairReal/paintRealRun).

#### Modification d'une automatisation
Deux entrées : le panneau `#modifyPanel` (caché par `showResult`, rouvrable seulement par `openModify()` qui n'est plus câblé) et surtout **le chat** (`backToChat` puis `buildChatSend` → `applyModify`).
- `openModify()` (l. 1346) : rouvre le panneau, lance `POST /api/diagnose {workflow}` → `issues` groupées en `remplir/connecter/structure`. Ce qui est corrigeable seul → bouton `auditFix()` ; ce qui exige l'utilisateur (OAuth) → notice informative. (Legacy fonctionnel.)
- `auditFix()` : préremplit `#modifyText` avec une consigne globale de correction et lance `applyModify()`.
- `applyModify()` (l. 1382) — étape 1 : exige 5 caractères et un `window._result.workflow`. `POST /api/modify-questions {workflow, instruction}` : si des questions reviennent → rendues dans `#modifyQuestions` via `optionBlock`, le bouton devient « Appliquer et re-vérifier » (`onclick` réécrit vers `runModifyNow()`) ; sinon `runModifyNow()` direct.
- `runModifyNow()` (l. 1400) — étape 2 : collecte les réponses (`collect('#modifyQuestions', modQDefs)`), pose `window._isModify=true`, `show(5)` + `resetBuildStudio(false)` + `startTimer()`, `POST /api/modify {workflow, instruction, answers}` → job → `poll(job)`. À la fin, `poll` détecte `_isModify` et retourne directement à p6 avec la bannière « Ce qui a changé » (`d.changes`) ; `saveRun(update:true)` évite les doublons.

#### Reprise, démo, seed (boot, lignes 1416–1463)
- `fluxo_resumeId` (posé par projets.html) : run retrouvé dans `fluxo_runs` → `showResult(r)` dans un try/catch (un rendu qui casse retombe sur `show(6)`, jamais coincé sur p1) ; introuvable → `show(2)`.
- `?demo=1` : fetch `demo.json` → `showResult` instantané (pitch sans réseau ni build).
- `fluxo_seed_ask` (posé par la landing) : préremplit `#ask` et `show(2)` (ignoré si resumeId).
- Boot profil : voir section Étape 1. Ordre de priorité effectif au chargement : resumeId > demo > seed > profil sauvé (saut à p2) > p1.

### 2.5 Ce qu'il ne faut PAS casser dans app.html

1. **La garde anti-cycle de `renderGraph`** (l. 951) : sa suppression fige la page sur tout workflow bouclant.
2. **`pvTab('preview')` avant `renderGraph` + setTimeout(40)** : rendre un graphe dans un pane caché produit un layout à zéro.
3. **La résilience de `poll()`** : retries réseau (20), try/catch autour du rendu, verrous one-shot `_previewShown/_keysAsked/_realCosts`. Idem la borne `tries>200` de `repairReal`.
4. **Les noms de champs de l'objet `costs`** et la sémantique `renderCosts` (c'est le contrat avec server.py).
5. **La logique d'honnêteté de `showResult`** (liste des statuts « bad ») : ne jamais afficher « vérifié » si l'exec réelle contient un échec.
6. **Les attributs `data-cred`/`data-field`/`data-keyidx`/`data-k`** : contrats entre le rendu HTML et `attachApiKeys`/`verifySourceKey`/`chatKeySave`.
7. **Le double `_hostOf`** : la version ligne 747 est celle qui s'applique (hostname). Toute « déduplication » change les clés du coffre.
8. **`saveRun` en mode update** : garantit qu'une modification met à jour le MÊME run (id conservé), pas un doublon.
9. **`esc()` n'échappe pas les quotes** : jamais dans des attributs HTML.
10. **L'ordre des scripts** : garde d'auth en premier, layout.js en dernier (il réécrit le nav ; `#credits` doit exister au moment où `refreshCredits`/`showLiveTotal` tournent, d'où les `if($('credits'))` défensifs).
11. Fonctions présentes mais non câblées (ne pas croire qu'elles sont mortes sans grep global) : `connectorsOf`, `SVC_STEPS`, `checkSubstance`, `verifyOnN8n`, `openModify`/`auditFix` (auditFix est appelé par le HTML généré d'openModify), `resumeLast`, `dismissResume`, `liveCredits`.

---

## 3. layout.js — nav, footer, toast, voix (partagé toutes pages)

IIFE exécutée sur chaque page qui inclut `<script src="layout.js"></script>` (toujours en fin de body).

- `initNav()` : **reconstruit entièrement** `nav .links` (innerHTML) selon `localStorage.fluxo_user`.
  - Connecté : liens Mes automatisations / Sécurité / pastille `#credits` (relue depuis `localStorage.credits`, défaut 8000) + avatar `.av-mini` (initiale) ouvrant `.acct-menu` (Mon profil, Crédits, Affiliation `profil.html#affil`, Se déconnecter). Le menu s'ouvre au clic (classe `open`, stopPropagation) et se ferme au clic document ; le CSS le montre aussi au survol (`.account:hover .acct-menu`). `#logoutBtn` supprime `fluxo_user` et renvoie à index.html.
  - Déconnecté : Créer / Sécurité / Crédits / CTA « Se connecter ».
  - La classe `navactive` marque la page courante (comparaison sur `location.pathname`).
  - **Conséquence pour app.html** : tout markup statique dans `nav .links` est jeté ; si tu ajoutes un lien de nav, fais-le ICI, pas dans les pages.
- `initFooter()` : remplace le `<footer>` minimal par le footer riche `.site-footer` (5 colonnes : marque, Produit, Sécurité, Légal, Aide + `.foot-bottom`). Même logique : le footer statique des pages n'est qu'un fallback.
- `initSmartLinks()` : si connecté, réécrit les `a[href="connexion.html"]` (dans le footer → projets.html « Mes automatisations » ; « Commencer » → app.html ; « Se connecter » → « Mon espace » → projets.html). Évite le passage éclair par la page de connexion.
- Bloc affiliation : capture `?ref=...` dans `localStorage.fluxo_ref_pending` si non connecté.
- `window.toast(msg)` : toast global unique (`.toast` créé au besoin, classe `show` 2600ms, timer débounce via `t._h`). Remplace tous les `alert()`. app.html en dépend partout.
- `window.fluxoAttachVoice(btn, target)` : dictée française via `SpeechRecognition`/`webkitSpeechRecognition` **native navigateur** (aucune dépendance ni appel externe ; nécessite HTTPS ou localhost + permission micro). Si l'API n'existe pas, le bouton se masque. Garde anti-double-branchement `btn._voiceWired`. Comportement : clic = start/stop ; `interimResults:true`, le texte dicté est APPOSÉ au contenu existant (base capturée au start) ; chaque résultat déclenche un `Event('input')` sur la cible pour réveiller `autoGrow`/oninput ; erreur `not-allowed` → toast. Classe `.listening` sur le bouton (pulsation CSS).
- Auto-câblage final : au DOMContentLoaded, tout bouton `[data-voice="idChamp"]` est relié au champ `#idChamp`. Les deux micros d'app.html (`ask`, `buildMsg`) passent par là. **Si tu ajoutes un champ dictable créé dynamiquement après le load, appelle `fluxoAttachVoice` toi-même.**

---

## 4. chooser.js — sélecteur de compte façon Google

Composant autonome utilisé par `connexion.html` (`openChooser({provider:p, appName:'Fluxo', onPick:(email)=>done(email)})`). Chargé aussi par app.html mais inutilisé là.

- `CHOOSER_CSS` : feuille de style injectée dans `<head>` à l'exécution (IIFE ligne 42). Overlay plein écran sombre `.gchooser`, boîte `.box` bi-colonne (logo fournisseur / liste de comptes), responsive < 760px.
- `PROVIDER_LOGOS` : rendus HTML des logos Google (lettres colorées), Facebook, Apple. `AV_COLORS` : 5 couleurs d'avatar cyclées.
- `chooserAccounts()` : lit `localStorage.fluxo_accounts` (JSON, jusqu'à 5 comptes `{name, email}`) ; à défaut, fabrique une base avec `fluxo_user` (s'il contient un @) + un compte de démonstration `demo@fluxo.fr`.
- `rememberAccount(email)` : déduplique, place en tête, tronque à 5, persiste.
- `openChooser({provider='Google', appName='Fluxo', onPick})` : construit l'overlay (liste `.acct` cliquable avec `data-em`, entrée « Utiliser un autre compte » `#chOther` qui révèle l'input `#chNew`, validé sur Enter si contient un @, liens légaux vers securite.html, bouton fermer). Sélection → `rememberAccount`, retrait de l'overlay, `onPick(email)`.

C'est une **simulation visuelle** de l'écran Google (pas un vrai OAuth) : ne pas la confondre avec les vraies autorisations OAuth, qui se font DANS n8n après déploiement (c'est le discours produit partout dans app.html).

---

## 5. style.css — design system (759 lignes)

Une seule feuille pour tout le site. Palette : indigo électrique (`--accent: hsl(221.21 83.19% 53.33%)`), encre `--ink:#0d0e14`, fond blanc. Variables clés dans `:root` : `--muted, --line, --line-strong, --accent-ink, --accent-soft, --ok, --card, --card-2, --danger, --shadow-sm/md/lg, --r-sm/md/lg, --mono`. Toute nouvelle couleur doit passer par ces variables.

Sections (dans l'ordre du fichier) :
- **Base** (l. 1–22) : reset, Inter, animation d'entrée de page `pagein` sur `main,.wrap,.profwrap`.
- **Navigation** (24–40) : nav sticky translucide (backdrop-filter), pastille `.credits`, `.navactive`, CTA.
- **Structure** (42–55) : `.wrap` (max 880px), `.hero`, `.card`, `.grid`, `.muted`, `.small`.
- **Boutons** (57–76) : hiérarchie stricte : bouton par défaut noir `#101116`, `.primary` accent avec ombre bleue, `.secondary` contour, `.ghost`, `.link-btn`, `.btn-row`. Utiliser ces classes, ne pas styler à la main.
- **Champs** (78–85) : inputs/textarea/select unifiés, focus ring `--accent-soft`.
- **Étapes** (87–97) : `.step`, `.step.active`, `.step.done` (vert, cliquable, préfixe ✓ via `:before`). Le JS s'appuie sur la classe `done` pour autoriser le clic.
- **Options** (99–103 puis correctifs 471–477) : les puces `.opt`. **Point critique** : ligne 472, `.opt input{position:absolute;opacity:0;...}` cache la checkbox native ; l'état visuel est porté par `.opt.sel` (fond accent + ✓ en `:before`). Si `styleOpts()` n'est pas appelé côté JS après un changement, la puce paraît morte. `.qblock>b` grossit les libellés de questions.
- **Modules/listes** (105–115) : `.module`, `.costline` (lignes de coût, utilisées aussi pour la liste de workflows n8n importables), `.notice`, `.ok`.
- **Toast** (117–121) : `.toast`/`.toast.show`, contrat avec `window.toast` de layout.js.
- **Footers** (123–135) : `footer` simple ET `.site-footer`/`.foot-*` (posés par layout.js).
- **Compte** (137–143 puis 588–593) : `.av-mini`, `.acct-menu` (ouvert par classe `.open` OU par `:hover` via `.account:hover .acct-menu` ; la zone tampon `:before` évite la fermeture au passage de souris).
- **Progression** (145–146) : `.progbar`/`.progfill` (transition width 0.6s : la barre de build est fluide sans JS d'animation).
- **Divers** (148–162) : `.price`, `ul.clean` (✓ verts), `.spin` (spinner inline utilisé PARTOUT par innerHTML), `.reveal` (motion au scroll, respecte prefers-reduced-motion).
- **Landing** (164–447) : classes `.land-*`, `.browser` (fenêtre mockup), `.metrics`, `.step-row`, `.proof`/`.terminal`, `.price-row`, `.faq`, et tout le **clone PrimeUI** `.p-*` (header, pill, hero, canvas sitemap animé `.p-canvas`, trio de cartes `.p-tcard-*`, stickers `.p-note/.p-holo`, film maison `.mv-*`, rapport `.report/.rep-*`, mailcard). Utilisées par index.html, pas par le studio ; ne pas y toucher pour modifier app.html.
- **Workspace/crumb** (449–462) : `.crumb`, `#p6 #modules` (fond pointillé, max-height 74vh, overflow auto : c'est LE conteneur scrollable du graphe en p6), `.dock` (legacy).
- **Graphe** (519–541 + 642–646) : contrat CSS de `renderGraph` :
  - `.g-wrap` (position relative, overflow hidden), `.gcanvas` (pointillés + scroll, min 360px, max 74vh), `.g-inner` (canevas interne dimensionné en JS).
  - `.g-svg path` : `stroke-dasharray:1; stroke-dashoffset:1` — combiné à l'attribut `pathLength="1"` posé en JS, permet l'animation de tracé par simple transition de `stroke-dashoffset` vers 0. Ne pas retirer ces propriétés, les liaisons deviendraient invisibles ou sans animation.
  - `.g-node` : opacité 0 par défaut, animée par `.g-wrap.play .g-node{animation:cvin ...; animation-delay:var(--d)}` — le JS pose `--d` et la classe `play`. États : `.g-ok/.g-bad/.g-wait` (bordures), coins `.g-corner-ok/bad/wait`, textes `.g-err/.g-wait-txt`.
  - Mobile < 560px : `.g-node` repasse en statique (liste verticale) ; les paths SVG ne suivent pas (limitation connue, acceptée).
  - `.g-zoom` : barre de zoom insérée par `addGraphZoom`.
- **Studio** (595–646) : `.studio-top`/`.studio` : grille `330px 1fr`, élargie à `min(1180px,95vw)` et centrée par `left:50%; transform:translateX(-50%)` (astuce pour déborder du `.wrap` 880px ; en dessous de 900px elle se neutralise). `#nodePanel` fixe en haut à droite, `.np-tabs`, `#npBody` mono. Chat : `.chatwrap` (max 56vh scrollable), `.bubble.user` (accent, aligné droite) / `.bubble.ai` (carte, badge `.btag`), `.chatbar`. `.mic-btn` + état `.listening` (pulsation `micpulse`). `.pv-tabs`/`.pv-pane` (min-height 340px), `#buildlog`/`.logrow`, `.pv-cost`.
- **App shell** (648–717) : sidebar type Claude (`.appshell`, `.aside`, `.sess*`, `.aside-menu`...) : utilisée par d'autres pages (projets/profil), pas par app.html.
- **Accueil panneau / cartes** (719–739) : `.home-ask`, `.card-grid`, `.a-card`, chips — pages projets/accueil.
- **Comparaison** (741–758) : table `.cmp` de la landing.

**Couplages CSS↔JS à respecter** : noms de classes consommés par app.html (`.g-*`, `.play`, `.sel`, `.opt`, `.step.done`, `.bubble`, `.pv-*`, `.spin`, `.toast.show`, `.listening`, `.costline`, `.module`, `.notice`, `.acct-menu.open`) et variables CSS posées par JS (`--d` sur nœuds/paths, `--r`/`--sd` sur la landing). Renommer une de ces classes exige un grep sur app.html, layout.js, index.html, projets.html, profil.html.

---

## 6. Référence des endpoints appelés par app.html

Tous en `POST /api/...`, JSON, via `api()` (routage dans `server.py` lignes ~4046–4231) :

| Endpoint | Payload | Utilisé par | Retour principal |
|---|---|---|---|
| `profile` | `{}` | boot, `loadProfile` | `{questions}` |
| `questions` | `{ask, profile}` | `askQuestions` | `{questions}` ou `{text}` |
| `plan` | `{ask, answers, profile}` | `makePlan` | `{text}` |
| `source-check` | `{ask, answers}` | `makePlan` (parallèle) | `{sources:[...]}` |
| `verify-source-key` | `{url, key}` | `verifySourceKey` | `{ok, fields, sample, count, auth_style, tested_url}` |
| `build` | `{ask, answers, plan, profile, sources}` | `build` | `{job}` |
| `status` | `{job}` | `poll`, `repairReal` | `{log, done, costs, workflow, modules, exec, guide, error, changes, live}` |
| `cred-plan` | `{workflow}` | `askKeysInChat`, `renderConnectors` | `{apikey:[{type,label,fields,link,nodes}], oauth:[{label}], other:[{type}]}` |
| `n8n-create-credential` | `{n8n_url, api_key, type, name, data}` | `attachApiKeys`, `attachSourceKeys` | `{ok, id, name}` |
| `deploy` | `{job, workflow, n8n_url, api_key}` | `deploy` (création) | `{ok, active, editor}` |
| `n8n-update` | `{n8n_url, api_key, id, workflow}` | `deploy` (workflow importé) | `{ok, editor}` |
| `n8n-list` | `{n8n_url, api_key}` | `importFromN8n` | `{workflows:[{id,name,active}]}` |
| `n8n-pull` | `{n8n_url, api_key, id}` | `pullFromN8n` | `{workflow}` |
| `n8n-verify` | `{n8n_url, api_key, id}` | `checkSubstance`, `paintRealRun`, `verifyOnN8n` | `{ok, ran, msg, nodes:[{node,status,msg,count,sample}]}` |
| `export-client` | `{workflow}` | `exportClient` | `{workflow, guide, stripped_nodes}` |
| `export-make` | `{workflow, zone, goal}` | `exportMake` | `{ok, blueprint, filename, mode, caveats}` |
| `make-deploy` | `{workflow, goal, config:{zone,token}}` | `makeDeploy` | `{ok, editor, mode, caveats, error}` |
| `export-zapier` | `{workflow}` | `exportZapier` | `{steps, caveats}` |
| `substance-check` | `{workflow}` | `checkSubstance` | `{nodes, exec, field_warnings}` |
| `repair` | `{workflow, sources, [n8n_url, api_key, id]}` | `repairReal` | `{job}` |
| `diagnose` | `{workflow}` | `openModify` | `{issues:[{type:'remplir'|'connecter'|'structure', text}]}` |
| `modify-questions` | `{workflow, instruction}` | `applyModify` | `{questions}` |
| `modify` | `{workflow, instruction, answers}` | `runModifyNow` | `{job}` |

Statuts d'exécution possibles dans `exec[]` (à connaître pour le graphe et showResult) : `ok`, `config` (à compléter), `crash`, `empty`, `undefined`, `empty_field`, `error`, `ratelimit` (traité comme ok avec note), `auth` (compte à connecter), `skip`. Statuts `n8n-verify` : `ok`, `error`, `empty` ; statuts `live` du repair : `proposed`, `needs_account`, `todo`.



## 4. Les pages du site

# Documentation Fluxo — pages du site (`/Users/loeismaire/Desktop/n8n-verified/site/`)

Documentation destinée à un partenaire technique qui modifie le code sans contexte préalable. Tout ce qui suit a été lu dans les fichiers réels, rien n'est deviné.

---

## 0. Vue d'ensemble : comment le site fonctionne

**Architecture.** Site statique multi-pages en HTML/CSS/JS vanilla, sans framework, sans build. Chaque page est autonome (HTML + `<script>` embarqué en bas de page) et charge :
- `style.css` — feuille de style unique partagée (~55 Ko), contient tous les styles (landing « prime », app shell, cartes, chooser, etc.) ;
- `layout.js` — script partagé chargé sur **toutes** les pages, qui reconstruit le nav et le footer selon l'état de connexion (voir §1).

**Serveur.** `server.py` (Python stdlib, `ThreadingHTTPServer`, aucun framework) sert à la fois les fichiers statiques (`do_GET`, ligne 4018 : `/` → `index.html`, content-type déduit du suffixe — attention, `.json` est servi en `text/plain`, ce qui marche quand même avec `fetch().json()`) et l'API (`do_POST`, ligne 4030, chaîne de `elif` sur `/api/...`). Lancement : `python3 site/server.py`, écoute sur `http://127.0.0.1:8800` (variables d'env `FLUXO_PORT`, `FLUXO_HOST`, ligne 4245-4251). **Les pages qui appellent `/api/...` (projets.html, profil.html, app.html) ne fonctionnent que servies par server.py** — en `file://` ou via un autre serveur statique, les fetch API échouent.

**« Backend » de session : localStorage.** Il n'y a **aucune base de données ni session serveur**. Tout l'état utilisateur vit dans le `localStorage` du navigateur. C'est le point central à comprendre avant toute modification. Inventaire complet des clés :

| Clé | Contenu | Écrite par | Lue par |
|---|---|---|---|
| `fluxo_user` | email = marqueur de session | connexion.html `done()` | toutes les pages (garde de connexion) |
| `fluxo_name` | nom affiché | profil.html `saveAccount()` | index, projets, profil, layout.js |
| `fluxo_org` | nom d'organisation | profil.html `saveOrg()` | profil.html |
| `fluxo_tz` | fuseau horaire | profil.html `savePrefs()` | profil.html |
| `credits` | solde numérique, défaut 8000 | connexion.html (init), app.html `spend()`, credits/profil (`reset`) | index, projets, credits, profil, app, layout.js |
| `fluxo_runs` | tableau JSON des automatisations (max 30, `slice(0,30)`) | app.html `saveRun()`, projets.html `importN8n()`/`del()` | projets.html, app.html |
| `fluxo_seed_ask` | texte tapé sur l'accueil projets | projets.html `startFromHome()` | app.html (consommé puis supprimé) |
| `fluxo_resumeId` | id du run à rouvrir dans le studio | projets.html `open_()` | app.html (consommé puis supprimé) |
| `fluxo_n8n_url` / `fluxo_n8n_key` | connexion n8n de l'utilisateur | projets.html `listN8n()`, profil.html `verifyPlatform('n8n')`, app.html | projets, profil, app |
| `fluxo_platforms` | objet `{n8n:{url,key,detail,verifiedAt}, make:{...}}` | profil.html `verifyPlatform()` | profil.html |
| `fluxo_members` | membres d'équipe invités | profil.html `inviteMember()` | profil.html |
| `fluxo_apikeys` | clés API Fluxo `[{name,key,date}]` | profil.html `genApiKey()` | profil.html |
| `fluxo_ref_pending` | code parrain capté via `?ref=` | layout.js (IIFE affiliation) | connexion.html `done()` |
| `fluxo_refs` | filleuls `[{who,ref,date}]` | connexion.html `done()` | profil.html `initAffil()` |
| `fluxo_accounts` | comptes mémorisés du chooser | chooser.js `rememberAccount()` | chooser.js |
| `fluxo_email`, `fluxo_keyvault`, `fluxo_credvault` | « coffre » email de livraison + clés API sources | app.html (capture pendant la construction) | profil.html `renderVault()` |
| `fluxo_profile` | réponses au profil métier | app.html | app.html |

**Garde de connexion.** Modèle uniforme : `if(!localStorage.fluxo_user){ location.href='connexion.html'; }` en tête de script sur projets.html (l.67), credits.html (l.78), profil.html (l.166) et app.html (l.231). connexion.html fait l'inverse **dans le `<head>`** (avant tout rendu, `location.replace('projets.html')`) pour éviter le flash.

**Convention de style (imposée par le propriétaire du projet)** : ton sobre, zéro emoji dans l'UI, pas de tirets cadratins, textes en français. Le design de la landing est un clone fidèle de primeui.com (tokens et structure extraits de leur source). Ne pas « moderniser » le style sans accord.

---

## 1. Dépendances partagées (à connaître avant de toucher aux pages)

### 1.1 `layout.js` (154 lignes) — chargé par TOUTES les pages
Quatre responsabilités :

1. **`initNav()`** (l.6-39) : trouve `nav .links` et **remplace entièrement son innerHTML**. Connecté → liens « Mes automatisations / Sécurité / X crédits » + avatar avec menu déroulant `.acct-menu` (Mon profil, Crédits, Affiliation, Se déconnecter — le logout supprime `fluxo_user` et renvoie à index.html). Non connecté → « Créer / Sécurité / Crédits / Se connecter ». Conséquence : **tout lien mis en dur dans `nav .links` d'une page est écrasé au chargement** (sauf sur index.html et projets.html qui n'ont pas de `nav .links` standard — index utilise `.p-header #pRight` avec son propre script, projets utilise l'app shell). La classe `navactive` marque la page courante.
2. **`initFooter()`** (l.41-82) : remplace le contenu de `<footer>` (même vide) par le footer riche 5 colonnes (Produit / Sécurité / Légal / Aide) + baseline « © 2026 Fluxo... Hébergé dans l'Union européenne ». C'est pour ça que securite.html, conditions.html, profil.html, index.html ont un `<footer></footer>` vide ou minimal : layout.js le remplit. Les liens du footer pointent vers conditions.html avec ancres `#confidentialite`, `#cookies`, `#mentions` — **ne pas renommer ces ids dans conditions.html**.
3. **`initSmartLinks()`** (l.86-93) : si connecté, réécrit tous les `a[href="connexion.html"]` (vers app.html si le texte contient « commencer », sinon projets.html).
4. **Capture d'affiliation** (l.101-106) : IIFE qui lit `?ref=` dans l'URL de n'importe quelle page et le stocke dans `fluxo_ref_pending` si non connecté.
5. **`window.toast(msg)`** (l.109-115) : feedback global non bloquant, utilisé partout à la place d'`alert()`. Crée/réutilise un div `.toast` (style dans style.css).
6. **`window.fluxoAttachVoice(btn, target)`** (l.120-145) : dictée vocale via `SpeechRecognition` natif (fr-FR), aucun appel externe ; le bouton se cache si le navigateur ne supporte pas ; nécessite HTTPS ou localhost. Auto-branché sur tout `[data-voice="idDuChamp"]` au DOMContentLoaded (l.148-153) — projets.html rebranche à la main car son champ est rendu dynamiquement.

### 1.2 `config.js`
`window.FLUXO_CONFIG` avec **un vrai `GOOGLE_CLIENT_ID` renseigné** (`1012686584232-...apps.googleusercontent.com`), plus `FACEBOOK_APP_ID` et `APPLE_CLIENT_ID` vides. Utilisé uniquement par connexion.html. Si l'ID est vidé, la page retombe automatiquement sur le sélecteur de démonstration.

### 1.3 `chooser.js`
Sélecteur de compte **façon Google, entièrement factice** (plein écran sombre, imitation visuelle du chooser Google : logo coloré, « Sélectionnez un compte »). API : `openChooser({provider, appName, onPick:(email)=>{}})`. Comptes proposés = `localStorage.fluxo_accounts` (mémorisés, max 5 via `rememberAccount()`), sinon le compte courant + `demo@fluxo.fr`. « Utiliser un autre compte » révèle un input email. Injecte son propre CSS (`CHOOSER_CSS`) dans `<head>`. C'est le repli de connexion quand Google Identity n'est pas chargé. Attention : les emails y sont injectés en innerHTML sans échappement (risque XSS théorique limité, valeurs locales).

### 1.4 `app.html` (hors zone mais lié)
Le « studio » de création (1468 lignes). Interactions avec la zone : garde de connexion (l.231) ; consomme `fluxo_seed_ask` (l.1445-1449) et `fluxo_resumeId` (l.1425-1432) posés par projets.html ; écrit `fluxo_runs` via `saveRun()` (l.837) ; décrémente `credits` via `spend()` (l.294) ; **mode démo** `?demo=1` (l.1435-1442) : `fetch('demo.json')` puis `showResult(d)` directement, sans réseau ni construction.

### 1.5 `server.py` — endpoints utilisés par la zone
- **`POST /api/n8n-list`** `{n8n_url, api_key}` — proxy vers l'API publique n8n du client (`GET /api/v1/workflows?limit=100`), nécessaire à cause du CORS ; la clé transite mais n'est jamais stockée côté serveur. **PIÈGE MAJEUR : le handler est défini DEUX FOIS** dans la chaîne elif (l.4109 et l.4176). Le premier gagne et renvoie `{workflows:[{id,name,active}], status}` — **sans champ `ok` ni compteur `nodes`**. Le second (l.4176, code mort) renvoie `{ok, workflows:[{id,name,active,nodes}]}` — c'est CE format qu'attend `listN8n()` de projets.html (`if(!d.ok)` + affichage `w.nodes`). Résultat actuel : le bouton « Voir mes workflows » de projets.html affiche toujours « Impossible : vérifiez l'adresse et la clé » même quand la connexion marche, alors que `importFromN8n()` d'app.html (qui lit `d.workflows` sans tester `ok`) fonctionne. **Correctif attendu : supprimer le premier bloc (l.4109-4118) ou fusionner les deux formats.** Vérifier qu'aucun autre appelant ne dépend du premier format (app.html n'en dépend pas : `d.workflows||[]`).
- **`POST /api/n8n-get`** `{n8n_url, api_key, id}` (l.4192) → `{ok:true, workflow:{name,nodes,connections,settings}}` ou `{ok:false,error}`. Utilisé par projets.html `importN8n()`.
- **`POST /api/platform-verify`** `{kind, config}` (l.4153 → fonction `platform_verify()` l.2223) : validation **réelle** contre l'API du service. `kind='n8n'` → `GET /workflows?limit=1` avec l'URL/clé fournies ; `kind='make'` → `GET /users/me` sur `https://{zone}.make.com/api/v2` avec le jeton ; `kind='zapier'` → renvoie `ok:null` (tri-état !) avec un message honnête « pas d'API publique de création de Zap ». Retour : `{ok:true,label,detail}` / `{ok:false,error}` / `{ok:null,detail}`. profil.html gère les trois cas — **ne pas casser le tri-état `ok===null`**.
- Endpoints coûteux (`/api/build`, `/api/plan`...) protégés par un contrôle (`_EXPENSIVE`, l.519) ; ne concernent qu'app.html.

---

## 2. `index.html` (357 lignes) — landing page marketing

**Rôle.** Page d'accueil publique. Classe `body.prime` (thème landing clonée de primeui.com dans style.css). Fonts Google (Inter, Geist Mono, Caveat) chargées par `<link>` — seule page avec fonts externes.

**Structure (sections dans l'ordre) :**
1. **Nav propriétaire** `.p-header` (l.13-19) : logo + zone `#pRight` contenant « Démo en direct » (→ `app.html?demo=1`) et « Commencer » (→ connexion.html). Ce nav n'est PAS géré par layout.js (pas de `nav .links`) mais par le premier script embarqué (voir plus bas).
2. **Héro** `.p-hero` (l.24-32) : titre « Des automatisations qui marchent. Pas qui ont l'air de marcher. », deux CTA.
3. **Film explicatif** `.p-video > #movie` (l.35-83) : « vidéo » maison en pur CSS/JS, 4 scènes `.mv-scene` (mv-s1 saisie tapée au clavier, mv-s2 graphe de nœuds, mv-s3 rapport d'exécution avec réparation, mv-s4 livraison), barre de progression `#mvCap` + 4 points `.mv-dots`.
4. **Section 01** `.p-step` + `.p-canvas#pCanvas` (l.86-105) : plan en nœuds reliés par des `<path>` SVG (viewBox 1000x560), 5 `.p-node` positionnés en absolu avec délais `--d` (CRON, Météo Chartres/open-meteo, Actus IA/Google News, Crypto/CoinGecko, Email/Gmail) + 2 bulles de conversation.
5. **Section 02** `.p-step` + `#runAnim` (l.108-124) : simulation d'exécution 4 nœuds (`run-node`) avec footer `#runFoot`.
6. **Section 03** (l.127-140) : maquette d'email reçu `.mailcard` (« Briefing quotidien », valeurs en dur : 9°/17°, Bitcoin 58 240 € +1,2 %).
7. **Trio de cartes** `.p-trio` (l.143-158) : carte sombre avec orbe, carte claire avec onglets Gmail/Sheets/Slack/Telegram/Drive, carte verte « 9/9 étapes ».
8. **Stickers** `.p-stick` (l.161-173) : post-its positionnés en absolu (Reporting/Veille/Briefing/Docs) + badges n8n/Gmail/Sheets, animés à l'apparition (classe `play`).
9. **Comparaison** `.p-compare` (l.176-195) : tableau `.cmp` Fluxo vs « Générateurs IA (n8n, Zapier, Make) » vs « Agences ». 5 lignes (exécution réelle, réparation auto, **229 sources sans clé**, workflow chez vous, prêt en une minute) avec cellules `<i class="y|n|p">`. Note de bas : « aucun générateur grand public ne teste sur données réelles » — c'est le moat affiché.
10. **Pricing** `.p-pricing` (l.198-228) : DEUX plans. **Découverte : 0 €**, 400 crédits offerts (~3 automatisations). **Pro : 29 €/mois**, 8 000 crédits/mois (~50 automatisations), dépassement **5 € les 1 000 crédits**, réparation continue, support prioritaire. Ces chiffres sont la référence produit (calculés sur les COGS réels ~1-2 ¢/automatisation) — **cohérence à maintenir avec credits.html et la FAQ ; profil.html est déjà incohérent (voir §6)**.
11. **FAQ** `.p-faq` (l.231-243) : 8 `<details>` natifs (cible, définition de « vérifié », clés API, où tournent les automatisations, modification par message, différence avec l'IA n8n, **fonctionnement des crédits** — « ~60 à 200 cr simple, ~250 à 700 cr difficile, 8 000 cr/mois en Pro », support).
12. **CTA final** `.p-ctafinal` (l.247-256) : marquee « automatisez · » répété 8 fois + « Sans carte bancaire ».
13. `<footer></footer>` vide → rempli par layout.js.

**Scripts embarqués (5 IIFE, l.260-355) :**
1. **Header connecté** (l.262-284) : si `fluxo_user` existe, remplace `#pRight` par « Mes automatisations / X crédits / avatar+menu » (solde formaté `fr-FR`, défaut 8000). Le logout (`#pLogout`) supprime `fluxo_user` et `location.reload()`. Puis **réécrit les CTA** : tout `a.pill/.pill-white/.pill-sm` dont le texte matche `/commencer/i` devient « Créer une automatisation » → app.html ; tout `a.p-demo` « Démo en direct » devient « Mes automatisations » → projets.html. Échappement minimal (`replace(/</g,'')`) sur nom/email.
2. **Film** (l.286-309) : timeline auto-jouée en boucle. `caps` = 4 légendes, `durs=[5200,5200,6200,4200]` ms, `typewrite()` tape le PROMPT caractère par caractère (42 ms) dans `#mvType`. Démarre via `IntersectionObserver` (threshold .35) sur `#movie`, puis boucle infinie par `setTimeout` chaîné. Le `void s.offsetWidth` force le reflow pour relancer les animations CSS.
3. **Exécution 02** (l.311-336) : `cycle()` = tableau `T` de `[délai, action]` qui simule exécution → **échec « champ vide : title » → réparation automatique → succès**, dernier nœud en statut `wait` (« à connecter, un clic chez vous »), reboucle à 9200 ms. Le storytelling (panne puis réparation) est voulu : c'est la démonstration du moat, ne pas le « simplifier » en tout-vert.
4. **Stickers** (l.338-342) : ajoute `.play` à `.p-stickzone` à l'apparition.
5. **Canvas 01** (l.344-354) : ajoute `.play` à `#pCanvas` puis anime le `stroke-dashoffset` des `<path>` avec délais synchronisés sur les `--d` des nœuds (3 premiers paths à 2000+k*300 ms, dernier à 3100 ms).

**Réel vs maquette :** tout le contenu visuel des animations (météo, prix Bitcoin, 9/9) est en dur, purement démonstratif. Le header connecté, le solde de crédits et la redirection des CTA sont réels (localStorage). Le tableau comparatif et le pricing sont du contenu éditorial réel (chiffres validés produit).

**À ne pas casser :** les ids `#pRight, #movie, #mvType, #mvCap, #pCanvas, #runAnim, #runFoot` sont requis par les scripts ; les classes `.mv-scene .mv-s1..s4`, `.run-node`, `.p-stickzone` aussi. Les positions absolues des `.p-node` (`left/top` en %) sont accordées aux `<path>` SVG dessinés en coordonnées fixes : si vous déplacez un nœud, il faut redessiner le path correspondant.

---

## 3. `connexion.html` (113 lignes) — connexion / inscription

**Rôle.** Unique porte d'entrée du compte. Pas de distinction inscription/connexion : donner un email = créer la session.

**Garde inversée** dans le `<head>` (l.6-7) : si `fluxo_user` existe, `location.replace('projets.html')` **avant tout rendu** (zéro flash). Ne pas déplacer ce script en bas de page.

**Trois chemins de connexion, dans l'ordre :**
1. **Vrai Google Identity Services** : `<div id="gbtn">` (l.27) rendu par la librairie `https://accounts.google.com/gsi/client` (chargée async, l.63). `initGoogle()` (l.96-104) lit `FLUXO_CONFIG.GOOGLE_CLIENT_ID` (config.js — actuellement renseigné, donc **le vrai Google est actif**), cache le bouton de repli `#gfallback`, initialise `google.accounts.id` avec callback `onGoogleCredential(resp)` qui décode le JWT (`decodeJwt`, l.91 : simple `atob` du payload — les claims email/name sont signés par Google mais **non vérifiés côté serveur**, acceptable car il n'y a pas de serveur de session) et appelle `done(info.email)`. Rendu bouton `renderButton` (theme outline, width 340, locale fr) + One Tap (`prompt()`). Un poller `setInterval` 100 ms x40 (l.106-108) attend le chargement de la lib.
2. **Repli « Continuer avec Google »** `#gfallback` (l.29-30) : visible tant que Google n'a pas chargé ou si l'ID client est vide ; appelle `social('Google')` → `openChooser()` de chooser.js (sélecteur factice) → `done(email)`.
3. **Email + mot de passe** (l.34-36) : `mailLogin()` valide juste la présence d'un `@` puis `done(email)`. **Le mot de passe n'est ni vérifié ni stocké** — champ purement cosmétique.

**`done(who)` (l.65-79) — le cœur :** pose `fluxo_user = who` ; initialise `credits = 8000` si absent (c'est ici que naît le solde — noter que la landing promet 400 crédits au plan Découverte, mais le code en donne 8000 : maquette) ; consomme `fluxo_ref_pending` (affiliation) en poussant `{who, ref, date}` dans `fluxo_refs` ; redirige vers projets.html.

**Style local** `<style>` (l.47-59) pour les boutons sociaux et le séparateur « ou ».

**Piège UX connu :** un visiteur non connecté qui clique « Démo en direct » sur index.html arrive sur `app.html?demo=1`, dont la garde (app.html l.231) le renvoie ici — le paramètre `?demo=1` est perdu et après connexion il atterrit sur projets.html, pas sur la démo.

**À ne pas casser :** l'ordre de chargement `config.js` → `chooser.js` → lib Google → script inline ; la clé `credits` initialisée dans `done()` ; le mécanisme `fluxo_ref_pending` → `fluxo_refs`.

---

## 4. `projets.html` (269 lignes) — espace « Mes automatisations » (app shell)

**Rôle.** Tableau de bord principal après connexion. Layout « app » (`body.app-body`, `.appshell#shell`) : sidebar repliable à gauche (sessions) + panneau principal. C'est aussi la cible des redirections post-connexion.

**HTML statique :** sidebar `#aside` (logo, bouton replier, « Nouvelle automatisation » → app.html, recherche `#search`, filtre plateformes `#platFilter`, liste `#sessList`, pied de compte `#acctMenu`/`.aside-acct` avec `#avaInit/#whoName/#whoCredits`) ; panneau `.mainpane` (top bar avec `#topTitle`, `#navCredits`, bouton « Connecter mon n8n » → `openN8n()`, « + Créer » → app.html ; corps `#mainBody` rendu en JS).

**Mécanique interne (tout le script, l.66-266) :**
- Garde de connexion (l.67), initialisation avatar/nom/crédits (l.69-74), logout (l.75).
- **Modèle de données :** `runs()` / `saveRuns()` (l.77-78) lisent/écrivent `fluxo_runs` (JSON, **tronqué à 30 entrées**). Un run = `{id:'r'+Date.now(), name, date, workflow:{name,nodes,connections,settings}, modules, guide, exec?, source?:{n8n_url,api_key,id}, platform?}`. `tsOf(run)` (l.80) extrait le timestamp de l'id (regex `^r(\d{10,})`) — **le format d'id `r<epoch_ms>` est porteur de sens, ne pas le changer** (tri et groupes de récence en dépendent). `esc()` (l.79) = échappement HTML systématique avant toute injection innerHTML.
- **Filtre plateformes** (l.83-101) : `PLATS` = all/n8n/make/zapier ; `runPlatform(r)` défaut `'n8n'` ; `renderPlatFilter()` affiche des chips avec compteurs ; `setRunPlatform(id,plat)` (appelé par le `<select>` du détail) persiste `r.platform`.
- **`renderSessions()`** (l.104-129) : filtre par recherche (`#search`, oninput) et plateforme, trie par `tsOf` décroissant, groupe en « Aujourd'hui / 7 derniers jours / 30 derniers jours / Plus anciennes » (les runs sans timestamp — ex. import — tombent dans « Plus anciennes »), rend chaque session avec nom, méta (plateforme + nb de modules) et bouton supprimer `×` (stopPropagation + `del(id)`).
- **`renderMain()`** (l.132-195), piloté par `_sel` (id sélectionné ou null) :
  - **Détail d'un run** : titre + chip (`r.source` présent → « Lié à votre n8n », sinon « Vérifiée »), sélecteur de plateforme, boutons « Ouvrir dans le studio » (`open_()` → pose `fluxo_resumeId` puis va sur app.html qui reprend au résultat), « **Télécharger le fichier** » (Blob JSON du `r.workflow`, nom de fichier assaini `[^\w\-]+→_`, **fonctionnel : c'est le vrai export n8n importable**), « Supprimer » ; chips des 14 premiers modules.
  - **Accueil** : `#n8nHost` (conteneur du panneau n8n), « Bonjour {nom} », **zone de saisie `#homeAsk`** (textarea ; Entrée sans Shift → `startFromHome()` qui pose `fluxo_seed_ask` et va sur app.html, lequel pré-remplit et saute à l'étape « Décrire ») + bouton micro `[data-voice="homeAsk"]` rebranché manuellement (l.193-194, car rendu dynamique) ; grille des 6 runs récents.
- **`del(id)`** (l.205-210) : `confirm()` natif puis filtre et re-rend tout.
- **Sidebar** : `toggleAside()` bascule `.collapsed` sur `#shell` et révèle `#openAside` ; `toggleAcct(e)` ouvre le menu compte, fermé par tout clic document.
- **Connexion n8n** (l.220-262) — **fonctionnalité réelle** :
  - `api(path,body)` (l.221) : helper `fetch('/api/'+path, POST JSON)`.
  - `openN8n()` : injecte dans `#n8nHost` un formulaire URL (`#n8nUrl`) + clé API (`#n8nKey`), pré-rempli depuis `fluxo_n8n_url/key`.
  - `listN8n()` : persiste URL/clé, appelle **`/api/n8n-list`** et attend `{ok, workflows:[{id,name,active,nodes}]}`. **BUG ACTUEL : le serveur renvoie le format de l'ancien handler dupliqué (sans `ok`), donc cette liste affiche toujours l'erreur « Impossible : vérifiez l'adresse et la clé » — voir §1.5, correctif côté server.py l.4109-4118.**
  - `importN8n(id,name)` : appelle **`/api/n8n-get`**, crée un run local avec `source:{n8n_url, api_key, id}` (⚠️ **la clé API n8n est stockée en clair dans `fluxo_runs`**) et ouvre le studio dessus.
- Boot final (l.264-266) : `renderPlatFilter(); renderSessions(); renderMain();`.

**Réel vs maquette :** tout est fonctionnel (persistance locale, export JSON, import n8n modulo le bug serveur). Rien de purement décoratif ici.

**À ne pas casser :** le trio de clés partagées avec app.html (`fluxo_runs`, `fluxo_seed_ask`, `fluxo_resumeId`) ; le format d'id `r<timestamp>` ; l'échappement `esc()` sur tout contenu utilisateur ; la limite de 30 runs (quota localStorage).

---

## 5. `credits.html` (92 lignes) — solde et grille tarifaire

**Rôle.** Page de suivi des crédits + explication publique du modèle de comptage. Accessible connecté uniquement (garde l.78).

**Sections :**
1. **Solde** : `#balance` (gros chiffre), barre de progression `#fill`, `#ofTotal` (« X sur 8 000 crédits ce mois »).
2. **Votre abonnement** (valeurs en dur, cohérentes avec la landing) : Formule **Pro**, **29 €/mois**, **8 000 crédits/mois**, dépassement **5 € les 1 000 crédits**, renouvellement le 1er du mois.
3. **Comment se comptent les crédits** — la grille de référence du produit (reflète le vrai modèle de coût : jetons réels pondérés par moteur, cascade Flash→Sonnet→Opus) :
   - Analyse et plan : **20 cr**
   - Génération moteur rapide : **8 cr / 1 000 jetons**
   - Génération moteur renforcé : **34 cr / 1 000 jetons**
   - Génération moteur maximal : **70 cr / 1 000 jetons**
   - Vérification sur données réelles : **3 cr / étape**
4. **En pratique (mesuré)** : simple ≈ 60-200 cr, difficile ≈ 250-700 cr, Pro ≈ 50 automatisations/mois. Ces fourchettes viennent de mesures réelles (BuildMeter : simple 58 cr, hard escaladé 275 cr) — **ne pas les modifier sans re-mesurer**.
5. Boutons : `topup()` → `alert('Le paiement sera disponible au lancement...')` (**pas de Stripe branché, maquette assumée**) ; `reset()` → remet `credits=8000` et recharge (**outil de démo, à retirer avant prod**).

**Script (l.77-88) :** `TOTAL=8000` en dur ; `bal = max(0, +localStorage.credits || 8000)` ; formate en `fr-FR` ; met à jour `#balance`, `#navCredits`, largeur de `#fill` (pourcentage de TOTAL), `#ofTotal`. Style local pour `.bar/.fill`.

**Interactions :** le solde est décrémenté ailleurs (app.html `spend()`), cette page ne fait que l'afficher. Le nav est reconstruit par layout.js (le `#navCredits` en dur dans le HTML est écrasé, layout.js met son propre lien crédits).

**À ne pas casser :** la constante `TOTAL=8000` est dupliquée dans profil.html — changer le forfait = changer les deux + index.html (pricing + FAQ). La clé `credits` est un nombre brut, sans namespace : ne pas la renommer sans migrer app.html, index.html, layout.js, projets.html, profil.html, connexion.html.

---

## 6. `profil.html` (415 lignes) — profil, équipe, plateformes, clés API, affiliation

**Rôle.** Page de compte à 8 sections, navigation par onglets latéraux. La plus riche fonctionnellement. Garde de connexion l.166.

**Navigation interne (l.180-184) :** `#profNav a[data-s]` ↔ `section[data-p]` ; le clic masque toutes les sections sauf celle dont `data-p === data-s`. **L'ancre `#affil` référencée partout (layout.js, index.html : « Programme d'affiliation » → `profil.html#affil`) n'est PAS gérée : aucun code ne lit `location.hash`, donc arriver avec `#affil` affiche quand même l'onglet Compte.** Piège connu ; si vous corrigez, ajoutez un handler de hash au chargement.

**Sections et mécanique :**
1. **Compte** : `#fName` (→ `fluxo_name` via `saveAccount()`, toast + reload), `#fMail` (affiché mais **jamais sauvegardé** — l'email EST l'identifiant de session, le modifier casserait tout).
2. **Organisation** : `#fOrg` → `fluxo_org` (`saveOrg()`). **Membres d'équipe** (l.200-229) : `members()`/`saveMembers()` sur `fluxo_members` ; `renderMembers()` affiche le propriétaire (vous) + les invités avec statut « invitation en attente » ; `inviteMember()` valide l'email (regex `.+@.+\..+`), déduplique, génère un `token` (btoa email+timestamp, 18 chars alphanumériques) et affiche un **lien d'invitation `location.origin+'/?invite='+token`** à envoyer manuellement (« l'email automatique part au lancement »). **PIÈGE : aucun code sur aucune page ne consomme `?invite=` — le lien ne fait rien à l'arrivée.** `removeMember(i)` avec confirm (attention : l'index passé est `idx-1` car le propriétaire est en tête de liste).
3. **Plateformes** (l.231-308) — **fonctionnalité réelle, la plus importante de la page** : constante `PLATFORMS` décrit n8n (champs url+key), Make (token+zone eu1/eu2/us1/us2) et Zapier (aucun champ, texte honnête « pas d'API publique »). `renderPlatforms()` génère les cartes (état lu dans `fluxo_platforms`) ; pré-remplit n8n depuis `fluxo_n8n_url/key` (rétro-compat avec projets.html). `verifyPlatform(kind)` collecte les champs `#pf_{kind}_{k}`, appelle **`POST /api/platform-verify`** et gère le **tri-état** : `ok===true` → persiste `{...cfg, detail, verifiedAt}` dans `fluxo_platforms` (+ recopie url/key n8n dans `fluxo_n8n_url/key`), pill « Connecté » ; `ok===null` (Zapier) → message neutre ; sinon → erreur rouge. `disconnectPlatform(kind)` supprime l'entrée (et les clés n8n legacy). ⚠️ **Les clés/jetons sont stockés en clair dans localStorage** — assumé (« Tout reste dans votre navigateur ») mais à savoir.
4. **Préférences** : langue/fuseau (`fluxo_tz` seul persisté via `savePrefs()`), case notifications non persistée.
5. **Sécurité** : bouton mot de passe → `alert('...disponible au lancement.')` (**maquette**) ; toggle 2FA → révèle juste un encart QR fictif (`toggle2fa()`, **maquette explicitement étiquetée**).
6. **Abonnement et crédits** : solde + barre (mêmes ids `#balance/#fill` que credits.html, `TOTAL=8000` dupliqué l.187). **INCOHÉRENCE À CORRIGER : affiche « Pro · 50 € / mois » (l.123) alors que la landing, credits.html et le modèle produit disent 29 €.** `resetCredits()` = outil démo. Bouton Recharger → alert maquette.
7. **Accès API** (l.350-380) : gestion de clés `flx_...` — `apiKeys()`/`saveKeys()` sur `fluxo_apikeys` ; `genApiKey()` exige un nom, génère `'flx_'+32 chars` via `Math.random().toString(36)` (**non cryptographique — à remplacer par `crypto.getRandomValues` si l'API devient réelle**), affiche la valeur une seule fois dans `#newKeyBox` ; `renderApiKeys()` masque (`maskKey` : 7 premiers + 4 derniers) ; `copyKey`/`delKey` (révocation avec confirm). Texte honnête : « L'API publique sera activée au lancement ». **Aucune de ces clés n'est acceptée par server.py aujourd'hui.**
8. **Affiliation** (l.382-388) : lien réel `location.origin+'/?ref='+btoa(user)` tronqué à 10 chars (l.177), copiable (`copyRef()`). Compteurs `[data-affil]` : filleuls = `fluxo_refs.length`, gains = **n × 10 €** (arbitraire ; le texte promet « 20 % de commission », soit 5,80 €/mois sur du 29 € — incohérence de maquette). **Limite structurelle : `fluxo_refs` est écrit dans le navigateur du FILLEUL à son inscription (connexion.html), donc le compteur du parrain ne bouge que si l'inscription a lieu dans le même navigateur.** Fonctionne pour une démo, pas comme vrai programme.

**Style local** `<style>` en fin de fichier (l.391-413) : layout `.profwrap` (sidebar sticky 250 px), `.member`, `.switch`, `.bar/.fill`, responsive < 760 px.

**À ne pas casser :** le tri-état de `platform-verify` ; la rétro-compat `fluxo_n8n_url/key` (partagée avec projets.html et app.html) ; les ids générés `pf_{kind}_{champ}` (contrat entre `renderPlatforms` et `verifyPlatform`) ; `esc()` sur toute donnée utilisateur ; le coffre (`renderVault`/`vaultForget`) qui lit `fluxo_email`, `fluxo_keyvault` (host → {apiKey}), `fluxo_credvault` (type → champs) — ces clés sont **écrites par app.html** pendant les constructions, profil.html ne fait que les afficher/masquer (`_maskVal`) et les oublier.

---

## 7. `securite.html` (60 lignes) — page sécurité et RGPD

**Rôle.** Page éditoriale statique, aucun script propre (seulement layout.js). Sert aussi de page « conditions » liée depuis connexion.html et chooser.js.

**Contenu :** trois « garanties d'architecture » en cartes : (1) les accès/identifiants tiers restent chiffrés dans le n8n de l'utilisateur, jamais chez Fluxo ; (2) les tests s'exécutent en environnement isolé avec **données factices** ; (3) pas d'entraînement d'IA sur les contenus (+ option modèle hébergé en interne « prévue »). Puis bloc **Conformité RGPD** (base légale : exécution du contrat ; données traitées : email, descriptions, journaux ; suppression sous 30 jours ; hébergement UE ; sous-traitants sur demande). Encart contact `securite@fluxo.fr` (**adresse non vérifiée comme active — le domaine fluxo.fr n'est pas confirmé détenu**).

**Point de vigilance éditorial :** la garantie 2 dit « données factices », alors que la landing (index.html) martèle « exécuté sur VOS vraies données ». Les deux se concilient (les sources publiques sans clé sont réellement appelées ; les comptes personnels type Gmail ne sont pas exécutés — cf. `exec` du demo.json où Gmail est en `skip`), mais toute réécriture de l'une des deux pages doit préserver cette nuance pour ne pas créer de contradiction juridique.

**À ne pas casser :** cette page est la cible de nombreux liens (footer layout.js x4, connexion.html, chooser.js, credits.html, conditions.html). Ne pas la renommer.

---

## 8. `conditions.html` (48 lignes) — conditions et mentions légales

**Rôle.** Page légale statique, aucun script propre. « Dernière mise à jour : 7 juillet 2026 ».

**Quatre cartes, dont trois avec ids servant d'ancres au footer (layout.js l.67-69) — ids À NE PAS RENOMMER :**
- Conditions d'utilisation (sans id) : service sur abonnement à consommation de crédits, l'utilisateur reste responsable de l'usage des automatisations et services tiers connectés.
- `#confidentialite` : données traitées minimales, pas de stockage d'identifiants tiers, pas d'entraînement d'IA, renvoi vers securite.html.
- `#cookies` : uniquement du stockage local (session + automatisations sur l'appareil), aucun cookie publicitaire ni traceur — **c'est exact techniquement** (tout est en localStorage) ; si vous ajoutez un analytics un jour, cette page devient fausse.
- `#mentions` : « Fluxo (société en cours de constitution) », contact@fluxo.fr, hébergement UE, et la phrase clé d'honnêteté : « **Ce site est en phase de test ; certaines fonctions sont des démonstrations.** » — c'est la couverture légale des parties maquette, ne pas la supprimer tant que le paiement/2FA/API restent factices.

---

## 9. `demo.json` (1 ligne compacte, ~7,5 Ko) — automatisation de démonstration

**Rôle.** Charge utile de la « Démo en direct ». Consommé exclusivement par app.html : `?demo=1` → `fetch('demo.json')` → `showResult(d)` (app.html l.1435-1442) qui affiche l'écran de résultat final (workflow au vert) **instantanément, sans réseau ni construction** — conçu pour pitcher. Le `catch(()=>{})` avale silencieusement toute erreur : si le JSON devient invalide, la démo ne montre rien, sans message.

**Structure exacte (contrat avec `showResult` d'app.html — les mêmes clés que `saveRun` produit) :**
- `id: "demo"`, `name: "Briefing quotidien (météo, actus, crypto)"`, `date: "exemple"`, `demo: true` (le flag empêche notamment la persistance comme un vrai run).
- `workflow` : **un vrai workflow n8n importable** (`name`, `nodes[6]`, `connections`, `settings.timezone: Europe/Paris`). Les 6 nœuds, avec ids UUID factices `1111...` à `6666...` : `scheduleTrigger` 8h00 (typeVersion 1.3) → en parallèle `httpRequest` open-meteo (Paris 48.8566/2.3522, typeVersion 4.4), `rssFeedRead` Google News tech FR (1.1), `httpRequest` CoinGecko bitcoin/eur (4.4) → `code` « Assembler le briefing » (jsCode réel, mode runOnceForAllItems, lit `$input.all()[0..2]`, optional chaining + valeurs par défaut) → `gmail` « Envoyer email Gmail » (sendTo `vous@entreprise.fr`, sujet et message en expressions n8n `={{ ... }}`). Ce JSON est téléchargeable tel quel via « Télécharger le fichier » et s'importe réellement dans n8n.
- `modules[6]` : libellés grand public par nœud (affichés comme chips/descriptions).
- `guide` : markdown du guide de mise en route (connecter le credential `googleApi` sur le node Gmail, puis Activate). Notez qu'il passe de « ## 1 » à « ## 3 » (numérotation trouée, cosmétique).
- `exec[6]` : le **rapport d'exécution réel capturé le 12/07/2026** — un objet par nœud `{node, status: "ok"|"skip", msg, sample (JSON stringifié tronqué), count}`. Météo : vraie réponse open-meteo (35.8 °C max) ; Actus : 20 items, vrai article Google News avec URL encodée ; Bitcoin : `{"bitcoin":{"eur":56095}}` ; « Assembler le briefing » : ok mais **le sample contient « Aucune actualité trouvée » et « ₿ N/A € »** (le code node lit `actus.items` et `bitcoin.bitcoin` sur des items séparés, artefact de la capture) — si vous re-capturez une démo, vérifiez que le briefing assemblé est complet, c'est visible dans l'UI ; Gmail : `status:"skip"`, « gmail non exécuté » — **cohérent avec la promesse sécurité (on n'exécute pas les nœuds à credentials personnels)**.

**Pour régénérer :** faire tourner une vraie construction dans le studio puis recopier l'objet run (même forme que `fluxo_runs[0]`) en ajoutant `"demo": true`. Garder le fichier en JSON strict une seule ligne ou indenté, peu importe, mais **les clés `workflow/modules/guide/exec` doivent toutes exister** sinon `showResult` affichera des sections vides.

---

## 10. Synthèse « réel vs maquette » (à jour au 14/07/2026)

**RÉEL (fonctionne vraiment) :**
- Connexion Google (vrai Google Identity Services, client ID configuré dans config.js) ; session localStorage.
- Persistance des automatisations (`fluxo_runs`), recherche/filtres/groupes de récence, export JSON n8n importable, reprise dans le studio.
- Connexion/validation n8n et Make (`/api/platform-verify` appelle les vraies API), import de workflows n8n (`/api/n8n-get` ; la liste via projets.html est cassée par le bug du handler dupliqué, §1.5).
- Dictée vocale (SpeechRecognition natif), toasts, liens intelligents du nav/footer.
- Lien d'affiliation `?ref=` (capté par layout.js, consommé à l'inscription) — mais suivi mono-navigateur seulement.
- Le contenu de demo.json (workflow + rapport d'exécution capturé sur vraies API publiques).
- Décompte de crédits pendant une vraie construction (app.html, sur jetons réels).

**MAQUETTE (assumée, souvent étiquetée « au lancement ») :**
- Paiement/recharge (alert), boutons « Réinitialiser (démo) ».
- Mot de passe (non vérifié à la connexion, non modifiable), 2FA (encart fictif).
- Clés API Fluxo (générées et gérées localement, acceptées par aucun endpoint).
- Email automatique d'invitation d'équipe ; le lien `?invite=` n'est consommé nulle part.
- Gains d'affiliation (n × 10 €, formule arbitraire vs « 20 % » annoncé).
- Chooser de compte façon Google (repli visuellement mimétique, purement local).
- Toutes les animations de la landing (météo, 9/9, prix Bitcoin en dur).

**INCOHÉRENCES CONNUES À CORRIGER (par priorité) :**
1. `server.py` l.4109-4118 : premier handler `/api/n8n-list` sans `ok` ni `nodes` → casse `listN8n()` de projets.html (le second handler l.4176-4187, au bon format, est du code mort). Supprimer le premier.
2. `profil.html` l.123 : « Pro · 50 € / mois » ≠ 29 € partout ailleurs.
3. `profil.html` : le hash `#affil` (linké depuis layout.js et index.html) n'ouvre pas l'onglet Affiliation.
4. Landing : plan Découverte promet 400 crédits, `connexion.html done()` en crédite 8000.
5. `app.html?demo=1` inaccessible aux non-connectés (garde → connexion.html, `?demo=1` perdu).

**RÈGLES DE PRUDENCE GLOBALES :**
- Ne jamais renommer les clés localStorage ni le format d'id `r<timestamp>` sans migrer TOUTES les pages listées au §0.
- Toute donnée utilisateur injectée en innerHTML doit passer par `esc()` (modèle en place dans projets/profil ; index et chooser sont plus laxistes).
- Les clés API n8n/Make transitent par le serveur local mais sont stockées en clair dans localStorage (`fluxo_n8n_key`, `fluxo_platforms`, et dans `source` des runs importés) : ne pas les logger, ne pas les envoyer ailleurs.
- `layout.js` écrase nav (`nav .links`) et footer : ne pas coder de contenu définitif dedans côté HTML.
- Conserver la mention « certaines fonctions sont des démonstrations » (conditions.html) tant que les maquettes ci-dessus existent.
- Style : zéro emoji dans l'UI, ton sobre, français ; le design landing est un clone primeui.com voulu.


## 5. Le pipeline eval/ (génération, validation, apprentissage)

# Documentation — `eval/` (cœur génération/validation de Fluxo)

Le dossier `/Users/loeismaire/Desktop/n8n-verified/eval/` contient le moteur du produit : les briques Python qui transforment une demande client vague en workflow n8n **vérifié**. Le site (`/Users/loeismaire/Desktop/n8n-verified/site/server.py`) fait `sys.path.insert` sur ce dossier (lignes 32-37) et importe directement : `harness` (génération LLM), `intake` (tous les prompts client), `validator` (validation statique + réparation), `telemetry` (autopsie d'exécution), `setup_guide` (guide de mise en route), `recipe_library` (RAG + auto-apprentissage). Toute modification ici impacte le site en production.

## Vue d'ensemble du pipeline

```
Client (site) ──/api/profile──> PROFILE_QUESTIONS (statique, intake.py)
              ──/api/questions─> Q_JSON_PROMPT (fallback Q_PROMPT)      [Flash]
              ──/api/plan──────> PLAN_PROMPT                            [Flash]
              ──/api/connectors> CONNECT_JSON_PROMPT                    [Flash]
              ──(sources)──────> SOURCE_PROMPT (server.py:940)          [Flash]
              ──/api/build─────> run_build (server.py:3722) :
                   1. RAG : recipe_library.retrieve(ask+answers, 3) → as_prompt
                   2. Génération : harness.gen_openrouter (échelle Flash→Flash→Sonnet→Opus,
                      ou Sonnet→Sonnet→Opus si gros process ; knowledge_pack.txt injecté)
                   3. harness.extract_json → validator.validate → validator.repair
                   4. Exécution sandbox n8n réelle → telemetry.execution_report /
                      config_issues / build_context → feedback → re-génération ciblée
                   5. Livraison : setup_guide.guide(wf) = le guide client
                   6. Auto-apprentissage : tout-vert → recipe_library.learn(ask, wf) ;
                      imparfait → lessons_queue.jsonl
```

Constantes modèles côté serveur (server.py:411-419) : `FLASH = "deepseek/deepseek-v4-flash"`, `SONNET = "anthropic/claude-sonnet-5"`, `OPUS = "anthropic/claude-opus-4.8"`, `BUILD_LADDER = [FLASH, FLASH, SONNET, OPUS]`. Les endpoints coûteux (`/api/build`, `/api/modify`, `/api/repair`, `/api/questions`, `/api/plan`…) sont rate-limités via `_EXPENSIVE` (server.py:519).

---

## `harness.py` — génération LLM + notation L1/L2 (le socle partagé)

**Rôle.** Double : (1) harness d'évaluation CLI (mesurer si un générateur produit des workflows n8n qui marchent, niveaux L1/L2, L3 déporté vers la sandbox) ; (2) **bibliothèque de fonctions réutilisées partout** — `gen_openrouter`, `gen_claude`, `extract_json`, `grade`. C'est le module le plus importé du repo (server.py, intake.py, bestof.py, mvp_pipeline.py, real_loop.py, fix_loop.py, reformulate.py).

**Fonctions clés.**
- `gen_claude(prompt, model) -> str` : appel direct API Anthropic (`urllib`, pas de SDK), `ANTHROPIC_API_KEY` requis, `max_tokens=8000`, system prompt `SYSTEM` (en anglais : « expert n8n workflow engineer… return ONLY the raw JSON object with keys: name, nodes, connections, settings »).
- `gen_openrouter(prompt, model, system="", on_usage=None) -> tuple[str, float]` : génération OpenAI-compatible via OpenRouter, `OPENROUTER_API_KEY` requis. Points critiques :
  - retourne `(texte, latence_secondes)` — la latence porte la thèse produit (« modèle rapide + boucle de vérification bat un gros modèle one-shot ») ;
  - `max_tokens=16000`, `"reasoning": {"enabled": False}` (les workflows ont besoin de tokens de sortie, pas de réflexion) ;
  - **4 tentatives** avec attente croissante (5/10/15/20 s) sur toute erreur réseau/provider/completion vide ; après échec total, retourne `("", latence)` — **tout appelant doit gérer le texte vide** ;
  - `on_usage(model, prompt_tokens, completion_tokens)` : callback optionnel appelé avec les **vrais jetons** consommés — c'est le compteur de crédits temps réel du site (pricing Fluxo). Ne pas le casser ;
  - `socket.setdefaulttimeout(240)` posé au niveau module (borne dure globale : plus jamais d'appel LLM bloqué 100 min) + `timeout=300` par requête ;
  - `_CTX = ssl._create_unverified_context()` : **la vérification SSL est désactivée** pour tous les appels. Choix assumé (environnement local), mais à savoir avant tout durcissement.
- `extract_json(text) -> dict | None` : extrait le JSON d'une réponse LLM. Enlève les fences ```` ```json ```` s'il y en a, cherche le premier `{`, puis `json.JSONDecoder().raw_decode` — donc **tolère du texte après le JSON** mais pas un JSON invalide. Retourne `None` si rien d'exploitable.
- `grade(wf, catalog) -> dict` : notation. **L1 structure** = `nodes` liste non vide + chaque node a `type` et `name` + `connections` est un dict. **L2** = chaque `type` existe dans le catalogue (comparaison en minuscules), sinon rempli `unknown_nodes` (le mode d'échec n°1 des LLM sur n8n : les types hallucinés). Calcule aussi `n_nodes` et `has_trigger` (`"trigger"` ou `"webhook"` dans le type).
- `main()` (CLI) : `--generator claude | openrouter:<model> | manual:<dir>`, `--limit`, `--rag N` (injecte N recettes via `recipe_library.retrieve`/`as_prompt`), `--tag` (suffixe du dossier de sortie). Charge `prompts.json` (corpus de prompts d'éval) et `nodes_catalog.json`. Pour `openrouter`, le prompt final = `SYSTEM + knowledge_pack.txt + bloc RAG éventuel + demande utilisateur`. Sorties dans `eval/outputs/<generator>/` : brut `{pid}.txt`, JSON validé `{pid}.json`, récap `_results.json`.

**Pièges.**
- **Cache fichier** : si `outputs/<dir>/{pid}.txt` existe, la génération est sautée. Pour re-générer, supprimer les `.txt`.
- `knowledge_pack.txt` est chargé s'il existe (commentaire : « same harness as v2 -> fair A/B ») — le supprimer change silencieusement les scores.
- Le mode `manual:<dir>` sert à noter les sorties d'outils concurrents (IA native n8n, extension Chrome) collées à la main.

---

## `intake.py` — l'admission : tous les prompts orientés client

**Rôle.** Transformer une demande floue d'un client **non technique** en spécifications constructibles. C'est avant tout une **bibliothèque de prompts** consommée par `site/server.py` ; le CLI en bas de fichier (`main()`) est minimal (modes `questions` / `connectors` / `plan`). Modèle par défaut : `MODEL = "deepseek/deepseek-v4-flash"`. Contrainte transversale de TOUS les prompts : **zéro jargon** (interdits explicites : workflow, API, node, webhook, JSON, trigger).

**Les prompts, un par un (noms exacts, format `.format()`) :**

- `Q_PROMPT` (placeholders : `{ask}`) : version **texte libre** des questions de clarification. Nombre adaptatif : 3 (simple) → 5-6 (moyen) → jusqu'à 10-12 groupées par thème avec titres (📌 Tes outils / 📌 Le déclenchement / 📌 Le résultat). Chaque question = une ambiguïté réelle, choix a/b/c quand possible, se termine par « Si tu ne sais pas répondre à une question, dis-le, on choisira pour toi. » Sert de **repli** sur `/api/questions` quand le JSON casse (server.py:4053-4055).

- `Q_JSON_PROMPT` (placeholders : `{ask}`) : version **structurée** pour l'interface — c'est LE prompt de `/api/questions` (server.py:4049, `_gen_capped(..., FLASH, cap=90)`). Sortie : tableau JSON d'objets `{"q": "...", "opts": ["choix a","choix b","choix c"], "multi": false}`. Règles encodées dans le prompt (à préserver si on le retouche) :
  - 3 à 8 questions, 2 à 4 choix concrets chacune, `multi=true` si plusieurs réponses possibles ;
  - **PAS d'option « Autre »** — l'interface l'ajoute automatiquement (en dupliquer une casserait l'UI) ;
  - impératif central : **tout ce qui est technique se décide ici, jamais « dans n8n »** — une question dédiée pour CHAQUE valeur propre au client : chaque destinataire d'envoi, chaque horaire, chaque seuil/filtre chiffré, chaque source ambiguë, chaque entrée existante que lui seul connaît. Raison : « une valeur non demandée = un champ vide ou un mauvais réglage plus tard », ne jamais deviner ;
  - destinations de sortie (tableur, fichier, dossier) : par défaut on en **crée** une automatiquement ; ne proposer un existant que si le client l'a voulu, avec les options exactes « Un nouveau, créé pour moi (recommandé) » / « Un existant, je le choisis en 1 clic au déploiement » — jamais « je préciserai dans n8n ».

- `PLAN_PROMPT` (placeholders : `{ask}`, `{answers}`) : LE plan de confirmation, `/api/plan` (server.py:4057). Structure **exacte** imposée (la modifier casse le rendu du site qui parse ces lignes) :
  1. Ligne 1 : `"Voici ce que je mets en place, <quand ça se déclenche> :"`
  2. Liste numérotée des étapes, une par ligne, format `"1. <action en clair>"` — aucune étape ni valeur du client oubliée (sources, filtre, déduplication, score, chaque sortie) ;
  3. Ligne `"Réglé pour vous : <valeurs captées + ce qu'on CRÉE automatiquement>"` ;
  4. Ligne `"Il vous restera juste, en 1 clic au déploiement : <autoriser vos comptes>"` ;
  5. Termine par `"C'est bien ça ?"`.
  Maximum 200 mots. C'est la **seule** validation demandée au client de tout le parcours — d'où l'exigence de complétude.

- `CONNECT_PROMPT` (texte, format `🔌 <Service> — <pourquoi>` + ligne `→ bouton un-clic OU clé à coller (60 s)`) et `CONNECT_JSON_PROMPT` (JSON : `{"service","why","type":"oauth"|"apikey","link","field"}`) : liste des comptes à connecter, affichée **pendant** le build pour que le client prenne de l'avance. `/api/connectors` utilise la version JSON (server.py:4061). Règle : `oauth` pour Google/Slack/Notion/Microsoft, `apikey` avec le **lien exact** de création de clé sinon ; n'inventer aucun service inutile.

- `MODIFY_Q_PROMPT` (placeholders : `{summary}`, `{diagnosis}`, `{instruction}`) : questions pour **modifier un workflow existant**, `/api/modify-questions` (server.py:4210-4221). Le serveur construit `summary` (liste `- <name> (<type court>)` des 20 premiers nodes) et `diagnosis` (sortie de `diagnose(wf)` côté serveur). Logique : si le client demande un audit (« corriger / rendre parfait ») → questions basées sur les problèmes détectés ; si changement précis → questions dont dépend ce changement ; `[]` seulement si tout est explicite ET aucun problème. Règle absolue : jamais de nom de champ technique (pas « champ 'to' » mais « à quelle adresse envoyer ? ») ; problème purement technique sans décision client → pas de question (on corrige seul). Pour les valeurs opérationnelles manquantes : question dédiée avec dernière option obligatoire « Je préciserai plus tard ». Max 4 questions.

- `SOURCE_PROMPT` (placeholders : `{ask}`, `{answers}`) : identifie les **sources de données externes à LIRE** (pas les destinations, pas les calculs, pas l'IA). Sortie JSON : `{"need","url","page_url","confidence":"high"|"low","note"}`. Utilisé par server.py:940 — les URLs proposées sont ensuite **testées par le code** (une URL qui ne renvoie pas de vraies données est marquée « non confirmée »). Le prompt embarque un énorme annuaire **GO-TO KEYLESS** d'APIs publiques vérifiées sans clé, classées par thème (actualités : Google News RSS, HN, arXiv, Reddit ; météo : open-meteo ; finance : frankfurter, BCE, Banque Mondiale ; crypto : CoinGecko, Binance, Kraken ; géo : geo.api.gouv.fr, api-adresse, Nominatim ; entreprises : recherche-entreprises.api.gouv.fr ; open-data FR OpenDataSoft ; science : CrossRef, OpenAlex, PubMed ; culture, nourriture/santé, espace, transport, sport, utilitaires). Priorité absolue au sans-clé ; API à clé en tout dernier recours ; `url=""` plutôt qu'une URL inventée ; scraping seul → `url=""` + note honnête.

- `PROFILE_QUESTIONS` : liste Python **statique** (pas un prompt) de 4 questions de profil (`secteur`, `taille`, `outils` multi, `sensible`), servie telle quelle par `/api/profile` (server.py:4047).

**Pièges.**
- Tous les prompts passent par `.format()` : toute accolade littérale dans un exemple JSON doit être **doublée** (`{{...}}`). C'est déjà le cas — ne pas « corriger » les doubles accolades en les croyant fautives.
- Les listes d'interdits lexicaux et les formats de sortie sont contractuels avec l'UI du site (cartes de questions, options cochables, ajout auto de « Autre »). Modifier la forme JSON = modifier le front en face.

---

## `validator.py` — validation statique + auto-réparation (étage 1, gratuit, instantané)

**Rôle.** Attraper — et quand c'est sûr, **réparer** — les classes de fautes mesurées sur l'éval n=25, AVANT tout import/exécution sandbox. API : `validate(wf, catalog=None) -> list[issues]` où issue = `{code, severity ("error"|"warn"), node, detail, fixable, suggestion?}`, puis `repair(wf, issues) -> (wf, applied)` où `applied` est la liste lisible des réparations. CLI : `python3 validator.py <wf.json> [--fix]` (écrit `<wf>.fixed.json`).

**Dépendances données** : `nodes_catalog.json` (liste plate JSON de ~1000 types réels, chargée par `_catalog()`) et `schemas.json` (lazy-load global `_SCHEMAS` via `_schemas()`, tombe sur `{}` si absent — les checks schéma se désactivent alors silencieusement).

**Les codes, détection et réparation :**

| Code | Détection | Réparation (`repair`) |
|---|---|---|
| `V1-dangling-src` / `V1-dangling-target` | connexion depuis/vers un node qui n'existe pas (4/25 à l'éval !). Tolère les cibles en string nue (« weak models sometimes emit plain-string targets ») | supprime la branche morte ; normalise au passage les cibles string en dicts `{"node","type","index"}` |
| `V2-unknown-node` | type absent du catalogue (comparaison lowercase) | fuzzy-map `difflib.get_close_matches(cutoff=0.8)` si suggestion non ambiguë, sinon flag |
| `V3-js-syntax` | pour chaque node `*.code` : le `jsCode` est enveloppé dans `async function __eval(){...}` puis `node --check` (fichier temporaire) — ligne exacte remontée | non réparable |
| `V4-bad-expr-ref` | regex `\$\(\s*['"]...['"]\s*\)` sur les `parameters` sérialisés : `$('Nom')` doit pointer un node existant | non réparable |
| `V5-dup-name` | noms de nodes dupliqués — fatal car les connexions sont indexées par nom | non réparable |
| `V6-no-trigger` | aucun node de départ. `is_start(t)` = `"trigger" in t` ou `t.endswith(".webhook")` ou `"emailreadimap"`, en **excluant** `respondtowebhook` | warning seulement |
| `V7-self-connection` | node câblé sur lui-même | branche supprimée |
| `V8-agent-no-model` | node `*.agent` sans node modèle câblé via connexion `ai_languageModel` (LA faute des petits modèles : ils mettent le modèle dans les params de l'agent) | **synthétise** un node `@n8n/n8n-nodes-langchain.lmChatOpenAi` (`gpt-4o-mini`, typeVersion 1.2) et le câble en `ai_languageModel` |
| `V9-resourcelocator-string` | param déclaré `resourceLocator` dans schemas.json (`_rl_params`) fourni en string nue → « Could not get parameter » | **bidirectionnel selon la version** : si `typeVersion` du node < `typeVersion` du schéma (vieille version), un objet RL posé à tort est **déballé** en string (mesuré : `lmChatOpenAi` v1 veut une STRING, v1.3 un resourceLocator → sinon « model.includes is not a function ») ; sinon la string est **enveloppée** en `{"__rl":true,"mode":"list","value":v,"cachedResultName":str(v)}` |
| V9-inverse général (pas de code, réparation directe) | objet `{value:...}` avec `__rl`/`mode` posé sur un param que le schéma déclare mais PAS resourceLocator | déballé en `v["value"]` |
| V10 (réparation directe) | params top-level de type `collection` requis par le code du node mais absents (ex : IF v2 crashe « Could not get parameter » sans `options:{}`) | ajoute `{}` |
| V11 (réparation directe) | `position` manquante/invalide (import n8n rejette « position Required ») | `[i*220, 0]` |
| `V12-network-in-code` | regex `fetch(|https?.request|axios|XMLHttpRequest|this.helpers.httpRequest|$http` dans le jsCode : **pas de réseau dans le runner JS de n8n** | non réparable — il faut un node HTTP Request |
| `V13-executecommand` | `executeCommand` indisponible au runtime n8n 2.x | remplacé par `n8n-nodes-base.noOp` avec params vidés |

**Pièges.**
- `repair` **mute le workflow en place** ET le retourne — ne pas supposer une copie.
- V3 exige `node` (Node.js) dans le PATH.
- Certaines réparations (V10, V11, V9-inverse, V13) s'appliquent **sans issue correspondante** dans `validate` — `repair` fait ses propres passes. Ne pas croire que `issues == tout ce que repair va toucher`.
- Consommateurs : server.py (`validate`, `repair`, `_catalog`), executor.py, real_loop.py, fix_loop.py, mvp_pipeline.py. Changer la forme des issues casse tous ces appelants.

---

## `telemetry.py` — l'autopsie d'exécution (le carburant de la fix-loop)

**Rôle.** Constat mesuré en tête de docstring : « un message d'erreur d'une ligne plafonne tout réparateur (mesuré : Sonnet 3/9, Flash 3/18) ». Ce module construit donc l'autopsie **complète** d'une exécution sandbox échouée, pour que le LLM réparateur ait le vrai contexte.

**Constantes.** `DB = ../sandbox/.n8n/database.sqlite` (la base SQLite du n8n sandbox local). `EVAL_CRED_IDS` = ensemble en dur des 12 ids de credentials « golden » préinstallées dans la sandbox (`EVALCREDOPENAI1`, `EVALCREDOLLAMA1`, `EVALCREDGEMINI1`, `EVALCREDANTHRO1`, `EVALCREDGROQ001`, `EVALCREDMISTRAL`, `EVALCREDOROUTER`, `EVALCREDDEEPSK1`, `EVALCREDXAI0001`, `EVALCREDCOHERE1`, `EVALCREDHF00001`, `EVALCREDQDRANT1`).

**Fonctions.**
- `unflatten(arr)` : parseur maison du format **`flatted`** (github.com/WebReflection/flatted) que n8n utilise pour sérialiser les données d'exécution : la racine est à l'index 0 et, à l'intérieur des conteneurs, **toute valeur string composée de chiffres est un pointeur** vers un index du tableau. Mémoïsation (`memo`) pour gérer les cycles. Sans ce parseur, `execution_data.data` est illisible.
- `_trim(obj, max_str=220, max_items=3, depth≤4)` : réduit n'importe quelle donnée à un échantillon « prompt-friendly » (strings tronquées, 3 items max par liste, 12 clés max par dict).
- `execution_report(workflow_id, db_path=DB) -> dict` : autopsie de la **dernière** exécution du workflow. SQL : dernier `execution_entity` par `workflowId`, puis `execution_data.data`. Retourne `{status, error: {message, description, node, stack_head}, last_node_executed, nodes: {nom: {status "ok"|"FAILED", error?, items_out, output_sample}}}` (max 15 nodes). C'est le « par-node : a tourné ou pas, combien d'items sortis, échantillon de sortie, erreur avec ligne de stack ».
- `config_issues(wf, schemas_path=eval/schemas.json) -> list[str]` : détecteur **pré-vol** maison du « workflow has issues » de n8n : (1) params `required` laissés vides — en respectant `showWhen` via `_applicable` (le champ ne compte que si les conditions d'affichage matchent la config réelle du node ; clés `@...` = conditions de version, ignorées) ; y compris resourceLocator avec `.value` vide ; (2) `credentials` d'un node référençant un id hors `EVAL_CRED_IDS` (credential fantôme) ; (3) node dont le schéma **exige** des credentials et qui n'en a aucune (n8n refuse alors d'exécuter) — exempté pour `.noOp`/`.code`. Max 20 issues.
- `build_context(pid, workflow_id, wf) -> str` : assemble la chaîne prompt-ready (≤ 6000 caractères) : `ERREUR` + `NODE FAUTIF` + `DESCRIPTION`, `DERNIER NODE EXÉCUTÉ`, `EXÉCUTION PAR NODE` (statut, items, erreur, échantillon de sortie), `PROBLÈMES DE CONFIG DÉTECTÉS (pré-vol)`. Fallback : `"(aucune télémétrie disponible)"`.

**Consommateurs.** fix_loop.py (`build_context`), real_loop.py et executor.py (`config_issues`, `execution_report`), server.py:166 et :3132 (`config_issues`).

**Pièges.**
- `EVAL_CRED_IDS` est **en dur** : ajouter une credential à la sandbox (voir aussi `eval/golden_creds.json`) sans l'ajouter ici fait apparaître de fausses issues « credential fantôme », ce qui pollue le feedback de réparation.
- Le chemin `DB` est relatif au repo : le module ne marche que si la sandbox `sandbox/.n8n/` existe.
- Les tailles de troncature (`6000`, `220`, 15 nodes) sont calibrées pour tenir dans les prompts de réparation — les gonfler augmente les coûts, les réduire dégrade la réparation.

---

## `setup_guide.py` — le guide de mise en route (déterministe, zéro LLM)

**Rôle.** Pour un workflow vérifié, produire la checklist markdown « très claire, détaillée et précise » de ce que **l'utilisateur, et lui seul**, doit faire : quels comptes connecter, quels champs remplir, dans quel ordre — sourcé depuis les **schémas réels de credentials** + la doc officielle clonée. Cœur déterministe : aucune génération, aucun coût. Importé par server.py comme `build_guide` (le guide livré au client à la fin du build). CLI : `python3 setup_guide.py outputs/<dir>/p001.json`.

**Mécanique.**
- `_SCHEMAS = json.load(open(HERE / "schemas.json"))` : chargé **au niveau module, à l'import** — si `schemas.json` manque, l'import du module plante (contrairement à validator/telemetry qui dégradent en `{}`).
- `CRED_INFO` : mapping en dur credential → `(label humain, type d'auth, où l'obtenir)` pour ~14 familles courantes (`openAiApi`, `anthropicApi`, `googlePalmApi`, `slackApi`, `telegramApi`, `gmailOAuth2`, `googleSheetsOAuth2Api`, `googleDriveOAuth2Api`, `notionApi`, `airtableTokenApi`, `microsoftOutlookOAuth2Api`, `whatsAppApi`, `httpHeaderAuth`). Credential inconnue → libellé générique « identifiants du service ».
- `_doc_link(node_type)` : résout la page de doc officielle via glob dans le clone `../data/docs/docs/integrations/builtin/` → URL `https://docs.n8n.io/...`. Retourne `None` si pas de clone/pas de hit.
- `guide(wf) -> str` (markdown) :
  1. Pour chaque node, `creds_actually_needed(n, s)` décide finement quelles credentials sont VRAIMENT nécessaires : si `node.credentials` est déjà posé → ses clés ; si node générique (`httprequest`, `webhook`, `wait`, `respondtowebhook`, `graphql`) → dépend de `parameters.authentication` (`"none"` → rien) puis `nodeCredentialType`/`genericAuthType` ; sinon node de service → la **première** credential du schéma. Déduplication globale par type de credential (`seen_creds`).
  2. Champs requis vides : pour chaque propriété `required` du schéma **applicable** (`_applicable` réplique `showWhen`, mêmes règles que telemetry) dont la valeur est vide → section « Renseigne tes choix » avec `displayName`.
  3. Assemblage : titre + intro (« Voici les SEULES actions qui t'appartiennent »), temps estimé = `max(5, 4*nb_creds + 2*nb_champs)` minutes, sections `## 1. Connecte tes comptes (dans cet ordre)`, `## 2. Renseigne tes choix`, `## 3. Active et vérifie` (bouton Activate, badge vert).

**Pièges.** La logique `_applicable`/`showWhen` est dupliquée entre `setup_guide.py` et `telemetry.config_issues` — corriger un bug dans l'une sans l'autre crée une divergence guide/pré-vol. `_doc_link` dépend du clone docs (`data/docs/`) ; absent, le guide sort sans liens (pas d'erreur).

---

## `recipe_library.py` — bibliothèque de recettes vérifiées + RAG + apprentissage

**Rôle.** Le levier « stage 2 » : injecter en few-shot dans le prompt de génération des **workflows vérifiés similaires** à la demande. Index local, scorer BM25-approché sur mots-clés — gratuit, sans embeddings (choix v0 explicite). Plus le mécanisme d'**auto-apprentissage** : chaque build livré tout-vert devient une recette.

**Fichiers de données.**
- `../data/recipe_library.json` (constante `LIB`) : l'index construit par `build()`.
- `../data/templates/[0-9]*.json` (constante `TPL_DIR`) : corpus de templates n8n bruts (`{"name", "description", "views", "workflow": {...}}`).
- `eval/outputs/templates_top50/_exec_results.json` : verdicts d'exécution sandbox (`{"id": "p<tid>", "verdict": ...}`) — requis par `build()`.
- `eval/recipes_learned.jsonl` (constante `LEARNED`) : recettes apprises, append-only (366 KB au moment de l'écriture).

**Fonctions.**
- `_tokens(text)` : mots `[a-zA-Z][a-zA-Z0-9_]+` en minuscules, > 2 caractères, hors stopwords FR+EN (`STOP`).
- `_skeleton(wf, max_nodes=20)` : réduit un workflow à son « squelette enseignable » : par node `{name, type, typeVersion, params}` où `params` = seulement les valeurs scalaires courtes (< 120 chars, 6 max) + les `connections` **complètes**. But : 2-3 recettes ≈ 2-3k tokens, pas 20k.
- `build()` : (re)construit l'index. Grade par verdict : `RUNS-CLEAN` → **gold**, verdict commençant par `EXTERNAL-BOUNDARY` → **sound** (graphe validé, bloqué à la frontière externe), sinon **raw**. Entrée d'index : `{id, grade, name, views, node_types (25 max, suffixes de type), text (name + description[:600] + node_types)}`. Gold/sound embarquent leur `skeleton` directement ; les raw non (lazy-load au retrieval).
- `learn(ask, wf)` : **AUTO-APPRENTISSAGE**. Un build livré tout-vert (appel dans `run_build`, server.py:3733, seulement si `not bad`) devient une recette **gold** ajoutée à `recipes_learned.jsonl` : `{id: "learned-<timestamp>", grade: "gold", name: ask[:120], text: ask[:600] + node_types, skeleton (max_nodes=30)}`. **Déduplication par intitulé exact** (`name == ask[:120]` déjà présent → no-op). Le système s'améliore à chaque build réussi, sans intervention. (Le pendant « build imparfait » n'est PAS ici : server.py écrit dans `eval/lessons_queue.jsonl` pour analyse groupée → règles.)
- `_load_learned(cap=300)` : ne recharge que les 300 **dernières** lignes du jsonl.
- `retrieve(ask, k=3)` : charge `LIB` + learned, tokenise tout, score BM25-ish `Σ tf/(tf+1.2) * log1p(N/(1+df))` sur les tokens de la requête, multiplié par un boost de grade (`gold 1.35`, `sound 1.15`, `raw 1.0`). Garde les k meilleurs avec score > 0. Pour les raw sans skeleton, lazy-load depuis `TPL_DIR/<id>.json` (seulement les k gagnants, pas le corpus).
- `as_prompt(recipes)` : formatage prompt : `### RECETTE VÉRIFIÉE (testée ✅ | graphe validé): <name>` + skeleton JSON compact tronqué à 4000 chars, joint par lignes vides.

**Consommateurs.** server.py `run_build` (`retrieve(f"{ask} {answers}", 3)` → `as_prompt`, ligne 3578-3579), harness.py `--rag`, bestof.py, mvp_pipeline.py. CLI : `python3 recipe_library.py build` / `python3 recipe_library.py query "texte"`.

**Pièges.**
- `retrieve` recharge et retokenise **tout l'index à chaque appel** (pas de cache) — O(corpus) par requête. Acceptable aujourd'hui, à surveiller quand `recipes_learned.jsonl` grossit.
- La dédup de `learn` est par intitulé exact uniquement : deux formulations différentes de la même demande créent deux recettes.
- `build()` **écrase** `data/recipe_library.json` et plante si `_exec_results.json` est absent. Il ne touche pas aux recettes apprises (fichier séparé).
- Le boost gold/sound/raw et les tailles (4000 chars, 300 learned, k=3) sont calibrés coût/qualité — pas des valeurs arbitraires.

---

## `schemas.json` — la vérité terrain des paramètres de nodes (structure)

**Ce que c'est.** 3,9 MB, dict JSON de **536 types de nodes** → schéma **réduit** extrait des vrais packages n8n installés. Généré par `eval/extract_schemas.js` (Node.js) qui charge chaque classe de node comme n8n le fait (depuis `~/.npm/_npx/**/node_modules/n8n-nodes-base` et `@n8n/n8n-nodes-langchain`) et dumpe une version trimée. Entrée pilotée par `wanted_types.json`. `schemas_full.json` est une copie identique ; `schemas_used52.json.bak` une ancienne version réduite.

**Structure d'une entrée** (`schemas.json[<node_type>]`) :
```json
{
  "displayName": "If",
  "typeVersion": 2.3,            // la DERNIÈRE version connue du node
  "inputs":  "[\"main\"]",       // string JSON, pas un tableau
  "outputs": "[\"main\",\"main\"]",
  "credentials": ["alibabaCloudApi"],   // noms des types de credentials requis
  "properties": [
    {"name": "conditions", "type": "filter", "default": {}},
    {"name": "modelId", "type": "resourceLocator", "displayName": "Model",
     "required": true, "default": {"mode": "list", "value": ""},
     "showWhen": {"@version": [{"_cnd": {"gte": 1.1}}],
                  "operation": ["message"], "resource": ["text"]}}
  ]
}
```
Clés possibles d'une propriété : `name`, `type`, `displayName`, `required`, `default`, `options`, `showWhen`. `showWhen` est le `displayOptions.show` de n8n aplati ; les clés commençant par `@` (`@version`) sont des conditions de version, **ignorées** par les fonctions `_applicable` de telemetry et setup_guide.

**Qui s'en sert et pour quoi.**
- `validator.py` : `type == "resourceLocator"` → V9 ; `type == "collection"` → V10 ; `typeVersion` du schéma = référence « latest » pour la logique **bidirectionnelle** V9 (string vs objet RL selon la version du node instancié).
- `telemetry.config_issues` : `required` + `showWhen` → params requis vides ; `credentials` → nodes sans credential configurée.
- `setup_guide.py` : `credentials` + `required`/`showWhen`/`displayName` → le guide.

**À ne pas casser.** Ne pas régénérer `schemas.json` à la légère : les `typeVersion` y servent d'ancre à la réparation V9 — un schéma régénéré sur une version n8n plus récente change le sens de « older » pour tous les workflows existants. Régénération = re-passer la suite de vérification. Distinct de `nodes_catalog.json` (liste plate de ~1000 types, qui sert uniquement à l'existence L2/V2 — le catalogue couvre PLUS de types que les 536 schémas détaillés).

---

## `knowledge_pack.txt` — le pack de connaissances injecté dans le prompt de génération (rôle)

**Ce que c'est.** ~17 KB de **texte brut injecté tel quel** dans le prompt de génération (harness.py chemin openrouter ; même logique côté serveur/executor). C'est l'anti-hallucination : le modèle génère AVEC la liste des types réels et les schémas des nodes critiques sous les yeux. Trois sections :

1. `=== RÈGLES ABSOLUES ===` — R1 à R11, chacune correspondant à un mode d'échec mesuré :
   - R1 : sortie = UNIQUEMENT le JSON (name, nodes, connections, settings), pas de markdown ;
   - R2 : chaque cible de `connections` = le `name` EXACT d'un node défini (cible fantôme = rejet — c'est V1) ;
   - R3 : types uniquement dans les listes ; préfixes abrégés `B.` = `n8n-nodes-base.`, `L.` = `@n8n/n8n-nodes-langchain.` (mais type COMPLET dans le JSON) ; ex. « B.ollama n'existe pas → L.lmChatOllama » ;
   - R4 : câblage IA : modèle→agent via connexion `ai_languageModel`, mémoire via `ai_memory`, tool via `ai_tool` (PAS `main`) — c'est V8 ; sortie d'un agent = `$json.output` (JAMAIS `.content`) ;
   - R5 : HTTP responseFormat text → `$json.data` (jamais `.body`) ; webhook entrant → payload sous `$json.body` ;
   - R6 : préfixe `=` pour toute expression `{{...}}` ; `$('Nom')` doit référencer un node existant EN AMONT (V4) ;
   - R7 : Code node = JavaScript uniquement (jamais pythonNative), `return [{json:{...}}]` ;
   - R8 : `typeVersion` pris de CORE_SCHEMAS si le node y figure ; R9 : exactement un trigger (V6) ;
   - R10 : params des nodes CORE strictement selon CORE_SCHEMAS (n'invente RIEN) ;
   - R11 : params resourceLocator TOUJOURS `{"__rl":true,"mode":"list","value":"..."}` — jamais une string nue (V9).
2. `=== TYPES VALIDES B.* ===` et `=== TYPES VALIDES L.* ===` — les listes exhaustives de types (versions courtes sans préfixe) qui empêchent l'hallucination de types (l'échec n°1).
3. `=== CORE_SCHEMAS ===` — schémas ultra-compacts (JSON une ligne, clés `v`=typeVersion, `props` avec `n`=nom, `t`=type, `opts`=valeurs permises, `d`=défaut, `req`) des 12 nodes les plus utilisés : `httpRequest` (v4.4), `code` (v2), `if` (v2.3), `set` (v3.4), `webhook` (v2.1), `respondToWebhook` (v1.5), `scheduleTrigger` (v1.3), `googleSheets` (v4.7), `agent` (v3.1), `lmChatOpenAi` (v1.3), `memoryBufferWindow` (v1.4), `chatTrigger` (v1.4).

**À ne pas casser.** Ce fichier est du **prompt**, pas du code : aucune vérification automatique ne garantit sa cohérence avec `nodes_catalog.json` / `schemas.json`. Si on met à jour n8n (nouveaux types, nouvelles typeVersion), il faut mettre à jour les trois de concert. Chaque règle R* neutralise une classe d'échec chiffrée — en retirer une fait remonter le taux d'échec correspondant, et le validator ne rattrape pas tout (V3, V4, V5, V12 ne sont pas réparables). Notez la redondance voulue : les règles préviennent en amont ce que le validator répare en aval, et ce que la sandbox attrape en dernier — c'est la défense en profondeur qui fait le « vérifié » de Fluxo.

---

## Récapitulatif des invariants inter-fichiers (à vérifier avant tout gros changement)

1. `gen_openrouter` retourne `("", latence)` en cas d'échec — tous les appelants gèrent le vide ; le callback `on_usage` alimente la facturation en crédits.
2. Les formats de sortie JSON des prompts d'intake (`Q_JSON_PROMPT`, `CONNECT_JSON_PROMPT`, `MODIFY_Q_PROMPT`, `SOURCE_PROMPT`) sont des contrats avec le front du site ; la structure ligne-par-ligne de `PLAN_PROMPT` aussi.
3. La forme des issues de `validate` (`{code, severity, node, detail, fixable, suggestion?}`) est consommée par server.py, executor.py, real_loop.py, fix_loop.py, mvp_pipeline.py.
4. `schemas.json` : `typeVersion` = ancre de la réparation V9 bidirectionnelle ; `required`/`showWhen` = base de `config_issues` ET de `setup_guide` (logique `_applicable` dupliquée dans les deux fichiers).
5. `EVAL_CRED_IDS` (telemetry.py) doit rester synchronisé avec les credentials réellement installées dans la sandbox.
6. `learn()` n'est appelé QUE sur un build tout-vert (server.py:3733) — c'est ce qui garantit que les recettes apprises sont gold ; ne jamais l'appeler sur un build imparfait (ceux-là vont dans `lessons_queue.jsonl`).
7. `setup_guide.py` charge `schemas.json` à l'import (plante si absent) ; validator/telemetry dégradent silencieusement en `{}` (les checks schéma se désactivent).


## 6. Racine, machine de durcissement, déploiement, infra

# Fluxo (n8n-verified) — Documentation de la zone racine : docs, deploy/, data/, infrastructure

Projet : générateur IA d'automatisations n8n **vérifiées** (générer → exécuter réellement → corriger en boucle → ne livrer que ce qui tourne). Racine : `/Users/loeismaire/Desktop/n8n-verified/`. Cette doc couvre les documents racine, `deploy/`, `data/`, et toute l'infrastructure (VPS, n8n HTTPS, lancement). Toutes les informations ci-dessous sont lues dans les fichiers réels, pas devinées.

---

## 1. Vue d'ensemble de l'arborescence

```
n8n-verified/
├── README.md                  # pitch + doc de la phase EVAL (partiellement daté, voir §2)
├── ONBOARDING.md              # brief complet du projet (autonome, à coller à Claude)
├── GUIDE_CONNEXIONS_N8N.md    # guide pas-à-pas : brancher les comptes de test dans le n8n du VPS
├── .env                       # OPENROUTER_API_KEY=... (JAMAIS commité, chmod 600)
├── .claude/launch.json        # config Claude Preview : lance python3 site/server.py, port 8800
├── deploy/                    # mise en prod VPS : DEPLOY.md, fluxo.service, nginx-fluxo.conf
├── site/                      # LE PRODUIT : server.py (backend, 4251 lignes) + pages HTML/CSS/JS
├── eval/                      # l'usine : harness, validator, executor, mock_server, fix_loop,
│                              #   campaign, live_verify, output_judge, recipe_library, intake...
├── data/                      # recipe_library.json, templates/ (9156 wf marketplace), docs/, ask_*.txt
├── sandbox/.n8n/              # base SQLite du n8n sandbox CLI (vérité-terrain des exécutions)
└── sandbox_server/.n8n/       # idem pour le n8n sandbox en mode serveur persistant
```

Chaîne de dépendances à retenir : `site/server.py` importe directement les briques de `eval/` (`harness`, `intake`, `validator`, `telemetry`, `setup_guide`, `recipe_library`) via `sys.path.insert(0, EVAL)`. **Modifier une signature dans eval/ peut casser le site.**

---

## 2. README.md (racine)

**Rôle** : pitch du projet + mode d'emploi de la phase EVAL (la preuve quantifiée du gap marché). C'est le document « public » du repo.

**Contenu réel** :
- Thèse : toutes les IA (IA native n8n, extensions, Claude brut) génèrent des *brouillons* de workflows ; personne ne vérifie que ça tourne. Le moat = la boucle génère → exécute en sandbox → corrige → livre, plus la bibliothèque de recettes testées.
- Doc de `eval/` : `collect_prompts.py`/`curate_prompts.py` (55 vraies demandes du forum n8n, catégorie « help-me-build-my-workflow »), `prompts.json`, `nodes_catalog.json` (561 types de nodes officiels base + langchain, pour détecter les nodes hallucinés), `harness.py` (notes L1 = JSON importable, L2 = zéro node halluciné, L3 = exécution sandbox).
- Commandes : `python3 harness.py --generator claude --limit 10` (nécessite `ANTHROPIC_API_KEY`), `--generator manual:outputs/n8n_native` pour noter des sorties collées à la main.
- Plan de lancement : publier le benchmark → MVP une page → bibliothèque de recettes → pricing (référence agence : 500-5000 € le workflow).

**Piège** : ce README décrit l'étape EVAL comme « l'étape actuelle » — c'est **daté**. Le projet a depuis construit le MVP complet (site/), la campagne de durcissement, le mode live. Ne pas s'en servir comme état du projet ; s'en servir comme contexte historique et doc de la couche eval.

---

## 3. ONBOARDING.md (racine)

**Rôle** : brief autonome co-fondateur — « colle-le à Claude en début de session pour lui donner TOUT le contexte ». C'est le meilleur point d'entrée conceptuel.

**Sections et contenu exact** :
1. **Une phrase** : le seul générateur qui livre des workflows VÉRIFIÉS FONCTIONNELS (génère, EXÉCUTE en sandbox, lit les erreurs, se corrige en boucle).
2. **Marché** : n8n = Zapier/Make self-hosted ; agences facturent 500-5000 €/workflow ; ~75 % des workflows générés par IA ne tournent pas tels quels ; précédent stratégique = Cursor vs Copilot (même modèle, meilleur harnais).
3. **Le pipeline construit** (tout dans `eval/`) : `collect_prompts`/`curate_prompts` (55 demandes, split 25 dev-set / 30 holdout), `harness.py` (génération + notes L1/L2, adaptateur OpenRouter avec retries), `validator.py` (réparations déterministes 0 token : connexions fantômes, fuzzy-fix des nodes inconnus, syntaxe JS, self-connections, auto-wire des agents IA), `executor.py` (LE CŒUR : sandbox n8n locale via npx, triggers remplacés par injecteurs de données de test, credentials factices pour 11 providers IA pointant vers le mock, verdict par vérité-terrain SQLite : RUNS-CLEAN / GENERATION-FAULT / EXTERNAL-BOUNDARY / HANG), `mock_server.py` (simule OpenAI, Anthropic, Gemini, Ollama, Cohere, Qdrant, écho HTTP intelligent), `telemetry.py` (autopsie node par node), `fix_loop.py` (réparations déterministes → réparation LLM avec télémétrie → re-exécution, ~0,2 centime/tour), `collect_templates.py` (marketplace n8n, 10 445 templates recensés).
4. **Chiffres d'époque** : Claude Sonnet one-shot 42 % → +boucle 50 % (~0,25 $/wf) ; DeepSeek V4-Flash one-shot 24 % → +boucle 52 % pour ~0,015 $/wf (~40× moins cher). Holdout 28 % → 41 %. **La valeur est dans la boucle, pas dans le modèle.** (Ces chiffres sont anciens ; les chiffres actuels sont au §9.)
5. **Roadmap 4 étages** : harnais → contexte (RAG recettes) → fine-tuning (gate : battre la base sur le holdout) → RL à récompense vérifiable (la sandbox EST la fonction de récompense).
6. **Moat honnête** : quasi nul au jour 0 ; se construit via les murs techniques payés, la roue de données (chaque workflow vérifié enrichit recettes/mocks/corpus), et être premier à publier.
7. **Conventions NON NÉGOCIABLES** (à respecter dans toute modif) :
   - **Le holdout est sacré** : on ne règle jamais le système dessus.
   - Verdicts honnêtes : séparer faute de génération / artefact moteur / frontière externe.
   - Tout changement moteur = re-mesure avant/après sur le holdout.
   - Budget : DeepSeek V4-Flash via OpenRouter pour le massif ; modèles chers seulement si prouvé nécessaire.
   - Secrets : clé OpenRouter dans `.env`, jamais commitée, jamais collée dans un chat.
   - **Sandbox : UN SEUL executor à la fois** (la SQLite se corrompt sinon) ; reset = supprimer `sandbox/.n8n/database.sqlite`.
8. **Commandes** (depuis `eval/`) : `python3 harness.py --generator manual:<dossier>` ; `python3 executor.py <dossier>` ; `python3 fix_loop.py <dossier> deepseek/deepseek-v4-flash t1` ; `python3 collect_templates.py 500`. Résultats dans `eval/outputs/*/_exec_results.json`.

**Piège** : comme le README, la section « TODO actuel » est dépassée (le MVP UI existe, le serveur n8n persistant aussi). Les conventions (§7) restent, elles, pleinement en vigueur.

---

## 4. GUIDE_CONNEXIONS_N8N.md (racine)

**Rôle** : guide opérateur pas-à-pas pour brancher les comptes de TEST dans le n8n du VPS (`72.60.88.134`), prérequis du mode « comptes dorés » (la campagne déploie chaque build dans ce n8n, l'exécute pour de vrai et note les VRAIS outputs).

**Règle d'or écrite en tête** : comptes de test dédiés uniquement (jamais le Gmail perso — les workflows envoient de vrais emails), et les clés se collent directement dans n8n, jamais dans un chat ou un fichier.

**Étapes** :
- **Étape 0 — HTTPS pour n8n** (prérequis Google OAuth, qui refuse les redirections HTTP sur IP publique) : domaine gratuit `n8n.72-60-88-134.sslip.io` (sslip.io résout tout seul), nginx en façade (`proxy_pass http://127.0.0.1:5678` + en-têtes Upgrade/Connection pour les websockets de l'éditeur), `certbot --nginx -d n8n.72-60-88-134.sslip.io`, puis variables n8n `N8N_EDITOR_BASE_URL` et `WEBHOOK_URL` = `https://n8n.72-60-88-134.sslip.io` (Docker : recréer le conteneur). **Cette étape est FAITE et en production** — voir §7.
- **Étape 1 — Google OAuth** : compte de test, projet Google Cloud `fluxo-test`, activer Gmail/Drive/Sheets/Calendar/Docs API une par une, écran de consentement External + « Utilisateurs de test », ID client OAuth type Application Web, coller l'OAuth Redirect URL de n8n (`.../rest/oauth2-credential/callback`) dans les URI de redirection autorisés, puis un credential n8n par service avec le même Client ID/Secret.
- **Étape 2 — Slack** : app « Fluxo » from scratch, Bot Token Scopes `chat:write`, `chat:write.public`, `channels:read`, `channels:join`, `files:write`, Install to Workspace, token `xoxb-` dans un credential n8n « Slack API », canaux de test + `/invite @Fluxo`.
- **Étape 3 — OpenAI** : clé API (5-10 $ de crédit) dans un credential n8n.
- **Étape 4 — Podio** : app ID + app token des apps « Projets Obligataire », « Institutionnels », « Structures » (cas client Collecticity), fournis au déploiement Fluxo ou en credential Header Auth.
- **Étape 5** : prévenir pour câbler le mode comptes dorés.

**Pièges découverts en le faisant** (mémoire projet, à connaître avant de refaire) : la redirect URI Google va dans « URI de redirection autorisés », PAS dans « Origines JavaScript » ; le compte connecté DOIT être dans Audience → Utilisateurs de test ; un compte supervisé Family Link déclenche une approbation parentale (prendre un compte de test neuf).

---

## 5. deploy/ — mise en production

### 5.1 deploy/DEPLOY.md
**Rôle** : procédure complète VPS Hostinger (calquée sur le déploiement de Paris d'Amis, même VPS). Étapes :
1. Code dans `/opt/fluxo/n8n-verified` (git clone ou rsync), créer `.env` à la racine : `OPENROUTER_API_KEY=sk-or-...` (jamais commité).
2. Test manuel : `FLUXO_PORT=8800 python3 site/server.py`, puis `curl http://127.0.0.1:8800/index.html` → 200.
3. systemd : copier `deploy/fluxo.service` dans `/etc/systemd/system/`, **ADAPTER `User=` et `WorkingDirectory=`**, `systemctl enable --now fluxo`.
4. nginx : copier `deploy/nginx-fluxo.conf` dans sites-available, remplacer `fluxo.tondomaine.fr`, symlink, `nginx -t && reload`.
5. HTTPS : `certbot --nginx -d fluxo.tondomaine.fr` (ajoute le bloc 443 + renouvellement auto).
6. Vérifier l'anti-abus : le proxy transmet `X-Forwarded-For` (déjà dans la conf) → la limite par IP marche ; seuils réglables dans `site/server.py` (`RATE_PER_IP_HOUR`, `DAILY_CAP`) ; `DAILY_CAP=600` borne la dépense OpenRouter du jour (un build ≈ 1-2 centimes → quelques dollars max même sous attaque).
- Mises à jour : `git pull && systemctl restart fluxo`. Sécurité : `.env` chmod 600 ; le serveur écoute 127.0.0.1 uniquement (jamais joignable en direct) ; rotation de la clé OpenRouter si fuite.

### 5.2 deploy/fluxo.service
Unit systemd `Type=simple` : `User=fluxo` (À ADAPTER), `WorkingDirectory=/opt/fluxo/n8n-verified` (À ADAPTER), `Environment=FLUXO_PORT=8800` et `FLUXO_HOST=127.0.0.1`, `ExecStart=/usr/bin/python3 site/server.py`, `Restart=always` / `RestartSec=3`, durcissement `NoNewPrivileges=true` + `PrivateTmp=true`. La clé OpenRouter n'est PAS dans le service : elle est lue depuis `.env` par server.py au démarrage (le WorkingDirectory doit donc être la racine du projet, sinon crash à l'import — voir §8, piège n°1).

### 5.3 deploy/nginx-fluxo.conf
Reverse proxy port 80 → `http://127.0.0.1:8800`. Points critiques, à ne PAS casser :
- `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` — **CRUCIAL** : server.py lit ce header pour la limitation par IP (`do_POST` prend le premier élément de X-Forwarded-For). Sans lui, toutes les requêtes ont l'IP du proxy et une seule limite globale.
- `proxy_read_timeout 600s;` — les builds sont longs (boucle + Sonnet/Opus) ; un timeout court couperait les requêtes de build.
- `client_max_body_size 1m;` — le serveur rejette déjà > 200 KB en interne (`MAX_BODY_BYTES`).
- Le bloc 443 n'est pas dans le fichier : certbot le génère.

---

## 6. data/ — le carburant

### 6.1 data/templates/ (9 156 fichiers `{id}.json`)
**Origine** : récoltés du marketplace public n8n par `eval/collect_templates.py`, via l'API que le site n8n utilise lui-même : `GET api.n8n.io/api/templates/search?page=N&rows=50&sort=totalViews:desc` puis `GET api.n8n.io/api/templates/workflows/{id}`. Tri par vues (signal de demande), lecture seule, 1 req/s, User-Agent `n8n-verified-research/0.1 (read-only)`. Usage : `python3 collect_templates.py <N_cible>` (défaut 500). Chaque fichier = méta + workflow JSON complet. C'est la matière première de la « raffinerie » : vérifier chaque template en sandbox et ne garder que les RUNS-CLEAN comme recettes.
**Ne pas casser** : les noms de fichiers sont les IDs marketplace ; `recipe_library.py build` lit ce dossier pour reconstruire l'index. Ne pas renommer/restructurer.

### 6.2 data/recipe_library.json (~11 Mo)
**Rôle** : l'index de la bibliothèque de recettes, consommé en RAG few-shot par CHAQUE build du site (voir §8). Construit et interrogé par `eval/recipe_library.py` :
- Structure : **liste de 9 145 entrées** `{id, grade, name, views, node_types, text}` ; les entrées vérifiées ont en plus `skeleton` (workflow réduit : nodes name/type/typeVersion + params courts, connexions).
- Grades réels au dernier comptage : **9 104 `raw`** (non vérifiées, servent au scoring), **33 `sound`** (EXTERNAL-BOUNDARY, graphe sain), **8 `gold`** (RUNS-CLEAN en sandbox).
- Retrieval : scorer BM25-ish maison sur mots-clés (`_tokens` avec stopwords fr/en, pas d'embeddings), `retrieve(ask, k=3)` → `as_prompt(...)` injecté dans le prompt de génération (2-3 recettes ≈ 2-3k tokens car réduites au `skeleton` via `_skeleton(wf, max_nodes=20)`).
- Commandes : `python3 eval/recipe_library.py build` (reconstruit l'index depuis data/templates), `python3 eval/recipe_library.py query "texte"` (test).
- **La roue de données** : `recipe_library.learn(ask, wf)` est appelé par `run_build` de server.py à chaque build TOUT-VERT → la recette vérifiée est ajoutée à ce fichier et profite aux builds suivants. Les builds imparfaits alimentent `eval/lessons_queue.jsonl` (analyse groupée → nouvelles règles).
**Ne pas casser** : le format des entrées (le retrieval et `as_prompt` en dépendent) ; ne pas supprimer les grades `gold`/`sound` (c'est le capital vérifié du projet) ; le fichier est réécrit par `learn()` — pas d'édition manuelle concurrente pendant que le serveur tourne.

### 6.3 data/docs/
Clone du repo **n8n-docs** officiel (docs.n8n.io) : référence locale pour l'indexation documentaire par node (levier prévu). Lecture seule, pas de logique dessus pour l'instant.

### 6.4 data/ask_sub.txt et data/ask_fusion.txt
Deux VRAIES demandes clients complexes (cas Collecticity/Podio) utilisées comme prompts de stress-test via l'option `--ask fichier` de `eval/bestof.py` :
- `ask_sub.txt` : sous-workflow n8n (Execute Workflow, entrée `{projet_item_id}`) « Création dossier Google Drive projet » pour un CRM Podio — lecture fiches Podio via HTTP+OAuth, routage par type de structure vers 3 racines Drive, recherche/création idempotente de dossiers, mise à jour de la fiche Podio.
- `ask_fusion.txt` : analyse financière de collectivités pilotée par webhook Podio — vérif SIREN (recherche-entreprises.api.gouv.fr), Google Sheets depuis modèle par type de structure, open data OFGL 2022/2023/2024 (datasets ofgl-base-syndicats/communes/gfp filtrés par SIREN+exercice), recherche récursive d'un PDF « Budget Principal » dans Drive (3 niveaux), OCR Mistral en deux passes (sommaire → pages ciblées).
Ces fichiers ont servi à calibrer la détection « gros process » du build (voir §8).

---

## 7. Infrastructure réelle (état au 14 juillet 2026)

### 7.1 Le VPS : 72.60.88.134 (Hostinger)
Une seule machine, partagée avec le projet Paris d'Amis (`paris.72-60-88-134.sslip.io`). Elle héberge :
- **n8n de test « comptes dorés »** : conteneur Docker, port **5678 fermé au public** (bindé 127.0.0.1), exposé via nginx + certbot à **`https://n8n.72-60-88-134.sslip.io`**. Variables `N8N_EDITOR_BASE_URL` et `WEBHOOK_URL` pointent sur cette URL. Le volume Docker `n8n_data` est préservé entre recréations. **L'ancien `http://72.60.88.134:5678` est MORT — ne plus l'utiliser nulle part.**
- Comptes connectés et PROUVÉS par exécution réelle : Gmail, Google Sheets, Drive, Calendar, Docs (OAuth Google), Notion, Telegram, Slack, Google Gemini. Les IDs de ces credentials (pas des secrets : inutilisables sans la clé API n8n, qui reste hors projet) sont dans **`eval/golden_creds.json`**, avec `n8n_url`, et les **ressources dorées** : canal Slack `C0BGVFD1ZR9` (#nouveau-canal), Google Sheet de test `1VAr6XnJVUD2N8Dkk0asQsde6Fk5LC0PRojP5jcAL0_4` (semée de données test), email de test **`loeismaire435@gmail.com`** (attention : le « 453 » donné initialement n'existait pas → bounces).
- **Piège de charge** : le VPS n8n a déjà saturé sous 4 exécutions live parallèles (docker restart nécessaire) → `campaign.py` sérialise les exécutions n8n via un `live_lock` + sleep 3 s (les builds restent parallèles ×4). Ne pas retirer ce lock.
- **Quirks API n8n découverts** (payés cher, ne pas re-payer) : déployer un webhook par API exige d'ajouter `webhookId` sinon le webhook n'est pas enregistré ; l'API n8n refuse toute propriété inconnue dans les nodes (« must NOT have additional properties ») — les marqueurs internes se posent via un node SET, pas en propriété JSON ; nodes à compte manquant : les passer `disabled=true` (n8n fait suivre les données) ; Calendar vide → `alwaysOutputData=true` ; `GET /api/v1/executions/{id}?includeData=true` expose `resultData.runData` par node + `resultData.error{node,message}` (c'est la base de la vérification live en lecture seule).

### 7.2 Le site Fluxo : comment tout se lance
- **En local (machine de dev, l'état actuel)** : `nohup python3 site/server.py` depuis la racine du projet → écoute sur `http://127.0.0.1:8800` (défauts `FLUXO_HOST=127.0.0.1`, `FLUXO_PORT=8800`, surchargeables par env). Démarrage ≈ 3 s. **Utiliser le python3 système, pas le .venv du projet darwin** (imports pathologiquement lents, scanning antivirus).
- `.claude/launch.json` définit la config Claude Preview `fluxo` (`python3 site/server.py`, port 8800). **Piège connu** : le serveur géré par le panneau Preview n'est PAS joignable depuis le Safari de l'utilisateur — après une session Preview, toujours rendre la main à `nohup python3 site/server.py`.
- **En prod (procédure prête, deploy/)** : systemd `fluxo.service` + nginx + certbot, cf. §5. Le serveur reste toujours derrière nginx (127.0.0.1 only). `FLUXO_HOST=0.0.0.0` est explicitement déconseillé dans le code.
- Le serveur = **stdlib pur** (`ThreadingHTTPServer`, aucune dépendance framework). `do_GET` sert les fichiers statiques de `site/` (types MIME html/css/js, 404 sinon) ; tout le reste est en POST JSON.

### 7.3 site/server.py — ce qu'il faut savoir pour y toucher (backend unique, 4 251 lignes)
- **Au chargement du module** (lignes 25-37) : lit `OPENROUTER_API_KEY` en parsant `../.env` (`(SITE.parent / ".env").read_text().split("OPENROUTER_API_KEY=")[1]...`) → **si `.env` manque ou ne contient pas la clé, le serveur CRASHE à l'import**. Importe ensuite `harness`, `intake`, `setup_guide`, `validator`, `telemetry` depuis `eval/`.
- **Modèles** (lignes 411-419) : `FLASH = "deepseek/deepseek-v4-flash"`, `SONNET = "anthropic/claude-sonnet-5"`, `OPUS = "anthropic/claude-opus-4.8"`, tous via OpenRouter (`_or_call` → `https://openrouter.ai/api/v1/chat/completions`). Cascade de build `BUILD_LADDER = [FLASH, FLASH, SONNET, OPUS]`.
- **Anti-abus** (lignes 515-540, exigé avant toute exposition publique) : `RATE_PER_IP_HOUR = 30` (appels coûteux/h/IP), `DAILY_CAP = 600` (plafond global/jour — borne la dépense), `MAX_BODY_BYTES = 200_000` (413 au-delà). La liste `_EXPENSIVE` énumère les endpoints qui coûtent un appel LLM : `/api/build`, `/api/modify`, `/api/repair`, `/api/questions`, `/api/plan`, `/api/connectors`, `/api/source-check`, `/api/modify-questions`, `/api/export-make`, `/api/make-deploy`, `/api/substance-check`, `/api/verify-source-key`. `_rate_check(ip)` renvoie 429. L'IP vient de `X-Forwarded-For` (premier élément) si présent. **Tout nouvel endpoint qui appelle un LLM DOIT être ajouté à `_EXPENSIVE`** (des endpoints ouverts = n'importe qui draine le budget OpenRouter).
- **Endpoints** (dispatch dans `H.do_POST`, lignes 4030-4242) :
  - Intake : `/api/profile` (questions de profil statiques), `/api/questions` (questions de cadrage, JSON avec repli texte), `/api/plan`, `/api/connectors` (+ `eta`), tous sur FLASH avec cap 90 s (`_gen_capped`).
  - Build : `/api/build` `{ask,answers,plan,sources}` → crée `JOBS["jobN"]`, lance `run_build` dans un thread daemon, renvoie `{job}`. Le client poll `/api/status` `{job}` → `{log, done, costs, workflow, modules, guide, changes, error, exec, live, escalated, preview}`.
  - Modification : `/api/modify-questions` (diagnostic + questions), `/api/modify` (job `modN` → `run_modify`, même cascade que la création).
  - Réparation : `/api/repair` (workflow existant ± `{n8n_url, api_key, id}` pour brancher la dernière exécution réelle via `_repair_from_live`).
  - Diagnostic sans IA : `/api/diagnose` → `diagnose(wf)` (0 token : `_logic_gaps` détecte les étapes qui ne font RIEN — code vide/boilerplate n8n, Set sans valeur, If/Filter sans condition, scheduleTrigger sans horaire — + erreurs `validate()` + `config_issues()` traduits en langage clair ; les champs de `_INTERNAL_FIELDS` ne sont JAMAIS montrés à l'utilisateur, `_FIELD_LABELS` traduit les autres ; max 20 items dédupliqués).
  - Sources : `/api/source-check` (sonde les URLs, découverte ODS/OFGL, rescue keyless), `/api/verify-source-key` (appelle la source AVEC la clé fournie, détecte le style d'auth).
  - Substance : `/api/substance-check` (le livrable est-il creux ?).
  - n8n client (proxy nécessaire : CORS empêche le navigateur d'appeler l'API n8n ; la clé transite, n'est jamais stockée) : `/api/n8n-list`, `/api/n8n-pull`, `/api/n8n-get`, `/api/n8n-update` (PUT après `sanitize_wf`), `/api/n8n-verify` (lecture seule de la dernière exécution — ne déclenche JAMAIS rien), `/api/n8n-create-credential` (crée les credentials à CLÉ API listés dans `CRED_META` — OpenAI, Anthropic, Mistral, Gemini, OpenRouter, Telegram, Notion, Airtable, SerpApi, httpHeaderAuth, httpQueryAuth ; l'OAuth ne passe jamais par là), `/api/n8n-creds` (types de credentials présents, n8n >= 2.8.0 sinon `supported:false`), `/api/deploy` (→ `deploy_to_n8n`).
  - Multi-plateforme : `/api/platform-verify` (valide POUR DE VRAI la connexion n8n/Make/Zapier), `/api/export-make` (blueprint Make natif via `build_make_native`, repli transpileur `wf_to_make_blueprint`), `/api/make-deploy` (`deploy_to_make`, API `https://{zone}.make.com/api/v2`), `/api/export-zapier` (guide de montage — Zapier n'a pas d'API de création de Zap), `/api/export-client`, `/api/cred-plan`.
- **`run_build` (lignes 3567-3756), le cœur produit** : RAG (`retrieve(ask+answers, 3)`) → détection « gros process » (`len(ask+answers) > 900` ou ≥ 5 étapes numérotées) → si gros, échelle `[SONNET, SONNET, OPUS]` d'emblée (mesuré : Flash fiable jusqu'à ~15 nœuds, au-delà il produit des squelettes une fois sur deux) → boucle générer/exécuter-sur-vraies-données/régénérer en ciblant l'erreur (`feedback` node par node avec hints par classe d'erreur), budget temps `BUILD_BUDGET_S = 150` s (porte à 60 % pour relancer un essai, escalade autorisée jusqu'à 300 s si résultat très incomplet, plafond absolu 600 s), on garde le MEILLEUR essai. Mode campagne `FLUXO_CAMPAIGN=1` : portes élargies (480/480/900 s) pour laisser la cascade complète s'exprimer. En sortie : guide d'installation via subprocess `eval/setup_guide.py`, et **auto-apprentissage** (tout-vert → `recipe_library.learn` ; imparfait → `eval/lessons_queue.jsonl`).
- **Crédits (BuildMeter, lignes 2773-2850)** : 1 crédit ≈ 0,0005 $. Variables et honnêtes : `CR_PER_1K_OUT = {FLASH: 8, SONNET: 34, OPUS: 70}` crédits/1000 jetons de sortie, entrée pondérée `CR_IN_FACTOR = 0.2`, `CR_PER_NODE_VERIF = 3` (exécution réelle d'un nœud), `CR_BASE_PLAN = 20`. `BuildMeter` écrit en temps réel dans `j["costs"]` (gen/verif/fix + flags `*_done` + modèle) — le client le lit à chaque poll et les lignes se cochent en direct. Ne pas casser la forme de `j["costs"]` : `app.html` l'affiche.
- **Règle absolue anti-invention** (dans `_MODIFY_SYS` et `_BUILD_SYS`) : toute valeur client inconnue (email, ID de document, URL, canal, seuil, horaire) reste **VIDE** — un champ vide est signalé « à renseigner », une valeur inventée envoie silencieusement au mauvais endroit (la pire erreur). Conserver cette règle dans tout nouveau prompt.
- **Jobs en mémoire** : `JOBS` est un dict process-local. Un restart du serveur perd les jobs en cours (les projets côté client vivent dans le localStorage du navigateur). Pas de persistance serveur — c'est un choix connu.

### 7.4 site/ — les pages (contexte minimal pour ne rien casser)
`index.html` (landing « Des automatisations qui marchent, prouvé »), `app.html` (LA page produit : wizard intake → plan → build avec log/coûts/aperçu temps réel → livraison/déploiement/modification), `projets.html` (Mes automatisations, localStorage), `connexion.html` + `chooser.js` (sélecteur de compte façon Google ; `config.js` contient le `GOOGLE_CLIENT_ID` réel — origine JS autorisée : `http://localhost:8800`), `credits.html`, `profil.html`, `securite.html`, `conditions.html`, `layout.js` (nav+footer partagés, RECONSTRUIT entièrement le nav ; crédits affichés depuis `localStorage.credits`, défaut 8000), `style.css` (design system sombre type PrimeUI, tokens ; piège responsive connu : le comportement de `.aside` en mobile a déjà coûté un cycle de debug), `demo.json` (workflow de démo). Le design est un clone fidèle de primeui.com (tokens et structure extraits de leur source). Style : zéro emoji, sobre.

### 7.5 Sandboxes locales
- `sandbox/.n8n/` : la base du n8n CLI utilisé par `eval/executor.py`. **La SQLite (`database.sqlite`) est la vérité-terrain des verdicts.** Corruption connue si executors parallèles ou kills sur timeout → UN executor à la fois ; reset = supprimer `database.sqlite`.
- `sandbox_server/.n8n/` : idem pour le n8n en mode serveur persistant (le remplacement du CLI, ÷10 sur le temps de vérification).
- L'exécution « micro-verify » des Code nodes côté site passe par un subprocess `node` (tmpfile + timeout 12 s, `run_code_node` ligne 1047) avec shims des globals n8n — TODO connu : vrai sandboxing isolated-vm pour la prod.

---

## 8. Pièges globaux / à ne PAS casser (checklist avant toute modif)

1. **`.env` obligatoire à la racine** avec `OPENROUTER_API_KEY=` : server.py crashe à l'import sinon. Jamais commité, chmod 600, rotation en cas de fuite.
2. **Tout endpoint LLM → `_EXPENSIVE`**, sinon budget drainable publiquement.
3. **`X-Forwarded-For` dans nginx** : sans lui la limite par IP est aveugle.
4. **`proxy_read_timeout 600s`** : les builds durent jusqu'à 10 min en cascade.
5. **Un seul executor sandbox à la fois** ; reset SQLite par suppression du fichier.
6. **`live_lock`** dans campaign.py : le VPS n8n sature sous exécutions live parallèles.
7. **Le holdout est sacré** ; tout changement moteur = re-mesure avant/après.
8. **Champs client inconnus = vides**, jamais inventés (règle des prompts système).
9. **`_INTERNAL_FIELDS` jamais exposés** à l'utilisateur (rouages n8n).
10. **Format de `recipe_library.json`** et appel `learn()` : c'est la roue de données.
11. L'API n8n refuse les propriétés inconnues ; webhook déployé par API exige `webhookId` ; ancien `http://IP:5678` mort.
12. Serveur local pour l'utilisateur = `nohup python3 site/server.py` (python3 système), PAS le serveur Claude Preview.
13. `deploy/fluxo.service` : adapter `User=` et `WorkingDirectory=` ; le WorkingDirectory doit être la racine du projet (lecture de `.env` relative).

---

## 9. Métriques actuelles (14 juillet 2026 — tableau final du programme de durcissement)

**Sandbox (78 prompts marché, campagne de durcissement, passes 1→6)** :
- **92 % global tout-vert** (record, pass 6) — progression : 64 % (pass 1) → 90 % (pass 2) → 92 %.
- Par difficulté : **simple 93 %** (37/39 au pass 2, ~93 % final), **moyen 100 %** (27/27), **complexe 75 % (9/12)** — les complexes étaient à 3/12 au pass 1.
- Builds complexes : **60-90 s / ~150 crédits sur Flash** grâce aux recettes (RAG).

**Live (exécution RÉELLE dans le n8n comptes dorés du VPS)** :
- Meilleur passage propre (pass 4bis) : **10/12 complexes exécutés en réel** (progression 0→3→4→10), 2 parfaitement propres, jusqu'à **19 nœuds à outputs réels** par workflow.
- Première preuve cliente : p68, 17 nœuds outputs réels + email d'onboarding réellement REÇU dans la boîte de test.
- 4 juges empilés en fin de campagne : sandbox → activation n8n → exécution réelle → **substance** (`eval/output_judge.py` : lit les emails réels reçus, étage 1 déterministe — motifs creux : champ vide après « : », undefined/null/NaN, `{{ }}` non résolu, [object Object] — + étage 2 sémantique Flash). Position produit : le « 100 % » atteignable = 100 % d'HONNÊTETÉ (rien de creux ne passe inaperçu).
- Frontières restantes connues : agents langchain (sub-node Chat Model), gmail get-by-id (seed d'un vrai email), params fins par service, re-passage propre post-fix concurrence.

**Coûts (mesurés, pas estimés)** :
- COGS génération : **~1-2 centimes de LLM par automatisation** (DeepSeek V4-Flash) ; all-in avec vérification et infra très probablement < 0,05-0,10 $. L'automatisation tourne ensuite dans le n8n DU CLIENT → coût runtime Fluxo = zéro.
- Cascade Flash → Sonnet → Opus : l'escalade est une queue rare → surcoût moyen quasi nul, filet de sécurité sur les prompts durs.
- Programme de durcissement complet : **~18-20 € réels** dépensés (compteur OpenRouter ~85 €, écart = crédits promo).
- Crédits produit : variables, calculés sur les jetons réels (BuildMeter) — build simple ≈ 58 cr, cas dur escaladé ≈ 275 cr, complexes ≈ 150 cr. Pricing : **Pro 29 €/mois = 8 000 crédits, dépassement 5 €/1 000 cr** (1 crédit ≈ 0,0005 $ de coût → marge 100-1000×, prix piloté par la valeur : les agences facturent 500-5 000 € le workflow).
- Anti-abus prod : `DAILY_CAP=600` builds/jour ≈ quelques dollars max même sous attaque.

Sources de ces chiffres : mémoire projet (rounds 44-48 du journal de campagne, 13-14 juillet 2026), `eval/campaign_state*.json` (`{done, spent_eur}`), résultats dans `eval/outputs/*/_exec_results.json` et `eval/campaign_results*.jsonl`. Les chiffres « historiques » de l'ONBOARDING (75 % d'échec des IA brutes, 42/50/52 % du match de modèles, holdout 28→41 %) restent valables comme benchmark de lancement mais décrivent un état antérieur du moteur.


---

## Par où commencer pour modifier…

- **Le site (pages publiques)** : `site/index.html` et `site/style.css` — statique,
  aucun build. Le pricing affiché doit rester cohérent avec `site/credits.html`
  et le modèle de crédits du serveur (`CR_PER_1K_OUT`, `CR_BASE_PLAN`).
- **Le studio (l'app)** : `site/app.html` — un seul fichier, écrans `p1`→`p6`,
  toutes les fonctions JS y sont. Toujours vérifier `node -e` la syntaxe des
  scripts inline avant de recharger.
- **Les règles de génération** : `_BUILD_SYS` dans `site/server.py`. TOUTE
  nouvelle règle doit passer la batterie (`python3 eval/selftest.py`) SANS
  régression avant d'être conservée.
- **Les prix/crédits** : `COST`/`CR_*`/`BuildMeter` dans `server.py` + les pages
  `credits.html`, `profil.html`, `index.html` (chiffres en dur à synchroniser).
- **Les tests** : `eval/selftest.py` (batterie 7 cas), `eval/campaign.py`
  (corpus complet, `--live` pour l'exécution réelle, `--workers 4`),
  `eval/output_judge.py` (substance des livrables).

## Glossaire maison

- **Sandbox** : exécution réelle des nœuds sans clé (HTTP/RSS/Code) par le
  serveur Fluxo lui-même, avant toute livraison.
- **Comptes dorés** : credentials de TEST connectés dans le n8n de test
  (`eval/golden_creds.json`) — permettent d'exécuter réellement les nœuds à
  compte (Gmail, Sheets, Slack, Gemini…).
- **Ressources dorées** : canal Slack, feuille Sheets (semée de données test),
  adresse email de test — injectées dans les sélecteurs vides au test.
- **Les 4 juges** : sandbox → validation d'activation n8n → exécution réelle →
  juge de substance (les livrables reçus ne doivent pas être creux).
- **Recette** : squelette d'un build tout-vert, mémorisé
  (`eval/recipes_learned.jsonl`) et réinjecté dans le contexte des builds
  similaires suivants (RAG).
- **Leçon** : cas d'échec versé dans `eval/lessons_queue.jsonl` ; la moulinette
  (`selftest.py --lessons`) regroupe les leçons en propositions de règles.
- **Cascade / escalade** : Flash → Flash → Sonnet → Opus ; les « gros process »
  démarrent directement sur Sonnet.
- **Seed payload** : données de test fabriquées pour le déclencheur en analysant
  les champs que le workflow référence.
- **Livraison client** : export du workflow SANS les credentials du vendeur +
  checklist de mise en service (`/api/export-client`).
