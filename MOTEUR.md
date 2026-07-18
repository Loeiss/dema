# MOTEUR Fluxo — la logique complète (état 19/07/2026)

## 1. Vocabulaire
- 10 816 templates catalogués (9 155 marché + 1 661 GitHub) : nom, services,
  déclencheur, taille, points d'attention, mots-clés, signature structurelle
  (8 707 uniques), distinction de variante.
- ~281 certifiés (exécution réelle verte au banc) → ~200 squelettes prouvés.
- 221 fragments + grammaire de transitions minée du marché.
- Banque de nœuds certifiés, recettes mémorisées.
- Flywheel : build tout-vert ⇒ squelette auto (gardé).

## 2. Équations de retrouvage
- Squelette : score = |kw ∩ demande| ; seuil 3 (AUTO : 7 + rejet URL étrangère).
- Catalogue : 2·services_communs (racines + alias FR→EN) + 0,5·kw + bonus
  déclencheur/certifié − parasites ; seuil 4.
- Arbitrage : squelette ≤3 ET catalogue ≥ squelette+2 ⇒ le marché guide.
- Facettes a+b+c+d=w : a=déclencheur, b=sources, c=transformations, d=sorties ;
  score PAR FACETTE (contexte = demande+questions+plan) ; briques multi-templates.

## 3. Pipeline de construction
Questions (métier only) → Plan → Assemblage (squelette | références+facettes |
composition) → Cascade de modèles PAR RÔLE (mesurés au banc : Flash petit/juge,
GLM gros, Sonnet architecture, DeepSeek-Pro code, K2.5 campagne) → ~35 réparations
déterministes idempotentes → portes statiques bloquantes → micro-exécution +
vote divergence → exécution RÉELLE ×2 + adversarial + juge de substance →
livraison (dernier-mot déterministe).

## 4. Mesure
Juge client v1 FIGÉ versionné : cahier des charges extrait de la demande, vérifié
sur le réel ; client_pret / conditionnel / echec. Base ~60-70 %, cible 90.
Leçons → classes (règle du triplet : détecteur + réparateur + test pytest).
Campagnes corpus 450, scoreboard nocturne.

## 5. Production
Réconciliation comptes client (le plus frais gagne) · dry-run auto (zéro envoi,
jugé à l'identique) · Gardien /api/heal (classes fermées, 0 LLM) · preuves de
terrain (services+verdicts, jamais les données client).
