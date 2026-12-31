#!/bin/bash
# Run independent checks to completion. A failed prerequisite never counts as a pass.
set -euo pipefail
group=$1
sdk="$RUNNER_TEMP/candidate"
scripts=.github/actions/verify-sdk
if [[ "$group" != compiler ]]; then
  exec python3 -B "$scripts/regression.py" --group "$group" "$sdk"
fi

check_installs() (
  cd compiler
  python3 -B ../.github/scripts/release/test-m25.py &
  seed=$!
  status=0
  python3 -B ../.github/scripts/release/test-m25.py --self-hosted || status=$?
  wait "$seed" || status=$?
  if [[ "$status" != 0 ]]; then exit "$status"; fi
  python3 -B ../.github/scripts/release/test-release.py
  python3 -B ../.github/scripts/release/release.py
)

# Every branch has its own output and status. Do not gate the other Macs
# on the smoke tests, isolated installs, stage comparison or source preview.
check_installs &
installs=$!
(
  "$sdk/bin/naxus" doctor
  "$sdk/bin/naxus" check
  cd compiler
  python3 -B ../tools/lsp/scripts/check-analyzer.py --sdk "$sdk"
  NAXUS_DAEMON=off python3 -B ../tools/lsp/scripts/test-analysis.py "$sdk" --issue 56
) &
smoke=$!
result=0
NAXUS_EARLY_SURVEY=1 NAXUS_VERIFY_SDK="$sdk" \
  python3 -B "$scripts/regression.py" --group compiler "$sdk" || result=$?
wait "$smoke" || result=$?
wait "$installs" || result=$?
exit "$result"
