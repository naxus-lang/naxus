#!/bin/bash
# The SDK application performs every operation. C test inputs supply temporary
# keys, an allocation counter and (in a separate binary) random-source errors.
set -euo pipefail
umask 077
ulimit -c 0
sdk=$(cd "${1:?pass the development SDK directory}" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
fixture="$here/fixtures/auth-crypto"
ssl=/opt/homebrew/opt/openssl@3
if [[ ! -f $ssl/include/openssl/evp.h ]]; then ssl=/usr/local/opt/openssl@3; fi
work=$(mktemp -d "${TMPDIR:-/tmp}/crypto.XXXXXXXX")
server=
stop_server() {
    if [[ -n $server ]]; then
        kill "$server" 2>/dev/null || true
        wait "$server" 2>/dev/null || true
        server=
    fi
}
cleanup() {
    stop_server
    rm -r "$work"
}
trap cleanup EXIT
export NAXUS_DAEMON=off NAXUS_SDK="$sdk" NAXUS_BOOTSTRAP_TRACE=1
unset NX_CRYPTO_CASE
mkdir -p "$work"/{normal,failure,api/src,unused,browser}
for name in normal failure; do
    cp "$fixture/vectors.nx" "$work/$name/main.nx"
    cp "$fixture/probe-ffi.nx" "$work/$name/"
    printf 'name="probe"\nversion="1"\n[libraries]\nmacos=["libfixture.a"]\n' > "$work/$name/naxus.toml"
done
cp "$fixture/"{api-controller,check}.nx "$work/api/src/"
printf 'name="api"\nversion="1"\n' > "$work/api/naxus.toml"
port=${NX_CRYPTO_PORT:-19041}
[[ $port =~ ^[1-9][0-9]{3,4}$ && $port -lt 65536 ]]
sed "s/PORT/$port/g" "$fixture/api.nx" > "$work/api/src/main.nx"
printf 'name="unused"\nversion="1"\n' > "$work/unused/naxus.toml"
cat > "$work/unused/main.nx" <<'NX'
import { AuthCrypto } from '@naxus/crypto';
class App {
  run() { return 0.0; }
}
NX
printf 'name="browser"\nversion="1"\n' > "$work/browser/naxus.toml"
cat > "$work/browser/main.nx" <<'NX'
import { WebApplication } from '@naxus/app';
import { Shell } from './shell.nx';
@WebApplication({ root: Shell })
class App { run() { return 0.0; } }
NX
cat > "$work/browser/shell.nx" <<'NX'
import { AuthCrypto } from '@naxus/crypto';
@Component({ selector: "app-root", templateUrl: "./shell.html" })
class Shell { count: int = 0; }
NX
printf '<main>{{ count }}</main>\n' > "$work/browser/shell.html"
printf '<!doctype html><app-root></app-root>\n' > "$work/browser/index.html"
if (cd "$work/browser" && "$sdk/bin/naxus" check) >"$work/browser.log" 2>&1; then
    echo "Unexpected browser access to @naxus/crypto" >&2
    exit 1
fi
grep 'NX2604 @naxus/crypto does not support target js' "$work/browser.log"
sed '1d' "$work/browser/shell.nx" > "$work/shell.nx"
mv "$work/shell.nx" "$work/browser/shell.nx"
(cd "$work/browser" && "$sdk/bin/naxus" check)

build() {
    local dir=$1
    shift
    (cd "$work/$dir" && "$sdk/bin/naxus" build "$@" 2>"$work/$dir.trace") || {
        cat "$work/$dir.trace" >&2
        return 1
    }
}

expect_failure() {
    local executable=$1 n=$2
    local code=0
    NX_CRYPTO_CASE="$n" "$executable" > "$work/out" 2> "$work/err" || code=$?
    [[ $code == 1 && ! -s $work/out ]] || { cat "$work/err"; exit 1; }
    grep -q 'unhandled error' "$work/err"
    grep -qx 'OpenSSL live=0' "$work/err"
    if (( n <= 2 )); then grep -qx 'failure injected' "$work/err"; fi
}

listen() {
    "$1" >"$work/server.log" 2>&1 &
    server=$!
    for (( i=0; i<100; ++i )); do
        kill -0 "$server"
        if { exec 3<>"/dev/tcp/127.0.0.1/$port"; } 2>/dev/null; then
            printf 'GET /api/probe HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n' >&3
            local response
            response=$(cat <&3)
            exec 3>&-
            [[ $response == HTTP/1.*' 200 '* && $response == *$'\r\n\r\nok' ]]
            stop_server
            return
        fi
        sleep 0.05
    done
    return 1
}

for mode in debug release; do
    flags=()
    if [[ $mode == release ]]; then flags+=(--release); fi
    for src in probe failure; do
        /usr/bin/clang -Wall -Werror -I"$ssl/include" -c "$fixture/$src.c" -o "$work/$src.o"
    done
    /usr/bin/ar rcs "$work/normal/libfixture.a" "$work/probe.o"
    # Keep the failure stub in the same archive member as fixture_start.
    # Otherwise ld can satisfy RAND_bytes from libcrypto before extracting it.
    /usr/bin/ld -r "$work/probe.o" "$work/failure.o" -o "$work/injected.o"
    /usr/bin/ar rcs "$work/failure/libfixture.a" "$work/injected.o"
    for dir in unused normal failure api; do
        build "$dir" ${flags[@]+"${flags[@]}"}
        if [[ $dir == unused ]]; then
            # A linker flag alone does not establish the executable's actual
            # load commands. Check both the plan and the Mach-O artifact.
            otool -L "$work/unused/out/$mode/unused" > "$work/unused.libs"
            if grep -- '-lcrypto' "$work/$dir.trace" || grep -F 'libcrypto.' "$work/unused.libs"; then
                echo "Unexpected libcrypto dependency for an unused import" >&2
                exit 1
            fi
        else
            grep -q -- '-lcrypto' "$work/$dir.trace"
        fi
    done
    normal="$work/normal/out/$mode/probe"
    failed="$work/failure/out/$mode/probe"
    otool -L "$normal" | grep 'libcrypto.3.dylib'
    /usr/bin/nm -uj "$normal" | grep -x '_RAND_bytes'
    "$normal" > "$work/out" 2> "$work/err" || { cat "$work/out" "$work/err"; exit 1; }
    [[ ! -s $work/out ]]
    grep '^OpenSSL 3\.' "$work/err"
    grep -x 'OpenSSL live=0' "$work/err"
    for n in 1 2; do expect_failure "$failed" "$n"; done
    for n in 3 4 5 6 7 8 9; do expect_failure "$normal" "$n"; done
    if [[ ${2:-} == --listen ]]; then listen "$work/api/out/$mode/api"; fi
    echo "$mode crypto vectors, PEM/JWK, invalid inputs, random failure, cleanup and link selection OK"
done
