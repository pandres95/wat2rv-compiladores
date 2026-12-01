#!/bin/sh
set -eu
ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
IMAGE=${WAT2RV_IMAGE:-wat2rv-toolchain:local}
PK=${WAT2RV_PK:-/opt/riscv/riscv-none-elf/bin/pk}

if [ "${WAT2RV_INSIDE_DOCKER:-${INSIDE_DOCKER:-}}" != 1 ]; then
    if [ "$PWD" != "$ROOT" ]; then
        echo "Run this script from the project directory: $ROOT" >&2
        exit 2
    fi
    exec docker run --rm -e WAT2RV_INSIDE_DOCKER=1 -v "$ROOT":/work -w /work "$IMAGE" ./run.sh "$@"
fi

FOLD=--no-fold
case "${1:-}" in --fold|--no-fold) FOLD=$1; shift ;; esac
[ $# -ge 2 ] || { echo "usage: $0 [--fold|--no-fold] FILE.wat EXPORT [HEX_ARG ...]" >&2; exit 2; }
WAT=$1; shift
export CARGO_TARGET_DIR="$ROOT/build/cargo-docker"
cargo build --locked --quiet --manifest-path "$ROOT/Cargo.toml"
mkdir -p "$ROOT/build"
STEM="$ROOT/build/$(basename "$WAT" .wat).${FOLD#--}"

"$CARGO_TARGET_DIR/debug/wat2rv" "$WAT" "$FOLD" -o "$STEM.s"
riscv-none-elf-gcc -march=rv32im -mabi=ilp32 -O2 "$STEM.s" "$ROOT/runtime/main.c" -o "$STEM.elf"
python3 "$ROOT/tests/verify_elf.py" "$STEM.elf"
exec spike --isa=rv32im_zicsr_zifencei_zicntr "$PK" "$STEM.elf" "$@"
