#!/bin/bash
# Move a demo firm's day-bound items to the day shown (default: today), so the demo does not depend on the date.
# Only mapping `demotag` is loaded: a handful of nodes, a minute or two. The practice data itself stands still.
#
#   BRAIN_API_URL=... BRAIN_CERT=... BRAIN_KEY=... BRAIN_CA=... BR=<folder with brain-runner> \
#     bash tagesstand.sh kanzlei|treuhand [YYYY-MM-DD]
#
# Run it in the checkout that holds the firm's brain-runner state (brain/.brain-runner). Exit code 0 only when
# the load went through. With access control switched to brokered the tenant certificate is refused (401): the
# run then needs the service certificate, or the switch taken off for its minute (demo/access/switch.sh).
set -euo pipefail
firm=${1:?kanzlei or treuhand}; day=${2:-$(date +%F)}
here=$(cd "$(dirname "$0")" && pwd); cd "$here/$firm/brain"; mkdir -p ../run ontology/generated
case $firm in
  kanzlei)  python3 "$here/ablaeufe/build_demotag.py" . --today "$day" ;;
  treuhand) python3 ../generator/build_stream.py --today 2026-12-21 --tag "$day" --out /dev/null \
              --tagesstand ontology/generated/tagesstand.json ;;
  *) echo "unknown firm $firm" >&2; exit 2 ;;
esac
"$BR/brain-runner" plan --config brain-config.yaml --mapping demotag --source folder --root . \
   --source-key definitions --out ../run/plan-demotag.json
"$BR/brain-runner" apply --plan ../run/plan-demotag.json > ../run/apply-demotag-result.json
echo "$firm: day-bound items stand at $day"
