# Dossier Bourse French Tech — Fluxo (cœur du dossier)

*Base à porter au PEPITE / Bpifrance. Aide sollicitée : non-dilutive, jusqu'à 50 k€
(70 % du budget). Dossier au fil de l'eau. Porteur : personne physique accompagnée par
un PEPITE (statut SNEE).*

## 1. Le projet en une phrase
Fluxo génère des **automatisations n8n livrées prouvées-fonctionnelles** : à partir d'une
demande en langage naturel, le logiciel construit le workflow, l'**exécute réellement**
sur les comptes concernés et ne le livre que si l'exécution est verte.

## 2. Le problème
Générer une automatisation par IA est devenu banal (n8n, Zapier, Make, String/Pipedream).
Mais **personne ne garantit qu'elle marche** : les tests publics montrent que même les
meilleurs modèles ne produisent un workflow sans erreur que **~25 % du temps**, et qu'une
validation « à blanc » (mock) affiche 73-79 % de réussite là où le réel n'est qu'à 4-8 %.
Le client reçoit un brouillon à déboguer lui-même.

## 3. Le caractère innovant (le cœur du dossier)
Fluxo ne pari pas sur un « meilleur modèle » mais sur une **chaîne de vérification** que
les acteurs financés ne font pas :
1. génération multi-modèles + **~35 réparations déterministes** (corrigent les défauts
   récurrents sans ré-appeler l'IA) ;
2. portes statiques + **exécution réelle sur une instance n8n de test avec 25 services
   connectés** (Gmail, Sheets, Slack, Notion, HubSpot…) ;
3. **juge de cahier des charges** qui vérifie que le livrable répond à la demande
   (bon canal, bonne forme, contenu réel) ;
4. **preuve avant livraison** : rien n'est remis qui n'ait tourné pour de vrai.

Différenciateur défendable, vérifié en veille concurrentielle : **l'AI Workflow Builder
natif de n8n n'exécute pas contre les comptes réels** (l'utilisateur revoit les
credentials *après*, données mock) ; **String/Pipedream** débogue « en temps réel » mais
ne prouve rien avant remise. Le livrable Fluxo est en **n8n** : portable, auto-hébergeable,
**le client le possède** (pas d'enfermement, contrairement au cloud Pipedream).

## 4. Preuves (résultats mesurés, pas des promesses)
Développé à trois (dont un porteur sur le moteur et un autre sur l'interface), le moteur
est déjà fonctionnel et **mesuré sur un corpus interne**,
juge figé et versionné, chaque chiffre moyenné sur plusieurs exécutions indépendantes :
- exécution techniquement verte (« tout-vert ») : **45 % → 74 %** sur les agents IA en
  quelques itérations de fermeture de défauts ; ~68-70 % sur le corpus général ;
- livraison **« client-prêt »** (juge de cahier des charges) : **40 % → 63 %** sur les
  agents ; ~58 % sur le général ;
- bibliothèque de **10 816 modèles** catalogués, dont **314 certifiés par exécution
  réelle** ;
- coût de production **~1 $ par campagne de mesure** (cascade de modèles ouverts à bas
  coût, pas de dépendance à un modèle frontier cher).

Objectif de la phase financée : **≥ 90 % de livraisons client-prêt** — le seuil au-delà
duquel le produit est vendable sans repasse humaine.

## 5. Marché
Marché de l'automatisation no-code/IA en forte croissance ; concurrents financés
(String/Pipedream 20 M$, n8n, Zapier, Make, Lindy, Gumloop). Fluxo ne vise pas la largeur
mais un créneau étroit et non-adressé : **la livraison vérifiée clé-en-main pour non-devs**
qui veulent un workflow n8n **qui marche et leur appartient**.

## 6. Usage de l'aide (budget prévisionnel)
| Poste | Détail | Montant |
|---|---|---|
| Prestation expert R&D | Ingénieur ML/automatisation (freelance) travaillant sur le moteur : substance des livrables, fine-tuning d'un petit modèle spécialisé sur le corpus certifié, robustesse du juge | 38 000 € |
| Crédits & infrastructure | API LLM (OpenRouter/OpenAI), location GPU ponctuelle pour l'entraînement, hébergement du banc n8n de vérification | 9 000 € |
| Prestation juridique | Création de structure, protection (marque, conditions) | 3 000 € |
| **Total dépenses éligibles** | | **50 000 €** |
| **Aide BFT sollicitée (70 %)** | | **35 000 €** |

L'aide finance directement les deux leviers manquants aujourd'hui : **un professionnel
du domaine qui travaille réellement sur le logiciel**, et les **crédits de calcul** de la
phase R&D.

## 7. Porteur & accompagnement
Trois porteurs, dont l'un sur le moteur (étudiant, bachelier) et un autre sur l'interface.
Développement depuis [mois]. Accompagnement :
PEPITE [nom] (statut national étudiant-entrepreneur). Projet non encore incorporé —
structure créée à l'obtention de l'aide.

---
*Chiffres issus du développement réel (voir `AMELIORATIONS.md` pour la feuille de route
détaillée et les sources de la veille). À confirmer avec le référent PEPITE avant dépôt.*
