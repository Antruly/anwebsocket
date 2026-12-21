#!/usr/bin/env bash
# Build one AnLang executable with the anwebsocket FFI bridge (OpenSSL SHA-1 and
# zlib raw deflate/inflate).  Usage: build_anl.sh <src.anl> <out> [cpu] [debug]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ANLANGC="${ANLANGC:-/home/zwy/projects/wsrpc-refs/toolchain/anlangc}"
ANLANG_STD="${ANLANG_STD:-/home/zwy/projects/wsrpc-refs/toolchain/std}"
CC="${CC:-clang}"
CPU="${3:-native}"
MODE="${4:-release}"
RUNTIME_LIB="${RUNTIME_LIB:-}"
src="$1"
out="$2"
mkdir -p "$ROOT/build" "$(dirname "$out")"
export ANLANG_INCLUDE_PATH="${ANLANG_INCLUDE_PATH:-$ANLANG_STD}"
bridge_obj="$ROOT/build/anwebsocket_bridge.o"
if [ ! -f "$bridge_obj" ] || [ "$ROOT/ffi/anwebsocket_bridge.c" -nt "$bridge_obj" ]; then
  $CC -O3 -c "$ROOT/ffi/anwebsocket_bridge.c" -o "$bridge_obj"
fi
tmp_ll="$ROOT/build/anws_build_$$.ll"
"$ANLANGC" --cpu "$CPU" ffi-emit-llvm \
  "$ROOT/ffi/x86_64-linux.anlabi" "$ROOT/ffi/anwebsocket.anlbind" "$src" "$tmp_ll"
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
  native) cflags+=("-march=native") ;;
  *) cflags+=("-march=$CPU") ;;
esac
if [ "$MODE" = "debug" ]; then cflags+=("-O0" "-g"); else cflags+=("-O3"); fi
rt=()
if [ -n "$RUNTIME_LIB" ] && [ -f "$RUNTIME_LIB" ]; then rt=("$RUNTIME_LIB"); fi
$CC "${cflags[@]}" -x ir "$tmp_ll" -x none "$bridge_obj" "${rt[@]}" \
  -lz -lcrypto -ldl -lm -o "$out"
