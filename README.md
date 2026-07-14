# n8n-verified

**Le seul générateur IA de workflows n8n qui livre des workflows VÉRIFIÉS FONCTIONNELS.**

Thèse : les IA génèrent des *brouillons* de workflows (l'IA native n8n, les extensions,
Claude brut) — personne ne **vérifie que ça tourne**. Notre moat = la boucle
génère → exécute en sandbox → corrige → livre ✅, plus une bibliothèque de recettes testées.

## Étape actuelle : l'EVAL (la preuve quantifiée du gap)

`eval/` contient :
- `collect_prompts.py` / `curate_prompts.py` — collecte de **55 vraies demandes**
  depuis le forum n8n (catégorie "help-me-build-my-workflow" + questions how-to).
- `prompts.json` — le jeu d'éval (demande réelle complète + source + vues).
- `nodes_catalog.json` — les **561 types de nodes** officiels (base + langchain),
  dérivés des packages GitHub n8n. Sert à détecter les nodes hallucinés.
- `harness.py` — génère + note chaque workflow :
  - **L1 structure** : JSON importable (nodes[] + connections{}).
  - **L2 nodes réels** : zéro node halluciné (l'échec n°1 des LLM sur n8n).
  - **L3 exécution** : tourne sur un n8n sandbox (à venir, voir plus bas).

### Lancer la baseline (Claude brut, sans harnais)
```bash
cd eval
export ANTHROPIC_API_KEY=sk-...
python3 harness.py --generator claude --limit 10   # d'abord 10 pour calibrer
python3 harness.py --generator claude              # puis les 55
```

### Noter l'IA native n8n / l'extension Chrome (manuel)
Colle leurs sorties dans `eval/outputs/n8n_native/{p001..}.json` puis :
```bash
python3 harness.py --generator manual:outputs/n8n_native
```

### L3 — sandbox d'exécution (l'étape d'après, le cœur du produit)
```bash
npx n8n            # ou docker run -it --rm -p 5678:5678 n8nio/n8n
# puis: importer chaque outputs/claude/{id}.json via l'API REST n8n,
# l'exécuter (webhook test / n8n execute), capturer l'erreur, boucler.
```
La boucle "exécute → lit l'erreur → corrige → re-exécute" EST le produit.
L'eval L3 en est la première brique.

## La suite (plan)
1. Publier le benchmark ("j'ai testé les générateurs IA n8n sur 55 vraies demandes,
   voici les taux d'échec") → forum n8n / Discord / X = lancement inbound, zéro vente.
2. MVP : une page, un prompt → workflow **vérifié** à télécharger.
3. Bibliothèque de recettes testées (chaque workflow validé l'enrichit).
4. Pricing : X gratuits → abonnement (référence marché : 500-5000 € le workflow en agence).
