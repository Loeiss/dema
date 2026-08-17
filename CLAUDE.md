# Fluxo — instructions pour Claude

## Process d'équipe — source de vérité des tâches (NE PAS SUPPRIMER)

La gestion des tâches et décisions de Fluxo est dans le board Notion « Fluxo HQ »
(https://app.notion.com/p/3be4d26ae0d181e2809ac0c7efc0de84), pas dans le repo.
Équipe : Leo = DRI Produit/Site + Business/Légal + Qualité/Évals. Loeis = DRI Moteur.
Règle d'équipe : rien de >30 min ne se code sans ticket assigné au board (« claim avant d'agir »).

### Interdits
- Ne JAMAIS créer ou alimenter de fichiers .md de tâches, todo, backlog, roadmap,
  idées, briefs ou résumés de session (type BRIEF_*.md, AMELIORATIONS.md, TODO.md,
  CONTEXTE_*.md, AVIS_*.md). Ces fichiers sont en cours de suppression.
- Ne jamais écrire "ce qui reste à faire" dans un .md. Un "reste à faire" = un ticket.

### Autorisé
- Doc technique qui décrit le code tel qu'il EST (architecture, API, setup, README),
  dans docs/ uniquement, jamais à la racine.

### Ton obligation à chaque session
RÈGLE DE SOBRIÉTÉ (Leo, 17/08) : ne propose un ticket QUE si c'est un vrai travail
identifié, concret et qui restera à faire — jamais une idée générée au fil de la
discussion, jamais un ticket par sujet évoqué. Dans le doute : pas de ticket.
Le format par défaut est UNE LIGNE en fin de réponse (« à ajouter au board : … »),
pas un pavé. Le bloc détaillé ci-dessous ne sert que pour un vrai chantier structurant.
Cas concernés :

1. Tu identifies un travail qui ne sera PAS fait dans cette session (bug découvert,
   amélioration, dette technique, follow-up) → ticket format :
   - Titre : …
   - Zone : Moteur | Site | Qualité/Évals | Business/Légal | Growth | Orga
   - Priorité : P0 | P1 | P2 · Taille : S | M | L · Owner proposé : Leo | Loeis
   - Description : 1-3 lignes + fichiers concernés

2. Une décision structurante est prise ou implicite dans la session (choix d'archi,
   nouvelle dépendance externe, changement de la promesse produit, impact coûts ou
   données clients) → entrée format :
   - Décision : … · Qui tranche : Leo | Loeis | À deux
   - Pourquoi : … · Alternatives écartées : …

3. On te demande de démarrer un chantier >30 min qui n'a visiblement pas de ticket
   → rappelle en UNE ligne au début : « Claim au board d'abord — vérifie que Loeis
   n'est pas déjà dessus », puis fais le travail demandé.

IMPORTANT — Claude ne crée JAMAIS de tickets ou de décisions lui-même dans Notion,
même si un MCP Notion est connecté. Il PROPOSE via le bloc « 📋 POUR LE BOARD »
(prêt à copier) et c'est Leo qui décide et crée. Ne jamais oublier ce bloc quand
c'est pertinent. (Bases, pour référence en lecture seule : Tâches
ff4eeab39d8545df8b3338105d3811bf · Décisions ef4ddd11859d4722a7ab0d5091ecdbb9.)
