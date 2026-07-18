#!/bin/bash
# CAMPAGNE DE NUIT — chasse industrielle aux classes inconnues.
# Une tranche du corpus chaque nuit (plafond en euros), exécution réelle incluse.
# Chaque échec alimente lessons_queue -> le diagnostic convertit les leçons
# convergentes en classes déterministes. Scoreboard : une ligne par nuit.
# Désactivation : systemctl disable --now fluxo-campagne.timer
set -u
cd /opt/fluxo
set -a; . ./fluxo.env 2>/dev/null || true; . ./.env 2>/dev/null || true; set +a

PLAFOND="${1:-3}"
TS=$(date +%Y%m%d)
LOG="/opt/fluxo/logs/campagne_nuit_${TS}.log"
mkdir -p /opt/fluxo/logs

# jamais en même temps qu'un utilisateur : activité build dans les 10 dernières
# minutes -> tranche sautée (la nuit suivante reprendra là où on en était)
ACT=$(journalctl -u fluxo --since "10 minutes ago" 2>/dev/null \
      | grep -c "POST /api/build\|POST /api/modify\|POST /api/status" || true)
if [ "${ACT}" != "0" ]; then
  echo "$(date -Is) activité utilisateur détectée, tranche sautée" >> "$LOG"
  exit 0
fi

# le plafond de campaign.py se compare à la dépense CUMULÉE du state -> on remet le
# compteur à zéro chaque nuit (le plafond devient PAR NUIT), en gardant la liste des
# prompts déjà passés. Cycle complet -> on repart de zéro (mesure fraîche du moteur).
python3 - <<'PY' >> "$LOG" 2>&1
import json
try:
    s = json.load(open("/opt/fluxo/eval/campaign_state.json"))
except FileNotFoundError:
    s = {"done": [], "spent_eur": 0}
corpus = {json.loads(l)["id"] for l in open("/opt/fluxo/eval/corpus_market.jsonl")
          if l.strip()}
if corpus and set(s.get("done", [])) >= corpus:
    s = {"done": [], "spent_eur": 0}
    print("cycle complet -> nouveau cycle (mesure fraîche du moteur)")
s["spent_eur"] = 0
json.dump(s, open("/opt/fluxo/eval/campaign_state.json", "w"))
PY

LECONS_AVANT=$(wc -l < /opt/fluxo/eval/lessons_queue.jsonl 2>/dev/null || echo 0)
echo "$(date -Is) tranche de nuit, plafond ${PLAFOND} €" >> "$LOG"
# le certificateur et la campagne se disputent le banc et les quotas IA (vu nuit du
# 17/07) : on SUSPEND la certification pendant la mesure, on la reprend après
pkill -STOP -f "certify_templates" 2>/dev/null || true
# mode campagne : échelle patiente + exemption anti-abus par drapeau disque
export FLUXO_CAMPAIGN=1
touch /opt/fluxo/.campaign_on
python3 eval/campaign.py --budget "$PLAFOND" --resume --live --workers 2 >> "$LOG" 2>&1 || true
rm -f /opt/fluxo/.campaign_on
pkill -CONT -f "certify_templates" 2>/dev/null || true
LECONS_APRES=$(wc -l < /opt/fluxo/eval/lessons_queue.jsonl 2>/dev/null || echo 0)

# CERTIFICATION DE TEMPLATES : le vocabulaire vient du marché, coût LLM zéro
# (30 templates/nuit au banc ; l'état reprend là où la nuit précédente s'est arrêtée)
SQ_AVANT=$(wc -l < /opt/fluxo/data/skeletons.jsonl 2>/dev/null || echo 0)
python3 eval/certify_templates.py --limit 30 >> "$LOG" 2>&1 || true
SQ_APRES=$(wc -l < /opt/fluxo/data/skeletons.jsonl 2>/dev/null || echo 0)
echo "$(date -Is) certification : bibliothèque ${SQ_AVANT} -> ${SQ_APRES} squelettes" >> "$LOG"

# scoreboard : la ligne de vérité de la nuit
python3 - "$LOG" "$LECONS_AVANT" "$LECONS_APRES" <<'PY'
import json, re, sys, time
log, avant, apres = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
txt = open(log, errors="replace").read()
m = None
for m in re.finditer(r"CAMPAGNE : (\d+) prompts, (\d+) tout-vert \((\d+) %\), ~([\d.]+) €", txt):
    pass
row = {"date": time.strftime("%Y-%m-%d"),
       "prompts": int(m.group(1)) if m else 0,
       "tout_vert": int(m.group(2)) if m else 0,
       "pct": int(m.group(3)) if m else 0,
       "eur": float(m.group(4)) if m else 0.0,
       "lecons_nouvelles": max(0, apres - avant)}
with open("/opt/fluxo/eval/scoreboard.jsonl", "a") as f:
    f.write(json.dumps(row, ensure_ascii=False) + "\n")
print("scoreboard:", json.dumps(row, ensure_ascii=False))
PY
