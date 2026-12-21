#!/bin/bash
# Load the invented Treuhand firm into its demo tenant (run in WSL after set_tenant.sh). Log: run/load.log
# The Core has no bulk write: about 20,000 facts and links at 6-8 a second, so 1 to 1.5 hours.
set -e; H=/mnt/d/Knovas/kc-local/demo/treuhand; S=$HOME/.knovas-treuhand; BR=/mnt/d/Knovas/brain-runner-venv/bin
export BRAIN_API_URL=https://api.knovas.ch:8443 BRAIN_CERT=$S/kz.crt BRAIN_KEY=$S/kz.key BRAIN_CA=$S/ca.crt
cd $H/brain; mkdir -p ../run
{
  echo "== start $(date -u +%FT%TZ)"
  python3 ../generator/build_stream.py --today "$(date +%F)" --out ../run/stream.jsonl --feed ../run/demo-feed.json
  cp ../run/demo-feed.json /mnt/d/Knovas/agents-treuhand-run/demo-feed.json
  $BR/brain-runner validate --config brain-config.yaml
  [ -f ../run/.ontology-done ] || { $BR/brain-runner ontology apply --config brain-config.yaml && touch ../run/.ontology-done; }
  $BR/brain-runner plan --config brain-config.yaml --mapping treuhanddb --source records --stream ../run/stream.jsonl \
     --source-key treuhanddb --out ../run/plan.json
  echo "== apply $(date -u +%FT%TZ)"
  $BR/brain-runner apply --plan ../run/plan.json > ../run/apply-result.json
  # the jobs Knovas does (ontology/ablaeufe.yaml): definitions, read from this folder
  python3 ../../ablaeufe/build_ablaeufe.py .
  $BR/brain-runner plan --config brain-config.yaml --mapping ablaeufe --source folder --root . \
     --source-key definitions --out ../run/plan-ablaeufe.json
  $BR/brain-runner apply --plan ../run/plan-ablaeufe.json > ../run/apply-ablaeufe-result.json
  $BR/brain-runner bundle --config brain-config.yaml --out /mnt/d/Knovas/kc-treuhand-run/bundle/bundle.json
  echo "== done $(date -u +%FT%TZ)"
} > ../run/load.log 2>&1
