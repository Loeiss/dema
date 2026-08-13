# Pilote de campagne d'actions — 13 août 2026

Ce document contient uniquement des agrégats techniques. Aucun prompt client,
identifiant de compte, jeton OAuth ou résultat fournisseur n'y est conservé.

## Résultats mesurés

- Catalogue découvert : 45 770 actions sur 1 178 applications.
- Répartition : 23 464 lectures, 12 608 écritures, 5 228 actions destructives et
  4 470 actions dont l'effet reste à revoir.
- Campagne planner : 100 demandes du corpus marché, 120 appels LLM, 844 714 jetons
  d'entrée, 16 680 jetons de sortie et **0,056855 USD** facturés par OpenRouter.
- 71 sélections de capacités valides, 29 réponses rejetées, 110 actions exactes
  sélectionnées. Ce score mesure la sélection de capacités, pas la livraison de
  workflows.
- Acceptation managée : cinq verticales sur cinq réussies, 19 lectures réelles,
  quatre écritures capturées et zéro échec. Aucune écriture n'a été envoyée.

## Décision de campagne

Le coût LLM de la découverte est négligeable. Le verrou est la qualité de sélection
et la disponibilité de comptes/fixtures sûrs, pas le solde OpenRouter. Une campagne
exhaustive des 45 770 actions n'est donc ni nécessaire ni probante.

Les neuf applications déjà connectées couvrent 1 534 candidates. La prochaine passe
réelle doit d'abord exploiter ces comptes. Pour élargir, les premières connexions à
préparer dans des environnements de test sont :

1. Shopify (boutique de développement) ;
2. Klaviyo (liste de test) ;
3. Telegram (bot et chat de test) ;
4. Stripe (mode test) ;
5. Pipedrive ou Apollo (espace de test).

Instantly, LinkedIn, Vapi, WhatsApp, QuickBooks et Xero restent différés : leurs
écritures peuvent envoyer des campagnes, publier, appeler ou toucher de la donnée
financière. Ils seront branchés uniquement lorsqu'une verticale dédiée aura ses
destinations jetables et ses critères métier.

## Suite ordonnée

1. Corriger les sélections invalides du planner bon marché.
2. Rejouer trois fois les cinq verticales actuelles avec panne réseau et reprise.
3. Certifier les lectures sélectionnées sur les neuf comptes existants.
4. Tester les écritures sur des ressources créées pour la campagne, avec outbox et
   vérification après écriture.
5. Tester une destruction uniquement sur une ressource créée par la même campagne.
6. Connecter le lot suivant en fonction de la fréquence mesurée, puis lancer 100 à
   180 demandes nouvelles.
7. Garder le holdout caché séparé de tout réglage.
