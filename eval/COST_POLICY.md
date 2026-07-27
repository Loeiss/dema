# Politique de coût par rôle

Mesures locales du 27 juillet 2026 (`eval/results/cost_*_2026-07-27.json`).
Elles guident la cascade, mais ne constituent pas une promesse marketing : seul un
jeu holdout exécuté dans n8n peut promouvoir une politique en production.

| Rôle | Premier choix | Repli | Motif mesuré |
|---|---|---|---|
| Gros workflow sans intégration nommée | Laguna S 2.1 (expérimental) | GLM → Sonnet → K3 | 85/100 sur l'épreuve gros workflow, $0,0022 sur le screen complet ; sortie limitée à 8k tokens. Une demande Shopify/Zendesk/Slack repasse directement sur la cascade robuste : Laguna a omis ces services lors du test live. |
| Architecture | DeepSeek Flash | Nemotron Nano | Flash 100/100 en 13,4s ; Nemotron 98/100 en 19,2s. |
| Patch JSON | DeepSeek Flash | GPT-OSS 120B | Même score code (73/100) que GPT-OSS, avec une latence plus faible. |
| Réparation Code | DeepSeek Pro | Flash / réparation déterministe | Pro est déjà le meilleur sur le banc historique ; pas de promotion sans test n8n. |
| Juge et questions | DeepSeek Flash | modèle séparé seulement si le banc se dégrade | Flash a fait 100/100 dans la comparaison directe ; il reste le choix le plus simple. |

Le candidat Laguna n'est pas la politique par défaut tant qu'un cas complexe
exécuté dans n8n n'est pas vert. Les modèles ne sont jamais promus sur un seul
score de génération JSON.
