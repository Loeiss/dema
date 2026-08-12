# Coûts du pilote Fluxo

État vérifié le 12 août 2026. Les prix peuvent évoluer; Composio annonce déjà
un changement au 15 août 2026. Les montants ci-dessous sont hors TVA et hors
abonnements métier propres aux clients (HubSpot, Google Workspace, etc.).

## Ce qu'il faut payer maintenant

| Poste | Choix pilote | Coût immédiat |
|---|---|---:|
| Modèles de génération/réparation | OpenRouter, enveloppe déjà créditée | **50 $ disponibles**, ne pas recharger avant mesure |
| OAuth et actions | Composio Free | **0 $/mois**, 20 000 appels/mois actuellement |
| OAuth de secours | OOMOL Free | **0 $/mois**, 20 000 appels/mois actuellement |
| Calcul isolé Python/JS/TS/Rust/Go/C/C++/Java | Modal Starter | **0 $/mois** tant que l'usage reste dans les 30 $ de crédits mensuels |
| Worker, planification, base chiffrée | worker SQLite Fluxo existant | **0 $ logiciel**, inclus dans le serveur Fluxo |
| n8n | non requis pour la voie managée certifiée | **0 $** |

Conclusion: aucune nouvelle dépense API n'est nécessaire pour terminer et
tester la première verticale. Les 50 $ OpenRouter actuels constituent le plafond
de benchmark conseillé. Configurer un budget Modal et des alertes avant des
tests en volume.

## Coût variable de la première verticale

Un cycle non vide exécute huit étapes logiques : jusqu'à trois lectures HubSpot,
trois transformations Modal, un upsert Sheets et un envoi Gmail. Un cycle vide
s'arrête après la première lecture HubSpot et les transformations nécessaires,
sans aucune écriture.
À 48 cycles/jour, cela représente au maximum environ 7 200 appels d'intégration
par entreprise et par mois (5 appels × 48 × 30), auxquels peuvent s'ajouter les
appels d'authentification/rafraîchissement. Le palier gratuit de 20 000 appels
permet donc seulement quelques entreprises très actives avant optimisation.

Cette estimation est volontairement prudente. Il faut instrumenter le nombre
réel d'appels par exécution avant de fixer un prix client. La génération LLM ne
se produit qu'à la création/réparation, pas à chaque cycle.

## Quand payer

- Composio: le plan actuel à 29 $/mois inclut 200 000 appels; 229 $/mois inclut
  2 millions. **Revalider après le changement tarifaire du 15 août 2026.**
- OOMOL: Pro coûte 20 $/mois, mais le quota d'appels annoncé reste 20 000; le
  dépassement vaut 0,3 crédit par tranche de 1 000 appels. Il reste surtout un
  secours ou une voie future auto-hébergeable.
- Modal: Starter inclut 30 $ de calcul mensuel. Le Sandbox est facturé à la
  seconde (CPU et mémoire); rester sur CPU et appliquer un plafond de dépense.
- Supabase Pro (environ 25 $/mois) devient utile pour migrer l'identité et l'état
  hors du SQLite lors d'un vrai déploiement multi-instance; il n'est pas requis
  pour le pilote actuel.
- Trigger.dev: Free inclut 5 $ de calcul; Hobby coûte 10 $/mois. Le worker durable
  Fluxo existe déjà, donc ajouter Trigger maintenant ferait doublon.
- Observabilité: commencer avec les offres gratuites Sentry/Langfuse/Better
  Stack; payer seulement quand la rétention et l'équipe l'exigent.
- Hébergement: conserver le VPS OVH pilote existant. Mesurer CPU/RAM et le nombre
  d'entreprises par hôte avant d'ajouter des VPS.

## Barrières budgétaires obligatoires

1. Plafond OpenRouter: ne jamais relancer un corpus sans budget maximum et reprise.
2. Plafond Modal au niveau workspace et environnement.
3. Compteur par entreprise: appels intégration, secondes Modal, tokens LLM et erreurs.
4. Arrêt automatique d'une automatisation en boucle ou au taux d'échec anormal.
5. Aucun fallback n8n payant ou non licencié dans la voie client managée.

## Sources officielles

- [Modal Pricing](https://modal.com/pricing)
- [Modal Billing](https://modal.com/docs/guide/billing)
- [Composio Pricing](https://composio.dev/pricing)
- [Composio Connected Accounts](https://docs.composio.dev/reference/v3/api-reference/connected-accounts)
- [OOMOL Pricing](https://oomol.com/en/pricing/)
- [OOMOL integrations et auto-hébergement](https://oomol.com/en/)
- [Trigger.dev Pricing](https://trigger.dev/pricing)
- [OVHcloud VPS](https://www.ovhcloud.com/fr/vps/)
