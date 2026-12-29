#!/usr/bin/env bash
set -euo pipefail
if [[ "$(uname -sm)" == "Darwin arm64" ]]; then
  exec python3 -B scripts/check-llvm.py
fi
compiler=target/debug/naxus
bad=examples/di-scopes/invalid/main.nx
test -f "$bad"
count=0
while IFS= read -r -d '' file; do
  if [[ "$file" == "$bad" ]]; then
    if output=$("$compiler" compile "$file" 2>&1); then
      echo "$file should fail" >&2
      exit 1
    fi
    grep -F 'DI スコープ違反: AuditService (アプリ共有) → RequestCache (HttpRequestScope)' <<< "$output"
    continue
  fi
  "$compiler" compile "$file"
  llvm-as "out/$(dirname "$file")/main.ll" -o /dev/null
  count=$((count+1))
done < <(find examples -name main.nx -type f -print0)
test "$count" -gt 0
echo "$count examples passed"
