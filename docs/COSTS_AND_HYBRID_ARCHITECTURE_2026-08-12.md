# Fluxo — architecture hybride et budget prévisionnel

État au 12 août 2026. Les tarifs externes changent : les liens officiels priment
sur ce document. Les montants sont hors TVA, frais de change, stockage client et
API métier payantes (SerpAPI, enrichissement, SMS, etc.).

## Ce que Fluxo sait désormais représenter

Le planner produit une représentation indépendante de n8n. Chaque étape est
attribuée à une seule classe d'exécution :

1. **Intégration managée** — Composio ou OOMOL, avec OAuth isolé par workspace,
   action et version épinglées, inputs contrôlés et écritures dédupliquées.
2. **Calcul isolé** — programme pur, sans réseau ni secret, dans une image
   polyglotte versionnée. Langages admis par le contrat : Python, JavaScript,
   TypeScript, Rust, Go, C, C++ et Java.
3. **Navigateur** — dernier recours uniquement si aucune API ni extraction HTTP
   autorisée ne suffit, avec autorisation client et cible certifiée. CAPTCHA,
   login ambigu et contournement d'accès restent bloqués.

Les langages ne sont pas choisis pour « en utiliser le plus possible ». Python,
JavaScript ou TypeScript conviennent à la majorité des transformations. Rust,
Go, C, C++ et Java ne sont retenus que lorsqu'un calcul borné et intensif le
justifie. Chaque langage supplémentaire augmente la surface de compilation et
de supply-chain ; il doit donc gagner sur une mesure concrète.

## Couches déjà présentes

- IR portable avec DAG, schedule, conditions, boucles bornées et références de
  sorties typées ;
- catalogue privé et fermé d'actions OAuth ; la découverte d'une action ne
  l'autorise jamais automatiquement ;
- compilation vers le provider choisi et résolution du compte dans le workspace
  courant ;
- dry-run avec lectures réelles et écritures capturées ;
- exécution de production avec ledger d'idempotence et politique de livraison ;
- stockage chiffré des graphes, schedules, runs et outbox ; reprise après crash ;
- surveillance des exécutions, retry sûr, pause si ressource client absente,
  file de réparation moteur et télémétrie sans données client ;
- benchmark de routage séparé du holdout et explicitement impropre à toute
  revendication de taux client-prêt ;
- prix OpenRouter actualisés depuis l'API publique avec cache privé et fallback ;
- plafond de crédits Fluxo côté serveur et budgets réels des campagnes.

## Ce qui reste volontairement fermé

- le runtime polyglotte ne s'active qu'après déploiement de l'image et certificat
  d'isolation Modal privé valide ;
- le navigateur ne s'active qu'après certification cible par cible ;
- une action Composio/OOMOL n'est exécutable qu'après revue de son schéma, de son
  effet, de sa version et de sa sémantique de retry ;
- le taux 97–98 % ne peut être annoncé avant un nouveau holdout caché exécuté de
  bout en bout. Le probe hybride actuel est un outil de développement, pas une
  preuve statistique.

## Acceptation réelle du 12 août 2026

Le banc `eval/managed_vertical_acceptance.py` a exécuté les cinq familles
revues sur le workspace pilote : contacts appelés HubSpot, journal Gmail,
alerte Slack, digest Notion→Slack et rapport HubSpot. Résultat : **5/5** avec
lectures OAuth réelles, transformations Modal réelles et toutes les écritures
capturées. Aucune sortie client ni référence de compte n'est persistée.

Ce passage a notamment détecté puis fermé un dépassement de payload dans le
journal Gmail : seuls les en-têtes nécessaires sont désormais transmis au
runtime isolé, jamais le corps complet. Cette acceptation prouve les cinq
verticales et leurs frontières, pas un taux général de 97–98 %.

### Rejeu du 13 août 2026

Les cinq verticales ont été rejouées trois fois avec les neuf connexions du
workspace pilote disponibles. Les trois passages ont donné **15/15 cas
réussis**, soit à chaque passage :

- 19 lectures OAuth réelles réussies ;
- 4 écritures capturées en sandbox ;
- 0 étape en échec ;
- 0 donnée client, sortie fournisseur ou identifiant de compte persisté dans
  les rapports.

Le benchmark de développement du planner a ensuite traité 30 demandes pour
**0,021828 $** : 30/30 sélections de capacités valides, 6 plans compilés
immédiatement, 14 plans encore en attente de valeurs ou de compilation, 8 cas
nécessitant une certification et 2 sans candidat exact. Ce benchmark est un
outil de développement authored et non un holdout : il mesure précisément les
prochains verrous mais ne constitue pas un taux client-prêt.

Les tests d'incident couvrent aussi la coupure réseau : une lecture reçoit un
retry durable borné, une écriture non rejouable reste bloquée, et le même
événement fournisseur conserve un run dédupliqué. Les références temporelles
relatives sont résolues depuis l'horloge immuable du run ; une année fixe non
demandée (par exemple 2025 pour « cette année ») est refusée avant exécution.

Les événements Gmail et Slack ont des contrats Composio revus. Les triggers
HubSpot actuellement exposés demandent en plus un `app_id` et une clé développeur ;
ils restent donc fermés tant qu'un flux de secrets serveur dédié et audité n'est
pas disponible. Fluxo ne demandera pas ces secrets dans un plan utilisateur.

## Coûts externes actuels

| Poste | Démarrage | Quand payer | Source officielle |
|---|---:|---|---|
| OpenRouter | paiement à l'usage | dès les appels LLM ; frais d'achat de crédits de 5,5 % (minimum 0,80 $) | <https://openrouter.ai/docs/faq> |
| Composio | 0 $ / mois, 20 000 tool calls | 29 $ / mois pour 200 000 appels ; 229 $ pour 2 M selon la grille actuelle | <https://composio.dev/pricing> |
| Modal | 0 $ fixe et 30 $ de compute mensuel inclus | au-delà du crédit ; Sandbox CPU à 0,00003942 $/core/s et RAM à 0,00000667 $/GiB/s | <https://modal.com/pricing> |
| Browserbase, optionnel | 0 $ : 1 heure navigateur, 3 runs agent | Developer 20 $ / mois, 100 heures ; ne pas prendre avant un besoin certifié | <https://www.browserbase.com/pricing> |
| Supabase, option de production | Free en pilote | Pro à partir de 25 $ / mois | <https://supabase.com/pricing> |
| Trigger.dev, option worker cloud | Free avec 5 $ de compute | Hobby 10 $, Pro 50 $ | <https://trigger.dev/pricing> |
| Langfuse, option observabilité LLM | Hobby gratuit | Core 29 $ / mois | <https://langfuse.com/pricing> |
| Better Stack, option alertes | offre gratuite | payer après dépassement des monitors/heartbeats | <https://betterstack.com/pricing> |

OOMOL reste un second adaptateur/fallback expérimental. Il ne faut pas dépendre
de lui sans contrat public stable de tarification, de scopes et de SLA.

## Budget OpenRouter conseillé maintenant

La campagne historique de 110 cas a coûté environ 32,57 €, soit ~0,30 € par cas,
mais elle mélange des difficultés et une ancienne cascade. À ce stade :

- conserver **au moins 20 $** de solde sain évite les interruptions de campagne ;
- mettre **50 $ supplémentaires** suffit raisonnablement pour développer,
  certifier quelques actions et rejouer un dev30 trois fois, si les plafonds et
  le routage économique restent actifs ;
- viser **75–100 $ de solde total**, pas 100 $ dépensés d'un coup, donne une
  marge pour les cas difficiles et les fallbacks sans financer une campagne
  massive avant que l'oracle client-prêt soit fiable ;
- aucun auto-rechargement élevé : alerte à 20 $, recharge manuelle de 25–50 $.

Fourchettes de travail à confirmer par les prochains `repair_outcomes` :

| Build | Objectif de coût LLM |
|---|---:|
| Simple | 0,02–0,15 $ |
| Moyen | 0,10–0,60 $ |
| Difficile | 0,40–3,00 $ |
| Dev30 × 3 répétitions | 25–55 $ |

Les prix exacts du catalogue OpenRouter sont désormais lus dynamiquement. Un
changement de tarif ne change ni la liste de modèles autorisés ni le routeur ;
il change seulement l'estimation et le plafond.

## Scénarios mensuels hors LLM et API métier

| Phase | Fixe raisonnable | Commentaire |
|---|---:|---|
| Développement local | 0 $ | Composio Free + Modal Starter + outils open source ; Browserbase désactivé |
| Pilote 5 entreprises | 0–65 $ | commencer sur les free tiers ; Supabase Pro + Trigger Hobby + Langfuse Core seulement si nécessaire |
| 20 entreprises | 64–143 $ + hébergement | Composio 29 $ si >20k appels, Supabase 25 $, Trigger 10–50 $, Langfuse 0–29 $, Browserbase 0–20 $ |

Ce tableau n'inclut pas un éventuel n8n Enterprise. Héberger les workflows et
credentials clients dans n8n nécessiterait l'accord commercial écrit de n8n.
La voie Composio/OOMOL + worker Fluxo sert précisément à rendre ce coût optionnel,
mais n8n peut rester un fallback interne tant que son usage respecte la licence.

## Ordre de dépense rationnel

1. OpenRouter : 50 $ de marge de développement.
2. Aucun abonnement navigateur tant qu'un cas réel ne passe pas les quatre gates.
3. Utiliser d'abord les crédits Modal inclus ; mesurer CPU, mémoire et durée par
   fonction avant tout plan payant.
4. Rester sur Composio Free pendant le pilote ; surveiller les tool calls par
   workspace et prendre 29 $ uniquement avant dépassement.
5. Ajouter Supabase/Trigger/Langfuse payants lorsque le serveur pilote, la rétention
   et le nombre d'opérateurs le rendent réellement nécessaire.
