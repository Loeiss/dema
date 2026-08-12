# Fluxo / DEMA — contexte complet du projet

> Document de passation pour l'équipe. État : 12 août 2026.
>
> Ce document décrit le produit, les décisions prises, les preuves obtenues et
> la feuille de route. Il ne contient ni clés API, ni jetons OAuth, ni données
> de clients. Les nombres de qualité cités ici sont volontairement prudents.

## 1. Le problème que Fluxo veut résoudre

Créer une automatisation reste aujourd'hui un travail technique : il faut
choisir les connecteurs, comprendre les données qui passent entre les étapes,
configurer les comptes OAuth, gérer les erreurs et maintenir le workflow quand
une API change.

**Fluxo vise une expérience inverse :** une personne décrit son besoin en
langage naturel ; Fluxo pose les questions réellement nécessaires, construit
l'automatisation, la teste sur des ressources autorisées, la déploie, la
surveille et tente de la réparer si elle casse.

L'utilisateur ne doit pas avoir besoin de comprendre n8n, les expressions,
les nœuds, les identifiants techniques ou les clés d'API. Il voit ses comptes
connectés, ses automatisations, leurs exécutions, leurs coûts et leurs
résultats dans Fluxo.

Exemple de besoin :

> « Toutes les 30 minutes, récupérer les appels HubSpot terminés, mettre à
> jour une feuille Google Sheets et envoyer un récapitulatif Gmail seulement
> lorsqu'il y a un changement. »

## 2. La thèse produit

Le produit ne doit pas être vendu comme « un générateur de JSON n8n ». Un LLM
peut souvent produire un brouillon, mais un brouillon n'est pas une livraison.
La valeur de Fluxo est la boucle complète :

```text
Demande métier
  -> compréhension et questions ouvertes utiles
  -> plan indépendant des fournisseurs
  -> compilation vers des actions exactes et des comptes autorisés
  -> sandbox (lectures réelles, écritures capturées)
  -> test de bout en bout
  -> livraison / déploiement
  -> surveillance, diagnostic, réparation et re-test
```

La différenciation recherchée est donc : **« Décrivez ce que vous voulez
automatiser ; Fluxo le construit, le teste, le déploie et le maintient. »**

## 3. Pourquoi l'architecture a évolué

### 3.1 Point de départ : workflows n8n vérifiés

Le projet a d'abord construit une forte boucle n8n : génération, analyse de
structure, corrections déterministes, exécution de test et réparations. Cette
base reste utile : elle a permis de comprendre les classes d'erreurs, les
défauts de données, l'idempotence, les credentials et les exigences de
livraison.

Mais n8n a confirmé que le fait d'héberger et gérer des workflows et
credentials de clients dans notre propre instance entre dans son modèle
Enterprise / embedded. Le prix Enterprise n'est pas public. Le laisser caché
au client sans accord commercial écrit créerait un risque de licence et de
multi-tenancy.

### 3.2 Décision actuelle : runtime Fluxo direct par défaut

Les nouveaux workflows sont construits vers le runtime managé Fluxo :

- **Composio** est la voie principale pour le grand catalogue d'intégrations et
  les comptes OAuth hébergés ;
- **OOMOL** est un second adaptateur / fallback pour les connecteurs qu'il
  couvre, sans basculement silencieux d'un coffre vers l'autre ;
- **Modal** exécute les transformations de données pures, isolées et bornées ;
- **n8n** n'est plus le chemin par défaut. Il reste un fallback interne
  éventuellement activable pendant une migration, pas une dépendance produit
  à exposer aux clients.

Cette décision évite de reconstruire tout de suite les milliers de connecteurs
et un moteur de jobs complet, tout en gardant Fluxo propriétaire du planner,
des tests, de l'expérience client et du cycle de vie.

## 4. Les trois couches supplémentaires qui donnent de l'ambition au produit

Ces trois couches sont la direction stratégique au-delà d'un générateur de
workflows. Elles sont volontairement construites progressivement, avec une
frontière de sécurité avant chaque activation.

### Couche A — routeur multi-runtime

Une automatisation n'est pas obligée de s'exécuter dans le même outil du début
à la fin. Fluxo représente le besoin sous une IR (représentation intermédiaire)
en DAG, puis choisit un runtime **par étape** :

| Besoin de l'étape | Runtime privilégié |
|---|---|
| Lire ou écrire dans Gmail, HubSpot, Sheets, Slack, Notion… | action OAuth managée Composio/OOMOL, avec contrat exact |
| Agréger, filtrer, mettre en forme, calculer, faire du matching | fonction isolée Modal |
| Site sans API utilisable | navigateur certifié, seulement après autorisation |
| Cas historique / migration | n8n, seulement si autorisé côté serveur |

Le modèle ne choisit jamais le compte OAuth, la clé fournisseur ni une version
arbitraire d'action. Il exprime une opération métier ; le serveur choisit un
contrat revu, une version précise et un compte sain appartenant au bon espace.

Pourquoi : cela permet de faire mieux qu'une chaîne de nœuds fixe. Une étape
de calcul complexe peut être faite dans une fonction isolée sans demander au
client d'éditer du JavaScript dans un outil tiers.

### Couche B — cycle de vie autonome

Une automatisation doit continuer à fonctionner des mois après sa création.
Fluxo normalise donc les résultats et distingue :

- **erreur moteur** : bug de graphe, paramètre ou mapping ;
- **ressource client absente** : OAuth à reconnecter, feuille/base/canal à
  choisir ;
- **dépendance externe** : API temporairement indisponible ou rate limit ;
- **inconnu** : incident à investiguer, jamais caché.

Les lectures et les écritures n'ont pas la même politique de retry. Une
écriture ne peut être rejouée que si son contrat garantit l'idempotence ; sinon
un résultat ambigu bloque et alerte plutôt que de créer un email ou une ligne
en double.

Un worker durable conserve les graphes, versions, schedules, leases, runs et
outbox de façon chiffrée. Il peut reprendre après un redémarrage. Les demandes
de réparation moteur entrent dans une queue séparée ; une réparation doit
passer validation et re-test de bout en bout avant publication.

Pourquoi : l'auto-réparation a une valeur plus durable que la génération
initiale. Mais le système ne prétend jamais réparer une classe tant qu'un
résultat final lié au même `build_id` ne confirme pas la réussite.

### Couche C — mini-logiciels générés, mais bornés

Certaines demandes ne sont pas seulement un workflow : elles demandent un suivi
des leads, une base de décisions, un tableau de reporting ou une vue métier.
Fluxo peut maintenant générer une **projection de tableau** au-dessus d'un
workflow certifié : table typée, métriques, vue liste/barre/ligne et rôles.

La première version est intentionnellement restrictive : aucun SQL, HTML,
code serveur, URL, script ou secret n'est généré. Les lignes viennent d'une
projection déterministe `data.project_table`, sont chiffrées au repos et
isolées par workspace. Le front rend uniquement le manifeste déclaratif.

Pourquoi : cela ouvre le chemin de « petites applications métier » sans
construire d'emblée un clone de Supabase, Replit et Retool, ni laisser un LLM
exécuter du code arbitraire.

## 5. OAuth et connecteurs : ce qui est réellement en place

Le profil Fluxo propose une connexion OAuth sans montrer n8n. L'utilisateur
autorise l'application dans la fenêtre officielle du fournisseur ; les jetons
ne traversent jamais le navigateur Fluxo et ne sont pas mis dans Git.

Les coffres disponibles sont :

| Coffre | Rôle actuel |
|---|---|
| Composio Managed Auth | chemin principal pour connecter et exécuter des actions revues |
| OOMOL Hosted ProjectConnector | alternative expérimentale, utilisable seulement avec contrat exact |
| Pipedream Connect | spike / compatibilité pour les contrats explicitement certifiés |
| OAuth Fluxo natif | utile plus tard pour les intégrations à très fort volume (Google, Slack…), pas nécessaire pour couvrir le long tail aujourd'hui |

Une connexion OAuth **ne rend pas automatiquement toutes les actions
exécutables**. C'est une frontière importante : connecter Slack donne accès au
compte Slack du client, mais Fluxo n'exécute une action Slack que lorsqu'elle
a un contrat revu (effet, version, paramètres, scopes, retry, idempotence).

### Découverte à grande échelle, certification à la demande

Fluxo a synchronisé un index local de **45 770 actions candidates sur 1 178
applications**. Ce n'est pas un catalogue exécutable : c'est un index pour
permettre au planner d'identifier la bonne capacité lorsqu'un client la
demande.

Le manifeste d'exécution local contient actuellement **51 contrats revus sur
cinq applications** : HubSpot, Gmail, Google Sheets, Slack et Notion.

Le mécanisme est :

```text
demande réelle -> le planner choisit une capacité candidate précise
               -> si elle n'est pas certifiée : file de revue
               -> OAuth + fixture de test
               -> sandbox / revue effet et idempotence
               -> contrat exact promu
               -> action utilisable pour les prochains builds
```

On ne doit donc pas connecter ni tester 1 178 applications à l'avance. Une
entreprise ne connecte que les outils nécessaires à son cas ; Fluxo certifie
en priorité les opérations répétées, représentatives et réellement demandées.

## 6. Preuves techniques obtenues à ce jour

Les succès suivants sont des **acceptances pilotes** : ils prouvent une tranche
définie avec des comptes et ressources de test, pas une fiabilité générale.

1. **HubSpot → Google Sheets → Gmail**
   - lecture des appels HubSpot terminés et de leurs contacts associés ;
   - transformations JSON isolées dans Modal ;
   - upsert Google Sheets idempotent ;
   - résumé Gmail dédupliqué ;
   - test vide traité comme succès métier, puis test non vide avec ressources
     explicitement étiquetées de test.

2. **Journal Gmail → Google Sheets**
   - lecture de messages correspondant à une requête explicite ;
   - boucle bornée, normalisation et upsert par `message_id` ;
   - acceptance non vide en sandbox puis production sur ressources de test.

3. **Lectures Slack, Notion et HubSpot + transformations Modal**
   - lectures OAuth réelles sur le workspace pilote ;
   - écritures Slack capturées en sandbox tant que la recette d'écriture
     n'a pas son acceptance de production.

4. **Tableau Fluxo**
   - lecture HubSpot, projection déterministe, publication chiffrée d'un
     tableau de suivi ;
   - aucun écriture HubSpot dans ce test ;
   - le tableau affiché au navigateur ne reçoit que les colonnes déclarées.

Ces preuves montrent que la direction directe sans n8n fonctionne sur des
verticales concrètes. Elles ne permettent **pas** de dire « 97–98 % client-prêt
sur toutes les demandes ».

## 7. Sécurité et règles produit déjà appliquées

- tokens, clés, credentials et sorties métier ne vont pas dans les prompts,
  logs publics, réponses API ou Git ;
- isolation stricte par `workspace_id` pour les comptes, graphes, runs,
  projections, triggers et données chiffrées ;
- callbacks OAuth liés à la session et au workspace attendu, avec contrôle
  anti-CSRF ;
- catalogues et fichiers privés en mode `0600` ;
- crédits et budgets contrôlés côté serveur : un solde visuel local ne fait pas
  foi ;
- écritures capturées en sandbox ; production seulement avec contrat de
  livraison, destination de test et idempotence adaptée ;
- navigateur et code polyglotte restent `fail-closed` tant que leur isolation
  n'est pas prouvée ; pas de contournement CAPTCHA, ACL ou login ambigu ;
- les données de réparation historiques non prouvées et contenant des données
  potentiellement client ont été retirées de l'apprentissage automatique ; les
  nouveaux signaux sont structurels et pseudonymisés.

## 8. Ce que « le produit apprend » veut vraiment dire

Fluxo ne s'améliore pas magiquement à chaque demande. Une boucle saine est :

1. chaque build produit un identifiant et un verdict final ;
2. l'erreur est classée (moteur, client, externe, inconnue) ;
3. un détecteur et un correcteur sont ajoutés uniquement lorsqu'une classe est
   comprise ;
4. la correction est re-testée sur le cas et sur des régressions ;
5. un `repair_outcome` confirme ou infirme la classe ;
6. les statistiques servent ensuite à router et prioriser les réparations.

Une simple répétition de la même erreur ne constitue pas un apprentissage. La
règle est : **chaque échec client doit pouvoir devenir une classe fermée —
détecteur, correcteur, test — mais jamais une fonctionnalité inventée « au cas
où ».**

Les LLM restent utiles pour comprendre un cas, proposer un plan ou une
réparation ciblée. Les règles déterministes, les contrats de provider et les
tests protègent ensuite ce résultat de la variabilité du modèle.

## 9. État des métriques et honnêteté scientifique

L'ancienne campagne de 110 cas a atteint environ **80 % de workflows propres
statiquement** : 92,3 % simples, 77,5 % moyens, 50 % complexes. Cela évalue
une ancienne pile et un oracle de structure ; cela ne prouve pas un succès
métier de bout en bout.

Le seuil produit visé est 97–98 % de livraisons client-prêtes sur une surface
clairement définie. Il reste donc à construire la preuve suivante :

1. corpus de développement stratifié avec fixtures et contrats métier
   explicites ;
2. trois répétitions par cas pour exposer la variance des modèles ;
3. résultats `build_id` + causes + outcomes de réparation ;
4. seulement après stabilisation, holdout réellement caché, gelé et indépendant ;
5. aucune revendication marketing avant le holdout.

Pour une borne basse de Wilson à 95 % au-dessus de 97 %, il faut au minimum
125 cas unseen réussis, avec zéro défaut grave. Un 30/30 est encourageant mais
ne suffit jamais à prouver 97–98 %.

## 10. Ce qui est fermé volontairement aujourd'hui

Ces limites ne sont pas des régressions ; elles évitent de livrer une promesse
fausse ou dangereuse.

- toutes les 45 770 actions candidates ne sont pas actives ;
- les écritures Slack/Notion qui n'ont pas de preuve réelle restent capturées ;
- le runtime de code polyglotte attend une isolation Modal déployée et
  certifiée ;
- le navigateur attend une certification site par site, un consentement et une
  politique d'accès claire ;
- HubSpot événementiel reste fermé tant qu'un coffre de clé développeur client
  n'est pas audité ;
- une automatisation multi-étapes ne devient active que si chaque étape a un
  runtime, un compte, un contrat et une politique de livraison valides ;
- le fallback n8n reste désactivé par défaut.

## 11. Feuille de route, dans l'ordre

### Prochaines étapes : renforcer le moteur direct

1. Certifier progressivement 10–20 actions à très forte valeur sur les cinq
   premières applications, d'abord les lectures puis les écritures idempotentes
   avec destinations de test.
2. Faire sélectionner ces candidates par des workflows réels, et traiter la
   file de certification au lieu de certifier arbitrairement le catalogue.
3. Ajouter les primitives de runtime encore nécessaires selon les cas :
   pagination, webhooks publics, attente, agrégation, sous-workflows,
   filtres/conditions/foreach bornés.
4. Compléter les déclencheurs Gmail, Slack, Notion et Sheets ; ne brancher
   HubSpot événementiel qu'avec son secret développeur dans un coffre serveur
   audité.
5. Faire tourner de vrais workflows directs via le worker durable et observer
   leur cycle de vie complet (pause, reconnect, reprise après crash,
   réparation, re-déploiement).

### Ensuite : élargir sans diluer la qualité

6. Ajouter une deuxième verticale clairement différente, par exemple
   Notion/Slack ou un reporting multi-source ; puis une troisième.
7. Améliorer le tableau généré avec les besoins réellement observés (filtres,
   recherche, pagination, vues), sans ouvrir du code généré arbitraire.
8. Déployer le runtime de calcul isolé seulement pour les quelques cas qui
   nécessitent réellement un calcul supérieur à une transformation JSON. Les
   langages sont choisis par mesure : Python/TS d'abord, Rust/Go/C++ seulement
   si un gain de calcul le justifie.
9. Ajouter le navigateur uniquement aux cas autorisés où API, HTTP et scraper
   spécialisé ne suffisent pas. Il reste le dernier recours.

### Enfin : mesurer et rendre vendable

10. Rejouer le corpus développement avec contrats métier et fixtures réelles.
11. Fermer les classes d'erreurs les plus fréquentes, en particulier schéma /
    activation, dataflow, idempotence et ressources client manquantes.
12. Constituer le holdout caché externe, exécuter le protocole complet, puis
    annoncer uniquement le taux qui est effectivement prouvé.

## 12. Coûts à garder en tête

Les montants changent ; `docs/COSTS_AND_HYBRID_ARCHITECTURE_2026-08-12.md`
reste le document de budget vivant avec les liens officiels.

Ordre de grandeur actuel :

| Phase | Coût fixe hors LLM/API métier | Notes |
|---|---:|---|
| Développement local | 0 $ | Composio Free, crédits Modal inclus et outils gratuits |
| Pilote de 5 entreprises | 0–65 $ / mois | paiements seulement lorsque les free tiers ne suffisent plus |
| 20 entreprises | 64–143 $ / mois + hébergement | dépend de Composio, base, worker et observabilité |

OpenRouter est à l'usage. Pour le stade actuel, conserver un solde de 75–100 $
au total est une marge saine ; ne pas financer une campagne géante avant que
l'oracle client-prêt soit crédible. Cible de coût LLM : environ 0,02–0,15 $
pour un build simple, 0,10–0,60 $ pour un moyen, 0,40–3 $ pour un difficile.

Le coût Composio dépend surtout des tool calls et du nombre d'utilisateurs
externes. n8n Enterprise n'est pas inclus : son prix n'est pas public et n'est
pas requis pour le chemin direct Fluxo.

## 13. Fichiers de référence dans le dépôt

- [Architecture et budget](COSTS_AND_HYBRID_ARCHITECTURE_2026-08-12.md)
- [OAuth managé et acceptances de verticales](MANAGED_OAUTH_PROVIDERS.md)
- [Sélection/certification à la demande](ACTION_CANDIDATE_PLANNER.md)
- [Synchronisation de l'index candidat](ACTION_CATALOG_SYNC.md)
- [Cycle de vie et réparation](LIFECYCLE_ENGINE.md)
- [Mini-logiciels / tableaux](MINI_SOFTWARE.md)
- [Règles du holdout caché](HIDDEN_HOLDOUT.md)

## Conclusion

Fluxo possède désormais une base crédible de **plateforme d'ingénierie
d'automatisation gérée**, et non seulement un générateur de workflows : OAuth
embarqué, runtime direct, contrats d'actions, tests sandbox, worker durable,
réparation structurée et premières projections métier.

La priorité n'est pas d'ajouter mille features. C'est de répéter la boucle sur
des cas réels : sélectionner, certifier, exécuter, mesurer, corriger et rejouer
— jusqu'à obtenir une preuve solide par famille avant d'élargir la surface.
