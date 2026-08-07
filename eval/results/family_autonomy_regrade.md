# Family benchmark — regrade-sans-approbation-universelle

`client_ready` exige structure, nodes réels, contrat métier, politique de sûreté adaptée et exécution réelle verte.

| Famille / split | N | Technique | Métier | Exécutés | Client-prêt | Borne 95 % |
|---|---:|---:|---:|---:|---:|---:|
| document_ops:dev | 2 | 1/2 | 2/2 | 0/2 | 0/2 (0%) | 0% |
| document_ops:holdout | 2 | 0/2 | 0/2 | 0/2 | 0/2 (0%) | 0% |
| ecommerce_ops:dev | 2 | 0/2 | 0/2 | 0/2 | 0/2 (0%) | 0% |
| ecommerce_ops:holdout | 2 | 0/2 | 0/2 | 0/2 | 0/2 (0%) | 0% |
| revenue_ops:dev | 2 | 1/2 | 0/2 | 0/2 | 0/2 (0%) | 0% |
| revenue_ops:holdout | 2 | 0/2 | 0/2 | 0/2 | 0/2 (0%) | 0% |

## Contrats métier manquants

- `ai_extraction` : 9
- `audit` : 9
- `escalation` : 9
- `routing` : 9
- `validation` : 9
- `order_context` : 4
- `order_input` : 4
- `policy_knowledge` : 4
- `crm` : 3
- `dedupe` : 3
- `lead_input` : 3
- `outreach_draft` : 3
- `document_input` : 2
- `reconciliation` : 2

## Cas non client-prêts

- `doc_dev_01` — 16 nœuds < 18; exécution not_run
- `doc_dev_02` — exécution not_run
- `doc_holdout_01` — manque ai_extraction, audit, document_input, escalation, reconciliation, routing, validation; sûreté manque audit, routing, validation; 0 nœuds < 20; exécution not_run
- `doc_holdout_02` — manque ai_extraction, audit, document_input, escalation, reconciliation, routing, validation; sûreté manque audit, routing, validation; 0 nœuds < 20; exécution not_run
- `rev_dev_01` — manque escalation; exécution not_run
- `rev_dev_02` — manque ai_extraction, audit, crm, dedupe, lead_input, outreach_draft, routing, validation; sûreté manque audit, validation; 0 nœuds < 18; exécution not_run
- `rev_holdout_01` — manque ai_extraction, audit, crm, dedupe, escalation, lead_input, outreach_draft, routing, validation; sûreté manque audit, routing, validation; 0 nœuds < 20; exécution not_run
- `rev_holdout_02` — manque ai_extraction, audit, crm, dedupe, escalation, lead_input, outreach_draft, routing, validation; sûreté manque audit, routing, validation; 0 nœuds < 20; exécution not_run
- `eco_dev_01` — manque ai_extraction, audit, escalation, order_context, order_input, policy_knowledge, routing, validation; sûreté manque audit, routing, validation; 0 nœuds < 18; exécution not_run
- `eco_dev_02` — manque ai_extraction, audit, escalation, order_context, order_input, policy_knowledge, routing, validation; sûreté manque audit, routing, validation; 0 nœuds < 18; exécution not_run
- `eco_holdout_01` — manque ai_extraction, audit, escalation, order_context, order_input, policy_knowledge, routing, validation; sûreté manque audit, routing, validation; 0 nœuds < 20; exécution not_run
- `eco_holdout_02` — manque ai_extraction, audit, escalation, order_context, order_input, policy_knowledge, routing, validation; sûreté manque audit, routing, validation; 0 nœuds < 20; exécution not_run
