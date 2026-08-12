# Synchronisation du catalogue d’actions Fluxo

Fluxo sépare désormais explicitement **découverte** et **autorisation
d’exécution**.

## Sources

- Composio fournit les toolkits, actions, versions et schémas utilisés pour
  produire le catalogue candidat.
- Le dépôt GitHub public de n8n fournit uniquement un index comparatif des noms
  de nodes. Aucun code n8n n’est copié ou exécuté par Fluxo.
- `FLUXO_MANAGED_ACTION_CATALOG` reste la seule autorité exécutable. Un élément
  présent dans le catalogue candidat n’acquiert jamais de droit d’exécution.

Le synchroniseur ne demande aucun compte Gmail, Slack, Notion ou autre. Il
utilise seulement la clé projet Composio déjà configurée. Les utilisateurs ne
connectent que les applications requises par leurs propres automatisations.

## Lancer la synchronisation

```bash
cd /Users/loeismaire/Desktop/DEMA-Studio-V2
python3 -m eval.action_catalog_sync
```

Sorties locales ignorées par Git et écrites en mode `0600` :

- `data/managed_action_candidates.json` : catalogue normalisé ;
- `data/managed_action_catalog_sync_report.json` : ajouts, suppressions et
  changements de version/schéma/statut depuis le passage précédent.

Le terminal n’affiche que des compteurs. La clé API, les comptes connectés, les
tokens et les données client ne sont jamais écrits dans ces artefacts.

## Statuts

- `certified` : contrat déjà revu, version exacte et schéma encore compatible ;
- `version_drift` / `schema_drift` : ancien contrat automatiquement fermé ;
- `contract_health.missing` : action certifiée disparue du catalogue fournisseur ;
- `read_sandbox_candidate` : lecture plausible, éligible à un test sandbox mais
  toujours non exécutable en production ;
- `quarantined_read_ambiguous` : nom de lecture, mais scope ou paramètre pouvant
  produire un effet secondaire ;
- `quarantined_write` : écriture à tester et doter d’une politique d’idempotence ;
- `quarantined_destructive` : action destructive exigeant une revue explicite ;
- `quarantined_unknown` : effet indéterminé, donc refus par défaut.

## Promotion d’une action

1. Choisir une action réellement demandée par un workflow/client.
2. Vérifier sa version, ses paramètres et son effet dans le catalogue candidat.
3. Pour une lecture, effectuer un test sandbox sur un compte de test.
4. Pour une écriture, définir en plus l’idempotence et la sémantique de reprise.
5. Ajouter un contrat exact au manifeste revu et rejouer les tests de dérive.
6. Ne jamais promouvoir automatiquement une action destructive.

Cette mécanique permet de connaître plusieurs milliers d’actions sans les
certifier manuellement à l’avance. Le travail de certification se concentre sur
les actions réellement utilisées dans les workflows représentatifs.
