#!/bin/bash
exec 9>/opt/fluxo/.mesure.lock
flock -n 9 || { echo "instance déjà en cours"; exit 0; }
cd /opt/fluxo/eval
set -a; . /opt/fluxo/.env 2>/dev/null; . /opt/fluxo/fluxo.env 2>/dev/null; set +a
export FLUXO_CAMPAIGN=1
touch /opt/fluxo/.campaign_on
for i in $(seq 1 45); do curl -s -o /dev/null -m 2 http://127.0.0.1:8800/ && break; sleep 2; done
python3 -u campaign.py --budget 10 --resume --live --workers 2 >> /opt/fluxo/logs/mesure_18juil.log 2>&1
rm -f /opt/fluxo/.campaign_on
cp /opt/fluxo/eval/corpus_full_410.jsonl /opt/fluxo/eval/corpus_market.jsonl
pkill -CONT -f '^python3 certify_templates' 2>/dev/null
