#!/bin/bash
# Vigie 20 min : certification + squelettes + chat telegram + anomalies
C=$(python3 -c "import json; s=json.load(open('/opt/fluxo/data/certify_state.json')); print(len(s['certified']), len(s['done']))" 2>/dev/null)
SK=$(grep -c . /opt/fluxo/data/skeletons.jsonl 2>/dev/null)
RUN=$(pgrep -f 'certify_templates' >/dev/null && echo oui || echo non)
CHAT=$(grep -q telegramChatId /opt/fluxo/eval/golden_creds.json && echo capté || echo attente)
LAST=$(tail -1 /opt/fluxo/logs/certif_pass3.log 2>/dev/null | head -c 70)
echo "certifiés/examinés: $C | squelettes: $SK | certif tourne: $RUN | chat TG: $CHAT | $LAST"
