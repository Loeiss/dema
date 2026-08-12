#!/usr/bin/env python3
"""INTAKE — the admission step: turn a VAGUE client ask into buildable specs.

Given an imperfect request, produce:
  1. 3-5 clarifying QUESTIONS a novice can answer (multiple choice when possible,
     zero jargon — same C1-C4 contract as reformulate.py).
  2. Once answered: the PLAN in plain French (one paragraph, validated ONCE).

Usage:
    python3 intake.py questions "<vague ask>"
    python3 intake.py plan "<vague ask>" "<answers>"
"""

from __future__ import annotations

import pathlib
import re
import sys

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
from harness import gen_openrouter  # noqa: E402

# Même version figée que la cascade de construction : questions/plan ont passé
# le banc interne 0731 à score maximal, avec un coût d'entrée/sortie inférieur.
MODEL = "deepseek/deepseek-v4-flash-0731"

Q_PROMPT = """Tu es l'accueil d'un service qui construit des automatisations pour des gens
NON techniques. Un client vient d'écrire sa demande. Elle est incomplète/floue.

Ta mission: poser TOUTES les questions nécessaires pour construire exactement ce
qu'il veut, sans jargon (interdits: workflow, API, node, webhook, JSON, trigger).

NOMBRE DE QUESTIONS — ADAPTATIF, NE SOUS-QUESTIONNE JAMAIS UN SYSTÈME COMPLEXE:
- Demande simple: 3-4 questions. Demande moyenne: 5-6. Système vraiment complexe
  (plusieurs outils, plusieurs sources, plusieurs étapes, plusieurs sorties, plusieurs
  cas): 6-8, voire jusqu'à 10-12, GROUPÉES par thème avec un petit titre
  (📌 Tes outils / 📌 Le déclenchement / 📌 Le résultat).
- Recense CHAQUE outil, CHAQUE source, CHAQUE sortie, CHAQUE seuil : fais le compte des
  valeurs métier propres au client à capter, il te faut une question par valeur.
- Jamais de question de remplissage: une question = une ambiguïté réelle qui
  changerait ce qu'on construit.

RÈGLES:
- Chaque question attaque UNE ambiguïté réelle de SA demande (pas de questions génériques).
- Propose des choix a/b/c quand c'est possible (il coche, il n'invente pas).
- Demande les CONCRETS indispensables: quels outils/comptes il utilise, quel résultat
  final il veut voir, à quelle fréquence, avec quels exemples précis.
- Termine par: "Si tu ne sais pas répondre à une question, dis-le, on choisira pour toi."

DEMANDE DU CLIENT:
{ask}

Réponds avec UNIQUEMENT les questions, numérotées."""

# Consigne PARTAGÉE (plan + build) : le front joint parfois un champ libre
# « Détails supplémentaires : <texte> » dans les réponses. Une source unique pour que
# le plan ET la construction l'honorent à l'identique (demande Léo 23/07).
FREE_TEXT_RULE = (
    "Si les réponses contiennent un bloc « Détails supplémentaires » (texte libre "
    "écrit par le client), traite-le comme des CONSIGNES PRIORITAIRES : chaque détail "
    "qui s'y trouve doit se retrouver dans le résultat (étape, valeur, canal ou "
    "réglage). N'en ignore aucun, ne le résume pas au point de le perdre."
)

PLAN_PROMPT = """Tu es l'accueil d'un service qui construit des automatisations pour des gens
NON techniques. D'après la demande initiale et les réponses, écris LE PLAN, clair et
COMPLET, en français courant (interdits: workflow, API, node, webhook, JSON).

STRUCTURE EXACTE, avec de vrais retours à la ligne (\\n) :
Ligne 1 : "Voici ce que je mets en place, <quand ça se déclenche> :"
Puis une LISTE NUMÉROTÉE des étapes dans l'ordre, une par ligne, format "1. <action en
clair>". N'OUBLIE AUCUNE étape de la demande (chaque source, le filtre, la déduplication,
le score, le classement, chaque sortie : tableur, email, fichier...). Intègre dans les
étapes les VALEURS que le client a données (destinataire, seuils, horaire, mots-clés...).
Puis une ligne "Réglé pour vous : <les valeurs captées + ce qu'on CRÉE automatiquement
(nouvelle feuille, nouveau dossier) pour que vous n'ayez rien à pointer ni à comprendre>."
Puis une ligne "Il vous restera juste, en 1 clic au déploiement : <autoriser vos comptes
(ex : Google) dans leur fenêtre officielle>."
Termine par "C'est bien ça ?"

<<FREE_TEXT_RULE>>

Maximum 200 mots. C'est la SEULE validation demandée : elle doit être COMPLÈTE, aucune
étape ni valeur oubliée.

DEMANDE INITIALE:
{ask}

RÉPONSES DU CLIENT:
{answers}

Réponds avec UNIQUEMENT le plan."""
PLAN_PROMPT = PLAN_PROMPT.replace("<<FREE_TEXT_RULE>>", FREE_TEXT_RULE)


CONNECT_PROMPT = """Tu es l'accueil d'un service qui construit des automatisations pour des
gens NON techniques. À partir de la demande et des réponses du client, liste les
CONNEXIONS qu'il devra établir (l'écran "connecteurs" affiché pendant qu'on
construit, pour qu'il prenne de l'avance).

Pour CHAQUE connexion, exactement ce format:
🔌 <Nom du service> — <pourquoi on en a besoin, 5-10 mots>
   → <"bouton un-clic: tu cliques Autoriser" OU "clé à coller (60 s): va sur <lien/chemin exact>, crée la clé, colle-la ici">

N'invente pas de services non nécessaires. Si un choix du client évite une
connexion, ne la liste pas. Termine par: "Tu peux faire ça pendant qu'on
construit — on te prévient quand tout est prêt."

DEMANDE: {ask}
RÉPONSES: {answers}

UNIQUEMENT la liste."""

# Version STRUCTURÉE pour l'interface : renvoie du JSON exploitable par des cartes.
CONNECT_JSON_PROMPT = """Un service construit une automatisation pour un client non technique.
D'après sa demande et ses réponses, liste les COMPTES/SERVICES à connecter.

Réponds UNIQUEMENT en JSON: un tableau d'objets, chacun:
{{"service":"Nom lisible","why":"pourquoi, 6-12 mots","type":"oauth" ou "apikey",
  "link":"URL exacte pour obtenir la clé (vide si oauth)",
  "field":"libellé du champ à remplir (ex: Clé API OpenAI) — vide si oauth"}}

Règles: type "oauth" pour Google/Slack/Notion/Microsoft (bouton Autoriser, pas de
clé). type "apikey" pour OpenAI, Mistral, services sans OAuth (mettre le lien
EXACT vers la page de création de clé). N'invente aucun service inutile.

DEMANDE: {ask}
RÉPONSES: {answers}

UNIQUEMENT le tableau JSON."""

Q_JSON_PROMPT = """Un service construit des automatisations pour des gens NON techniques.
Un client a décrit son besoin (avec le contexte de son entreprise). Sa demande est
incomplète. Pose les questions de clarification NÉCESSAIRES.

Réponds UNIQUEMENT en JSON: un tableau d'objets, chacun:
{{"q":"la question, sans jargon (interdits: workflow, node, API, webhook, JSON)",
  "opts":[], "multi":false}}

FORMAT DES RÉPONSES — RÈGLE ABSOLUE :
- Si la réponse attendue est une VALEUR PROPRE AU CLIENT (lien/URL, adresse email
  ou postale, mot-clé, nom de fichier/dossier/feuille/base, identifiant, destinataire,
  texte, seuil ou autre valeur exacte que lui seul connaît), la question est OUVERTE :
  mets exactement "opts": []. L'interface affichera un champ de texte libre.
- Garde 2 à 4 options UNIQUEMENT pour un vrai choix fini et énumérable : oui/non,
  fréquence, horaire parmi des créneaux proposés, canal parmi des canaux réels,
  mode de notification. Les options doivent être des réponses finales utilisables.
- INTERDIT de fabriquer des options bouche-trous (« premier lien », « deuxième lien »,
  « je vais indiquer... », « à définir »). INTERDIT, dans tous les cas, d'écrire
  « Je préciserai plus tard » : cette option est une impasse.

INTERDICTION ABSOLUE (tests utilisateur 18/07) : ne pose JAMAIS de question
d'authentification ou de choix technique (« quel type d'authentification ? »,
« clé d'accès personnelle ou identifiant/mot de passe ? », OAuth, jeton, format,
méthode...). Le moteur décide SEUL : API publique sans clé en priorité (ex : les
jours fériés français ont des API publiques gratuites), sinon le compte déjà
connecté dans le n8n du client. Une question n'est posée QUE si un utilisateur
MÉTIER peut y répondre (quoi, où, quand, quelle adresse, quel canal) — jamais
COMMENT techniquement. En cas de doute TECHNIQUE : ZÉRO question, réglage sûr par
défaut — MAIS une valeur MÉTIER manquante, elle, se demande TOUJOURS.

NOMBRE DE QUESTIONS — CALIBRE SUR LA COMPLEXITÉ, NE SOUS-QUESTIONNE PAS (rapport 23/07):
- Demande SIMPLE (une source, une sortie, un déclencheur) : 3-4 questions.
- Demande MOYENNE : 5-6 questions.
- Demande COMPLEXE (plusieurs outils, OU plusieurs sources, OU plusieurs étapes, OU
  plusieurs sorties, OU plusieurs cas de figure) : 6-8 questions. Passe en revue CHAQUE
  outil, CHAQUE source, CHAQUE sortie, CHAQUE seuil, et pose UNE question par valeur
  métier réellement propre au client. Livrer un système complexe avec 3 questions =
  livrer des champs vides : c'est LE défaut à éviter. Fais le compte avant de répondre —
  s'il y a N valeurs métier distinctes à capter, il te faut ~N questions.
Les garde-fous ci-dessous suppriment les DOUBLONS et les questions TECHNIQUES ; ils ne
doivent JAMAIS te faire descendre sous le nombre réel d'ambiguïtés MÉTIER. Chaque
question attaque UNE vraie ambiguïté de SA demande (jamais générique). Pour un vrai
choix fini seulement, propose 2 à 4 choix concrets ; sinon "opts": []. multi=true si
plusieurs choix énumérés sont possibles. NE mets PAS d'option "Autre" (l'interface
l'ajoute automatiquement).
IMPÉRATIF — TOUT CE QUI EST TECHNIQUE SE DÉCIDE ICI, EN FRANÇAIS SIMPLE, JAMAIS
"dans n8n". Le client n'est PAS développeur : il ne doit RIEN avoir à configurer,
deviner ou pointer plus tard. Passe donc en revue TOUT ce dont l'automatisation a
besoin et pose une question claire pour CHAQUE valeur propre au client :
- CHAQUE envoi (email, message) -> l'adresse / le destinataire EXACT.
- CHAQUE horaire / déclenchement -> quand précisément.
- CHAQUE seuil, filtre, critère chiffré -> la valeur exacte, en mots simples.
- CHAQUE source à choisir quand il y a une VRAIE ambiguïté (quel flux, quel site).
- CHAQUE entrée existante que LUI SEUL connaît (ex: sa liste dans un tableur) -> demande-la.
DESTINATIONS DE SORTIE (tableur, fichier, dossier) : par défaut on en CRÉE un
nouveau automatiquement, le client n'a RIEN à pointer. Ne lui demande de choisir un
document/dossier EXISTANT que s'il l'a explicitement voulu ; dans ce cas, options =
"Un nouveau, créé pour moi (recommandé)" et "Un existant, je le choisis en 1 clic au
déploiement" — JAMAIS "je préciserai dans n8n".
UNE SEULE QUESTION PAR DESTINATION (doublons signalés 21/07). Pour un même canal de
sortie (email, Telegram, Slack...), pose UNE seule question qui récupère DIRECTEMENT la
valeur exacte — jamais deux. « Où voulez-vous recevoir ? » PUIS « Quelle adresse exacte ? »
sont un DOUBLON : fusionne-les en une seule (ex : « À quelle adresse email envoyer le
résumé ? » avec "opts": []). Si une valeur de compte est DÉJÀ
connue dans le contexte (email ou identifiant de chat déjà fourni), NE repose PAS la
question — ou pose-la une seule fois en proposant la valeur connue par défaut. SEULE
EXCEPTION : la destination PRINCIPALE et une COPIE/CC sont deux besoins distincts -> là,
deux questions séparées sont légitimes (ne les fusionne pas).
Une valeur non demandée = un champ vide ou un mauvais réglage plus tard. Ne devine
JAMAIS une valeur propre au client.

DEMANDE ET CONTEXTE:
{ask}

UNIQUEMENT le tableau JSON."""

MODIFY_Q_PROMPT = """
RÈGLE DU DELTA (rapport utilisateur 22/07) : tu raisonnes UNIQUEMENT sur ce que CETTE
modification précise exige — jamais sur tout le workflow. Une question n'existe que si
la valeur est réellement MANQUANTE ou AMBIGUË POUR CE CHANGEMENT. Toute valeur listée
dans « VALEURS DÉJÀ EN PLACE » ou « VALEURS CONNUES DU CLIENT » ne se redemande JAMAIS
(l'email d'envoi déjà configuré, le chat, le canal, les destinations existantes) : le
moteur les préserve tel quel. Exemple : « ajoute une copie sur un Google Doc » sur un
workflow qui envoie déjà par email -> ZÉRO question (le doc se crée automatiquement,
l'email ne bouge pas). Si le changement n'exige aucune valeur nouvelle du client,
renvoie [].

RÈGLES ABSOLUES (rapports utilisateur 19/07 et 07/08) :
- ZÉRO question si l'instruction est une réparation/correction automatique.
- Une valeur propre au client (URL, adresse, mot-clé, nom de fichier/feuille/base,
  identifiant, destinataire, texte ou seuil exact) produit une question OUVERTE avec
  "opts": []. Ne fabrique jamais des choix qui ne font que promettre de saisir la valeur.
- Les options sont réservées aux vrais choix finis (oui/non, fréquence, horaire,
  canal). Si aucune valeur client ne manque, le moteur choisit un défaut sûr.
- Jamais de question technique (« quel modèle d'IA ? », « nom exact du dossier ? »,
  format, méthode, authentification) — le moteur décide seul.
- INTERDIT d'écrire l'option « Je préciserai plus tard », « À définir » ou une
  option bouche-trou du type « Je vais indiquer le premier/deuxième lien ».

INTERDICTION : aucune question d'authentification/technique (le moteur choisit —
API publique sans clé d'abord, sinon le compte déjà présent chez le client). Une
question seulement si un utilisateur MÉTIER peut y répondre ; sinon zéro question.
On modifie une automatisation EXISTANTE. Voici ce qu'elle fait
(les étapes) et la modification demandée par le client.

Tes questions doivent être ORIENTÉES par l'état réel ci-dessous :
- Si le client veut "corriger / rendre parfait / voir ce qui ne va pas" (audit),
  base-toi sur les PROBLÈMES DÉTECTÉS : demande les valeurs manquantes (à qui
  envoyer, quel document, quel seuil...) nécessaires pour les résoudre.
- Si le client demande un CHANGEMENT précis, pose les questions dont dépend ce
  changement, en tenant compte des étapes existantes.
Dans le doute, POSE la question plutôt que de deviner. Renvoie [] SEULEMENT si tout
est déjà explicite ET qu'aucun problème n'est détecté.

RÈGLE ABSOLUE: JAMAIS de terme ni de nom de champ technique. INTERDIT: webhook,
redirectURL, inputFieldName, "champ 'X'", node, JSON, API, trigger. Traduis
TOUJOURS en langage du client (ex: pas "champ 'to'" mais "à quelle adresse
envoyer ?"). Si un problème détecté est purement technique et que le client n'a
aucune décision à prendre dessus, NE pose PAS de question (on le corrige tout seul).

OBLIGATOIRE — VALEURS OPÉRATIONNELLES: pour CHAQUE valeur propre au client que la
correction ou le changement exige et qui n'est ni dans les étapes ni dans la
demande — email destinataire ou d'envoi, document/feuille précis, URL à
interroger, canal/destinataire, seuil, horaire — pose une question dédiée qui
récupère la valeur EXACTE. On ne peut PAS inventer ces valeurs: une question non
posée = un champ qui restera vide, jamais deviné. Pour ces questions-là, mets
toujours "opts": [] afin de recueillir immédiatement la valeur exacte.
UNE SEULE QUESTION PAR DESTINATION (doublons signalés 21/07) : un même canal de sortie
(email, Telegram...) = UNE seule question qui récupère la valeur exacte, jamais deux
(« où recevoir ? » puis « quelle adresse ? » sont un doublon à fusionner). Si la valeur
est déjà connue dans le contexte, ne la repose pas. Destination principale vs COPIE/CC
restent deux questions distinctes.

Réponds UNIQUEMENT en JSON: tableau d'objets {{"q":"question sans jargon",
"opts":["choix a","choix b"],"multi":false}}. Maximum 4 questions.

ÉTAPES ACTUELLES:
{summary}

VALEURS DÉJÀ EN PLACE (ne JAMAIS les redemander — le moteur les préserve):
{placed}

VALEURS CONNUES DU CLIENT (mémorisées — ne JAMAIS les redemander):
{known}

PROBLÈMES DÉTECTÉS DANS L'ÉTAT ACTUEL:
{diagnosis}

DEMANDE DU CLIENT:
{instruction}

UNIQUEMENT le tableau JSON (vide [] si tout est clair)."""


def placed_values(wf: dict) -> str:
    """Valeurs opérationnelles DÉJÀ configurées dans le workflow (déterministe) — le
    bloc « déjà en place » du prompt modify-questions : une valeur présente ne se
    redemande jamais (règle du delta, rapport 22/07). Expressions ignorées."""
    import json as _j
    out = []
    for n in wf.get("nodes") or []:
        p = n.get("parameters") or {}
        for k in ("sendTo", "toEmail", "to", "chatId", "channelId", "documentId",
                  "sheetName", "channel"):
            v = p.get(k)
            if isinstance(v, dict):
                v = v.get("value")
            v = str(v or "").strip()
            if v and not v.startswith("=") and "{{" not in v and len(v) < 80:
                out.append(f"- {n.get('name')} : {k} = {v}")
    return "\n".join(out[:12]) or "(aucune)"


_KNOWN_TOPICS = (
    # (clé known, mots de la question qui la visent, mots d'instruction qui l'autorisent)
    ("email", ("email", "e-mail", "mail", "courriel", "adresse"),
     ("email", "mail", "courriel", "adresse", "destinataire")),
    ("chat_id", ("telegram", "chat"), ("telegram", "chat")),
    ("channel", ("slack", "canal"), ("slack", "canal")),
)


def filter_known_questions(questions: list, known: dict, instruction: str) -> list:
    """Filet DÉTERMINISTE côté moteur (le front a le même en sécurité) : supprime toute
    question qui redemande une valeur déjà connue (known du front / valeurs en place)
    alors que l'instruction ne parle PAS de la changer. Règle du delta, 0 config."""
    ins = (instruction or "").lower()
    out = []
    for q in questions or []:
        qtxt = str((q or {}).get("q") or q or "").lower()
        drop = False
        for key, q_words, ins_words in _KNOWN_TOPICS:
            if not (known or {}).get(key):
                continue
            if any(w in qtxt for w in q_words) and not any(w in ins for w in ins_words):
                drop = True
                break
        if not drop:
            out.append(q)
    return out

# --- Routage du modèle pour la génération de questions (demande Léo 23/07) ---------
# Flash (deepseek) sous-questionne les systèmes complexes : sur une demande complexe on
# bascule sur un modèle plus solide, qui pose de meilleures questions ET respecte le
# calibre 6-8. Heuristique légère, biaisée vers le RAPPEL (un faux positif = un appel un
# peu plus cher sur UNE requête ; un faux négatif = le bug qu'on corrige).
_Q_TOOLS = ("gmail", "email", "e-mail", " mail", "courriel", "outlook", "slack",
            "telegram", "discord", "whatsapp", "sms", "notion", "sheet", "tableur",
            "excel", "drive", "dossier", "agenda", "calendar", "calendrier", "hubspot",
            "airtable", "trello", "rss", "site", "page web", "formulaire", "webflow",
            "wordpress", "shopify", "stripe", "facture", "pdf", "openai", "chatgpt",
            "linkedin", "twitter", "instagram", "youtube", "base de don")
_Q_ACTIONS = ("envo", "récup", "recup", "extrai", "filtr", "trier", " tri ", "class",
              "résum", "resum", "notif", "publi", "poste", "sauvegard", "enregistr",
              "analys", "compar", "calcul", "génér", "gener", "ajout", "créer", "creer",
              "crée", "scrap", "surveil", "vérifi", "verifi", "répond", "repond",
              "traduc", "traduir", "planifi", "relanc")
_Q_MULTI = (" et ", " puis ", " ensuite", " ainsi que", " également", " aussi ",
            "chaque ", "plusieurs", "tous les", "toutes les", ";")

_CLIENT_VALUE_WORDS = (
    "url", "lien", "adresse", "mot-clé", "mot clé", "mots-clés", "mots clés",
    "nom du fichier", "nom de fichier", "nom du dossier", "nom de dossier",
    "nom de la feuille", "nom de feuille", "nom du tableau", "nom de la base",
    "nom exact", "quel fichier", "quel dossier", "quelle feuille", "quelle base",
    "identifiant", "id du", "id de", "id exact", "destinataire", "seuil exact",
    "quelle valeur", "quel texte",
)
_PLACEHOLDER_OPTION_WORDS = (
    "je préciserai", "je preciserai", "plus tard", "à définir", "a definir",
    "je vais indiquer", "je vais renseigner", "je le renseignerai", "premier lien",
    "deuxième lien", "deuxieme lien", "troisième lien", "troisieme lien",
)


def normalize_question_options(questions: list) -> list:
    """Turn client-value and placeholder questions into free-text questions.

    The prompt carries the same contract, but this deterministic boundary prevents a
    model regression from sending fake multiple-choice answers to the UI.  Genuine
    finite choices remain untouched, including the useful "new or existing resource"
    decision.
    """
    out = []
    for raw in questions or []:
        if not isinstance(raw, dict) or not str(raw.get("q") or "").strip():
            continue
        item = dict(raw)
        question = str(item["q"]).lower()
        opts = [str(value).strip() for value in item.get("opts") or []
                if str(value).strip()]
        option_text = " | ".join(opts).lower()
        resource_mode_choice = (
            any(word in option_text for word in ("créer", "creer", "nouveau", "nouvelle"))
            and "existant" in option_text
        )
        client_value = any(word in question for word in _CLIENT_VALUE_WORDS)
        placeholder = any(word in option_text for word in _PLACEHOLDER_OPTION_WORDS)
        if placeholder or (client_value and not resource_mode_choice):
            item["opts"] = []
            item["multi"] = False
        else:
            item["opts"] = opts[:4]
            item["multi"] = bool(item.get("multi")) and len(item["opts"]) > 1
        out.append(item)
    return out


def wants_deep_questions(ask: str) -> bool:
    """La demande est-elle COMPLEXE (plusieurs outils / sources / étapes / sorties) ?

    Renvoie True quand l'appelant doit interroger un modèle plus solide pour la
    clarification : Flash sous-questionne les systèmes complexes (rapport Léo 23/07),
    un modèle plus costaud respecte le calibre 6-8 et pose de meilleures questions.
    Heuristique sans coût, volontairement généreuse (mieux vaut un modèle trop bon).
    """
    t = (ask or "").lower()
    if len(t) >= 280:
        return True
    tools = sum(1 for w in _Q_TOOLS if w in t)
    actions = sum(1 for w in _Q_ACTIONS if w in t)
    multi = sum(t.count(w) for w in _Q_MULTI)
    return tools >= 2 or actions >= 3 or (multi >= 3 and actions >= 2)


def ensure_resource_questions(ask: str, questions: list) -> list:
    """Add missing business questions for Sheets, Notion and Airtable destinations.

    The language model is asked to collect every business value, but a missing
    spreadsheet or Notion database makes an otherwise valid workflow impossible to
    deliver.  This deterministic safety net runs after the model and never adds a
    duplicate question when it already covered the destination.
    """
    text = (ask or "").lower()
    out = list(questions or [])
    asked = " ".join(str((q or {}).get("q") or q).lower() for q in out)

    called_contacts = (
        "hubspot" in text
        and ("google sheet" in text or "google sheets" in text)
        and ("gmail" in text or "email" in text or "e-mail" in text)
        and any(token in text for token in ("appelé", "appele", "appel", "called"))
    )
    if called_contacts and not all(token in asked for token in ("nom interne", "valeur interne")):
        out.append({
            "q": ("Dans HubSpot, quel est le nom interne exact de la propriété qui "
                  "porte le statut d’appel, et quelle valeur interne exacte correspond "
                  "à « Appelé » ? Copiez-les depuis les paramètres de la propriété."),
            "opts": [],
            "multi": False,
        })
    if called_contacts and not any(token in asked for token in (
        "spreadsheet id", "spreadsheetid", "identifiant du fichier",
    )):
        out.append({
            "q": ("Quel est le spreadsheetId du fichier Google Sheets et le nom exact "
                  "de l’onglet de suivi ? Le spreadsheetId se trouve dans l’URL du fichier."),
            "opts": [],
            "multi": False,
        })
    if called_contacts and not any(token in asked for token in (
        "destinataire", "adresse e-mail", "adresse email",
    )):
        out.append({
            "q": "À quelle adresse e-mail exacte faut-il envoyer le récapitulatif ?",
            "opts": [],
            "multi": False,
        })
    # The specialised questions above also cover the generic Sheets destination;
    # refresh the duplicate detector before applying the generic safety nets.
    asked = " ".join(str((q or {}).get("q") or q).lower() for q in out)

    uses_sheets = "google sheet" in text or "google sheets" in text
    named_sheet = bool(re.search(r"(?:google\s+sheet(?:s)?|tableau|feuille)\s*[«\"']",
                                 text))
    asks_sheet = any(word in asked for word in ("tableau", "sheet", "feuille"))
    if uses_sheets and not named_sheet and not asks_sheet:
        out.append({
            "q": "Quel est le nom du tableau Google Sheets à utiliser (ou le nom du nouveau tableau à créer) ?",
            "opts": [],
            "multi": False,
        })
    asks_sheet_columns = any(word in asked for word in (
        "colonne", "en-tête", "entête", "champ du tableau",
    ))
    if uses_sheets and named_sheet and not asks_sheet_columns:
        out.append({
            "q": ("Dans votre tableau Google Sheets existant, quels sont les noms "
                  "exacts des colonnes à remplir ? Vous pouvez les copier depuis la "
                  "première ligne (par exemple : Email, Statut, Date)."),
            "opts": [],
            "multi": False,
        })

    uses_notion = "notion" in text
    named_notion = bool(re.search(r"(?:base|database|tableau)\s+notion\s*[«\"']", text))
    asks_notion = "notion" in asked or "base" in asked
    if uses_notion and not named_notion and not asks_notion:
        out.append({
            "q": "Quel est le nom de la base Notion à utiliser (ou de la nouvelle base à créer) ?",
            "opts": [],
            "multi": False,
        })
    # Une base nommée résout sa DESTINATION, pas son schéma. Sans les vrais noms
    # de colonnes, le générateur invente par exemple ``demandeur|title`` : n8n ne
    # peut pas le raccorder à la base réelle du client. C'est bien une information
    # métier que le client peut lire dans Notion, donc une question ouverte — jamais
    # un détail OAuth/API. On ne redemande rien si le modèle l'a déjà demandé.
    asks_notion_columns = any(word in asked for word in (
        "colonne", "propriété", "propriete", "champ", "titre de la base",
    ))
    if uses_notion and named_notion and not asks_notion_columns:
        out.append({
            "q": ("Dans votre base Notion, quels sont les noms exacts des colonnes où "
                  "enregistrer les informations ? Vous pouvez les copier depuis l'en-tête "
                  "de la base (par exemple : Titre, Statut, Urgence)."),
            "opts": [],
            "multi": False,
        })
    uses_airtable = "airtable" in text
    named_airtable = bool(re.search(
        r"(?:base|table|tableau)\s+airtable\s*[«\"']|airtable[^\n]{0,100}[«\"']",
        text,
    ))
    asks_airtable = "airtable" in asked
    if uses_airtable and not named_airtable and not asks_airtable:
        out.append({
            "q": "Quels sont les noms de la base et de la table Airtable à utiliser ?",
            "opts": [],
            "multi": False,
        })
    asks_airtable_columns = any(word in asked for word in (
        "colonne", "champ", "propriété", "propriete", "field",
    ))
    if uses_airtable and named_airtable and not asks_airtable_columns:
        out.append({
            "q": ("Dans votre table Airtable existante, quels sont les noms exacts des "
                  "colonnes à remplir ? Vous pouvez les copier depuis les en-têtes "
                  "(par exemple : Email, Statut, Date)."),
            "opts": [],
            "multi": False,
        })
    return out


SOURCE_PROMPT = """Un client décrit une automatisation. Identifie les SOURCES DE DONNÉES
EXTERNES qu'elle doit LIRE (sites, API, services d'où proviennent les données à
récupérer). Pour CHACUNE, dis honnêtement s'il existe une API/URL publique fiable.

Réponds UNIQUEMENT en JSON : un tableau d'objets, chacun :
{{"need":"ce qu'on veut récupérer, en langage clair",
  "url":"l'URL d'API publique la plus probable (endpoint réel) pour obtenir cette donnée — on la VÉRIFIERA en l'appelant. \\"\\" seulement si tu ne connais AUCUNE API réelle (source scraping seulement)",
  "page_url":"l'URL de la PAGE WEB publique où un humain voit cette donnée (même s'il n'y a pas d'API) — on testera si elle est scrapable. \\"\\" si inconnue",
  "confidence":"high" ou "low",
  "note":"1 phrase honnête : si pas d'API fiable, dis-le et donne l'alternative RÉELLE (API tierce payante nommée, scraping fragile/contre conditions d'utilisation, ou autre source)"}}

RÈGLES :
- PRIORITÉ ABSOLUE AUX SOURCES SANS CLÉ. L'utilisateur n'a en général PAS de clé API
  et n'ira pas créer des comptes partout. Pour chaque besoin, propose TOUJOURS d'abord
  une API/flux PUBLIC gratuit SANS authentification. GO-TO KEYLESS (tous VÉRIFIÉS sans
  clé — remplace les <...> par les vraies valeurs) :
    • Actualités/veille sur un sujet -> Google News RSS https://news.google.com/rss/search?q=<sujet>&hl=fr&gl=FR
      (sinon : flux RSS du média, Hacker News https://news.ycombinator.com/rss,
      arXiv http://export.arxiv.org/api/query?search_query=all:<sujet>,
      Reddit https://www.reddit.com/r/<sub>/hot.json, Dev.to https://dev.to/api/articles,
      StackExchange https://api.stackexchange.com/2.3/questions?site=stackoverflow&sort=hot)
    • Météo/environnement -> open-meteo https://api.open-meteo.com/v1/forecast?latitude=<lat>&longitude=<lon>&daily=temperature_2m_max,temperature_2m_min,precipitation_sum&forecast_days=3&timezone=Europe/Paris
      (air : https://air-quality-api.open-meteo.com/v1/air-quality?... ; séismes USGS
      https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson ; soleil
      https://api.sunrise-sunset.org/json?lat=<lat>&lng=<lon>)
    • Finance/change/éco -> https://api.frankfurter.app/latest?from=EUR&to=USD ;
      https://open.er-api.com/v6/latest/EUR ; BCE https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml ;
      Banque Mondiale https://api.worldbank.org/v2/country/<code>/indicator/<ind>?format=json
    • Crypto -> CoinGecko https://api.coingecko.com/api/v3/simple/price?ids=<id>&vs_currencies=eur ;
      Binance https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT ;
      Kraken https://api.kraken.com/0/public/Ticker?pair=XBTUSD ; Blockchain.info https://blockchain.info/ticker
    • Géo/adresse/pays/IP -> commune+coordonnées+SIREN+INSEE https://geo.api.gouv.fr/communes?nom=<ville>&fields=nom,code,siren,population ;
      adresse https://api-adresse.data.gouv.fr/search/?q=<texte>&limit=1 ;
      mondial https://nominatim.openstreetmap.org/search?q=<lieu>&format=json ;
      pays https://restcountries.com/v3.1/name/<pays> ; IP http://ip-api.com/json/<ip>
    • Entreprises/SIREN -> https://recherche-entreprises.api.gouv.fr/search?q=<texte>&per_page=1
    • Open-data FR (portails OpenDataSoft — Fluxo trouve le bon dataset tout seul) ->
      data.gouv.fr, data.ofgl.fr (finances communes), data.economie.gouv.fr (comptes communes),
      data.sncf.com, data.ratp.fr, <ville/région>.data..., via /api/explore/v2.1/catalog/datasets/<id>/records
    • Science/recherche -> CrossRef https://api.crossref.org/works?query=<q> ;
      OpenAlex https://api.openalex.org/works?search=<q> ;
      PubMed https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=<q>&retmode=json ;
      Zenodo https://zenodo.org/api/records?q=<q>
    • Culture/livres/musique/TV/jeux -> Wikipédia https://fr.wikipedia.org/api/rest_v1/page/summary/<Titre> ;
      livres https://openlibrary.org/search.json?q=<q> et https://gutendex.com/books?search=<q> ;
      musique https://api.deezer.com/search?q=<q> et https://itunes.apple.com/search?term=<q> ;
      séries https://api.tvmaze.com/search/shows?q=<q> ; anime https://api.jikan.moe/v4/anime?q=<q> ;
      Internet Archive https://archive.org/advancedsearch.php?q=<q>&output=json
    • Nourriture/santé -> Open Food Facts https://world.openfoodfacts.org/api/v2/product/<code-barres>.json ;
      santé publique https://disease.sh/v3/covid-19/countries/<pays> ;
      médicaments https://api.fda.gov/drug/label.json?search=<q> ;
      essais cliniques https://clinicaltrials.gov/api/v2/studies?query.term=<q>
    • Espace -> SpaceX https://api.spacexdata.com/v4/launches/latest ;
      ISS http://api.open-notify.org/iss-now.json ; astres https://api.le-systeme-solaire.net/rest/bodies/<corps>
    • Transport FR -> via OpenDataSoft (data.sncf.com, data.ratp.fr, transport.data.gouv.fr) ;
      vélos libre-service : flux GBFS de la ville
    • Sport -> TheSportsDB https://www.thesportsdb.com/api/v1/json/3/searchteams.php?t=<équipe> ;
      ESPN https://site.api.espn.com/apis/site/v2/sports/<sport>/<ligue>/scoreboard
    • Utilitaires -> jours fériés https://date.nager.at/api/v3/PublicHolidays/<année>/<pays> ;
      dictionnaire https://api.dictionaryapi.dev/api/v2/entries/<lang>/<mot>
  Ne propose une API À CLÉ (qui exige une clé/compte) qu'en TOUT DERNIER RECOURS, s'il
  n'existe vraiment AUCUNE alternative publique gratuite — et dis-le clairement dans note.
- PROPOSE une URL candidate dès qu'une API publique réelle existe plausiblement
  (data.gouv.fr, *.api.gouv.fr, data.ofgl.fr, api officielles, OpenDataSoft...).
  Le code la testera : si elle ne renvoie pas de vraies données, elle sera marquée
  "non confirmée" — jamais présentée comme fiable. Donc ne sur-joue pas la prudence.
- MAIS ne fabrique pas une URL au hasard : propose seulement des endpoints d'API
  que tu connais réellement. Si tu n'en connais aucun, url="" (mieux vaut ça qu'une URL fausse).
- Si c'est du scraping seulement (ex : cotes Winamax), url="" et explique dans note.
- Ne liste QUE les sources de DONNÉES EXTERNES à lire. PAS les destinations (Gmail,
  Slack, un tableur où on ÉCRIT), PAS les calculs internes, PAS l'IA.
- Si l'automatisation ne lit aucune donnée externe, renvoie [].

DEMANDE : {ask}
RÉPONSES DU CLIENT : {answers}

UNIQUEMENT le tableau JSON."""

PROFILE_QUESTIONS = [
    {"q": "Quel est votre secteur d'activité ?", "key": "secteur",
     "opts": ["Commerce / e-commerce", "Services / conseil", "Industrie / BTP",
              "Santé / social", "Public / collectivité", "Autre"]},
    {"q": "Combien de personnes dans votre structure ?", "key": "taille",
     "opts": ["Moi seul", "2 à 10", "11 à 50", "Plus de 50"]},
    {"q": "Quels outils utilisez-vous déjà au quotidien ?", "key": "outils",
     "opts": ["Google (Gmail, Sheets, Drive)", "Microsoft (Outlook, Excel)",
              "Un CRM (HubSpot, Pipedrive...)", "WhatsApp / Telegram",
              "Je ne sais pas trop"], "multi": True},
    {"q": "Ce que vous automatisez touche-t-il des données sensibles ?",
     "key": "sensible",
     "opts": ["Non, données publiques", "Oui, données clients / privées",
              "Je ne sais pas"]},
]


def main() -> None:
    mode, ask = sys.argv[1], sys.argv[2]
    if mode == "questions":
        out, dt = gen_openrouter(Q_PROMPT.format(ask=ask), MODEL)
    elif mode == "connectors":
        out, dt = gen_openrouter(CONNECT_PROMPT.format(ask=ask, answers=sys.argv[3]), MODEL)
    else:
        out, dt = gen_openrouter(PLAN_PROMPT.format(ask=ask, answers=sys.argv[3]), MODEL)
    print(out.strip())


if __name__ == "__main__":
    main()
