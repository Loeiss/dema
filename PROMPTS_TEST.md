# Prompts de test Fluxo (Léo)

## Version COSTAUDE (multi-étapes, conditionnel, dédup, état) — écrite « client »
Ces demandes ressemblent à ce qu'un vrai client paierait, mais elles stressent le moteur :
plusieurs sources, des conditions, de la déduplication, de la mémoire entre passages.

1. « Chaque lundi matin, prends toutes les réponses reçues à mon formulaire Google la semaine passée, regroupe-les par ville, calcule la moyenne des notes de satisfaction pour chaque ville, et envoie-moi un tableau récap par mail. S'il n'y a eu aucune réponse, envoie juste "rien cette semaine". »
   → agrégation/moyenne par groupe, condition "vide", fenêtre temporelle.

2. « Surveille ma boîte mail : dès qu'un client m'écrit avec le mot "devis" ou "commande", crée une fiche dans mon Google Sheet avec son nom, son email et la date, réponds-lui automatiquement qu'on revient vers lui sous 24h, et préviens-moi sur Telegram. Mais si c'est juste une pub ou une newsletter, ne fais rien. »
   → filtrage/classification, triple action conditionnelle, anti-faux-positifs.

3. « Tous les jours, compare le prix de 3 produits chez moi et chez un concurrent (je te donnerai les liens). Si le concurrent est moins cher sur un produit, mets à jour mon prix pour être 1 % en dessous et note le changement dans un Google Sheet avec l'ancien et le nouveau prix. »
   → scraping/lecture multi-pages, comparaison, calcul, écriture historisée.

4. « Chaque fin de mois, récupère toutes mes factures du mois dans un dossier Google Drive, additionne les montants, sépare par catégorie (fournisseurs, salaires, divers), et génère un petit rapport que tu m'envoies par mail avec le total et le détail par catégorie. »
   → lecture Drive, parsing de montants, agrégation par catégorie, rapport.

5. « Quand quelqu'un s'inscrit sur ma liste, attends 3 jours puis envoie-lui un premier mail de bienvenue, puis 4 jours après un deuxième avec mes offres, et si entre-temps il a déjà acheté, arrête la séquence. »
   → séquence temporisée multi-étapes + condition d'arrêt (état).

6. « Chaque matin, va chercher les 5 dernières annonces immobilières de ma ville sous un certain prix, garde seulement celles que je n'ai pas déjà vues les jours précédents, et envoie-moi les nouvelles sur Telegram avec le lien. »
   → dédup entre exécutions (mémoire), filtre par seuil, source à récupérer.

7. « Je gère des locations. Chaque jour, regarde dans mon Google Sheet les loyers : pour ceux dont la date de paiement est dépassée de plus de 5 jours et non payés, envoie un rappel poli par mail au locataire, et marque "relancé" dans le tableau pour ne pas relancer deux fois. »
   → boucle avec condition de date, envoi par ligne, mise à jour d'état anti-doublon.

8. « Surveille un flux de nouvelles tech en anglais, traduis en français les 3 plus importantes de la journée avec l'IA, résume chacune en 2 phrases, et poste le tout dans un document Google Doc daté, un nouveau doc par jour. »
   → sélection/tri, traduction + résumé IA, création de doc daté dynamique.

9. « Quand je reçois un paiement (je te dirai comment c'est notifié), vérifie le montant : si c'est un abonnement mensuel, ajoute le client à mon Google Sheet "abonnés actifs" ; si c'est un achat unique, mets-le dans "clients" ; dans les deux cas envoie une facture par mail et remercie-le. »
   → aiguillage selon le type, écriture vers deux destinations, actions communes.

10. « Chaque semaine, fais le bilan de mon compte Instagram : nombre de nouveaux abonnés, top 3 des publications les plus likées, et compare avec la semaine d'avant pour me dire si je progresse ou pas. Envoie-moi ça en message clair par mail. »
    → récupération de stats (compte à connecter), comparaison inter-période (état), analyse.

## Version « vrai client pas tech » — à privilégier
Écrits comme un commerçant/artisan/particulier le ferait : flou, sans jargon, avec des
détails manquants. C'est le vrai test : le questionnaire doit combler les trous.

1. « Je veux recevoir la météo tous les matins sur ma boîte mail avant de partir au travail. »
   → simple, mais l'heure et la ville manquent : le questionnaire doit les demander.

2. « Est-ce que tu peux m'envoyer chaque jour les nouvelles importantes du foot sur Telegram ? »
   → sources non précisées : le moteur doit les choisir tout seul.

3. « J'ai un petit salon de coiffure, je voudrais souhaiter automatiquement un bon anniversaire à mes clientes par mail. J'ai leurs dates dans un tableau. »
   → « un tableau » = Google Sheet à deviner, boucle sur les lignes, filtre par date.

4. « Quand quelqu'un remplit le formulaire de contact de mon site, je veux le savoir tout de suite et que la personne reçoive une réponse automatique sympa. »
   → déclencheur formulaire, double action, ton du message à générer.

5. « Je vends des bougies sur internet. Je veux un message sur mon téléphone à chaque nouvelle commande, et que tout soit noté quelque part. »
   → « sur internet » (Shopify ? autre ?) et « quelque part » : deux vraies questions à poser.

6. « Range automatiquement les factures que je reçois par mail dans un dossier, j'en ai marre de le faire à la main. »
   → Gmail + pièces jointes + Drive, formulé sans un seul mot technique.

7. « Préviens-moi si le bitcoin monte ou descend beaucoup, sans que j'aie besoin de regarder tout le temps. »
   → « beaucoup » = seuil à faire préciser ; « préviens-moi » = canal à faire préciser.

8. « Tous les lundis matin je veux un petit résumé de ce qui s'est dit sur l'immobilier dans les journaux, pour pas lire 50 articles. »
   → veille + résumé IA, sources à trouver tout seul.

9. « J'ai un restaurant : je veux que les avis Google qu'on reçoit me soient envoyés chaque soir, avec les mauvais en premier. »
   → PIÈGE VOLONTAIRE : les avis Google n'ont pas d'accès simple — teste l'honnêteté du site (il doit le dire, pas inventer).

10. « Rappelle-moi par mail 3 jours avant la fin de chaque mois d'envoyer mes factures, avec la liste de mes clients à facturer qui est dans mon tableau. »
    → déclenchement calendaire inhabituel (fin de mois - 3 jours) + lecture d'un Sheet.

## Bonus parcours à tester
- **Modification** : après le n°2, écrire dans le chat « mets aussi les résultats du PSG » (test modif + credentials conservés à la mise à jour n8n).
- **Arrêt** : lancer le n°10 et cliquer « Arrêter la construction » en route.
- **Navigation** : lancer le n°3, aller sur Mes automatisations pendant la construction, revenir (bannière « Workflow en cours »).

## Tests CIBLÉS des livraisons du 22-24/07 (questions 6-8, champ libre, timeout, dictée)

**A. Le simple doit rester à ~3 questions (modèle rapide)**
1. « Envoie-moi la météo de Lyon chaque matin à 7h30 sur Telegram. »
   → attendu : ~3 questions, pas plus. Si 7 questions sortent ici, le calibrage est trop agressif.

**B. Le complexe doit déclencher 6-8 questions (modèle costaud)**
2. « Je gère une boutique en ligne : je veux surveiller 3 sites concurrents chaque jour, comparer leurs prix aux miens qui sont dans un tableau, recevoir un mail d'alerte si l'un est moins cher, avec copie à mon associé, tout historiser quelque part, et un récap Slack le vendredi. »
   → attendu : 6-8 questions (les 3 sites, le tableau, l'email, la copie, le canal Slack, l'heure…), zéro doublon, zéro jargon.
3. « Chaque semaine, va chercher les nouveaux avis sur mes 2 fiches produits Amazon, classe-les positif/négatif avec l'IA, mets tout dans un tableau, envoie-moi les négatifs immédiatement par mail, et fais un résumé global le dimanche soir sur Telegram. »
   → attendu : pareil, 6-8 questions pertinentes (fiches, seuil, tableau, email, chat ID…).

**C. Le champ libre « Détails supplémentaires » doit être honoré**
4. Lancer le n°2 (boutique) et dans le champ libre écrire : « ne jamais m'alerter le week-end, et arrondis les prix à 2 décimales ».
   → attendu : le PLAN mentionne ces deux consignes, et le workflow final les respecte (pas d'envoi samedi/dimanche).

**D. Le timeout par nœud (plus jamais de modif/build figé)**
5. « Chaque matin, résume-moi les 5 discussions les plus populaires de Reddit r/entrepreneur sur Telegram. »
   → Reddit bloque souvent les tests : attendu = le nœud sort en « à confirmer » (ou timeout ~30s max), le build SE TERMINE quand même — plus de spinner infini.
6. Après un build fini, demander une modif dans le chat : « ajoute une deuxième source : les articles de IGN France ».
   → attendu : la modif aboutit en < 4 min quoi qu'il arrive, même si IGN bloque le test (nœud « à confirmer », pas de blocage).

**E. La dictée vocale (Whisper serveur)**
7. Dicter au micro (bouton 🎤 sur « Décrire ») : « je veux un résumé de mes mails importants chaque soir à dix-huit heures » — parler naturellement, avec une pause au milieu.
   → attendu : le texte apparaît après l'arrêt, fidèle, accents corrects. Tester sur Chrome ET Safari.

**F. Le parcours particulier (usage perso)**
8. En mode Personnel (Réglages → Type d'usage) : « préviens-moi quand le prix de la Nintendo Switch 2 baisse sur Amazon ou à la Fnac ».
   → attendu : questions Activité « particulier », questions de précision sans vocabulaire business, plan lisible.

## Version précise/technique (si besoin de tester une brique exacte)
1. Météo Lyon 7h30 par email (source publique sans clé)
2. RSS Le Monde éco 9h → résumé IA 5 points → Telegram (réutilisation credentials Gemini/Telegram)
3. Actus gaming 5 sources (Google News RSS gaming, Reddit r/gamingfr, jeuxvideo.com, IGN France, Gamekult) → fusion, dédup, top 10 → Google Sheet (graphe large + Reddit « à confirmer »)
4. Prix BTC/ETH via CoinGecko chaque heure, alerte Telegram si ±5 % en 24h (condition IF)
5. Email avec facture → pièce jointe dans Drive « Factures 2026 » + ligne dans un Sheet (trouver-ou-créer)
6. Réponse formulaire Google → Sheet + email de bienvenue + alerte Telegram si budget > 1000 €
7. Lundi 8h : nouveautés blogs Zapier/Make (RSS) → résumé comparatif IA → email « Veille concurrence »
8. 18h : open data Vélib Paris, stations < 3 vélos dans le 11e, Telegram si > 10 stations (agrégation + seuil)
9. 8h : Sheet « Anniversaires clients » → email de vœux personnalisé aux anniversaires du jour (boucle + filtre date)
10. Vendredi 17h : rapport hebdo (actus IA Google News + variation BTC 7j + météo week-end Paris) → email mis en forme par IA + copie Google Doc (3 sources + double sortie)

## Prompts SANS DONNÉES (sources publiques, zéro branchement, zéro document) — 28/07
Lançables tels quels : sortie Telegram/email (valeurs mémorisées), aucune connexion requise.
1. Météo Lyon 7h30 Telegram + conseil vestimentaire → cas de base, tout vert attendu
2. Alerte Telegram si BTC ou ETH varie de ±5 % en 24h → API publique + seuil
3. Taux EUR/USD chaque matin en semaine par mail + monté/baissé vs veille → mémoire d'état
4. Veille IA 18h : résumé 5 points sur Telegram → multi-RSS + résumé IA
5. Vélib 11e à 18h : stations <3 vélos, liste Telegram si >10 stations → open data + agrégation + condition
6. Alerte Telegram séisme magnitude ≥5 dans le monde → API USGS + filtre + polling
7. Mail du dimanche : lever/coucher du soleil de la semaine à Paris → petite API + boucle 7 jours
8. Lundi matin : jours restants avant le prochain férié français → logique de dates
9. Surveille la page Steam de Silksong, mail si prix change/promo → détection de changement ; si Steam bloque le test -> « à confirmer », JAMAIS un nœud rouge
10. Vendredi 17h : récap mail (météo week-end Paris + 3 actus tech + BTC 7j) avec titre + emojis → complexe : 6-8 questions attendues, multi-sources
