# Politique de campagne des actions Fluxo

## Pourquoi Fluxo ne teste pas les 45 770 actions en bloc

Le catalogue découvert contient actuellement quatre classes différentes :

- lectures candidates ;
- écritures candidates ;
- actions destructives candidates ;
- actions dont l'effet reste ambigu.

Une entrée découverte n'est jamais une autorité d'exécution. Une campagne exhaustive
consommerait des appels fournisseur, demanderait plus de mille comptes de test et
produirait surtout des preuves sans rapport avec les demandes réelles des clients.

Fluxo utilise donc une certification à la demande : le planner sélectionne une action
exacte pour une demande réelle, le serveur la place dans la file du tenant, puis le
certifieur applique la politique correspondant à son effet.

## Niveaux de preuve

### L1 — lecture sans valeur client

Fluxo revalide l'application, l'action, la version, l'effet et le schéma auprès du
fournisseur. Il exécute ensuite une lecture bornée avec l'unique compte sain du tenant.
La sortie brute reste en mémoire ; seuls son type et le contrat exact sont conservés.

### L2 — lecture avec identifiant, date, filtre ou requête

La valeur doit provenir de l'une de ces sources :

1. valeur explicite donnée par le client ;
2. référence temporelle calculée au moment du run (`today`, `days_ago`, etc.) ;
3. sortie d'une action de découverte déjà certifiée ;
4. ressource jetable créée et possédée par la campagne.

Fluxo n'invente jamais un identifiant. Une réponse vide prouve le transport et le
contrat, mais pas encore une valeur métier non vide.

### L3 — écriture contrôlée

Une écriture réelle exige simultanément :

- un contrat d'effet et de livraison revu ;
- une clé d'idempotence métier stable ;
- l'outbox durable du worker ;
- un compte de test sain du tenant ;
- une destination explicitement autorisée ou créée par la campagne ;
- une lecture de vérification après l'écriture ;
- un nettoyage ou une conservation volontaire documentée.

La première passe reste en sandbox : les lectures sont réelles et les écritures sont
capturées. La production n'est activée qu'après réussite de cette passe.

### L4 — action destructive

Une suppression ou révocation ne peut cibler qu'une ressource créée par la même
campagne. Le reçu de création, le workspace, l'application et l'identifiant doivent
correspondre. La campagne relit la ressource avant et après suppression. Une ressource
client préexistante n'est jamais une fixture destructive, même avec un compte pilote.

## Taille des campagnes

1. **Pilote** : 30 demandes (10 cœur, 10 long-tail, 10 composition), une répétition,
   puis les cinq verticales live en mode lectures réelles/écritures capturées.
2. **Élargissement** : uniquement les familles et actions sélectionnées par le pilote,
   trois répétitions, avec incidents réseau et reprise worker.
3. **Campagne large** : 100 à 180 demandes nouvelles, comptes connectés par lot et non
   par anticipation. Ce lot n'est lancé qu'après fermeture des classes récurrentes du
   pilote.
4. **Holdout caché** : séparé, non utilisé pour régler le planner ou les réparateurs.

## Connexions nécessaires

Une connexion saine par application couvre toutes les actions de cette application.
Il ne faut donc pas connecter un compte par action ni les 1 178 applications à
l'avance. Le pilote utilise les applications déjà connectées. Une nouvelle OAuth est
demandée seulement lorsqu'une demande récurrente sélectionne une action exacte d'une
application absente.

## Mesures obligatoires

Chaque campagne conserve uniquement des métriques sans données client :

- cas, strate et statut ;
- action exacte et état de certification ;
- appels LLM, jetons, coût fournisseur et source du coût ;
- latence ;
- étape en échec et catégorie fermée ;
- lectures réussies, écritures capturées/réelles et déduplications ;
- résultat final et identifiant opaque du build.

Une panne réseau est une dépendance externe et ne doit jamais être mélangée à une
dérive de contrat ou une erreur du planner.
