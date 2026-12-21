#!/usr/bin/env bash
# Build the anwebsocket C ABI shared library (AnLang module + FFI bridge).
# Usage: build_lib.sh <out.so> [cpu] [debug]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ANLANGC="${ANLANGC:-/home/zwy/projects/wsrpc-refs/toolchain/anlangc}"
ANLANG_STD="${ANLANG_STD:-/home/zwy/projects/wsrpc-refs/toolchain/std}"
CC="${CC:-clang}"
CPU="${2:-native}"
MODE="${3:-release}"
RUNTIME_LIB="${RUNTIME_LIB:-}"
out="$1"
mkdir -p "$ROOT/build" "$(dirname "$out")"
export ANLANG_INCLUDE_PATH="${ANLANG_INCLUDE_PATH:-$ANLANG_STD}"
bridge_obj="$ROOT/build/anwebsocket_bridge_pic.o"
if [ ! -f "$bridge_obj" ] || [ "$ROOT/ffi/anwebsocket_bridge.c" -nt "$bridge_obj" ]; then
  $CC -O3 -fPIC -fvisibility=hidden -c "$ROOT/ffi/anwebsocket_bridge.c" -o "$bridge_obj"
fi
tmp_ll="$ROOT/build/anws_lib_build_$$.ll"
trap 'rm -f "$tmp_ll"' EXIT
"$ANLANGC" --cpu "$CPU" ffi-emit-llvm \
  "$ROOT/ffi/x86_64-linux.anlabi" "$ROOT/ffi/anwebsocket.anlbind" \
  "$ROOT/src/capi.anl" "$tmp_ll"
if [ -z "$RUNTIME_LIB" ]; then
  if [ -f "$(dirname "$ANLANGC")/libanlangrt.a" ]; then
    RUNTIME_LIB="$(dirname "$ANLANGC")/libanlangrt.a"
  elif [ -f "$ROOT/build/libanlangrt.a" ]; then
    RUNTIME_LIB="$ROOT/build/libanlangrt.a"
  elif [ -f "/home/zwy/projects/AnLangCode/build/libanlangrt.a" ]; then
    RUNTIME_LIB="/home/zwy/projects/AnLangCode/build/libanlangrt.a"
  fi
fi
cflags=()
case "$CPU" in
  baseline) ;;
  *) cflags+=("-march=$CPU") ;;
esac
if [ "$MODE" = "debug" ]; then cflags+=("-O0" "-g"); else cflags+=("-O3"); fi
rt=()
if [ -n "$RUNTIME_LIB" ] && [ -f "$RUNTIME_LIB" ]; then rt=("$RUNTIME_LIB"); fi
$CC "${cflags[@]}" -shared -fPIC -x ir "$tmp_ll" -x none "$bridge_obj" "${rt[@]}" \
  -Wl,-z,defs -lz -lcrypto -ldl -lm -lpthread -o "$out"
