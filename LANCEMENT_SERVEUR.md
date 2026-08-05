# ⚠️ À régler AVANT le lancement sur serveur

Liste vivante des choses qui **fonctionnent aujourd'hui côté navigateur (localStorage)**
mais qui sont des **façades non sécurisées / non partagées**. Elles doivent être branchées
sur un vrai backend (comptes + base de données) avant d'ouvrir à de vrais clients.

> Règle générale : **tout ce qui vit dans le `localStorage` du navigateur** est
> (a) perdu si on vide le cache / change d'appareil, (b) modifiable par l'utilisateur,
> (c) non partagé entre plusieurs personnes. Le chantier commun = **comptes serveur +
> stockage côté serveur**. Périmètre : Loeis (server.py / base de données).

Dernière mise à jour : 2026-07-22.

---

## 1. Comptes & authentification — LE cœur du problème
- **Aujourd'hui** : pas de vrais comptes. Le « compte » = juste un email posé dans le
  navigateur. Le **mot de passe n'est jamais vérifié** (n'importe quel mot de passe
  connecte). Pas de session serveur.
- **Risque au lancement** : aucune sécurité, aucun compte réel, impossible de facturer
  ou d'identifier qui que ce soit. Un client qui change d'ordinateur « perd tout ».
- **Vrai fix** : authentification réelle (email + mot de passe vérifié, ou OAuth Google
  réel), sessions serveur. C'est le prérequis de presque tout le reste de cette liste.
- Bouton « Continuer avec Google » : échoue tant que l'origine de prod n'est pas
  enregistrée dans la console Google Cloud. Le faux sélecteur `chooser.js` est masqué mais
  à supprimer définitivement.

## 2. Crédits & facturation
- **Aujourd'hui** : les crédits sont un **compteur décoratif dans le navigateur**. Le
  serveur *calcule* le coût mais **ne débite ni ne vérifie aucun solde**. Un bouton
  « Réinitialiser (démo) » remet à zéro. La coupure « crédits épuisés » pendant la
  construction (bandeau « Mettre à niveau ») est faite **côté navigateur** → contournable
  en éditant le localStorage.
- **Risque au lancement** : n'importe qui peut consommer des appels IA (= ton argent
  OpenRouter) à volonté. Impossible de facturer réellement.
- **Vrai fix** : solde stocké et débité **côté serveur**, vérifié à chaque appel coûteux ;
  refuser le build si solde insuffisant ; paiement réel (Stripe) branché.
- **Limite de dépense OpenRouter** (le compte de Loeis) : à plafonner AVANT toute expo
  publique — sinon un pic de trafic vide le budget. (Loeis avait dit s'en charger.)
- Prix Pro : vérifier la cohérence partout (avait été à 29 € vs 50 €, unifié à 29 €).

## 3. Organisation & équipe
- **Aujourd'hui** : l'organisation (nom, membres, invitations) vit dans le localStorage.
  Le lien d'invitation fait rejoindre l'espace (badge, rôle Membre) **mais rien n'est
  synchronisé entre appareils** : le propriétaire ne voit pas que l'invité a accepté, et
  **les automatisations ne se partagent pas** entre les membres.
- **Risque au lancement** : l'organisation « ne marche pas » vraiment dès qu'il y a plus
  d'une personne — c'est cosmétique tant qu'il n'y a pas de serveur.
- **Vrai fix** : organisations, membres, rôles et **automatisations partagées** stockés
  côté serveur, avec droits d'accès par membre.

## 4. Persistance des automatisations
- **Aujourd'hui** : toutes les automatisations (`fluxo_runs`) et les brouillons en cours
  (`fluxo_wizard`, `fluxo_activeBuild`) sont dans le navigateur. **Vider le cache = tout
  perdu** (déjà arrivé à Léo). Limite silencieuse à 30 automatisations gardées.
- **Récup partielle actuelle** : celles **déployées dans n8n** survivent (elles sont sur
  le VPS n8n) → ré-importables via « Connecter mon n8n ». Les non-déployées sont perdues.
- **Vrai fix** : stockage des automatisations côté serveur, lié au compte. En attendant,
  un bouton **export/import** (sauvegarde locale) est faisable côté site — à faire si on
  retarde les comptes serveur.
- **Type d'usage** (`fluxo_usage` = perso/pro, choisi à l'inscription + réglable dans le
  profil) : dans le localStorage aussi → à rattacher au compte serveur pour qu'il suive
  l'utilisateur sur tous ses appareils. Sans compte serveur, vider le cache le remet à
  « perso » par défaut. Le moteur reçoit déjà `usage` (questions/plan/build) — voir brief Loeis.

## 5. Sécurité du compte
- **2FA** et **changement de mot de passe** : boutons grisés « bientôt disponible » —
  purement décoratifs, à implémenter réellement (dépend des comptes serveur).
- **Clés API Fluxo** (`flx_...`) : générées aléatoirement côté navigateur, ne servent à
  rien. L'API publique n'existe pas encore. Section masquée aujourd'hui.
- **« Mes informations mémorisées »** (email, chat ID Telegram, clés API des sources,
  tokens connecteurs) : tout est dans le localStorage. Lisible par quiconque a accès à
  l'ordinateur/au profil du navigateur. Le vrai stockage sécurisé (chiffré côté serveur)
  vient avec les comptes.

## 6. Anti-abus / robustesse (à durcir avant expo publique)
- Anti-abus actuel : 30 appels LLM/h/IP + plafond journalier + corps max 200 Ko. OK pour
  du test, à revoir pour de vrais volumes.
- **Empêcher les faux comptes / multi-comptes** : aujourd'hui rien n'empêche de recréer
  des comptes pour re-toucher les crédits offerts. À gérer (vérif email, limites par
  compte réel) — sinon on se fait « liquider » vite (mot de Léo).
- **`N8N_API_KEY` obligatoire dans l'env de prod** : sans elle, le moteur livre
  silencieusement « sur vérification build seule » (aucune exécution réelle) — vu en réel
  le 28/07 : un workflow livré avec une erreur détectable. Brief envoyé à Loeis : banc
  indisponible = incident bruyant (refus de démarrer ou alerte), jamais silencieux.
- Détails serveur : `.env` obligatoire au boot (crash sinon) ; TLS non vérifié
  (`ssl._create_unverified_context`) sur les appels sortants → activer la vérif en prod.

## 7. Infrastructure
- Site Fluxo : tourne en local chez Léo + procédure de déploiement prête dans `deploy/`
  (VPS Hostinger, systemd + nginx + basic auth). Domaine de prod à choisir.
- Quand le trafic montera : le VPS actuel ne tiendra pas les gros volumes d'appels IA →
  prévoir montée en charge (GPU/serveurs, modèles open source) — évoqué, pas urgent.
- Cache navigateur : ajouter `Cache-Control: no-cache` sur les fichiers statiques
  (server.py) pour éviter que les utilisateurs voient une vieille version. (Loeis)

---

## Ce qui, au contraire, est DÉJÀ solide (ne pas casser)
- Le cœur produit : générer → exécuter sur vraies données → réparer → livrer.
- Déploiement réel dans le n8n du client (création/màj credentials, mise à jour en place).
- La synchro auto du moteur local de Léo (LaunchAgent, voir `sync_moteur.sh`).
