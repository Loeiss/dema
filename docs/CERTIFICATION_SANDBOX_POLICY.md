# Politique de certification par sandbox

## Décision de routage

Pour une action et une empreinte de schéma exactes, Fluxo sélectionne :

1. une sandbox officielle du fournisseur si une route isolée est déclarée ;
2. sinon une sandbox comportementale exécutable ;
3. sinon aucune exécution de certification dangereuse.

Le registre est défini par `FLUXO_CERTIFICATION_SANDBOX_REGISTRY`. Il ne contient
ni secret, ni valeur client, ni identifiant de ressource métier. Il constitue
toutefois une frontière de confiance et doit être un fichier privé en mode `0600`.

## Niveaux de preuve

- `schema_only` : identité, version et schéma vérifiés sans effet métier ;
- `synthetic` : comportement vérifié dans une machine d'état Fluxo ;
- `official_sandbox` : comportement vérifié dans l'environnement de test officiel ;
- `live` : ancienne preuve contrôlée sur une intégration réelle ;
- `legacy_unclassified` : preuve historique à reclasser.

Une réconciliation de version ne fabrique jamais une preuve d'exécution : elle
reste `schema_only`.

## Actions dangereuses

Une certification destructive doit prouver simultanément :

- l'isolation vis-à-vis de la production ;
- la création et la possession de la ressource jetable par la session de test ;
- la transition dangereuse attendue sur cette seule ressource (suppression,
  archivage, révocation, etc.) ;
- l'absence de changement sur les autres ressources ;
- l'absence de deuxième effet lors du rejeu ;
- le nettoyage final.

La preuve obtenue est enregistrée comme `sandbox_verified_destructive`. Elle ne
crée aucun contrat exécutable : l'état client reste
`sandbox_verified_activation_required`, et la barrière d'activation destructive
du runtime demeure fermée.

## Sandbox comportementale

La sandbox comportementale est une machine d'état, pas une réponse simulée
`success: true`. Le scénario déclare un état initial et une opération (`create`,
`update`, `delete` ou `archive`). Le certificateur compare les snapshots avant, après et
après rejeu, puis supprime la fixture. Les sorties et identifiants de fixture ne
sont jamais enregistrés dans le registre global.
