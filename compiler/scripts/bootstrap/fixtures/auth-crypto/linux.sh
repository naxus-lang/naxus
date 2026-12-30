#!/bin/bash
set -euo pipefail
# Cross-compile the immutable Naxus IR for Linux and run it under a real
# arm64 kernel. No disk, host filesystem, credentials or network in the VM.
sdk=$(cd "${1:?path to development SDK}" && pwd)
sysroot=$(cd "${2:?Debian arm64 sysroot}" && pwd)
kernel=${3:?arm64 Linux Image}
fixture=$(cd "$(dirname "$0")" && pwd)
lib=$sysroot/usr/lib/aarch64-linux-gnu
work=$(mktemp -d "${TMPDIR:-/tmp}/crypto-linux.XXXXXXXX")
trap 'rm -r "$work"' EXIT
vm=$work/initramfs
mkdir -p "$vm"/{bin,dev,proc,lib,tmp}
cp "$sysroot/usr/bin/busybox" "$vm/bin/busybox"
ln -s busybox "$vm/bin/sh"
cp -L "$lib"/{ld-linux-aarch64.so.1,libc.so.6,libm.so.6,libcrypto.so.3,libgcc_s.so.1,libz.so.1,libzstd.so.1} "$vm/lib/"
cp "$fixture/init" "$vm/init"
chmod 755 "$vm/init"
cd "$work"
cp "$fixture/probe-ffi.nx" .
cp "$fixture/vectors.nx" main.nx
NAXUS_DAEMON=off "$sdk/bin/naxus-compiler" compile "$work/main.nx" "$sdk/packages" "$work/main.ll"
rt=$sdk/runtime
for level in 0 2; do
    for kind in normal failure; do
        extra=()
        if [[ $kind == failure ]]; then extra+=("$fixture/failure.c"); fi
        clang --target=aarch64-linux-gnu --sysroot="$sysroot" -mno-outline-atomics \
            -fuse-ld=lld -nostdlib -no-pie -Wno-override-module "-O$level" \
            "$lib/crt1.o" "$lib/crti.o" main.ll "$rt/naxus_rt.c" "$rt/naxus_list.c" "$rt/naxus_io.c" \
            "$rt/naxus_streams.c" \
            "$fixture/probe.c" ${extra[@]+"${extra[@]}"} -L"$lib" -lcrypto -lm -lc "$lib/crtn.o" -o "$vm/$kind$level"
        llvm-readelf -d "$vm/$kind$level" | grep 'NEEDED.*libcrypto.so.3'
    done
done
(cd "$vm" && find . -print | cpio -o -H newc > "$work/root.cpio")
timeout 25 qemu-system-aarch64 -M virt -cpu max -accel tcg -m 512M -nodefaults \
    -nic none -no-reboot -display none -monitor none -serial stdio \
    -kernel "$kernel" -initrd "$work/root.cpio" \
    -append 'console=ttyAMA0 rdinit=/init panic=-1 quiet' | tee "$work/log"
grep -q '^Linux crypto OK' "$work/log"
