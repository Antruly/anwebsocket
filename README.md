# anwebsocket

A pure-AnLang, **sans-IO WebSocket (RFC 6455) protocol layer** with optional
**permessage-deflate (RFC 7692)**, designed to be embedded in a caller's I/O
loop. It does **not** open sockets, run a TCP stack, manage an event loop, or
provide a server; callers feed received bytes and transmit produced bytes.

- Handshake parsing and generation on both server and client sides (HTTP/1.1
  Upgrade, `Sec-WebSocket-Accept`, subprotocol selection, extension
  negotiation, 101/400/405/426/431 responses, client response verification).
- RFC 6455 frame codec: FIN/RSV/opcode checks, 7/16/64-bit lengths with
  minimal-encoding enforcement, masking direction rules, control-frame limits,
  fragmentation and reassembly, zero-copy unmasked payload spans, configurable
  `max_frame`/`max_message`.
- Incremental, fail-fast UTF-8 validation across fragments and partial frames
  with a `u8x32` SIMD ASCII fast path.
- Close handling: code/reason parsing, valid/sendable code rules, empty/1-byte
  payload rules, auto close replies, ping→pong, pong consumption, post-close
  state handling.
- RFC 7692 permessage-deflate negotiation and raw DEFLATE streams with
  context-takeover/no-context-takeover semantics and bounded inflation.
- Handle-based, closure-free AnLang API with a pinned zero-copy event queue,
  in-place `bytes` handle span APIs (`mask_inplace_pat`/`mask_inplace_fast`, `ws_recv_bytes`,
  `write_frame_range_at`, `parse_frame_bytes`) and reusable deflate buffers.
- SHA-1 via OpenSSL EVP and Base64 via `std.codec`; DEFLATE via zlib through a
  small bridge (`ffi/`). No hash or compression algorithm is hand-written.

## Repository layout

```text
src/
  model.anl      constants, options, result/event/frame types
  crypto.anl     accept-key derivation (OpenSSL SHA-1 + std.codec Base64)
  utf8val.anl    streaming UTF-8 validator (SIMD ASCII + range DFA)
  mask.anl       masking/unmasking (in-place bytes XOR + legacy copy paths)
  frame.anl      frame header/payload parse, encode, close payloads
  deflate.anl    RFC 7692 raw DEFLATE/INFLATE wrappers
  handshake.anl  server/client Upgrade handshake and extension negotiation
  conn.anl       connection state machine, event queue, send/receive API
  capi.anl       C ABI shared library wrapper (anws_ parser/result/helpers)
  main.anl       line-oriented test/diagnostic CLI
  capi.anl       C ABI shared library wrapper (frames, handshakes, connection layer)
include/         anwebsocket.h (C11/C++ public header)
ffi/             OpenSSL SHA-1/RAND_bytes + zlib bridge and .anlbind/ABI bindings
tests/           logic_test.anl, Python vector/Autobahn/compression/split/fuzz suites,
                 autobahn_matrix.py, capi_smoke.py and capi_c_smoke.c
tests/bench/     uWS WebSocketProtocol harness, AnLang benchmark, C ABI microbenchmark
docs/            COMPLIANCE.md, BENCHMARKS.md, C_API.md
```

## Quick start

Requirements: the AnLang toolchain (`anlangc` + stdlib), `clang`/`clang++`,
OpenSSL and zlib development libraries, GNU Make and Python 3. The Makefile
defaults to the workspace snapshot and can be overridden:

```sh
make check                 # ffi-check every source module and test
make build                 # build/anwebsocket + build/logic_test (--cpu native)
make test                  # logic + vectors + Autobahn port + compression + split + fuzz
make autobahn-matrix       # full 12.x/13.x compression matrix (216 cases x 1000 msgs)
make build-bench           # build/bench_uws, build/bench_anwebsocket(+_baseline)
make bench                 # REPEATS=3 ROUNDS=15 alternating benchmark
make lib                   # C ABI shared library build/libanwebsocket.so
make capi-test             # C ABI ctypes + C11 smoke tests
make conn-extra-test       # extra streaming/compression/close/window-bits checks
make e2e-transport-test    # real loopback TCP + TLS end-to-end test
make bench-capi            # optional C ABI microbenchmark (not HttpArena)
```

```make
ANLANGC ?= /home/zwy/projects/wsrpc-refs/toolchain/anlangc
ANLANG_STD ?= /home/zwy/projects/wsrpc-refs/toolchain/std
CPU ?= native
UWS_DIR ?= /home/zwy/projects/wsrpc-refs/uwebsockets
AUTOBAHN_DIR ?= /home/zwy/projects/wsrpc-refs/autobahn
```

`scripts/build_anl.sh` runs `anlangc ffi-emit-llvm` with
`ffi/x86_64-linux.anlabi` and `ffi/anwebsocket.anlbind`, compiles
`ffi/anwebsocket_bridge.c`, and links clang + `libanlangrt.a` (probed next to
`anlangc`, `build/libanlangrt.a`, or `/home/zwy/projects/AnLangCode/build/`).
Set `RUNTIME_LIB=/path/to/libanlangrt.a` to override.

## API overview

All protocol state is handle-based (`i64` handles); there are no closures or
callbacks. Sources live in [`src/`](src).

### Handshake

```lisp
(import "handshake.anl"
  (only handshake_server handshake_server_opts handshake_client_request
        handshake_client_parse_opts))
(import "model.anl" (only ws_server_opts ws_client_opts))

;; Server: parse an HTTP Upgrade request and build the 101 response.
(let opts (make ws_server_opts
  (field subprotocol "chat")
  (field enable_deflate (const bool true))
  (field no_context_takeover (const bool true))
  (field server_max_window_bits (const u32 15))
  (field client_max_window_bits (const u32 15))
  (field max_header_bytes (const u64 65536))))
(let hs (call handshake_server_opts request_bytes opts))
;; (get hs ok) (get hs response) (get hs accept) (get hs protocol)
;; (get hs deflate) (get hs server_no_context_takeover) (get hs extensions)
;; (get hs http_status) (get hs err); (drop hs)
```

`handshake_server(request_bytes)` uses default options (no subprotocol, no
extensions). On errors the result carries `http_status` (400/405/426/431) and a
ready-to-send `response` string.

```lisp
;; Client: build the request, then verify the server's 101 response.
(let req (call handshake_client_request key_b64 client_opts))
;; (get req response) is the HTTP request bytes.
(let hs (call handshake_client_parse_opts response_bytes key_b64 client_opts2))
;; Checks 101, Upgrade/Connection tokens, Sec-WebSocket-Accept, subprotocol and
;; extension response; result fields mirror the server result.
```

`accept_key(key)` returns `Base64(SHA1(key + GUID))` (RFC 6455 example:
`dGhlIHNhbXBsZSBub25jZQ==` → `s3pPLMBiTxaQ9kYGzzhZRbK+xOo=`).

### Connection API

```lisp
(import "conn.anl"
  (only ws_conn_new ws_conn_apply_handshake ws_recv ws_recv_bytes
        ws_next_event ws_has_event ws_send_text ws_send_binary ws_send_ping
        ws_send_pong ws_send_close ws_send_text_frag ws_conn_append_frame
        ws_send_begin ws_send_write ws_send_end ws_conn_set_mask_key
        ws_conn_set_paused ws_conn_paused ws_conn_timeout_close ws_flush
        ws_conn_free))
(import "model.anl" (only ws_options options_default))

(let opts (make ws_options
  (field max_frame (const u64 16777216))
  (field max_message (const u64 67108864))
  (field allow_non_minimal (const bool false))
  (field auto_pong (const bool true))
  (field auto_close_reply (const bool true))
  (field permessage_deflate (const bool false))
  (field client_no_context_takeover (const bool false))
  (field server_no_context_takeover (const bool false))
  (field client_max_window_bits (const u32 15))
  (field server_max_window_bits (const u32 15))
  (field auto_fragment_size (const u64 0))
  (field mask_seed (const u32 0))   ;; 0 = OpenSSL RAND_bytes CSPRNG
  (field validate_utf8 (const bool true))))
(let h (call ws_conn_new (const u32 0) opts))  ;; 0 = server, 1 = client

;; Feed any chunking of bytes; incomplete frames are buffered internally.
(let consumed (call ws_recv h bytes off len))
;; Or feed a caller-owned mutable bytes handle, unmasking payloads in place:
;; (let got (call ws_recv_bytes h buf_handle off len))
(while (call ws_has_event h) (do
  (let ev (call ws_next_event h))
  ;; (get ev kind) (get ev opcode) (get ev code) (get ev flags)
  ;; (get ev payload) (get ev reason)
  (drop ev)))

;; Produce frames (client role masks automatically; server role does not).
(let wire (call ws_send_text h "hello"))
(let pong (call ws_send_ping h "probe"))
(let bin  (call ws_send_binary h payload))
(let close_frame (call ws_send_close h (const u32 1000) "bye"))

;; Incremental streaming send (arbitrary chunks, optional compression/fragments):
(call ws_send_begin h (const u32 1))
(let f1 (call ws_send_write h "part one"))
(let f2 (call ws_send_end h))

;; Auto pong/close replies queued while receiving:
(let replies (call ws_flush h))
(call ws_conn_free h)
```

`ws_conn_apply_handshake(h, hs)` copies negotiated permessage-deflate
parameters (enabled flag, no-context flags, window bits) from a handshake
result into a connection created with `ws_options`; `ws_conn_new` already maps
the option fields by role, so either path is valid. Incoming compressed
messages are inflated incrementally per fragment (with incremental UTF-8
validation and bounded output); `ws_conn_set_paused`/`ws_conn_paused` implement
pause/resume and `ws_conn_timeout_close` is the sans-IO close-timeout hook.
Client masking uses a fresh CSPRNG key per frame when `mask_seed == 0`; a
nonzero seed or `ws_conn_set_mask_key` is for reproducible tests/caller keys.

### Events, state and errors

| Event kind | Value | Fields |
| --- | ---: | --- |
| `ev_message_start` | 1 | `opcode` (1 text, 2 binary), `flags` compressed bit |
| `ev_fragment` | 2 | `opcode` of message, `flags` FIN/compressed, `payload` |
| `ev_message_complete` | 3 | `opcode`, `payload` (zero-copy for unmasked single frames) |
| `ev_ping` | 4 | `payload` |
| `ev_pong` | 5 | `payload` |
| `ev_close` | 6 | `code`, `reason` |
| `ev_error` | 7 | `code` = `err_*` identifier |

Connection states: `st_open(0)`, `st_close_sent(1)`, `st_closed(2)`,
`st_failed(3)` (query with `ws_conn_state`). Protocol errors map to close codes
via `error_close_code`: `1002` protocol, `1007` invalid payload/UTF-8/deflate,
`1009` frame/message too big.

Messages are emitted as `ev_message_start`, one `ev_fragment` per frame, and
`ev_message_complete` on the final fragment. Fragmented text is validated
incrementally; an invalid byte emits `ev_error` before any event for the
offending frame (partial-frame fail-fast is supported for chunks inside a
single frame as well). Close processing queues `ev_close` and, when
`auto_close_reply` is enabled, puts a close reply in the outbox; frames after
close are ignored. Auto pong replies are queued in the outbox and retrieved
with `ws_flush` / `ws_take_out`.

### Frame, UTF-8, masking and deflate helpers

These modules are usable directly:

- `frame.anl`: `parse_frame(data, off, end, role, allow_rsv1, allow_non_minimal,
  max_frame) -> ws_frame` (`status`: 0 need more, 1 ok, 2 error),
  `parse_frame_bytes(buf_h, off, end, ...)`, `peek_frame_header(...)`,
  `encode_frame(op, fin, rsv1, payload, masked, key)`,
  `append_frame_string`/`append_frame_range`, `write_frame_range_at` (fixed
  pre-sized staging buffer), `parse_close_payload`, `encode_close_payload`,
  `close_code_valid`, `close_code_sendable`.
- `utf8val.anl`: `state_new`, `feed_bytes(data, off, len, state)`,
  `state_finish`, `valid`, `validate_range`.
- `mask.anl`: `key_from_header`, `key_from_bytes`, `pat_handle_new`,
  `mask_pattern_set`, `mask_inplace_pat`, `mask_inplace`, `mask_copy_pat`,
  `mask_copy`, `mask_copy_phase`, `mask_copy_vec4`, `mask_copy_simd32`;
  alignment-aware hot paths `mask_buf_align`, `mask_inplace_pat_aligned`,
  `mask_inplace_pat_fast`, `mask_inplace_pat_gap0`, `mask_inplace_pat_gap16`
  and `mask_inplace_fast` (query a buffer's base alignment once, XOR an
  aligned middle with `bytes.xor_pattern_unchecked`, and handle short split
  edges with 8-byte unchecked word XORs / a 16-byte fast path).
- `deflate.anl`: `deflate_default_level`, `zlib_deflate_new/free`,
  `zlib_inflate_new/free`, `compress_message`, `decompress_message`,
  `compress_once`, `decompress_once`, `compress_message_buf`,
  `decompress_message_buf`, `deflate_into`, `inflate_into`; the bridge uses
  zlib `memLevel=4` with library default level 3 (fast; explicit levels 0–9
  pass through), and inflates directly into a pre-sized output handle in one
  call (falling back to its context buffer for highly compressible messages).
  The benchmark hot path uses one FFI call each for deflate and inflate with
  no per-call copies or allocations.

### C ABI shared library

`make lib` builds `build/libanwebsocket.so` from `src/capi.anl`
(`(module anwebsocket.capi)`) with the public header
[`include/anwebsocket.h`](include/anwebsocket.h). `scripts/build_lib.sh` emits
LLVM IR with `anlangc ffi-emit-llvm`, compiles the PIC/hidden FFI bridge
object and links the AnLang runtime statically; `ldd` depends only on libc,
libm, libz and libcrypto. All 103 exported symbols use the `anws_` prefix and
cover:

- incremental frame parsing (`anws_parser_new/new_ex/free/reset/execute/
  take_result/error/max_frame_size`) with `max_frame_size` checked when the
  header is available, arbitrary chunking, multiple frames per input via
  consumed loops, roles/flags (`ANWS_ROLE_*`, RSV1/non-minimal flags) and
  opaque result handles (`anws_result_*`) exposing FIN/RSV/opcode/masked/
  mask_key/payload pointer or two-phase copy;
- reusable parser context (`anws_ctx_new/new_ex/free/reset/max_frame_size/
  error/feed/step/info/payload_ptr/payload_copy/mask_key`) with a reusable
  pending buffer, reusable unmasked payload buffer, `anws_frame_info`
  snapshots, sticky errors, header-time `max_frame_size`, and no per-frame
  allocation in steady state;
- allocation-free frame building (`anws_frame_wire_size`, `anws_build_frame`
  writing the header directly and copying/masking the payload in place;
  byte-identical to the existing encoding path for normal frames) and
  zero-copy in-place masking (`anws_mask_inplace` with offset);
- strict zero-copy UTF-8 validation (`anws_utf8_validate`/`_ex` with error
  offset, plus reusable `anws_utf8_ctx_new/free/validate/validate_ex`) and
  close payload parse/build (`anws_close_parse`/`anws_close_build`);
- zlib context APIs (`anws_deflate_ctx_*`, `anws_inflate_ctx_*`) including
  streaming chunks, and permessage-deflate helpers (`anws_pmd_new/free/
  compress/decompress/output_len/output_ptr/extension_header`) with
  direction-aware context takeover/no-context takeover, 64 MiB default inflate
  bound and 512 MiB zlib message limit;
- CSPRNG keys (`anws_random_bytes`, `anws_client_key_generate`), server/client
  HTTP Upgrade handshake parsing/generation/validation (`anws_handshake_*`,
  `anws_hs_*`, subprotocol preference, multiple permessage-deflate offers,
  error responses and 101 verification) and the full connection layer
  (`anws_conn_*`: events, reassembly, UTF-8 policy, auto ping-pong/close,
  pause/resume, close timeout, CSPRNG or injected mask keys, streaming send
  with `ANWS_RC_AGAIN` backpressure, streaming compressed inflate).

Handles are single-threaded; the AnLang runtime keeps process-global
allocation state without a lock, so synchronize calls externally or isolate
runtimes per thread (`dlmopen`/separate `.so` copies, documented but not
exercised by the test suite). Parser feeds copy input once into the parser or
reusable context buffer; stable-state `anws_ctx_step` payloads live in the
context until the next feed/step/reset/free; UTF-8 validation, frame building
and `anws_mask_inplace` are zero-copy over caller buffers; compression output
pointers reference context-owned memory. API details, ownership, limits and
libuvcpp adapter notes are in [docs/C_API.md](docs/C_API.md).

## Test CLI

`build/anwebsocket` reads newline-separated commands from stdin and prints
line-oriented results (hex for binary values):

```text
accept dGhlIHNhbXBsZSBub25jZQ==
utf8 68656c6c6f
hs-server <request_hex> [subproto=<hex>] [deflate=1] [noctx=1] [swb=15] [cwb=15]
hs-req key=<b64> [host=<hex>] [target=<hex>] [protocols=<hex>] [deflate=1] ...
hs-resp key=<b64> resp=<hex> [protocols=<hex>] [deflate=1] ...
open <slot 0|1> <role 0|1> [max_frame=..] [max_message=..] [nonminimal=1]
     [auto_pong=0] [auto_close=0] [deflate=1] [cnc=1] [snc=1] [cwb=9] [swb=9]
     [frag=1300] [seed=1] [utf8=0]
recv <slot> <hex>
recv-bytes <slot> <hex>   # feed a caller-owned bytes handle (in-place unmask)
events <slot>             # EV k op code flags payload reason ... END
state <slot>              # STATE n
flush <slot>              # OUT <hex>
send-text <slot> <hex>    # FRAME <hex>
send-binary <slot> <hex>
send-text-frag <slot> <hex> <chunk>
send-ping <slot> <hex>
send-pong <slot> <hex>
send-close <slot> code=<n> reason=<hex>
free <slot>
```

## Tests and compliance

Latest local run (`make build` and the Python suites):

| Suite | Result |
| --- | --- |
| `build/logic_test` | ok (AnLang API, UTF-8, mask variants, frame, handshake, conn, deflate, limits) |
| `tests/vectors_test.py` | 165 passed, 0 failed |
| `tests/autobahn_test.py` | 177 passed, 0 failed (32 case groups incl. 7.13, 9.7–9.9; ported 1.x–10.x) |
| `tests/autobahn_matrix.py` | 216 passed, 0 failed (216 cases / 216,000 messages; full 12.x/13.x matrices, forked per case under 3 GiB ulimit) |
| `tests/compression_test.py` | 13 passed, 0 failed (RFC 7692, external zlib decode) |
| `tests/split_test.py` | 20 passed, 0 failed (5227 split sessions plus recv-bytes sweep) |
| `tests/fuzz_test.py` | 9 checks passed, 0 failed (2930 random/mutated/valid streams) |
| `tests/capi_smoke.py` | 953 passed, 0 failed (C ABI via ctypes; connection layer, reusable contexts, incremental inflate; 181 ported Autobahn/vector cases) |
| `tests/capi_c_smoke.c` | 145 checks PASS (C11 link/ABI smoke incl. handshake/connection/streaming) |
| `tests/conn_extra_test.py` | 61 passed, 0 failed (streaming PMD takeover/no-context, compression bomb cap, direct multi-message feed, interleaved ping, invalid UTF-8 fragments, multi-offer/window-bits 8, CSPRNG mask keys, deferred outbox, inline-arena reuse/tail fallback, direct control/close/errors, 150 KiB streamed roundtrip, no-context multi-message pmd) |
| `tests/e2e_transport.py` | 16 passed, 0 failed (real loopback `127.0.0.1` TCP and TLS: handshake, compressed echo, streaming binary echo, ping/pong, close) |

`make capi-test` covers the two C API suites; `make conn-extra-test` and
`make e2e-transport-test` cover the extra connection and real-transport tests.
See [docs/COMPLIANCE.md](docs/COMPLIANCE.md) for RFC clause mapping, Autobahn
coverage details, negotiation semantics and known limitations (the upstream
Autobahn runner was attempted but is Python 2.7-only on this host; the full
wire-level port is used instead).

## Benchmarks (summary)

Measured with `REPEATS=3 ROUNDS=15 BENCH_CPU=1 ./tests/bench/run_bench.sh`
on an Intel Core Ultra 5 125H (powersave governor, host load average ~7.4),
`taskset -c 1`, median / min ns per operation. Full methodology, fairness
notes, RSS columns and bottleneck analysis are in
[docs/BENCHMARKS.md](docs/BENCHMARKS.md).

| Workload | uWS median/min | anwebsocket native median/min | native throughput | native / uWS |
| --- | ---: | ---: | ---: | ---: |
| mask_unmask_1k | 17.259 / 12.513 ns | 13.976 / 11.273 ns | 73268.8 MB/s | 1.23x |
| mask_unmask_64k | 1696.288 / 1506.987 ns | 1633.106 / 1446.664 ns | 40129.7 MB/s | 1.04x |
| frame_parse_small | 9.438 / 8.300 ns/frame | 3.559 / 3.113 ns/frame | 3.56 ns/frame | 2.65x |
| text_utf8_1k | 59.383 / 52.641 ns | 19.285 / 17.069 ns | 53097.3 MB/s | 3.08x |
| text_utf8_64k | 2602.790 / 2265.876 ns | 840.920 / 688.526 ns | 77933.7 MB/s | 3.10x |
| echo_roundtrip_1k | 88.725 / 75.670 ns | 61.661 / 54.622 ns | 16607.0 MB/s | 1.44x |
| echo_roundtrip_64k | 7395.904 / 6520.062 ns | 4514.300 / 3908.794 ns | 14517.4 MB/s | 1.64x |
| fragment_reassembly_64k | 7728.696 / 6285.458 ns | 3008.044 / 2583.825 ns | 21786.9 MB/s | 2.57x |
| permessage_deflate_4k | 18650.510 / 16258.915 ns | 7300.330 / 6380.288 ns | 561.1 MB/s | 2.55x |

Stage 1 is **9/9 workloads >= 1.0x** and eight of nine are >= 1.2x: deflate
improved from 1.15x to 2.55x with the fast default level and single-call
bridge paths, 1 KiB masking is 1.23x, and echo/fragment/frame improved with
unchecked frame primitives. The remaining target gap is 64 KiB masking
(1.04x): it is limited by in-place read+write cache/memory bandwidth; a
same-core alternating C AVX2 XOR reference measured 1648.87 ns median vs
anwebsocket's 1644.97 ns (1518.02 vs 1503.34 ns min), while uWS was 1824.84 ns
median in that floor run. Reaching 1.2x would require going below the C AVX2
reference median and essentially to its minimum sample on this hardware.
Stage 2 (30% beyond the top HttpArena frameworks) was **not
measured/achieved**; no leaderboard frameworks were run. Peak RSS is lower for
anwebsocket on every workload (see `docs/BENCHMARKS.md`). Remaining gaps and
missing primitives are documented in [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

A separate C ABI microbenchmark (`make bench-capi`) compares one-shot and
reusable-context C calls through `libanwebsocket.so` with libuvcpp's own
parser, uWebSockets UTF-8 validation, direct zlib, and same-harness frame/
alternate-mode references, including handshake, connection echo/fragmented/
ping/close, compressed context-takeover vs no-takeover and streaming send.
In the 3x9-round run on core 0 (host load 11.00-10.27, `powersave`
governor; absolute times inflated by concurrent load), the frame/reference
lanes are 2.40x libuvcpp for `frame_parse_small`, 5.57x for `frame_build_256`,
2.47x uWebSockets for `text_utf8_1k`, 2.24x for `text_utf8_64k`, 8.55x/8.63x
for mask and 0.99x wall time for `permessage_deflate_4k` (zlib floor).
Handshake lanes have no standalone uWS/libuvcpp reference and report absolute
latency/Ir (4.41 us / 5.82 us). Connection-layer lanes improved Ir 2.05x
(echo1k, 3345 -> 1633), 4.35x (echo64, 146,129 -> 33,587), 1.96x (fragment,
173,932 -> 88,536), 1.51x (ping, 1298 -> 859), 1.14x (close, 2013 -> 1772),
1.44x (stream, 186,944 -> 129,556), 1.07x/1.16x (compressed takeover/noctx);
same-run wall ratios vs references are 1.40x/1.51x/1.38x/1.85x/1.80x for
echo1k/echo64/fragment/ping/close, 0.88x/1.02x for takeover/noctx (reciprocal
alternate-mode references) and 0.97x for streaming vs one-shot. The requested
>=2x connection-lane wall multiple was **not** reached for the copy-bound
lanes and is mathematically impossible for both reciprocal pmd mode rows or
for streaming vs the same-copy one-shot path; evidence is reported honestly
in [docs/C_API.md](docs/C_API.md) and [docs/BENCHMARKS.md](docs/BENCHMARKS.md),
with raw JSON/CSV and environment/CPU/hash metadata in `results/`.
See the full table, host load, Ir, connection ratios and copy semantics in
[docs/C_API.md](docs/C_API.md).

## Contributing and licence

See [CONTRIBUTING.md](CONTRIBUTING.md), [GOVERNANCE.md](GOVERNANCE.md),
[SECURITY.md](SECURITY.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md),
[DISCLAIMER.md](DISCLAIMER.md), [AGENTS.md](AGENTS.md),
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [CHANGELOG.md](CHANGELOG.md).

MIT License, Copyright (c) 2026 zhuweiye. See [LICENSE](LICENSE).
