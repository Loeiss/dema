# Holdout caché Fluxo

Le holdout final n'est ni un corpus d'entraînement, ni un corpus de réparation,
ni un jeu sur lequel le routeur est réglé. Ses prompts, valeurs client et résultats
restent dans `data/managed_hidden_holdout*.jsonl`, fichiers locaux ignorés par Git
et protégés en mode `0600`.

## Règles

- Le corpus est gelé avant le premier build.
- Chaque cas possède un contrat métier gold observable.
- Chaque cas produit exactement un `build_id` et un résultat final.
- Timeout, statut inconnu, ressource client absente, erreur externe ou nœud rouge
  comptent comme échec. Aucun cas difficile n'est retiré après coup.
- Le rapport ne contient que des agrégats par famille et difficulté.
- Un corpus créé en interne est utile au développement, mais ne prouve aucune
  affirmation marketing.
- Le gate 97 % exige au moins 125 cas externes et aveugles, zéro défaut grave,
  un taux brut supérieur à la cible **et** une borne basse de Wilson à 95 %
  supérieure à la cible. Pour viser 98 %, il faut augmenter l'échantillon ; un
  petit `30/30` n'est jamais une preuve suffisante.

## Exécution

```bash
chmod 600 data/managed_hidden_holdout.jsonl \
  data/managed_hidden_holdout_results.jsonl
python3 eval/hidden_holdout.py \
  --cases data/managed_hidden_holdout.jsonl \
  --results data/managed_hidden_holdout_results.jsonl \
  --report data/managed_hidden_holdout_report.json \
  --target 0.97
```

Le code de sortie `2` signifie simplement que la preuve marketing n'est pas
encore acquise. Il ne doit jamais être transformé en succès silencieux.
