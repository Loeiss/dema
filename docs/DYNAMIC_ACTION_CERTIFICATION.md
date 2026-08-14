# Certification dynamique des actions Fluxo

Une action découverte dans le catalogue fournisseur n'est **jamais** exécutable
par défaut. Le catalogue contient des candidates ; seul le manifeste managé
privé contient les contrats exacts déjà certifiés.

## Lecture : découverte, test, promotion

Pendant un build, Fluxo peut examiner jusqu'à douze lectures candidates
pertinentes. Pour chacune, il suit cette séquence bornée :

1. sélectionner les candidates correspondant à la demande ;
2. chercher les identifiants nécessaires par cascades de lectures : par
   exemple `list_channels → channel_id → get_thread` ;
3. limiter les listes et la pagination ;
4. relire le schéma et la version exacts chez le fournisseur ;
5. exécuter la lecture avec le seul compte sain de l'espace de travail ;
6. vérifier le contrat métier : collection ou objet, champs nécessaires quand
   ils sont explicitement connus, et pagination bornée ;
7. écrire uniquement des métadonnées de contrat dans le manifeste, jamais les
   réponses, identifiants, prompts ou comptes.

Un résultat vide peut prouver l'authentification, le schéma et le transport ;
il ne prouve pas qu'un workflow métier produit des données non vides. Cette
distinction reste visible dans les rapports de campagne.

## Écriture : ressource jetable obligatoire

Une écriture ne possède pas de faux équivalent universel. Avant sa promotion,
le test contrôlé doit fournir :

- une destination jetable et explicitement autorisée ;
- le champ d'entrée qui cible cette destination ;
- une sémantique de livraison `idempotent` ou `at_most_once` ;
- un premier effet réel ;
- un rejeu strictement identique vérifiant qu'aucun second appel fournisseur
  n'est effectué.

`eval.write_certification.certify_write()` applique ce protocole. Les valeurs
de destination et le contenu envoyé vivent seulement en mémoire. La promotion
persistée ne contient que l'opération, l'effet et la sémantique de livraison.

Les suppressions et effets destructifs restent bloqués : ils ne sont pas
certifiés par ce mécanisme.

## Évolution du catalogue

Les contrats génériques de forme sont créés pendant une lecture vérifiée. Les
contrats métiers stricts sont ajoutés lorsque Fluxo connaît la sortie requise
par une verticale : par exemple, une liste HubSpot utile à un score doit
contenir les champs `id`, `status` et `updatedAt`, pas seulement une réponse
HTTP 200. Les données client ne sont jamais utilisées pour écrire ces
contrats.
