# FLUXO — Brief complet (état au 16/07/2026)

Document autoportant : contexte, architecture, tout ce qui a été construit, la saga des
15 builds avec causes racines, le diagnostic de fond, l'état actuel honnête, et les
questions ouvertes. Destiné à être transmis tel quel à un tiers (humain ou IA) pour un
regard extérieur, sans accès à la conversation d'origine.

---

## 1. Le produit et le contexte

**Fluxo** est un générateur d'automatisations n8n avec une promesse différenciante :
livrer des workflows **vérifiés-fonctionnels**, pas des JSON à déboguer. Fondé par
Loeis Maire (18 ans, non-développeur, produit/vision) et Léo Defendi (site/UI).
Objectif business : financer le développement par des services d'automatisation
(freelance : gap mesuré 15-300 € pour du « workflow vérifié » sur ComeUp/Malt),
produit finalisé visé fin d'été 2026.

**Stack** : serveur Python (`site/server.py`, ~5 200 lignes, sans framework) + front
HTML/JS (`site/app.html`). Génération par cascade de modèles via OpenRouter :
DeepSeek Flash → Claude Sonnet → Claude Opus (escalade sur échec, budget interactif
150 s). Déployé sur un VPS Hostinger (systemd + nginx + basic auth) :
https://fluxo.72-60-88-134.sslip.io. Une instance n8n « dorée »
(https://n8n.72-60-88-134.sslip.io) sert de banc d'exécution réelle, avec ~13 comptes
de services réels connectés (Gmail, Sheets, Drive, HubSpot, Gemini…).

**Le principe cœur** : le modèle génère, mais la confiance vient d'un empilement de
couches déterministes + exécution réelle. « Le déterministe a le dernier mot. »

## 2. Le pipeline de livraison (l'architecture)

Chaque build traverse, dans l'ordre :

1. **Squelette** (`eval/skeleton_lib.py`) : si la demande matche une intention connue,
   un graphe prouvé-vert est injecté dans le prompt (« garde la structure, change les
   valeurs métier »). Auto-promotion : tout build réellement tout-vert devient un
   squelette (dédup par signature structurelle).
2. **RAG** (`eval/recipe_library.py`) : 3 recettes similaires injectées en exemples
   (9 145 templates n8n + ~118 recettes apprises). **Gates d'entrée ET de sortie** :
   une recette au squelette toxique n'est jamais servie, un build à défaut haut
   n'apprend jamais (le RAG a été décontaminé : 7 recettes « gold » portaient
   exactement les bugs que les builds recopiaient — le RAG enseignait le bug).
3. **Blocs Code prouvés** (`eval/code_blocks.py`) : pour les formes de nœud Code qui
   causaient 58 % des échecs mesurés (agrégation, union multi-source, parse IA,
   stockage idempotent), le code correct-par-construction est injecté au prompt ET
   renvoyé en feedback ciblé quand un défaut correspondant bloque.
4. **Génération** (cascade) puis **réparations déterministes** (~17 fonctions `_fix_*`,
   toutes idempotentes — voir §3).
5. **Vérification sandbox** : chaque nœud exécuté sur vraies données, réparation
   ciblée nœud par nœud, remplissage des configs incomplètes.
6. **Barrière d'exécution RÉELLE** : déployé et exécuté sur le n8n doré. Preuve
   d'idempotence par SECONDE exécution (le create de stockage doit être sauté).
7. **Verrous statiques** (`eval/prod_lint.py` + `eval/dataflow_lint.py`) : ~12 classes
   de défauts, tout défaut « haut » bloque la livraison tout-vert.
8. **Auto-guérison** : sur échec, les réparations déterministes sont ré-appliquées et
   re-testées en réel AVANT toute régénération.
9. **Livraison** : le reheal complet s'applique au candidat FINAL quel que soit le
   chemin (même un build jamais tout-vert, livré flaggé honnêtement, reçoit les
   réparations). Idem au **déploiement** (l'artefact vient du navigateur et peut être
   périmé) et à la **modification**.
10. **Auto-diagnostic** (`eval/coverage.py`) : après chaque build imparfait, toutes les
    leçons (~254) sont re-clusterisées et croisées avec la couverture ; le rapport
    (`data/coverage_report.md`) désigne la lacune la plus coûteuse. C'est ce diagnostic
    qui a guidé les derniers chantiers (param_vide → catalogue → …).

## 3. L'arsenal déterministe (détecteurs + réparations)

Discipline non négociée : **zéro faux positif** — chaque détecteur/réparation est
validé contre un corpus de ~110 workflows prouvés-verts avant d'entrer, et durci
jusqu'à 0 signalement erroné. Réparations toutes **idempotentes** (ré-application = 0).

Classes couvertes (détection D / réparation R) :
- **Structure** : noms/ids dupliqués, auto-boucles, refs `$('X')` fantômes (D) ;
  dédoublonnage + suppression d'auto-boucles + recâblage des orphelins par leur
  référence (R, `fix_structural_dedup`). Les refs dans les commentaires JS sont
  ignorées (faux positif évité).
- **Idempotence** : create de Sheet/dossier non gardé dans un workflow récurrent (D,
  critère par-nœud : gardé ssi un IF le précède directement) ; construction complète
  du motif trouver-ou-créer depuis un simple create (R, `fix_idempotent_storage`,
  prouvé sur 2 runs réels).
- **Recherche idempotente malformée** : le nœud « Trouver » qui CRÉE (folder,
  createFromText, upload) → converti en vraie recherche fileFolder par nom (R).
- **Lecture déguisée** : « Lire X » qui crée un spreadsheet (dédup morte) → converti
  en vraie lecture alimentée par une recherche par nom (R, `fix_read_masquerade`).
- **Flux de données** (`dataflow_lint.py`, moteur de propagation des clés de sortie
  nœud par nœud, invariant « connu = complet », abstention au moindre doute) :
  clés testées jamais produites en amont (branches mortes) ; agrégats déclarés
  vides/0 jamais calculés ; paramètres critiques (sheetName, documentId, email,
  canal) lisant une clé jamais produite (D).
- **Agrégateur au fallback halluciné** : `$('Précédent')` etc. → le code du nœud est
  REMPLACÉ par le bloc d'agrégation prouvé si son contrat de sortie est couvert
  (R, `swap_broken_aggregator`).
- **Mode/méthode Code** : `$input.item` en mode tous-les-items (et l'inverse) —
  invalide dans tous les cas, 0 FP par construction (D+R, `fix_input_item_mode`).
- Plus : merge chooseBranch/combine recombinant, append Sheets defineBelow→autoMap,
  sheetName littéralement vide, parse Gemini sans `content.parts[0].text`, lecture
  après un envoi, retry HTTP manquant, credential frère manquant, placeholders,
  nœud inventé (catalogue réel des ~1000 nœuds n8n) vs nœud réel non installé
  (« installez le nœud X », non-régénérable, livraison honnête).

## 4. La saga des 15 builds (le même workflow CRM, l'histoire empirique)

Demande : « Chaque jour 8h30 : lire les contacts HubSpot, filtrer >7j sans contact,
dédupliquer contre un Sheet de relances (<30j), scorer par IA Gemini, rédiger des
brouillons pour les chauds, envoyer un récap email, journaliser dans le Sheet. »

| Build | Défaut principal | Cause racine | Devenu |
|---|---|---|---|
| #4 | « Lire Sheet » = create ; agrégateur teste des champs inexistants (récap toujours 0) | RAG empoisonné (recettes « gold » portant ce motif) + réécriture totale | détecteurs dataflow + décontamination RAG |
| #5 | recherche idem = création de dossier → id de dossier utilisé comme id de Sheet (« Bad request ») ; agrégateur VIDÉ (compteurs hardcodés 0) | le modèle « répare » en vidant ; motif posé cassé | `fix_malformed_idem_search` + `dead_aggregates` |
| #7 | « Trouver feuille » = createFromText ; réf `$('Précédent')` hallucinée | variante n°2 du même motif cassé ; tic n°1 du fallback | détecteur Drive nom-vs-op |
| #8 | placeholder `$('NomDuNoeudPrecedent')` jamais rempli + 3 défauts idempotence | tic n°2 ; réécriture totale | verrou structurel (comments ignorés) |
| #9 | idem #8, redéployé | l'artefact du navigateur, pipeline contourné | reheal à la livraison (« dernier mot ») |
| #10 | createFromText again + « Lire »=create à opération omise ; **agrégateur correct pour la 1ère fois** (bloc) | trous de détection (op. par défaut, garde globale) | garde par-nœud + op par défaut + réparation createFromText |
| #11 | motif trouver-ou-créer CORRECT (réparé) ; restait « Lire »=create | — | `fix_read_masquerade` → **prouvé vert ×2 en réel** |
| #12 | motif émis EN DOUBLE (mêmes noms) → auto-boucle + nœud orphelin | réécriture totale | `fix_structural_dedup` → **vert ×2** |
| #13 | UN défaut : `$('HTTP Request')` halluciné (tic n°4) | le tic, encore | `swap_broken_aggregator` → **vert ×2** |
| #14 | UN défaut : `$input.item` en mode tous-les-items (crash au nœud récap) | tic inédit | `fix_input_item_mode` → **vert ×2** |
| #15 | = #14 redéployé depuis le navigateur (10 min APRÈS le fix) | le endpoint deploy n'appliquait pas les réparations | reheal dans `deploy_to_n8n` + workflow live réparé en place |

**Trajectoire** : 4-6 défauts/build → 1 défaut/build, et tout ce qui est réparé reste
réparé. Trois builds consécutifs prouvés verts ×2 en exécution réelle après réparation
automatique.

## 5. Le diagnostic de fond (pourquoi ça semblait infini)

1. **La loterie de la réécriture totale.** À chaque échec, la boucle demandait au
   modèle de régénérer ~700 lignes de JSON. Chaque régénération = nouveau tirage :
   même à 98 % de justesse par nœud, sur 23 nœuds à références croisées, presque
   chaque tirage contient un défaut, à un endroit aléatoire. C'est LA cause de
   « ça casse toujours quelque part ». Le correctif de principe : **patcher le nœud
   fautif, ne jamais rejouer le reste** — appliqué en déterministe (blocs,
   réparations) ; c'est aussi ce qui explique pourquoi une analyse humaine/IA-forte
   converge là où la génération ne converge pas (analyser un artefact ≫ plus facile
   que synthétiser à l'aveugle).
2. **Le RAG enseignait le bug.** Les exemples « vérifiés » servis au modèle
   contenaient les motifs cassés qu'il recopiait fidèlement. Décontaminé + gates.
3. **Les tics du modèle de génération.** Reproductibles à travers Flash ET Sonnet :
   fallback halluciné vers un nœud inexistant (4×), reconstruction systématiquement
   cassée du nœud de recherche du motif trouver-ou-créer (3 variantes), mismatch
   mode/méthode. Chaque tic est devenu une réparation permanente.
4. **Les chemins de contournement.** Un build jamais tout-vert sautait les verrous ;
   l'artefact du navigateur pouvait être redéployé périmé. Les deux sont fermés :
   le reheal s'applique au dernier mot de TOUS les chemins (livraison, déploiement,
   modification).

## 6. État actuel, honnête

**Acquis** : la classe dominante (58 % des échecs mesurés) est couverte à la source
et au verrou ; le RAG est propre et gardé ; l'auto-diagnostic tourne seul ; les
builds #11-#14 réparés tournent verts ×2 sur infrastructure réelle ; le workflow CRM
live de l'utilisateur est réparé et fonctionnel.

**Limites réelles** :
- La génération reste une loterie sur ce qu'elle réécrit : chaque build peut apporter
  UN tic inédit (le coût est borné : il devient une réparation permanente, mais
  l'utilisateur voit encore « ça s'arrête quelque part » à la première occurrence).
- La régénération LLM complète existe toujours comme fallback quand aucun patch
  déterministe ne s'applique — c'est là que la loterie subsiste.
- Le mode « modification par message » d'un workflow importé est faible (relevé en
  réunion).
- 2FA/OAuth/gestion des crédits/limites de conso : à l'état de chantier (réunion).

**Chantier de fond recommandé (pas encore fait)** : remplacer la régénération complète
par un mode patch systématique — quand les défauts sont localisés sur des nœuds
nommés, ne régénérer QUE ces nœuds (micro-appels), le reste bit-identique. La
machinerie existe partiellement (`_fill_config_gaps`, blocs, swap). C'est la
généralisation du principe qui a fait converger #13/#14.

## 7. Question légale n8n (licence)

n8n est sous **Sustainable Use License** (fair-code, PAS open source). Ce qui compte
pour Fluxo :
- **Autorisé sans licence commerciale** : usage interne ; consulting/services payants
  autour de n8n (construire des workflows pour des clients est explicitement permis) ;
  distribuer des **JSON de workflows** (ce sont les données de l'utilisateur, pas le
  logiciel n8n).
- **Interdit sans accord commercial** : white-labeler/embarquer n8n dans un produit
  payant ; **héberger n8n pour des tiers** (offrir l'exécution des workflows de
  clients sur SES instances = « hosted/managed service ») ; gérer les credentials de
  clients sur une instance qu'on opère pour eux.
- **Implication directe** : le modèle actuel (générer + vérifier sur l'instance dorée
  interne + livrer le JSON + déployer dans le n8n DU CLIENT) est dans les clous.
  Le jour où Fluxo héberge les workflows des clients (offre « managed »), il faut
  l'accord n8n Embed (payant). La vérification interne sur l'instance dorée est un
  usage interne légitime. En cas de doute sur un cas précis : license@n8n.io.

## 8. Points de la réunion du 16/07 (Loeis × Léo) — backlog produit

UI : menu déroulant pour les étapes (pages trop longues), retirer le bouton
« vérifier/réparer » (redondant/confus), animation de chargement pendant la création,
saisie de la clé API AVANT la création + déplacée dans le profil utilisateur (pas en
clair sur la page de déploiement), scanner les credentials n8n existants avant le
build. Produit : couper Zapier/Make temporairement (prioriser n8n), OAuth popup, 2FA,
plafond de crédits (100 offerts, blocage au plafond), suivi financier automatisé.
Infra : VPS actuel, GPU envisagé plus tard pour modèles open source. Échéance :
produit finalisé fin d'été ; session de transfert de connaissances à Léo.

## 9. Questions ouvertes pour un regard extérieur

1. Architecture : faut-il pousser jusqu'au « patch-only » (jamais de régénération
   complète) ? Quels risques de dérive d'un artefact patché N fois ?
2. Génération : un modèle spécialisé/fine-tuné sur les JSON n8n (ou du
   constrained-decoding sur le schéma n8n) éliminerait-il la loterie mieux que
   l'empilement de réparations ?
3. Le banc d'essai : la barrière « verte ×2 » prouve l'exécution, pas la justesse
   métier (un récap peut être vide-mais-vert). Jusqu'où pousser la vérification de
   SUBSTANCE sans coût LLM prohibitif ?
4. Stratégie : la valeur défendable est-elle le générateur (loterie résiduelle) ou le
   HARNAIS de vérification/réparation lui-même (vendable comme CI/CD de workflows,
   indépendant du générateur) ?
5. Licence : valider le montage exact (instance dorée interne + déploiement chez le
   client) auprès de license@n8n.io avant tout lancement payant.

## 10. Pointeurs

- Repo : github.com/Leo478930/DEMA-Studio-V2 (branche main ; l'historique des commits
  de juillet 2026 raconte chaque correctif en détail).
- Modules clés : `site/server.py` (pipeline), `eval/prod_lint.py` (verrous),
  `eval/dataflow_lint.py` (flux de données), `eval/idem_fix.py` (réparations),
  `eval/code_blocks.py` (blocs prouvés + swap), `eval/recipe_library.py` (RAG gardé),
  `eval/skeleton_lib.py` (squelettes), `eval/coverage.py` (auto-diagnostic),
  `eval/live_verify.py` (exécution réelle).
- Données : `eval/lessons_queue.jsonl` (254 leçons), `eval/recipes_learned.jsonl`
  (118 propres), `eval/recipes_quarantine.jsonl` (7 toxiques), `data/skeletons.jsonl`,
  `data/coverage_report.md`.
- Prod : VPS 72.60.88.134 (`/opt/fluxo`, service `fluxo`), n8n doré sur le même hôte.
  Aucun secret dans ce document ni dans le repo.
