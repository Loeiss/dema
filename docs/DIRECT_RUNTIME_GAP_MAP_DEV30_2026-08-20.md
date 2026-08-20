# Cartographie des écarts du runtime direct — dev30 — 20 août 2026

## Conclusion

La campagne `baseline_dev30_5eur_v2` n'a pas testé les 30 demandes jusqu'à la sélection de capacités. Les 30 jobs ont été arrêtés par le même garde-fou avant planification et avant exécution.

Cause immédiate vérifiée : `FLUXO_ACTION_CANDIDATE_CATALOG` n'est pas configuré et le fichier par défaut `data/managed_action_candidates.json` est absent. Dans ce cas, `_managed_request_apps()` retourne un ensemble vide, même si le manifeste certifié contient des applications. La condition d'entrée du runtime managé n'est donc jamais satisfaite et `run_build()` termine en `direct_runtime_unsupported`.

Conséquences :

- 30/30 refus génériques ne prouvent pas 30 incompatibilités équivalentes ;
- aucune opération fournisseur, aucun compte et aucun graphe n'ont été testés ;
- les 0 USD OpenRouter confirment qu'aucune sélection ou planification LLM n'a démarré ;
- la campagne est exploitable pour prouver le garde-fou sans n8n, mais pas comme mesure de couverture fonctionnelle.

## Surface réellement certifiée

Le manifeste privé contient 58 contrats répartis sur 9 applications : HubSpot (12), Gmail (11), Google Sheets (10), Notion (9), Slack (9), Linear (3), Google Drive (2), Airtable (1) et GitHub (1).

Cette largeur est trompeuse sans regarder les opérations :

- Google Drive : recherche de fichiers et de dossiers uniquement ; aucun upload, téléchargement, déplacement ou déclencheur « nouveau fichier » ;
- Airtable : liste des bases uniquement ; aucune création ou mise à jour d'enregistrement ;
- HubSpot : contacts et lectures CRM disponibles, mais pas de création de deal ni de tâche CRM ;
- Gmail : lecture, email simple, brouillon et réponse disponibles ; `send_email` ne permet pas de pièce jointe ;
- Slack : messages et lectures disponibles, mais pas d'envoi de fichier certifié ;
- Google Sheets : lecture et écriture couvrent la plupart des cas du corpus ;
- Notion : lecture, recherche et création de page disponibles.

Le runtime possède aussi des déclencheurs internes durables pour les horaires, le webhook public Fluxo, Gmail, Slack, Notion et Google Sheets. Cela ne couvre pas encore les événements Typeform, Stripe, Shopify, Calendly, WhatsApp ou Zendesk.

## Carte des 30 cas après correction de la découverte

La colonne « écarts » est une analyse statique des opérations demandées par rapport aux contrats certifiés. Elle ne prétend pas que le cas passera : les comptes, identifiants client, schémas réels et tests sandbox restent ensuite à valider.

| Cas | Capacités déjà présentes | Écarts principaux à certifier ou construire |
| --- | --- | --- |
| `dev30_s01_p01` | webhook Fluxo, Sheets append, Gmail send | Aucun écart externe évident ; premier candidat de validation réelle après réparation de la découverte |
| `dev30_s02_p03` | horaire, Slack send | Apify run actor + lecture du résultat |
| `dev30_s03_p05` | Gmail send, contacts HubSpot | trigger Calendly, création de deal HubSpot |
| `dev30_s04_p06` | Notion create page, Slack send | trigger Typeform |
| `dev30_s05_p08` | trigger/lecture Gmail, Sheets append, recherche Drive | upload et classement Drive |
| `dev30_s06_p10` | horaire/attente internes | trigger GoHighLevel, SMS Twilio, email sortant à normaliser vers un provider certifié |
| `dev30_s07_p13` | horaire, pagination interne, Sheets append | lecture paginée des commandes Shopify |
| `dev30_s08_p16` | horaire, Gmail send | Cas produit obsolète : il surveille explicitement n8n ; à remplacer par la surveillance des exécutions Fluxo |
| `dev30_s09_b04` | Slack send | trigger Stripe `invoice.payment_failed` |
| `dev30_s10_b07` | trigger/lecture Gmail, recherche Drive | upload/renommage Drive |
| `dev30_m11_p02` | horaire, Gmail send | lecture HTTP contrôlée, résumé IA durable, état de comparaison entre exécutions |
| `dev30_m12_p11` | horaire | Zendesk list/update tickets, classification IA durable |
| `dev30_m13_p18` | Gmail draft/reply, recherche Drive | trigger Tally, édition/export Google Slides, upload Drive, envoi Gmail avec pièce jointe |
| `dev30_m14_p25` | Slack send | trigger Stripe, création de reçu QuickBooks Online |
| `dev30_m15_p38` | primitives de branchement | trigger/send Telegram, réponse IA avec contexte et escalade humaine |
| `dev30_m16_p46` | Gmail send, attentes planifiées | trigger Google Calendar, génération IA durable |
| `dev30_m17_p48` | Sheets read/update, logique conditionnelle | trigger/send WhatsApp, mémoire conversationnelle, email provider explicite |
| `dev30_m18_p56` | recherche Drive, transformations internes partielles | trigger/download Drive, transcription, embeddings/base vectorielle, Typebot, interrogation IA ; retirer la contrainte n8n du texte |
| `dev30_m19_b16` | HubSpot search/create/update contact, routage, Slack send | trigger Typeform ; ouverture/résolution d'un DM Slack à confirmer |
| `dev30_m20_b23` | webhook Fluxo, Sheets read/write, recherche Drive | HTML vers PDF, upload Drive, Gmail avec pièce jointe, compteur transactionnel/anti-doublon à prouver |
| `dev30_h21_p40` | webhook Fluxo, HubSpot contact, Sheets, Slack, déduplication/routage | triggers Facebook Lead Ads et Google Ads Lead Forms |
| `dev30_h22_p42` | trigger/lecture Gmail, Sheets, recherche Drive | extraction structurée IA de PDF, QuickBooks bill draft, upload/classement Drive |
| `dev30_h23_p50` | horaire, Sheets read/update | génération texte/image durable, publication Instagram/Facebook/LinkedIn/X |
| `dev30_h24_p54` | webhook Fluxo, HubSpot contact, Sheets | génération IA, envoi vers Dripify/API contrôlée, contrat exact de la source PhantomBuster |
| `dev30_h25_p62` | horaire, Gmail send | Xero reads/reconcile, matching IA, seuil et revue d'exceptions |
| `dev30_h26_p67` | trigger/lecture Gmail, Sheets, Slack, Gmail send, recherche Drive | extraction PDF/Word, scoring IA, upload/classement Drive |
| `dev30_h27_p70` | Sheets read/update, recherche Drive, logique de garde | trigger/send/media WhatsApp/Whapi, réponse IA contrainte, téléchargement brochure, collecte KYC sécurisée, escalade avec mémoire |
| `dev30_h28_doc_dev_01_adaptive` | trigger/lecture Gmail, Slack send, Airtable list | extraction PDF IA, QuickBooks vendor/PO/bill, Airtable write, fichier Slack, journal d'idempotence |
| `dev30_h29_rev_dev_01_adaptive` | HubSpot contact, Gmail send, Airtable list, routage | trigger Typeform, enrichissement société, scoring IA, création de tâche CRM, Airtable write |
| `dev30_h30_eco_dev_01_adaptive` | logique de décision et interdiction d'effet automatique | Shopify order read, suivi transporteur, base de connaissance, IA, Zendesk create/update |

## Manques communs regroupés

Les priorités suivantes comptent les cas touchés, pas le nombre brut d'applications citées :

1. **Découverte et diagnostic — 30 cas** : catalogue candidat absent, repli de reconnaissance absent et statut public trop générique.
2. **Exécution IA durable — environ 14 cas** : le modèle sert aujourd'hui à construire, mais le runtime direct ne possède pas encore une étape IA certifiée pour chaque exécution métier.
3. **Drive au-delà de la recherche — 8 cas** : upload, téléchargement, déplacement/classement et événement nouveau fichier.
4. **Documents/PDF/transcription/vectorisation — au moins 6 cas** : génération PDF, extraction de documents, transcription, embeddings et parsers.
5. **Déclencheurs SaaS absents — au moins 10 cas** : Typeform, Stripe, Shopify, Calendly, GoHighLevel, Google Calendar, WhatsApp, Zendesk, Facebook Lead Ads et Google Ads.
6. **Connecteurs métier récurrents** : QuickBooks (3 cas), Typeform (3), Shopify (2), Stripe (2), Zendesk (2), WhatsApp (2), Airtable write (2).
7. **Sorties avec fichiers** : Gmail `send_email` et Slack n'ont pas de contrat certifié d'envoi de pièce jointe.
8. **Longue traîne** : Apify, Twilio, Tally, Google Slides, Telegram, Typebot, Xero, Dripify, réseaux sociaux, suivi transporteur et collecte KYC.

## Ordre de correction recommandé

### Vague 0 — rendre chaque prochain échec explicite

1. Générer/configurer le catalogue candidat privé, sans lui donner d'autorité d'exécution.
2. Faire échouer le préflight avec `candidate_catalog_unavailable` si ce catalogue manque.
3. Reconnaître au minimum les applications déjà certifiées même si la découverte candidate est indisponible.
4. Exposer dans le statut de job : `required_apps`, `certified_operations`, `candidate_actions`, `missing_capabilities`, `missing_connections` et `managed_stage`.
5. Faire conserver ces champs par le harness et les agréger par cause.

Cette vague doit être validée sur un petit sous-ensemble sans effet réel. Aucun nouveau dev30 identique avant que les statuts ne divergent utilement.

### Vague 1 — cas simples à rendement rapide

- valider `s01` avec les contrats actuels ;
- ajouter Drive upload pour `s05` et `s10` ;
- ajouter les triggers Typeform, Shopify et Stripe pour `s04`, `s07` et `s09` ;
- ajouter Apify run actor pour `s02` ;
- ajouter Calendly + HubSpot create deal pour `s03`.

Objectif : rendre interprétables puis potentiellement exécutables 8 des 10 cas simples. `s06` reste un chantier communication multi-provider ; `s08` doit être remplacé, pas implémenté contre n8n.

### Vague 2 — fondations transversales

- étape IA certifiée et bornée à l'exécution ;
- pipeline document/PDF ;
- Drive lecture/écriture/événements ;
- HTTP sortant contrôlé ;
- mémoire/idempotence durable et fichiers sortants.

### Vague 3 — connecteurs métier et longue traîne

Certifier par fréquence et valeur métier : QuickBooks, Zendesk, WhatsApp, Shopify, Stripe, Typeform, puis les intégrations unitaires restantes.

## Nettoyage du benchmark pour l'objectif « jamais n8n »

Conserver `eval/stratified_dev30.jsonl` comme artefact historique de la baseline. Créer une version directe v2 au lieu de modifier silencieusement la baseline :

- remplacer `s08` par la surveillance des exécutions Fluxo ;
- retirer « Workflow n8n » du texte de `s09` et `s10` sans changer leur intention ;
- retirer la contrainte « instance n8n self-hosted » de `m18` ;
- ajouter un critère global : aucun résultat, guide ou activation ne dépend de n8n.

## Critère de sortie de la cartographie

La cartographie est terminée quand un run de diagnostic sur 6 à 8 cas représentatifs retourne des causes distinctes et actionnables, sans `UNKNOWN`, sans fallback n8n et sans effet externe : couverture complète, opération absente, certification requise, compte manquant, valeur client manquante ou validation sandbox échouée.
