

# Propositions du 2026-07-13 21:00 (28 cas en file)
## Champs requis vides sur nœuds d'API/service (adresse à interroger, document, modèle IA, etc.)
**Cause :** le générateur pose un nœud (HubSpot, Google Sheets, OpenAI, Drive…) sans jamais remplir ses paramètres obligatoires (URL/ID de ressource, document cible, modèle, etc.), alors que ces valeurs sont soit connues du prompt soit dérivables d'un nœud amont.
**Règle proposée :** Avant de finaliser un nœud, vérifier que 100% de ses champs marqués « requis » sont renseignés avec une valeur littérale ou une expression référençant un nœud amont — jamais laissés vides ; si l'information manque dans la demande, la déduire du contexte (ex. nom du document/sheet cité dans le prompt) plutôt que de laisser le champ vide.

## Nœuds « Code » ou logique métier laissés vides
**Cause :** des nœuds Function/Code sont insérés comme placeholders (parsing de work order, préparation de consultation, log d'email envoyé) sans jamais écrire le code correspondant à la logique demandée.
**Règle proposée :** Interdire de générer un nœud Code/Function sans corps de fonction complet et fonctionnel couvrant explicitement la transformation décrite dans la demande ; si la logique n'est pas encore déterminée, préférer un nœud natif (Set, Filter, IF) plutôt qu'un Code vide.

## Emails générés sans sujet/corps
**Cause :** les nœuds d'envoi ou de marquage d'email (Gmail « marquer comme lu/traité », envoi de confirmation) sont créés sans mapper le contenu dynamique depuis les données amont, produisant un email vide.
**Règle proposée :** Tout nœud email doit avoir son sujet et son corps explicitement composés à partir des champs des nœuds précédents (expéditeur, données extraites, etc.) — jamais laissés en valeur par défaut ou vides.

## Appel HTTP brut vers une API disposant d'un nœud natif n8n
**Cause :** le générateur utilise un nœud HTTP Request générique vers des API Google (googleapis.com) ou autres alors qu'un nœud dédié avec gestion OAuth existe dans n8n.
**Règle proposée :** Pour toute intégration disposant d'un nœud natif n8n (Google Sheets, Drive, Gmail, Docs…), interdire le HTTP Request brut et imposer l'usage du nœud dédié avec credentials OAuth appropriés.

## Échecs d'authentification / requêtes vers API externes (HTTP 401, 404, HTTP 0)
**Cause :** credentials manquants/invalides, URLs mal construites (IDs de collection/ressource vides menant à des routes du type `/collections//items`), ou nœuds HTTP appelés sans configuration de base URL/auth testée.
**Règle proposée :** Avant de connecter un nœud HTTP/API externe, vérifier que (a) les credentials sont assignés et valides, (b) aucune variable d'URL n'est vide (contrôle déterministe : rejeter toute URL générée contenant `//` consécutifs hors protocole ou des segments vides) — sinon, insérer un nœud de récupération d'ID amont avant l'appel.

## Récupération de données amont retournant un tableau vide propagé sans contrôle
**Cause :** un nœud censé alimenter la suite du workflow (ex. récupération de commandes) échoue silencieusement ou retourne vide, et les nœuds suivants (pagination, dédoublonnage) héritent de ce vide sans détection ni retry.
**Règle proposée :** Après tout nœud de récupération de données en masse, insérer une vérification explicite (IF/Filter) sur la non-vacuité du résultat avant de poursuivre le pipeline, avec branche d'erreur/log si le tableau est vide.

## Champs de sélection (dropdown/select) non résolus dans les nœuds d'interface (Slack, boutons…)
**Cause :** les nœuds nécessitant un choix parmi une liste dynamique (canal Slack, select d'options) sont générés sans valeur choisie ni expression pour la résoudre.
**Règle proposée :** Pour tout champ de type sélection/liste, soit fixer une valeur explicite cohérente avec la demande (ex. nom du canal Slack mentionné), soit la lier par expression à une donnée amont — jamais laisser le sélecteur non résolu.


# Propositions du 2026-07-14 10:58 (58 cas en file)
# Analyse des échecs récurrents — Générateur de workflows n8n

## Classe 1 : Champs requis laissés vides
**Cause** : Le générateur crée la structure du nœud (type, position, connexions) mais omet de renseigner les paramètres obligatoires de l'API/service (driveId, documentId, modèle IA, inputDataFieldName, destinataire, select Slack…). n8n bloque alors l'exécution.

**Règle proposée** : *Avant de finaliser un nœud, vérifier par rapport au schéma de l'intégration que tous les champs marqués « required » sont remplis avec une valeur réelle ou une expression valide issue des nœuds amont — jamais laisser un champ vide ou un placeholder générique. Si une valeur ne peut être connue qu'au déploiement (ID de sheet, de drive, de board…), la signaler explicitement comme paramètre à configurer, pas comme un champ silencieusement vide.*

## Classe 2 : Contenu dynamique non composé (sujet/corps email vides)
**Cause** : Les nœuds d'envoi (Gmail, notifications) sont posés avec des champs `subject`/`body` vides au lieu d'être générés à partir des données des nœuds précédents.

**Règle proposée** : *Pour tout nœud d'envoi de message (email, Slack, SMS, Telegram), construire systématiquement le sujet et le corps via des expressions référençant les données produites en amont — ne jamais laisser ces champs vides ou statiques par défaut.*

## Classe 3 : Nœuds Code laissés vides ou incomplets
**Cause** : Des nœuds "Code"/"Function" censés porter la logique métier (mapping, parsing, calculs, routage) sont créés sans corps de script.

**Règle proposée** : *Chaque nœud Code doit contenir une implémentation JavaScript complète et fonctionnelle correspondant à sa description ; interdiction de générer un nœud Code vide ou avec un simple commentaire placeholder.*

## Classe 4 : Conditions IF absentes ou non calculées
**Cause** : Les nœuds IF/Switch censés router le flux (doublon détecté, lead froid, alerte RH…) n'ont pas de condition réelle, ou dépendent d'un booléen jamais calculé en amont.

**Règle proposée** : *Pour chaque nœud conditionnel, écrire une expression booléenne explicite basée sur des champs réellement présents dans les données amont ; si la condition nécessite un calcul, l'implémenter dans un nœud Code juste avant plutôt que de laisser l'IF vide.*

## Classe 5 : Perte de données lors de la fusion de branches multiples
**Cause** : Un nœud recevant plusieurs branches en entrée (Merge, agrégation finale) ne lit qu'une seule source via `$input.first()` au lieu de traiter toutes les entrées avec `$input.all()`.

**Règle proposée** : *Dès qu'un nœud a plusieurs connexions entrantes, son code doit itérer sur `$input.all()` (ou équivalent Merge configuré explicitement) afin de traiter toutes les branches, jamais une seule implicitement.*

## Classe 6 : Nœuds/champs produisant 0 élément (pipeline cassé en silence)
**Cause** : Des nœuds intermédiaires (préparation, agrégation) renvoient un tableau vide car ils dépendent d'un nœud amont défaillant (Code vide, condition absente, erreur HTTP) — effet domino des classes 1 à 4.

**Règle proposée** : *Après génération, simuler mentalement le flux de données nœud par nœud et vérifier qu'aucun nœud ne peut structurellement renvoyer 0 élément à cause d'un nœud amont incomplet ; corriger la cause racine plutôt que le symptôme.*

## Classe 7 : Appels HTTP/API non résolus ou mal ciblés (HTTP 0, 403, 404)
**Cause** : Requêtes vers des services externes (Notion, Airtable, DSers, sites scrapés, API météo) échouant faute d'URL/endpoint correct, d'authentification, ou parce que la cible bloque le scraping — souvent combiné à des champs de requête vides (« adresse à interroger »).

**Règle proposée** : *Pour tout nœud HTTP Request ou nœud d'intégration propriétaire, vérifier que l'URL/endpoint est complet et correspond à la documentation officielle de l'API visée, que l'authentification est référencée, et qu'aucun paramètre d'adresse/requête n'est vide ; pour le scraping de sites tiers, prévoir des en-têtes (User-Agent) réalistes et signaler le risque de blocage (403) plutôt que de générer un nœud voué à échouer silencieusement.*


# Propositions du 2026-07-14 16:50 (119 cas en file)
## Classe : Nœuds de configuration laissés vides ou non résolus (paramètres cibles)
**Cause** : Les nœuds nécessitant un identifiant concret (spreadsheetId, documentId, databaseId, sheet name, destinataire) sont générés avec ces champs vides ou en placeholder, alors que n8n refuse d'exécuter/activer un nœud incomplet.
**Règle proposée** : « Pour tout nœud référençant une ressource externe (Sheet, Doc, Notion DB, canal de notification), soit résoudre dynamiquement l'ID via un nœud précédent, soit exiger explicitement sa valeur auprès de l'utilisateur avant génération — jamais laisser un champ requis vide ou avec un ID fictif. Si la ressource n'existe pas encore, ajouter une étape de création (`operation: create`) qui produit l'ID et le propage aux nœuds suivants. »

## Classe : Références à des données produites plus tôt dans le workflow non branchées correctement
**Cause** : Des nœuds en aval (KYC, réservation, journalisation) attendent des champs (`sendTo`, `from`, `name`, `message`, `dossierKYCId`) qui ne sont jamais peuplés car le mapping depuis le nœud producteur est manquant ou mal référencé.
**Règle proposée** : « Après génération, vérifier pour chaque champ requis d'un nœud qu'il existe une expression (`{{$json...}}` ou équivalent) pointant vers un nœud amont réellement exécuté dans ce chemin ; sinon, ajouter le mapping explicite ou refuser de générer le nœud tel quel. »

## Classe : Appels API mal formés / paramètres invalides à l'exécution live
**Cause** : Des nœuds (Gmail "obtenir email complet", Google Sheets "lire feuille", notifications Slack/Teams) envoient des requêtes avec des paramètres incorrects ou vides, provoquant des `Bad request` ou refus d'activation.
**Règle proposée** : « Valider systématiquement, avant de finaliser un nœud d'appel API, que les paramètres obligatoires de l'opération choisie sont non vides et du bon type ; utiliser un exemple minimal fonctionnel de la doc de l'intégration comme référence de structure. »

## Classe : Nœuds/étapes qui produisent 0 élément (split/extraction en amont)
**Cause** : Les nœuds de découpage (ex. "Éclater Pièces Jointes") ne trouvent pas de données à traiter, probablement parce que le nœud précédent ne renvoie pas les pièces jointes dans le format attendu.
**Règle proposée** : « Pour tout nœud de type split/extraction, vérifier explicitement que le nœud amont expose bien les données attendues (ex. `binary data` pour les pièces jointes) et ajouter une branche de garde (IF/vérification de longueur) qui alerte plutôt que de continuer silencieusement sur une liste vide. »

## Classe : Crash d'exécution par accès à une propriété d'un objet undefined
**Cause** : Du code (Function/Code node) ou une expression accède à une propriété (`.execute`, `.toLowerCase`) d'une variable qui peut être `undefined`, typiquement issue d'un appel précédent ayant échoué ou d'un champ optionnel non garanti.
**Règle proposée** : « Dans tout nœud Code/Function manipulant des données issues de nœuds précédents, ajouter des vérifications de nullité (`?.`, valeurs par défaut) avant tout accès à une propriété ou méthode, en particulier sur les objets provenant d'appels API ou d'IA. »

## Classe : Substance du livrable corrompue par un artefact de template
**Cause** : Un caractère ou identifiant remplacé par un symbole orphelin (`#`) au lieu de la vraie valeur interpolée (numéro de suivi manquant dans le message final).
**Règle proposée** : « Avant de finaliser un template de message/notification, vérifier qu'aucune variable interpolée ne reste vide ou remplacée par un symbole de placeholder ; si la donnée source est absente, soit l'omettre proprement du texte, soit bloquer l'envoi avec une alerte explicite. »
