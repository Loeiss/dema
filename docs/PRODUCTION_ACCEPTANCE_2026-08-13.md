# Acceptation contrôlée du runtime managé — 13 août 2026

## Portée

Ce passage mesure le moteur Fluxo sans n8n. Il ne constitue ni un holdout caché,
ni une preuve du taux client-prêt de 97–98 %. Les dix demandes sont les recettes
cœur connues du corpus de développement.

La barrière appliquée est :

1. compilation de l'IR Fluxo revue ;
2. lectures réelles et écritures capturées ;
3. production uniquement pour trois opérations bornées et certifiées ;
4. outbox durable avant chaque effet ;
5. rejeu avec un nouvel exécuteur ;
6. rapport agrégé sans sortie, entrée, identifiant de compte ou donnée client.

Les seules écritures autorisées par ce banc sont `gmail.create_draft`,
`google_sheets.upsert_rows` et `slack.send_message`. Un nouveau type d'effet est
refusé avant l'appel fournisseur.

## Résultats réels

- Préflight cœur : **10/10** recettes compilées et exécutées avec lectures
  réelles ; les écritures étaient capturées.
- Cas sans effet déclenché : **7/7** ont traversé la production sans défaut.
- Gmail : cinq brouillons réels ont été créés par la recette « fils sans
  réponse ». Aucun message n'a été envoyé.
- Sonde Gmail statique : un brouillon `[FLUXO-CERT]` a été créé au premier
  passage ; un nouvel exécuteur a rejoué le même graphe avec **zéro second appel
  d'écriture**. Le statut final des deux passages est `succeeded`.
- Google Sheets : après création du classeur `fluxo-acceptance-sheet`, l'upsert
  réel dans l'onglet `Emails` a réussi. Le rejeu a effectué **zéro** second
  appel d'écriture.
- Slack : après création du canal `fluxo-certification`, un résumé réel a été
  écrit dans le canal. Le rejeu a effectué **zéro** second appel d'écriture.
- L'alerte conditionnelle portant sur le marqueur `FLUXO-CERT` n'a pas trouvé
  de résultat via la recherche Slack pendant le passage et a donc été ignorée
  proprement ; aucune alerte vide n'a été envoyée.

Ainsi, le moteur prouve l'exécution réelle et l'absence de double effet sur les
trois frontières principales du pilote : Gmail, Google Sheets et Slack.

## Résilience déjà exercée automatiquement

Les tests couvrent le lease et la reprise du worker, l'écriture ambiguë, la
révocation OAuth, le rate limit, le quota du fournisseur et les timeouts. Les
écritures `at_most_once` ne sont jamais répétées après un résultat ambigu. Les
lectures réessayables passent par un backoff borné ; les erreurs de compte et de
ressource client sont distinguées des défauts du moteur.

## Commandes

Préflight réel (aucune écriture fournisseur) :

```bash
python3 -m eval.managed_vertical_acceptance \
  --workspace-id "$FLUXO_TEST_WORKSPACE" \
  --catalog data/managed_actions.local.json \
  --report data/managed_vertical_acceptance_report.json \
  --allow-real-reads
```

Le banc de production exige en plus `--allow-real-writes` et une liste explicite
de `--case`. Il ne doit être lancé que sur un espace pilote et après préflight.

## Prochaine fermeture

Une base Notion jetable sera ensuite nécessaire pour certifier les futures
écritures Notion, qui ne sont pas encore autorisées par ce banc. Il reste aussi
à rendre le test de recherche Slack immédiatement observable malgré le délai
d'indexation de Slack ; ce point ne remet pas en cause l'écriture Slack déjà
réussie par la recette Notion → Slack.
