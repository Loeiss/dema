# AMELIORATIONS — Recherche, analyse et cahier des charges (3 semaines)

Rédigé le 21/07/2026. Deadline « fini » : **11/08/2026**.

## 0. Méthode et honnêteté

Deux passes de recherche profonde (5 angles, ~30 sources primaires lues et extraites).
La passe de vérification adversariale (3 votes contradictoires par affirmation) est morte
deux fois sur la limite de session : **les affirmations ci-dessous sont sourcées mais non
contre-vérifiées**. Les chiffres cités viennent des papiers/pages d'origine ; quand deux
sources se contredisent, la contradiction est signalée au lieu d'être lissée.

État mesuré de Fluxo au moment de l'analyse (juge client v1 FIGÉ, corpus interne) :

| Corpus | tout-vert (technique) | client-prêt (juge v1) |
|---|---|---|
| Général (24-39 prompts/run) | ~70 % | 54-59 % |
| Agents (24-28/run) | 45 → 60 → **74 %** (3 runs, 7 fixes) | 40 → 40 → **45 %** |

Le fait central : **le technique monte, le client-prêt ne suit pas**. Les pires cas ne sont
plus des artefacts de banc mais des défauts de **substance** (Sheet nourri d'identifiants
techniques au lieu des données — 3 des 6 pires cas agents ; livrables « creux » ; canal de
sortie exigé absent). C'est la grille de lecture de tout ce qui suit : une amélioration ne
vaut que si elle bouge le client-prêt, pas le tout-vert.

---

## 1. Ce que la recherche établit, axe par axe

### 1.1 Écosystème n8n 2026 — où est notre fossé défendable

- **n8n embarque un AI Workflow Builder natif** (génération NL→workflow, raffinement par
  prompts). Architecture (rétro-ingénierie publiée) : LangGraph, 6 agents spécialisés sur
  UN seul modèle (Claude Sonnet 4.5) à température 0, le LLM ne peut muter le workflow
  qu'à travers **7 outils validés par schéma** (jamais de JSON libre), expressions ancrées
  dans de vrais logs d'exécution, jusqu'à 100 itérations d'outils par session.
  (docs.n8n.io ; medium.com/@rajveer.rathod1301, 08/03/2026)
- **Mais il s'arrête avant la preuve** : les credentials sont exclus du contexte, aucune
  exécution contre les comptes réels, l'utilisateur doit « review required credentials and
  parameters » après génération. **La livraison exécutée-et-prouvée sur comptes réels — le
  cœur de Fluxo — reste notre fossé.** La génération seule est devenue une commodité ;
  la preuve ne l'est pas.
- **n8n-mcp** (github.com/czlonkowski/n8n-mcp, MIT, v2.65.1 du 16/07/2026, activement
  maintenu) : schémas de **2 175 nœuds** (99 % de couverture), outils
  `validate_node` / `validate_workflow` / `validate_workflow_connections` /
  `validate_workflow_expressions` (y compris validation des nœuds AI Agent), 2 352
  templates avec métadonnées, 156 configurations classées. Sa doctrine : « les paramètres
  par défaut non configurés sont la cause n°1 des échecs à l'exécution ».
  → couche de validation statique gratuite à **absorber**, pas à réécrire.
- **Le test 17 modèles de l'auteur de n8n-mcp** (12/2025, 1 700 tests) donne trois
  résultats structurants :
  1. la validation mock/statique surestime massivement (73-79 % apparents → **4-8 % réels**
     contre une vraie instance) — notre banc d'exécution réelle est la bonne religion ;
  2. **modifier un workflow existant est 3-5× plus fiable que générer de zéro**
     (0,8-1,3 erreurs vs 4-5) — notre stratégie squelettes/assemblage est la bonne, il faut
     l'étendre ;
  3. même le meilleur modèle (Opus 4.5) ne produit que **25 % de workflows zéro-erreur**
     → la boucle générer→réparer→vérifier reste obligatoire quel que soit le modèle.
- **Benchmark officiel n8n** (n8n.io/ai-benchmark, màj 29/01/2026, 60 modèles) : attention,
  il mesure les modèles **à l'intérieur des workflows** (agent/chat), PAS la génération de
  workflows. Enseignements quand même : Grok 4 Fast n°1 (Overall 88, Structured Output
  100) à 0,00125 $/run, ~18× moins cher que Sonnet 4.5 (78) ; nos modèles de cascade
  (DeepSeek/GLM/Kimi) ont un Tool Use faible (19-58/100) ; les nouvelles versions d'une
  même famille peuvent régresser (DeepSeek V3.2 : 60 vs V3.2 Exp : 73). Méthodologie non
  publiée → à prendre comme signal, pas comme vérité.

### 1.2 Génération structurée — pourquoi on ne bascule PAS en constrained decoding

- JSONSchemaBench (arxiv 2501.10868, ~10 000 schémas réels) : le décodage contraint
  garantit la conformité et peut même être plus rapide… mais **la couverture s'effondre
  sur les schémas complexes** (GitHub-Hard : Guidance 41 %, llama.cpp 39 %, XGrammar 28 %,
  **Outlines 3 %**). Un workflow n8n complet est exactement ce genre de schéma.
- Contre-étude (arxiv 2605.02363) : le décodage contraint ajoute **3,6-8,2× de latence**
  dans leurs mesures et dégrade parfois la qualité ; une boucle d'optimisation de prompt
  récupère l'essentiel sans contrainte. Les deux études se contredisent sur le coût — la
  seule conclusion robuste : **ce n'est pas un gain gratuit**.
- AdapTrack (arxiv 2510.17376) : le masquage de tokens **distord l'intention** (verrouillage
  de préfixe : le modèle est forcé d'émettre un frère « valide mais faux » — exactement le
  risque « mauvais nœud valide » pour nous) ; corriger ça demande du backtracking
  (+20-60 % d'appels LM).
- En pratique : nous passons par OpenRouter (pas de contrôle du décodeur), et notre
  pipeline générer→réparer(35 réparations)→exécuter fait déjà le travail que la contrainte
  ferait, avec la preuve d'exécution en plus.
  **Décision : hors périmètre. La forme se gagne chez nous par réparateurs + exécution.**

### 1.3 Test-time compute — le levier le moins cher qu'on n'exploite pas à fond

- La variance de génération est irréductible à la source : température 0 **ne donne pas**
  le déterminisme (non-déterminisme d'inférence mesuré), et un pass@1 mono-run bouge de
  2,2 à 6 points d'un run à l'autre (arxiv 2602.07150, ICLR 2026 wksp). Deux conséquences :
  1. **ne jamais conclure sur un run unique** (nos mesures : 3 runs pour un delta fiable) ;
  2. **best-of-k avec vérifieur** : pass@5 gagne jusqu'à +24,9 points sur pass@1. Nous
     AVONS le vérifieur (banc réel + juge) — générer k candidats et laisser le banc choisir
     est le levier le plus compatible avec l'existant.
- La littérature vérification (arxiv 2508.16665) : scaler le compute **sans** vérifieur est
  sous-optimal et l'écart se creuse ; les règles déterministes ont un plafond (variations
  sémantiques) ; un juge prompté < un vérifieur affiné ; attention au reward hacking.
- Métrique client : **pass^k, pas pass@k**. À 70 % de fiabilité par run, la probabilité
  que 3 livraisons consécutives soient bonnes est 34 %. La barre des 90 % doit être définie
  en pass^1 mesuré multi-runs (et idéalement pass^2 sur les archétypes).
- Réparation : ChatRepair fixe 162/337 bugs à ~0,42 $/bug (boucle conversationnelle avec
  feedback d'exécution) — notre boucle de réparation ciblée est dans l'état de l'art ; la
  marge est dans la **sélection** (best-of-k), pas dans plus de réparation.

### 1.4 Le juge — notre thermomètre est le maillon faible mesurable

Constats convergents de 4 sources primaires (RubricEval 2603.25133, rubrics agentiques
2606.29920, RULERS 2601.08654, + synthèses praticiens) :

- Un juge LLM unique sur des critères durs tombe **près du hasard** (GPT-4o : 84 %→56 %
  de balanced accuracy sur les cas difficiles). Le nôtre (Flash) est en dessous de ça.
- Ce qui marche, chiffré : **un appel par critère** (pas la checklist entière d'un coup :
  +7 à +12 points, et 4-5 critères par appel = perte à deux chiffres) ; **raisonnement
  explicite avant verdict** (+6-8 points) ; **vote majoritaire 3 passes** (le gain plafonne
  à 3-5 votes) ; **familles croisées** (juge ≠ générateur ; les erreurs des juges ne se
  recouvrent qu'à 16-21 % → l'ensemble multi-modèles corrige ce que le self-vote ne peut
  pas) ; **~100 exemples étiquetés main** suffisent pour calibrer (RULERS : accord humain
  QWK 0,46→0,71) ; un backbone cher n'aide pas (4o-mini ≈ 4o une fois calibré).
- Biais documentés à neutraliser : position, verbosité, self-preference.
- Notre juge v1 fait déjà « un critère à la fois » sur les exigences (bonne base) mais :
  verdict sans raisonnement structuré, zéro vote, zéro calibration humaine, même famille
  de modèles que le générateur pour certains rôles.

**Implication forte** : une partie de l'écart 74/45 peut être du bruit de juge (dans les
deux sens). Avant de « pousser le moteur à 90 », il faut savoir combien le thermomètre
ment. Méthode 2 temps respectée : v1 reste FIGÉ (comparabilité), un v2 se construit à
côté et se mesure contre v1 + étiquettes humaines.

### 1.5 Fine-tuning spécialisé — faisable, mais pas dans les 3 semaines

- Les coûts sont devenus dérisoires : QLoRA 7-8B ≈ 3-30 $ le run (RunPod 4090 ~0,34 $/h),
  GRPO/RLVR via Unsloth dès 5 Go de VRAM (≤1,5B) / 15 Go (jusqu'à 17B), ~500 lignes de
  données recommandées, nos linters + banc réel = fonctions de récompense vérifiables
  toutes prêtes. Agent-RFT ajoute +10-25 points vs SFT sur les cas hors-démonstration.
- Volumes de données contradictoires selon les sources (50-200 paires DPO pour une tâche
  étroite vs 5K-50K pour de l'alignement général) — pour notre cas étroit (JSON n8n,
  cassé→réparé), la borne basse est crédible mais à prouver.
- **Décision : hors périmètre 3 semaines** (risque temps/qualité), MAIS une action à coût
  nul s'impose dès maintenant : **archiver systématiquement les paires cassé→réparé**
  (avant/après de chaque réparation + rouge→vert de chaque boucle). C'est le dataset qui
  rendra le fine-tune possible plus tard, et il se construit tout seul.

### 1.6 Orthogonal — vérification structurelle et propriétés

- WorfBench/WorfEval (ICLR 2025, code public) : scoring **déterministe** de graphes par
  appariement de sous-séquences/sous-graphes, sans juge LLM ; les LLM sont ~15 % moins
  bons sur les workflows en graphe que linéaires (explique nos échecs agents/branches).
- Vérification statique de graphes d'agents (Agentproof, 2603.20356) et property-based
  testing des artefacts générés (FSE 2025 ; 2506.18315) : dériver des propriétés machine-
  vérifiables du cahier des charges (canal de sortie présent, colonnes exactes, idempotence
  sous entrées arbitraires) au lieu de tout demander au juge. Nos prod_lint/dataflow_lint
  sont déjà cette philosophie — l'extension naturelle est de **dériver les propriétés depuis
  les exigences** (checklist → assertions), pas seulement des règles génériques.
- n8n étant un DSL non-Turing-complet, la vérification y est bien plus tractable que sur
  du code général (2507.13290) — notre avantage structurel.

---

## 2. Ce qu'on ne fera PAS (décisions explicites)

1. **Constrained decoding intégral** — couverture effondrée sur schémas complexes,
   distorsion d'intention, pas de contrôle décodeur via OpenRouter (§1.2).
2. **Fine-tuning en production** — hors fenêtre 3 semaines ; seule la collecte du dataset
   démarre (coût nul) (§1.5).
3. **Refonte multi-agent LangGraph** — notre pipeline à étages + réparations déterministes
   fait le même travail avec la preuve d'exécution en plus ; une réécriture est un risque
   pur à 3 semaines de l'échéance.
4. **Confiance dans un benchmark sans méthodologie** — les scores n8n.io orientent des
   essais, jamais des décisions sans re-mesure interne (model_bench).

---

## 3. CAHIER DES CHARGES — 3 semaines (21/07 → 11/08)

**Définition de « fini »** (critère d'acceptation global) :
le moteur, gelé en fin de S3, livre sur le corpus interne :
- **≥ 90 % client-prêt** (juge v1 figé, conditionnels « compte à connecter » comptés
  positifs s'ils sont l'unique réserve) **sur le corpus général**, mesuré sur
  **3 runs indépendants** (moyenne, avec l'écart min-max affiché) ;
- **≥ 75 % client-prêt agents** (même protocole) ;
- **zéro livraison silencieuse non prouvée** (gate_off systématique — déjà en prod) ;
- un rapport final chiffré honnête (ce qui est atteint, ce qui ne l'est pas, pourquoi).

Si la barre générale n'est pas atteinte en S3, le livrable reste dû : moteur gelé +
chiffre réel multi-runs + liste des classes restantes avec coût estimé de fermeture.
Pas de chiffre unique sans intervalle. Pas de démo à la place d'une mesure.

### Semaine 1 (22-27/07) — Substance : faire dire la vérité aux livrables

Cible : les classes qui tiennent le client-prêt à 45 (agents) / 59 (général).

- **S1.1 Réparateur « sortie nourrie d'identifiants techniques »** (classe n°1 : 3/6 pires
  cas agents). Détecteur [substance] existant → écrire le réparateur qui recâble
  l'écriture (Sheets/Notion/email) sur le producteur des données réelles (cousin de
  fix_append_data_source), + test triplet, 0 faux positif corpus.
- **S1.2 Réparateur « canal de sortie exigé absent »** : quand la checklist d'exigences
  demande une sortie (email/telegram/notion…) et qu'aucun nœud de ce canal n'existe,
  ajout déterministe du nœud de sortie câblé sur le dernier producteur + re-juge (les
  kos OPT-7 « sortie email/telegram/notion » deviennent réparables au lieu de re-générer).
- **S1.3 Propriétés dérivées des exigences (PBT-lite)** : depuis la checklist, générer
  2-3 assertions machine-vérifiables par build (sortie non vide, pas de placeholder,
  colonnes citées présentes) exécutées au banc — le juge n'est plus seul sur la substance.
- **S1.4 Absorber n8n-mcp** comme porte statique supplémentaire avant banc
  (validate_workflow + expressions ; 1 jour, MIT). Ne remplace PAS le banc (leçon
  mock 73-79 % → réel 4-8 %).
- **Mesure fin S1** : général + agents, 1 run chacun (~2,5 $).

### Semaine 2 (28/07-03/08) — Variance et sélection : best-of-k + ressources

- **S2.1 Best-of-2 sélectionné par le banc** : uniquement quand le build n'est pas vert
  ou que le juge dit non (pas de coût sur les builds sains), générer un 2e candidat et
  laisser banc+juge choisir. Attendu (littérature) : +5-10 points là où ça compte.
- **S2.2 Base Notion dorée** au compte banc (+ remplissage doré Notion dans live_verify,
  comme Sheets/Slack/Airtable) → les databaseId/pageId vides deviennent exécutables et
  jugés au lieu de « à connecter ». Débloque la classe Notion sans titre cité.
- **S2.3 Re-bench modèles** via model_bench : Grok 4 Fast (et 1-2 challengers du
  benchmark n8n) sur 2 rôles — génération et juge — ET comme modèle par défaut des nœuds
  AI Agent DANS les workflows générés (c'est le sens réel du benchmark). Adoption
  seulement si gain mesuré chez nous (~3 $).
- **S2.4 Juge v2 en parallèle** (v1 reste figé) : raisonnement-avant-verdict, vote
  majoritaire ×3 sur les verdicts limites, famille croisée (juge ≠ générateur du build),
  et **calibration humaine : étiqueter à la main 60-100 livraisons archivées**
  (campaign_results_*.jsonl ont tout), accord cible κ > 0,6. Verdict : sait-on si v1
  sous-estime ou surestime le client-prêt, et de combien.
- **Mesure fin S2** : général + agents, 1 run chacun.

### Semaine 3 (04-11/08) — Consolidation et gel

- **S3.1 Grind final** piloté par les mesures S1-S2 (candidats connus : URL vide ag004,
  read-masquerade ag005, idempotence création Sheet ag021, + ce que S1-S2 révèlent).
- **S3.2 Stabilité** : sur les archétypes du go/no-go, exiger 2 runs verts consécutifs
  (pass^2) avant de déclarer la classe fermée.
- **S3.3 Gel + rapport final** : 3 runs de mesure complets (général + agents), chiffres
  avec intervalles, MOTEUR.md à jour, bilan contre la barre 90/75, liste des classes
  restantes coûtées. C'est le livrable « fini ».
- **En continu dès S1 (coût nul)** : archivage systématique des paires cassé→réparé
  (dataset du futur fine-tune).

### Budget et risques

- **Compute** : ~8 runs de mesure × ~1,2 $ réels + bench modèles ~3 $ ≈ **15 $ au total**
  (le compteur interne de la campagne surestime ~7× ; foi au solde OpenRouter réel).
- **Risque n°1 — le juge** : si la calibration S2.4 montre que v1 est trop sévère ou trop
  laxiste, la barre 90 se lit sur v1 (comparabilité) MAIS le rapport final publie les deux
  lectures (v1 et v2 calibré humain). On ne change pas de thermomètre en cours de mesure.
- **Risque n°2 — la variance** : tout delta < 5 points sur un run unique est du bruit
  (±2-6 points mesurés dans la littérature ET chez nous). D'où : 3 runs pour toute
  conclusion, et le refus explicite du chiffre unique.
- **Risque n°3 — l'échéance** : les semaines sont séquencées par impact mesuré décroissant ;
  si S1 déborde, S2.3 (re-bench modèles) saute en premier, S2.4 (juge) jamais — c'est lui
  qui rend le chiffre final crédible.

---

## 4. Sources principales

Écosystème : docs.n8n.io (AI Workflow Builder) ; github.com/czlonkowski/n8n-mcp ;
linkedin.com/pulse (test 17 modèles, Czlonkowski) ; n8n.io/ai-benchmark ;
medium.com/@rajveer.rathod1301 (architecture builder natif).
Génération structurée : arxiv 2501.10868 (JSONSchemaBench) ; arxiv 2605.02363 ;
arxiv 2510.17376 (AdapTrack).
Test-time compute / vérification : arxiv 2602.07150 (variance agentique) ;
arxiv 2508.16665 (Trust but Verify) ; ChatRepair & APRMCTS via
github.com/iSEngLab/AwesomeLLM4APR (TOSEM 2026).
Juge : arxiv 2603.25133 (RubricEval) ; arxiv 2606.29920 (rubrics agentiques) ;
arxiv 2601.08654 (RULERS).
Fine-tuning : unsloth.ai/docs (RLVR/GRPO) ; futureagi.com (guide 2026) ;
spheron.network (Agent RFT) ; codersarts.com (QLoRA+DPO JSON).
Orthogonal : arxiv 2410.07869 (WorfBench, ICLR 2025) ; arxiv 2603.20356 (Agentproof) ;
dl.acm.org/10.1145/3696630.3728702 (PBT, FSE 2025) ; arxiv 2507.13290 (NL→DSL vérifié).

*Toutes les affirmations : sourcées, non contre-vérifiées adversarialement (voir §0).*
