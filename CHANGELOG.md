# Changelog

All notable changes to anwebsocket are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Conventional
Commits; while pre-1.0, releases increment the minor version.

## [Unreleased]

### Added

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
  compression tests (12 checks), split-invariance (5187 split sessions plus a
  matching `recv-bytes` sweep, 20 checks), fuzz properties (2930 streams, 9
  checks) and a line-oriented test CLI.
- Benchmark harnesses for uWebSockets `WebSocketProtocol.h` (C++), anwebsocket
  `--cpu native` and `--cpu baseline`, plus the alternating 3×15 driver and
  `docs/BENCHMARKS.md`.

### Changed

- Masking/unmasking now uses primitive v4 `bytes.xor_pattern_unchecked` with
  alignment-aware splitting: `mask_buf_align` queries a buffer's base alignment
  once and the prepared paths (`mask_inplace_pat_gap0`,
  `mask_inplace_pat_gap16`, `mask_inplace_pat_aligned`, `mask_inplace_pat_fast`,
  `mask_inplace_fast`) run an aligned AVX2 middle span with cache-line-safe
  short edges. The safe `mask_inplace_pat`/`mask_inplace` APIs keep one
  handle/range validation pass and fall back to the unaligned helper for other
  offsets. Existing in-place APIs (`pat_handle_new`, `mask_pattern_set`,
  `mask_copy_pat`) and legacy string APIs (`mask_copy`, `mask_copy_phase`,
  `mask_copy_vec4`, `mask_copy_simd32`) remain compatible.
- The FFI bridge adds a small alignment query (`anws_align_gap`) over the
  documented bytes handle layout and switches deflate contexts to zlib
  `memLevel=4`; `inflate_into`/`decompress_message_buf` now inflate directly
  into the output handle in one bridge call, with a context-buffer fallback
  when capacity is too small.
- Frame APIs gained caller-buffer spans: `parse_frame_bytes`,
  `write_frame_range_at`, `append_frame_range`/`append_frame_string`; masked
  client frame encoding now masks in place inside the output bytes buffer.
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
- `tests/logic_test.anl` adds aligned/edge mask-path coverage, bounds-error
  checks and a deflate output-capacity fallback test.
- `scripts/build_anl.sh` now keeps `-march=native` when adding `-O3`, so native
  and baseline builds actually use their documented CPU flags.
- Benchmark driver adds `BENCH_CPU` core selection, `BENCH_INDEX` single
  workload runs and peak-RSS measurement; the uWS mask/echo/fragment harnesses
  use rings and runtime buffers as documented in `docs/BENCHMARKS.md`.
