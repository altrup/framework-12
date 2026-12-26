#!/bin/bash
# Builds, loads, and removes the palm filter. Run it as your user; it asks for sudo when needed.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

NAME=0010-framework-12-palm.bpf
OBJECT=$PWD/build/$NAME.o
TARGET=/etc/udev-hid-bpf/$NAME.o
RULE=/etc/udev/rules.d/99-framework-12-palm.rules
HEADERS=build/udev-hid-bpf
HEADERS_COMMIT=1188a705a13d417e96944d3576a258a948f44d6e

fail() { echo "$1" >&2; exit 1; }

build() {
    if [ "$(git -C "$HEADERS" rev-parse HEAD 2> /dev/null)" != "$HEADERS_COMMIT" ]; then
        rm -rf "$HEADERS"
        git init -q "$HEADERS"
        git -C "$HEADERS" fetch -q --depth 1 https://gitlab.freedesktop.org/libevdev/udev-hid-bpf.git "$HEADERS_COMMIT"
        git -C "$HEADERS" checkout -q FETCH_HEAD
    fi
    clang -std=gnu11 -fno-stack-protector -O2 -target bpf -g -c -fms-extensions -Wall \
        -Wno-microsoft-anon-tag "-D__$(uname -m)__" -I"$HEADERS/src/bpf" "$NAME.c" -o "$OBJECT"
    llvm-strip -g "$OBJECT"
    python3 test/test_filter.py
}

find_device() {
    device=$(compgen -G "/sys/bus/hid/devices/0018:222A:5539.*" | head -1) || fail "No Framework 12 touchscreen found."
}

read_limit() {
    limit=$(< limit.txt)
    [[ $limit =~ ^[0-9]{4,5}$ ]] || fail "limit.txt must hold one number, for example 2500."
}

load() {
    command -v udev-hid-bpf > /dev/null || fail "Install udev-hid-bpf first."
    sudo udev-hid-bpf add --replace --property "PALM_SIZE_LIMIT=$limit" "$device" "$1"
}

case "${1:-}" in
    build)
        build ;;
    try)
        find_device; read_limit; build; load "$OBJECT"
        echo "Loaded with limit $limit until the next restart. To undo it now: $0 remove" ;;
    install)
        find_device; read_limit; build
        sudo install -Dm644 "$OBJECT" "$TARGET"
        sudo tee "$RULE" > /dev/null << EOF
ACTION=="add", SUBSYSTEM=="hid", KERNEL=="0018:222A:5539.*", RUN+="/usr/bin/udev-hid-bpf add --replace --property PALM_SIZE_LIMIT=$limit \$sys\$devpath $TARGET"
EOF
        sudo udevadm control --reload
        load "$TARGET"
        echo "Installed with limit $limit. It loads at every start." ;;
    remove)
        find_device
        sudo udev-hid-bpf remove "$device"
        sudo rm -f "$TARGET" "$RULE"
        sudo udevadm control --reload
        echo "Removed." ;;
    *)
        fail "Usage: $0 build|try|install|remove" ;;
esac
