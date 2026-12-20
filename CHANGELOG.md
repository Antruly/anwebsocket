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
  compression tests (12 checks), split-invariance (5187 split sessions), fuzz
  properties (2250+ streams) and a line-oriented test CLI.
- Benchmark harnesses for uWebSockets `WebSocketProtocol.h` (C++), anwebsocket
  `--cpu native` and `--cpu baseline`, plus the alternating 3×15 driver and
  `docs/BENCHMARKS.md`.
