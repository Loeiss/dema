#!/bin/bash
# Pouls de la mesure : une ligne d'état, et AUTO-SUSPENSION si gaspillage détecté.
LOG=/opt/fluxo/logs/mesure_18juil.log
L=$(grep -n "66 prompt" $LOG | tail -1 | cut -d: -f1)
SEG=$(tail -n +$L $LOG)
V=$(echo "$SEG" | grep -c "\-> VERT")
T=$(echo "$SEG" | grep -cE "^\[p[0-9]+\] [0-9]+s")
NET=$(echo "$SEG" | grep -cE "429|refused")
CRED=$(echo "$SEG" | grep -c "Credentials not found")
SP=$(python3 -c "import json; print(round(json.load(open('/opt/fluxo/eval/campaign_state.json'))['spent_eur'],2))" 2>/dev/null)
FIN=$(grep -c "CAMPAGNE :" $LOG)
if [ "$FIN" -ge 2 ]; then
  echo "TERMINE — $(grep 'CAMPAGNE :' $LOG | tail -1) | tranche2: $V verts/$T"
  exit 0
fi
ALERTE=""
[ "$NET" -gt 5 ] && ALERTE="réseau($NET)"
[ "$CRED" -gt 6 ] && ALERTE="$ALERTE credentials($CRED)"
if [ "$T" -ge 15 ] && [ $((V * 100 / T)) -lt 25 ]; then ALERTE="$ALERTE taux<25%($V/$T)"; fi
if [ -n "$ALERTE" ]; then
  for P in $(pgrep -f 'python3 -u campaign.py'); do kill -STOP "$P"; done
  echo "ALERTE-SUSPENDU: $ALERTE — dépensé ${SP}EUR, campagne gelée"
  exit 0
fi
PROC=$(pgrep -fc 'python3 -u campaign.py')
if [ "$PROC" -eq 0 ]; then echo "MORTE sans ligne finale — $V/$T, ${SP}EUR"; exit 0; fi
echo "en cours: $V verts/$T jugés | ${SP}EUR/10 | réseau:$NET cred:$CRED"
exit 42
