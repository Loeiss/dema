# Première tranche mini-logiciel

Fluxo possède désormais un contrat déclaratif pour transformer un graphe
d'automatisation certifié en futur petit logiciel : tables typées, vues,
métriques et rôles. Le modèle ne peut fournir ni SQL, ni HTML, ni routes, ni
code serveur. Chaque table doit être alimentée par une étape `read` existante
du graphe immutable ; une sortie d'écriture ne peut jamais devenir une source
de données publique.

Cette première tranche reste volontairement `runtime_ready=false`. Elle prouve
la frontière de génération mais ne publie pas encore un dashboard client : les
outputs métier des exécutions ne sont actuellement pas persistés en clair, et
les exposer sans projection privée par workspace casserait la frontière de
confidentialité. La tranche suivante devra ajouter un store de projection
chiffré/tenanté, une politique de rétention puis un renderer générique des vues.

Cette fermeture est une propriété de sécurité, pas une fonctionnalité manquante
masquée : un manifeste peut être compilé et inspecté, mais il ne peut être servi
aux clients avant que le store de projection soit certifié.
