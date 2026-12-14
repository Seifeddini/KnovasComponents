#!/bin/bash
# Once the Treuhand demo tenant exists: write its id into the local run folders, copy its certificate,
# make the Agents secrets, build the Brain stream for today. Usage: set_tenant.sh <tenant-uuid>
set -e; T="$1"; [[ "$T" =~ ^[0-9a-f-]{36}$ ]] || { echo "usage: set_tenant.sh <tenant-uuid>"; exit 1; }
for f in /mnt/d/Knovas/kc-treuhand-run/platform.env /mnt/d/Knovas/kc-treuhand-run/agents.env \
         /mnt/d/Knovas/agents-treuhand-run/run_agents.sh /mnt/d/Knovas/agents-treuhand-run/agents.env \
         /mnt/d/Knovas/agents-treuhand-run/make_secrets.sh; do sed -i "s#__TENANT__#$T#g" "$f"; done
bash /mnt/d/Knovas/agents-treuhand-run/make_secrets.sh
echo "tenant set: $T"
