# n8n-verified — Brief complet du projet (onboarding co-fondateur)

> Ce document est autonome : colle-le à Claude en début de session pour lui donner
> TOUT le contexte, ou lis-le pour comprendre le projet de zéro.

## 1. C'est quoi, en une phrase
**n8n-verified = le seul générateur IA de workflows n8n qui livre des workflows
VÉRIFIÉS FONCTIONNELS** — il génère le workflow, l'EXÉCUTE réellement dans une
sandbox, lit les erreurs, se corrige en boucle, et ne livre que ce qui tourne.

## 2. Le contexte marché (pourquoi ça existe)
- **n8n** = plateforme d'automatisation open-source (équivalent Zapier/Make en
  self-hosted), en très forte croissance. Un "workflow" = un graphe JSON de
  "nodes" (déclencheur → actions : Gmail, Slack, IA, HTTP…). Les agences
  facturent 500-5 000 € le workflow.
- **Le gap vérifié** : toutes les IA qui génèrent des workflows (IA native n8n,
  Zapier Copilot, extensions Chrome, ChatGPT/Claude bruts) produisent du JSON
  *plausible* mais souvent **cassé à l'exécution** — et n8n n'attrape presque
  rien à l'import. Le debugging est le pain n°1 des utilisateurs (source :
  reviews publiques + notre benchmark).
- **Précédent stratégique** : Cursor a battu GitHub Copilot avec les MÊMES
  modèles mais un meilleur harnais. Nous = "Cursor pour n8n", avec la
  vérification par exécution comme différenciateur que personne n'a.
- **Distribution prévue = inbound** (zéro démarchage) : publier notre benchmark
  dans la communauté n8n (forum/Discord/X) + SEO. Les builders n8n cherchent
  déjà ces outils.

## 3. Ce qui est CONSTRUIT et MESURÉ (tout fonctionne, chiffres réels)
Le projet vit dans `~/Desktop/n8n-verified/` :

### Le pipeline complet (eval/)
1. **`collect_prompts.py` / `curate_prompts.py`** → 55 VRAIES demandes récoltées
   sur le forum n8n (catégorie "help me build my workflow"). Split rigoureux :
   **25 dev-set** (pour régler le système) / **30 holdout** (jamais utilisées
   pour régler quoi que ce soit → le chiffre honnête).
2. **`harness.py`** → génère les workflows (Claude API ou OpenRouter) et note :
   L1 = JSON valide/importable ; L2 = zéro node inventé (catalogue officiel de
   1 000 types dans `nodes_catalog.json`). Adaptateur OpenRouter avec retries.
3. **`validator.py`** → validations + **réparations déterministes** (0 token,
   0 ms) : connexions fantômes, nodes inconnus (fuzzy-fix), syntaxe JS,
   self-connections, **auto-wire des agents IA** (faute n°1 des petits modèles :
   modèle mis en paramètre au lieu d'un sub-node câblé en ai_languageModel).
4. **`executor.py`** → LE CŒUR : sandbox n8n locale (installée via npx),
   remplace les triggers par des injecteurs de données de test réalistes,
   credentials factices pour 11 providers IA pointant vers notre mock,
   exécute RÉELLEMENT, verdict par vérité-terrain SQLite :
   RUNS-CLEAN / GENERATION-FAULT / EXTERNAL-BOUNDARY / HANG.
5. **`mock_server.py`** → simule les services externes : OpenAI (chat,
   embeddings, Responses API), Anthropic, Gemini, Ollama, Cohere, Qdrant,
   écho HTTP intelligent (JSON/HTML scrapable/XML DAV selon ce que le node attend).
6. **`telemetry.py`** → l'autopsie d'un échec : trace node par node (sorties,
   items), node fautif + erreur exacte, problèmes de config détectés en pré-vol.
7. **`fix_loop.py`** → LA BOUCLE PRODUIT : réparations déterministes → réparation
   LLM avec la télémétrie complète → re-exécution. Itérable, ~0,2 centime/tour.
8. **`collect_templates.py`** → récolte du marketplace n8n public (10 445
   templates ; on prend les gratuits, triés par vues) → future bibliothèque de
   recettes VÉRIFIÉES (RAG + corpus de fine-tuning).

### Les chiffres (exécution réelle, pas du vibe)
- **~75 % des workflows n8n générés par IA ne tournent PAS tels quels** (mesuré
  sur nos 55 demandes réelles). L'import n8n ne détecte presque rien.
- Match des modèles (mêmes 25 demandes, même harnais) :
  Claude Sonnet one-shot **42 %** → +boucle **50 %** (~0,25 $/wf) ;
  **DeepSeek V4-Flash** one-shot 24 % → **+boucle 52 %** pour **~0,015 $/wf**
  (11 s/étape, ~40× moins cher) ; Qwen3.5-9B éliminé (29 % L2).
  → **La valeur est dans NOTRE boucle, pas dans le modèle.** C'est le produit.
- **Holdout (30 demandes jamais vues)** : 28 % → **41 %** après un sprint de
  couverture moteur (gains 100 % déterministes → généralisent). Dev-set 52 %.
  L'écart dev/holdout = notre backlog de couverture, il se referme sprint
  après sprint.

## 4. La roadmap d'entraînement (4 étages, dans l'ordre de ROI)
1. **Harnais** (fait/en continu) : eval → règles/schémas exacts injectés →
   réparations déterministes → sandbox+télémétrie → boucle → cycle de couverture.
2. **Contexte** (prochain) : RAG few-shot depuis la bibliothèque de recettes
   vérifiées ; optimisation du prompt mesurée sur le dev-set ; best-of-N.
3. **Fine-tuning** (dès ~500-5 000 paires vérifiées) : LoRA sur modèle ouvert,
   gate obligatoire : battre la base SUR LE HOLDOUT sinon poubelle.
4. **RL à récompense vérifiable** (le moat final) : notre sandbox EST la fonction
   de récompense — generate-N, garder ce qui passe, ré-entraîner (+ DSpark/
   décodage spéculatif pour servir vite en self-hosted).

## 5. Le moat, honnêtement
Au jour 0 : quasi nul (n'importe qui avec Claude peut re-coder ça en semaines).
Le vrai moat se construit : (a) l'accumulation des ~centaines de murs techniques
déjà payés (format d'exécution interne n8n, mocks, classes de fautes…) ;
(b) **la roue de données** : chaque workflow vérifié enrichit recettes/mocks/
corpus — inrattrapable avec de l'usage ; (c) être PREMIER à publier le benchmark
dans la communauté. Risque principal : n8n le fait en natif (mitigation :
vitesse, et rachat = exit acceptable).

## 6. TODO actuel (par priorité)
1. Serveur n8n persistant (remplacer le CLI : ÷10 sur le temps de vérification).
2. Diagnostic réel des 3 HANGs restants du holdout (logs debug, node bloquant).
3. Raffinage des templates récoltés → bibliothèque vérifiée → RAG few-shot.
4. Sous-workflows (executeWorkflow), mocks WhatsApp/YouTube/Drive.
5. MVP UI (une page : prompt → workflow vérifié à télécharger) + post de
   lancement avec les chiffres honnêtes (dev ET holdout affichés).

## 7. Conventions de travail (NON NÉGOCIABLES)
- **Le holdout est sacré** : on ne règle JAMAIS le système dessus, on le mesure.
- **Verdicts honnêtes** : toujours séparer faute de génération / artefact de
  notre moteur / frontière externe. Un vérificateur doit être plus fiable que
  ce qu'il vérifie.
- **Tout changement moteur = re-mesure** avant/après sur le holdout.
- **Budget** : DeepSeek V4-Flash via OpenRouter pour tout ce qui est massif
  (centimes) ; modèles chers uniquement où c'est prouvé nécessaire.
- **Secrets** : la clé OpenRouter vit dans `.env` (jamais commitée, jamais
  collée dans un chat). Demande à Loeis ou crée la tienne (openrouter.ai).
- Sandbox : un seul executor à la fois (la base SQLite se corrompt sinon) ;
  reset = supprimer `sandbox/.n8n/database.sqlite`.

## 8. Lancer les trucs (depuis `~/Desktop/n8n-verified/eval/`)
```bash
# grading L1/L2 d'un dossier de workflows générés
python3 harness.py --generator manual:<dossier>
# exécution sandbox + verdicts
python3 executor.py <dossier>            # ex: flash_holdout
# boucle de réparation (télémétrie + LLM) puis re-verdict
python3 fix_loop.py <dossier> deepseek/deepseek-v4-flash t1
python3 executor.py <dossier>_t1
# récolte marketplace
python3 collect_templates.py 500
```
Les résultats sont dans `eval/outputs/*/_exec_results.json`.
