#!/bin/bash
# TestApp invokes its entry without arguments. Each isolated Naxus fixture
# supplies the argument vector and checks the real CLI through @Spec.
set -eu
cd "$(dirname "$0")/../.."
compiler=${1:-"$PWD/target/debug/naxus"}
case "$compiler" in /*) ;; *) compiler="$PWD/$compiler" ;; esac
echo "Compiler $compiler"
(cd naxus-compiler && "$compiler" test --all --jobs 3)
work=$(mktemp -d "${TMPDIR:-/tmp}/naxus-contracts.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
cp -R naxus-compiler/src naxus-compiler/contracts "$work/"
cp "$work/contracts/inputs/broken/source.txt" "$work/contracts/inputs/broken/main.nx"
cp "$work/contracts/protect/previous.txt" "$work/contracts/protect/out.ll"
for dir in "$work"/contracts/*/spec; do
  (cd "$dir/.." && "$compiler" spec)
done
