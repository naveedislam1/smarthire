#!/usr/bin/env bash
# Run every package's tests (each service has its own pytest config/pythonpath).
set -euo pipefail
cd "$(dirname "$0")/.."
status=0
for dir in libs/smarthire_common services/*/; do
  dir=${dir%/}
  [ -d "$dir/tests" ] || continue
  echo "== $dir"
  (cd "$dir" && uv run pytest -q -p no:cacheprovider) || status=1
done
exit $status
