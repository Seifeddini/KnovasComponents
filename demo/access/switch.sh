#!/usr/bin/env bash
# Switch access control on or off for the two demo tenants (FEAT-2026-11-19-demo-law-firm; SS-748, SS-699).
# Invented data only: Quarzfels 817f2330 and Arvenhof b320a353. Never another tenant.
#
#   bash switch.sh status            # reads only, no login
#   bash switch.sh on  [quarzfels|arvenhof]    # wall to `brokered`, the two agents registered, agent rights on
#   bash switch.sh off [quarzfels|arvenhof]    # agent rights off, wall back to `disabled`
#
# Run in WSL. It asks for your Knovas employee e-mail and password once per tenant (rbac_switch.py asks, no
# echo); nothing is stored. Before `on`: demo_access.py apply has written <tenant>.result.json (the group ids),
# and KnowledgeBase PR 705 is merged, app-config synced and secure-api restarted (the script checks).
# Needs: kubectl with the contexts below, python3, a KnowledgeBase checkout (KB), the run folders (broker keys).
set -euo pipefail

KB="${KB:-/mnt/d/Knovas/kb-release}"                        # a clean master checkout with scripts/ops/rbac_switch.py (as on 14 Dec)
AKS="${AKS:-knovas-prod-aks}"                                # internal-api (admin routes, manage_agents.py)
CS="${CS:-knovas-cloudscale-prod}"                           # secure-api (document CLI)
NS="${NS:-knovas-prod}"
API="${API:-https://api.knovas.ch}"                          # as on the 12 Dec page, step 16.3
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/config:$HOME/.kube/knovas-cloudscale-prod-public.yaml}"
HERE="$(cd "$(dirname "$0")" && pwd)"
RESULTS="${RESULTS:-$HERE/run}"                              # <tenant>.result.json of demo_access.py apply
# as the 14 Dec runs: the Python 3.12 venv and the weekend environment, when they are there
[ -f "$HOME/.venv-brain/bin/activate" ] && . "$HOME/.venv-brain/bin/activate"
[ -f "$HOME/.knovas-weekend.env" ] && . "$HOME/.knovas-weekend.env"

declare -A TENANT=( [quarzfels]=817f2330-3d31-4b56-b363-cc308521bae0 [arvenhof]=b320a353-6b7a-4dab-810e-75f1463a1eeb )
declare -A SERIAL=( [quarzfels]=0x71F87C1D327EA5134D23052DA4BE3A2A4EE1DA3D [arvenhof]=0x79A5395D2EB1D5A73E9C813E11F82220E729B125 )
declare -A BROKER=( [quarzfels]="${QUARZFELS_BROKER_DIR:-/mnt/d/Knovas/kc-demo-run/broker}"
                    [arvenhof]="${ARVENHOF_BROKER_DIR:-/mnt/d/Knovas/kc-treuhand-run/broker}" )

say() { printf '\n== %s\n' "$*"; }
die() { printf 'STOP: %s\n' "$*" >&2; exit 1; }
names() { case "${1:-both}" in quarzfels|arvenhof) echo "$1";; both|"") echo "quarzfels arvenhof";; *) die "unknown tenant '$1'";; esac; }
sql() {  # one read-only SELECT in secure-api; prints rows
  kubectl --context "$CS" -n "$NS" exec -i deploy/secure-api -c secure-api -- python3 - "$@" <<'PY'
import sys
from services.db_services import PostgreSQLService
for row in PostgreSQLService().execute_query(
        "SELECT id, rbac_enforcement, agent_rights FROM clients WHERE id = ANY(%s::uuid[])", (sys.argv[1:],)) or []:
    print(*(row.values() if isinstance(row, dict) else row))
PY
}
agents_cli() { kubectl --context "$AKS" -n "$NS" exec deploy/internal-api -- python3 CLI/manage_agents.py "$@"; }

status() {
  say "posture and agent rights (id, wall, agent rights)"
  sql "${TENANT[quarzfels]}" "${TENANT[arvenhof]}"
  say "thread grants accepted for (PRINCIPAL_DELEGATION_HOLDERS in secure-api)"
  kubectl --context "$CS" -n "$NS" exec deploy/secure-api -c secure-api -- printenv PRINCIPAL_DELEGATION_HOLDERS || echo "(not set)"
  for n in quarzfels arvenhof; do
    say "agents registered for $n"; agents_cli list --tenant "${TENANT[$n]}" || true
  done
}

preflight() {
  local n="$1" t="${TENANT[$1]}"
  [ -f "$KB/scripts/ops/rbac_switch.py" ] || die "no KnowledgeBase checkout at $KB (set KB=...)"
  [ -f "$RESULTS/$n.result.json" ] || die "$RESULTS/$n.result.json is missing: run demo_access.py apply --plan $n.yaml first"
  [ -f "${BROKER[$n]}/broker_ed25519.pub" ] && [ -f "${BROKER[$n]}/broker_ed25519.kid" ] \
    || die "the Platform's public broker key is not in ${BROKER[$n]} (set ${n^^}_BROKER_DIR=...)"
  kubectl --context "$CS" -n "$NS" exec deploy/secure-api -c secure-api -- printenv PRINCIPAL_DELEGATION_HOLDERS 2>/dev/null \
    | grep -qi "$t" || die "secure-api does not name $t in PRINCIPAL_DELEGATION_HOLDERS yet: merge KnowledgeBase PR 705, sync ConfigMap app-config (selective), restart secure-api"
}

register_agents() {  # the plan's agents with their group ids, from the result file of demo_access.py apply
  local n="$1" t="${TENANT[$1]}" line id role groups verb
  while IFS=$'\t' read -r id role groups; do
    verb=register; agents_cli list --tenant "$t" 2>/dev/null | grep -q "$id" && verb=change
    # shellcheck disable=SC2086
    agents_cli "$verb" --tenant "$t" --agent "$id" --role "$role" $groups
    echo "agent $id: $verb done"
  done < <(python3 - "$RESULTS/$n.result.json" <<'PY'
import json, sys
for a in json.load(open(sys.argv[1], encoding="utf-8")).get("agents") or []:
    ids = [g for g in a.get("group_ids") or [] if g]
    if len(ids) != len(a.get("groups") or []):
        sys.exit(f"agent {a['id']}: a group has no id in the result file")
    print(a["id"], a.get("role") or "reader", " ".join(f"--group {g}" for g in ids), sep="\t")
PY
  )
}

on() {
  local n="$1" t="${TENANT[$1]}" kid
  preflight "$n"
  kid="$(tr -d '[:space:]' < "${BROKER[$n]}/broker_ed25519.kid")"
  say "$n ($t): wall to brokered"
  ( cd "$KB" && python3 scripts/ops/rbac_switch.py --tenant "$t" --api "$API" --context "$AKS" --namespace "$NS" \
      --cli-context "$CS" --cli-namespace "$NS" --to brokered \
      --broker-key "$kid=${BROKER[$n]}/broker_ed25519.pub" --platform-serial "${SERIAL[$n]}" \
      --backfill --adopt-default ) || die "$n: the switch did not go through; nothing after it was done. Way back: bash switch.sh off $n"
  say "$n: agents"
  register_agents "$n"
  agents_cli rights --tenant "$t" --on
  say "$n: done. Wall and agent rights are on."
}

off() {
  local n="$1" t="${TENANT[$1]}"
  say "$n ($t): agent rights off, wall to disabled"
  agents_cli rights --tenant "$t" --off || true
  ( cd "$KB" && python3 scripts/ops/rbac_switch.py --tenant "$t" --api "$API" --context "$AKS" --namespace "$NS" \
      --cli-context "$CS" --cli-namespace "$NS" --to disabled )
  echo "note: RbacPostureLowered fires for $t for up to an hour (planned; silence it if it pages)."
}

case "${1:-}" in
  status) status ;;
  on)  for n in $(names "${2:-both}"); do on "$n"; done; status
       echo; echo "Next: tell Claude in the thread that the switch is done (the demo stacks then start with thread grants required)." ;;
  off) for n in $(names "${2:-both}"); do off "$n"; done; status ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
