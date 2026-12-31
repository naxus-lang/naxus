#!/bin/bash
set -euo pipefail
mise run aot | tee "$RUNNER_TEMP/di.log"
grep -Fx naxus "$RUNNER_TEMP/di.log"
cd compiler
python3 -B scripts/check-preview-web.py
python3 -B scripts/check-preview.py
