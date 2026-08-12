# Première tranche mini-logiciel

Fluxo possède désormais un contrat déclaratif pour transformer un graphe
d'automatisation certifié en futur petit logiciel : tables typées, vues,
métriques et rôles. Le modèle ne peut fournir ni SQL, ni HTML, ni routes, ni
code serveur. Chaque table doit être alimentée par une étape `read` existante
du graphe immutable ; une sortie d'écriture ne peut jamais devenir une source
de données publique.

Le manifeste compilé reste volontairement `runtime_ready=false` jusqu'à sa
publication. `site/mini_software_store.py` fournit maintenant cette frontière :
il revalide le schéma strict, chiffre le manifeste et chaque ligne métier au
repos, isole tous les accès par workspace, valide les types et effectue les
upserts idempotents via un digest privé de la clé primaire. Après cette
publication, l'application devient une projection privée exploitable en
lecture, sans exécuter de SQL, HTML, route ou code serveur généré.

Cette fermeture est une propriété de sécurité, pas une fonctionnalité manquante
masquée : le renderer générique et ses routes authentifiées restent à brancher
avant d'exposer ces projections dans l'interface client.
