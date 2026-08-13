# Validation du moteur managé — 13 août 2026

## Résultat vérifié

- Le corpus de développement comporte 30 demandes : 10 cœur, 10 longue traîne et
  10 compositions.
- Les 10 demandes cœur compilent désormais toutes vers l'IR Fluxo, sans n8n.
- Les 10 verticales cœur passent le banc réel en mode sandbox : les lectures sont
  réellement exécutées sur les comptes du workspace et les écritures sont capturées.
- Le dernier passage du benchmark de planification a coûté 0,005605 USD selon les
  données d'usage du fournisseur.
- La suite locale compte 667 tests réussis.

Ces résultats prouvent le fonctionnement du noyau revu. Ils ne constituent pas
encore une mesure de généralisation à 97–98 %, car ce corpus est un corpus de
développement connu et non un holdout caché.

## Classes fermées dans ce lot

1. Les cinq anciennes familles cœur ont été complétées par cinq recettes
   déterministes : brouillons Gmail, résumé des deals HubSpot, base Notion,
   fils Slack et qualité Google Sheets.
2. Les identifiants techniques Google Sheets ne sont plus demandés au client dans
   les verticales HubSpot et Gmail : Fluxo recherche le classeur par son nom via
   Google Drive, conserve l'identifiant seulement pendant l'exécution et refuse
   l'écriture si la ressource n'est pas trouvée.
3. Les bases Notion et canaux Slack sont résolus de la même manière à partir de
   noms humains. Aucun identifiant fournisseur n'est demandé au planner.
4. Les boucles `foreach` peuvent sélectionner un champ borné de chaque élément,
   ce qui permet d'enchaîner proprement une lecture et une action par objet.
5. Le lot Gmail est borné à cinq fils par exécution pour respecter la limite
   d'entrée du runtime isolé ; les passages suivants pourront utiliser la
   pagination plutôt que charger un compte entier en mémoire.
6. Le rejeu d'une écriture ambiguë est couvert par un test durable : un nouveau
   worker et un nouveau ledger ne recréent pas le même brouillon Gmail.

## Dates et maintenance

Les dates relatives ne sont pas codées en dur. Le planner produit des références
`$time` (`current_year`, `today`, `now_iso`, débuts de période et fenêtres
relatives), résolues une seule fois à l'heure réelle du run. La politique
temporelle refuse un millésime fixe absent de la demande. Une automatisation créée
en 2025 ne doit donc pas créer une colonne « 2025 » en 2026 lorsque l'utilisateur
a demandé l'année courante.

Le worker managé conserve les briques de cycle de vie : lease durable, reprise
après interruption, idempotence/outbox, classification moteur/client/dépendance
externe, backoff et dispatch de récupération. Une coupure Wi-Fi est donc classée
comme dépendance externe et n'est jamais comptée comme une réussite du moteur.

## Limite honnête sur les certifications longue traîne

Le benchmark a sélectionné des lectures Airtable, GitHub, Dropbox, Stripe, Asana,
Salesforce, QuickBooks et Gmail Attachment. Elles ne peuvent pas toutes être
promues automatiquement aujourd'hui :

- `AIRTABLE_LIST_RECORDS` exige une base et une table ; le compte connecté n'en
  contient aucune ;
- `GITHUB_LIST_REPOSITORY_ISSUES` exige un dépôt ; le compte connecté n'en expose
  aucun ;
- Dropbox, Stripe, Asana, Salesforce et QuickBooks ne sont pas tous connectés ;
- Gmail Attachment exige l'identifiant d'une pièce jointe réelle.

Fluxo a bien validé en lecture réelle et sans persister les données les actions
de découverte sûres déjà disponibles (Airtable bases, GitHub dépôts, Linear
équipes/issues et Google Drive fichiers/dossiers). Une réponse vide prouve
l'authentification, le transport et le contrat, mais pas une sémantique métier
sur une ressource inexistante. Le moteur reste donc fail-closed au lieu d'inventer
un identifiant ou d'annoncer une fausse certification.

## Prochaine mesure

Créer un nouveau corpus de validation caché et indépendant, puis exécuter les
verticales sur des ressources jetables autorisant les écritures réelles. Les
critères doivent compter tout timeout ou état inconnu comme un échec et vérifier
les invariants métier, les branches, l'absence de doublons et la reprise après
crash. C'est seulement ce banc qui permettra d'estimer un taux client-prêt.
