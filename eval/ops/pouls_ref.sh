#!/bin/bash
L=/opt/fluxo/logs/reference_v1.log
V=$(grep -c "\-> VERT" $L 2>/dev/null)
T=$(grep -cE "^\[p[0-9]+\] [0-9]+s" $L 2>/dev/null)
NET=$(grep -cE "429|refused" $L 2>/dev/null)
SP=$(python3 -c "import json; print(round(json.load(open('/opt/fluxo/eval/campaign_state.json'))['spent_eur'],2))" 2>/dev/null)
if grep -q "CAMPAGNE :" $L 2>/dev/null; then
  echo "RÉFÉRENCE v1 COMPLÈTE:"; grep -E "CAMPAGNE :|CLIENT-PRÊT" $L | tail -2; exit 0
fi
if [ "${NET:-0}" -gt 5 ]; then
  for P in $(pgrep -f 'python3 -u campaign.py'); do kill -STOP "$P"; done
  echo "ALERTE-GELÉ: $NET erreurs réseau — ${SP}EUR"; exit 0
fi
pgrep -f 'python3 -u campaign.py' >/dev/null || { echo "MORTE — $V/$T, ${SP}EUR"; exit 0; }
echo "référence: $V verts/$T jugés | ${SP}EUR/8"
exit 42
