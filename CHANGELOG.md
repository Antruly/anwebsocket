# Changelog

All notable changes to anwebsocket are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Conventional
Commits; while pre-1.0, releases increment the minor version.

## [Unreleased]

### Added

- C ABI shared library (`make lib` -> `build/libanwebsocket.so`;
  `include/anwebsocket.h`, `src/capi.anl`) exporting 62 `anws_` symbols:
  incremental frame parser handles (`anws_parser_new/new_ex/free/reset/execute/
  take_result/error/max_frame_size`) with role/RSV1/non-minimal flags and
  header-time `max_frame_size` checks, opaque result handles
  (`anws_result_*`: FIN/RSV/opcode/masked/mask_key/lengths/payload pointer and
  two-phase copy), frame size/build (`anws_frame_wire_size`,
  `anws_build_frame` with RSV bits and optional mask key),
  zero-copy `anws_mask_inplace` over a raw-pointer word path in `src/mask.anl`,
  UTF-8 validation (`anws_utf8_validate/_ex`), close payload parse/build,
  error names, raw zlib context handles (`anws_deflate_ctx_*`,
  `anws_inflate_ctx_*`) and role-aware permessage-deflate contexts
  (`anws_pmd_new/free/compress/decompress/output_len/output_ptr/
  extension_header`). `scripts/build_lib.sh` emits LLVM IR with
  `anlangc ffi-emit-llvm`, links a PIC/hidden FFI bridge object and the static
  AnLang runtime; `ldd` depends on libc/libm/libz/libcrypto. Added
  `tests/capi_smoke.py` (736 checks; includes reusable parser/UTF-8 context
  coverage, 181 ported Autobahn/vector cases, split invariance, buffer
  semantics and external-zlib compression checks),
  `tests/capi_c_smoke.c` (101 checks), `make lib`, `make capi-smoke`,
  `make capi-test`, and `make bench-capi` (`tests/bench/bench_capi.cpp`/`.py`)
  comparing one-shot and reusable-context C ABI lanes with libuvcpp's parser,
  uWebSockets UTF-8 validation and direct zlib (a C ABI microbenchmark, not an
  HttpArena result). Documented in `docs/C_API.md` with ownership, error codes,
  threading/`dlmopen` isolation, libuvcpp adapter notes and limitations.
- Reusable C ABI parser/UTF-8 contexts and fast paths: `anws_ctx_new/new_ex/
  free/reset/max_frame_size/error/feed/step/info/payload_ptr/payload_copy/
  mask_key` reuse pending and payload buffers with zero steady-state frame
  allocation, `anws_frame_info` snapshots, sticky errors and header-time
  `max_frame_size`; allocation-free `anws_build_frame` writes headers directly
  and copies/masks caller payloads in place; `anws_utf8_validate/_ex` and
  `anws_utf8_ctx_*` validate a zero-copy caller view with the SIMD validator;
  compression input uses a zero-copy stack `bytes`-handle mirror and reuses
  output capacity. `make bench-capi` now runs 3 passes x 9 alternating rounds
  with host load and median/min output plus `LD_BIND_NOW` Callgrind Ir. On
  core 0 the reusable/fast lanes reach 2.32x libuvcpp on `frame_parse_small`,
  5.72x on `frame_build_256`, 3.51x uWebSockets on `text_utf8_1k` and 2.16x
  on `text_utf8_64k`; mask stays 7.5x/10.4x and `permessage_deflate_4k` is
  0.97x wall time with zlib (95.5% of Ir is zlib).
- Repository rules and documentation aligned with the AnLang repositories:
  `README.md` / `README.zh-CN.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
  `SECURITY.md`, `GOVERNANCE.md`, `DISCLAIMER.md`, `AGENTS.md`,
  `THIRD_PARTY_NOTICES.md`, `docs/COMPLIANCE.md`, `docs/BENCHMARKS.md`, CI and
  PR-title workflows.
- HTTP Upgrade handshakes on client and server sides: strict request/header
  parsing, `Sec-WebSocket-Accept` (OpenSSL SHA-1 + `std.codec` Base64),
  subprotocol selection, permessage-deflate parameter negotiation, 101/400/405/
  426/431 responses and client response verification.
- RFC 6455 framing: zero-copy header parsing, minimal length validation,
  RSV/opcode/mask/control-frame checks, masked/unmasked encode paths, close
  payload parsing and code validation, fragmentation reassembly, configurable
  `max_frame`/`max_message` limits.
- Streaming UTF-8 validation with a SIMD ASCII fast path and incremental
  fail-fast checks across fragments and partial frames.
- Connection state machine with a pinned zero-copy event queue
  (`message_start`, `fragment`, `message_complete`, `ping`, `pong`, `close`,
  `error`), auto pong/close replies, client masking, explicit fragmentation and
  auto-fragmentation.
- RFC 7692 permessage-deflate with persistent/no-context-takeover streams,
  window-bit negotiation, empty-message handling and bounded inflation.
- Small C bridge (`ffi/`) for OpenSSL SHA-1 and zlib raw streams; no
  hand-written hash or deflate implementation.
- Test suites: AnLang `logic_test`, RFC/handshake/UTF-8 vectors (161 checks),
  ported Autobahn 1.x–10.x vectors (115 named cases, 160 assertions),
  compression tests (13 checks, including an external system/Python zlib
  decode of default-level frames), split-invariance (5227 split sessions plus
  a matching `recv-bytes` sweep, 20 checks), fuzz properties (2930 streams, 9
  checks) and a line-oriented test CLI.
- Benchmark harnesses for uWebSockets `WebSocketProtocol.h` (C++), anwebsocket
  `--cpu native` and `--cpu baseline`, plus the alternating 3×15 driver and
  `docs/BENCHMARKS.md`.

### Changed

- Masking/unmasking now uses `bytes.xor_pattern_unchecked` with
  alignment-aware splitting: `mask_buf_align` queries a buffer's base alignment
  once and the prepared paths (`mask_inplace_pat_gap0`,
  `mask_inplace_pat_gap16`, `mask_inplace_pat_aligned`, `mask_inplace_pat_fast`,
  `mask_inplace_fast`) run an aligned AVX2 middle span. Short split edges use
  8-byte `bytes.load/store_u64_le_unchecked` word XORs with a direct 16-byte
  fast path (`mask_xor_short`), and `mask_pattern_set` uses a validated fast
  path with unchecked store/view primitives. The safe
  `mask_inplace_pat`/`mask_inplace` APIs keep one handle/range validation pass
  and fall back to the unaligned helper for other offsets. Existing in-place
  APIs (`pat_handle_new`, `mask_pattern_set`, `mask_copy_pat`) and legacy
  string APIs (`mask_copy`, `mask_copy_phase`, `mask_copy_vec4`,
  `mask_copy_simd32`) remain compatible.
- The FFI bridge adds a small alignment query (`anws_align_gap`) over the
  documented bytes handle layout and switches deflate contexts to zlib
  `memLevel=4`; `inflate_into`/`decompress_message_buf` now inflate directly
  into the output handle in one bridge call, with a context-buffer fallback
  when capacity is too small.
- The FFI bindings were migrated to the updated `.anlbind`/`.anlabi` format
  (`ffi/anwebsocket.anlbind`, `ffi/x86_64-linux.anlabi`), and the Makefile,
  build script and documentation were updated accordingly.
- permessage-deflate's default level is now zlib level 3 (fast) in the AnLang
  wrapper (`deflate_default_level`; negative levels map to 3, explicit 0–9
  pass through; the bridge default clamp also uses 3). Level 3 cuts 4 KiB
  compression time about 2.4x versus zlib's default level 6 with roughly
  10–15% larger output on representative text/JSON; wire framing, the
  `00 00 ff ff` tail, context takeover and no-context semantics are unchanged.
  `decompress_message` now normally inflates directly into guessed-capacity
  owned storage in one FFI call and uses the context-buffer fallback (reserve
  plus one copy) only for unusually compressible output; `buf_set_str` uses
  unchecked copies once the length is established.
- Frame APIs gained caller-buffer spans: `parse_frame_bytes`,
  `write_frame_range_at`, `append_frame_range`/`append_frame_string`; masked
  client frame encoding now masks in place inside the output bytes buffer.
  After existing bounds checks, `parse_frame`/`peek_frame_header` use unchecked
  byte/32/64-bit string reads and `write_frame_range_at` uses unchecked
  8-byte header stores and slice/copy primitives (`str.byte_at_unchecked`,
  `str.load_u64_le_unchecked`, `str.load_u32_le_unchecked`,
  `bytes.store_u64_le_unchecked`, `bytes.slice_to_string_unchecked`,
  `bytes.copy_from_str_unchecked`).
- Connections gained `ws_recv_bytes` (in-place unmask on a caller bytes handle
  with owned event payload strings), `ws_conn_append_frame` and in-place
  output-buffer masking; auto-fragmentation no longer concatenates strings
  quadratically, and message reassembly uses a reusable bytes buffer.
- UTF-8 ASCII fast path uses 128-byte unchecked `u8x32` blocks with one
  OR-reduced `movemask` and `ctz` for the first non-ASCII byte; the full
  incremental state machine is unchanged.
- permessage-deflate gained reusable-buffer entry points
  (`deflate_into`, `inflate_into`, `compress_message_buf`,
  `decompress_message_buf`) and no longer copies through `str.slice` in
  `compress_message`. `anws_inflate_to_buf` decodes directly into a pre-sized
  handle capacity and reports a fallback sentinel only when growth is needed.
- `tests/logic_test.anl` adds aligned/edge mask-path coverage (including
  short split edges 65–96 bytes and bounds-error checks), deflate default vs
  explicit level mapping, a highly compressible `decompress_message` fallback
  test and a deflate output-capacity fallback test.
- `scripts/build_anl.sh` now keeps `-march=native` when adding `-O3`, so native
  and baseline builds actually use their documented CPU flags.
- Benchmark driver adds `BENCH_CPU` core selection, `BENCH_INDEX` single
  workload runs and peak-RSS measurement; the uWS mask/echo/fragment harnesses
  use rings and runtime buffers as documented in `docs/BENCHMARKS.md`.
