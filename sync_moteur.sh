#!/bin/zsh
# Synchronisation du moteur local avec GitHub (machine de Léo).
# Lancé toutes les 5 min par launchd (com.fluxo.syncmoteur) : si Loeis a poussé,
# on récupère et on REDÉMARRE le serveur local — sinon il garde l'ancien moteur
# en mémoire. Ne touche jamais aux modifications de site en cours d'édition.
cd "$(dirname "$0")" || exit 0

git fetch origin -q || exit 0
LOCAL=$(git rev-parse HEAD 2>/dev/null)
REMOTE=$(git rev-parse origin/main 2>/dev/null)
[ -z "$REMOTE" ] && exit 0
# déjà à jour (origin/main contenu dans HEAD) -> rien à faire
git merge-base --is-ancestor "$REMOTE" "$LOCAL" 2>/dev/null && exit 0

# le serveur local APPREND dans des fichiers de données suivis par git : cette dérive
# locale (données de test) se jette, sinon elle bloque toute mise à jour
git checkout -- eval/recipes_learned.jsonl eval/lessons_queue.jsonl \
  data/recipe_library.json data/skeletons.jsonl data/coverage_report.md 2>/dev/null

# des modifs de CODE non commitées ? on ne touche à rien : le site est en cours
# d'édition, la synchro repassera au prochain tour
git diff --quiet -- site/ || exit 0
git diff --cached --quiet || exit 0

git merge --ff-only origin/main -q 2>/dev/null \
  || git merge origin/main -q -m "sync moteur (auto)" \
  || { git merge --abort 2>/dev/null; exit 0; }

# nouveau moteur récupéré -> on redémarre le serveur local avec
lsof -ti:8800 | xargs kill 2>/dev/null
sleep 1
# uv fournit Python 3.12 : depuis le pivot d'août le moteur exige >=3.10, le Mac n'a que 3.9
UV_BIN=$(command -v uv || echo /opt/homebrew/bin/uv)
nohup "$UV_BIN" run --python 3.12 python site/server.py >> /tmp/fluxo-local.log 2>&1 &
echo "$(date '+%Y-%m-%d %H:%M') moteur mis à jour -> $(git rev-parse --short HEAD)" >> /tmp/fluxo-sync.log
