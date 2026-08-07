# Couverture des échecs — 252 leçons, 376 échecs

Classé par fréquence réelle. `LACUNE` = classe fréquente sans mécanisme dédié -> prochaine amélioration à plus fort impact.

- **217** (58%) flux de données : nœud Code qui sort du vide / la mauvaise donnée
    couvert par : prod_lint:dataflow (dead_reads, dead_aggregates), code_blocks:agg_summary,multi_source_union
- **40** (11%) appel HTTP/API externe (429/5xx/timeout, URL vide)
    couvert par : prod_lint:retry, _fix_flaky_http_retry, _autofill_urls
- **24** (6%) config de nœud invalide / activation n8n refusée / sous-nœud non câblé
    couvert par : validate/repair + verrou d'activation live
- **17** (5%) référence/expression ($('X') cassé, lecture après envoi, préfixe =)
    couvert par : prod_lint:reference, _fix_expression_prefix, _carry_context
- **16** (4%) type de nœud inventé, ou réel mais pas installé sur l'instance
    couvert par : static: type inventé (catalogue réel 1000) ; barrière live: nœud non installé -> livraison honnête « installez ce nœud », non-régénérable
- **15** (4%) idempotence : ressource recréée à chaque run / recherche malformée
    couvert par : prod_lint:idempotence, _fix_idempotent_storage, _fix_malformed_idem_search
- **12** (3%) paramètre critique résolu à vide/invalide au runtime (sheet '', email, canal)
    couvert par : prod_lint:dataflow (dead_param_refs, params critiques)
- **10** (3%) google sheets : mapping/append/colonnes/sheetName
    couvert par : prod_lint:config (defineBelow, sheetName vide), _fix_sheets_append, prod_lint:dataflow (sheetName/documentId lisant clé absente)
- **7** (2%) crash JS à l'exécution dans un nœud Code (type/null/const/return)
    couvert par : validator: const + syntaxe (node --check, ligne exacte), barrière live: erreurs de type (infaisables en statique proprement)
- **5** (1%) credential/compte manquant ou incohérent
    couvert par : prod_lint:credential, _fix_missing_sibling_credential, reconcile_credentials
- **3** (1%) valeur d'exemple/placeholder laissée par le générateur
    couvert par : server: détecteur placeholder (VOTRE_/YOUR_/REPLACE_ME)
- **3** (1%) parsing de réponse IA (Gemini/OpenAI) en JSON
    couvert par : prod_lint:parse, code_blocks:parse_llm
- **3** (1%) erreur de syntaxe JS dans un nœud Code
    couvert par : validator: node --check (ligne exacte)
- **2** (1%) non classé
    couvert par : — (rien de dédié)
- **2** (1%) structure (noms/ids dupliqués, réf fantôme, auto-boucle)
    couvert par : prod_lint:structure (verrou avant déploiement)
