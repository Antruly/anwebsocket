# Compliance and verification

anwebsocket implements the WebSocket protocol layer of **RFC 6455** (framing,
handshake, masking, UTF-8, close, fragmentation, control frames) plus optional
**RFC 7692** permessage-deflate. It is sans-IO: callers feed bytes with
`ws_recv` and transmit bytes returned by the send helpers or `ws_flush`.

This document records:

1. what is implemented and which RFC clauses it follows;
2. how the Autobahn|Testsuite cases were ported and what is covered;
3. RFC 7692 negotiation and context-takeover semantics;
4. verification suites, counts and known limitations/gaps.

## 1. Handshake (RFC 6455 §4.1–4.2)

`src/handshake.anl` parses HTTP/1.1 Upgrade requests and responses with strict
CRLF line endings and case-insensitive header names.

Validated on the server side (`handshake_server_opts`, default
`handshake_server`):

- request line is `GET <visible-target> HTTP/1.1` with exactly one SP between
  components; other methods return `405`;
- `Upgrade` contains the `websocket` token (case-insensitive);
- `Connection` contains the `Upgrade` token in a comma-separated list;
- exactly one `Host` header (non-empty), one `Sec-WebSocket-Version` header
  equal to `13` (otherwise `426` with `Sec-WebSocket-Version: 13`), and one
  `Sec-WebSocket-Key` header that Base64-decodes strictly to 16 bytes;
- header names are RFC 7230 tokens; values reject C0 controls except HTAB and
  reject DEL; obs-fold is rejected; duplicate key/version/host are rejected;
- optional `Origin`, `Sec-WebSocket-Protocol` (comma-separated tokens, exact
  match; the server option may be a comma-separated preference list and the
  first server preference offered by the client is selected), and
  `Sec-WebSocket-Extensions`;
- `Sec-WebSocket-Accept = Base64(SHA1(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"))`.
  SHA-1 is computed by OpenSSL EVP through `ffi/anwebsocket_bridge.c`; Base64
  uses `std.codec.base64_encode`; no hash is hand-written;
- response generation: `101 Switching Protocols` with `Upgrade`, `Connection`,
  `Sec-WebSocket-Accept`, selected protocol and extension headers; error
  responses `400`, `405`, `426`, `431` with `Connection: close` and
  `Content-Length: 0`;
- incomplete requests report `hs_err_partial`; headers larger than
  `max_header_bytes` (default 65536) report `hs_err_too_large` / `431`.

Client side:

- `handshake_client_request(key, opts)` validates the 24-char Base64 key
  (16-byte payload), and emits the HTTP request with `Host`, `Upgrade`,
  `Connection`, `Sec-WebSocket-Key`, `Sec-WebSocket-Version: 13`, optional
  `Origin`, protocol list and permessage-deflate offer. `crypto.client_key`
  generates a fresh key from OpenSSL `RAND_bytes` (the C ABI generates one when
  `key == NULL && key_len == 0`); callers may also supply an explicit key.
  `handshake_client_request_ext(resp, key, opts, ext_offer)` emits an explicit
  raw `Sec-WebSocket-Extensions` offer list (multiple comma-separated
  permessage-deflate offers).
- `handshake_client_parse_opts(resp, key, opts)` (and
  `handshake_client_parse_ext` for raw offers) requires `HTTP/1.1 101`, a
  single `Sec-WebSocket-Accept` equal to the expected value, token checks on
  `Upgrade`/`Connection`, a returned subprotocol that was offered, and an
  extension response compatible with at least one offered permessage-deflate
  configuration (unoffered response parameters are rejected). Non-101 statuses
  report `hs_err_status` with the parsed HTTP status.

Handshake errors produced by the vector suite include RFC 6455's key example
(`dGhlIHNhbXBsZSBub25jZQ==` → `s3pPLMBiTxaQ9kYGzzhZRbK+xOo=`), case-insensitive
field names/token values, token lists, duplicate/missing headers, bad keys,
bad methods/versions, obs-fold, bare LF (incomplete), oversized headers and
deflate negotiation cases.

## 2. Framing (RFC 6455 §5)

`src/frame.anl` provides `parse_frame`, `peek_frame_header` (header-only parse
used for fail-fast UTF-8 on partial payloads), `encode_frame` and close payload
helpers. `src/mask.anl` provides masking/unmasking.

- Header fields: FIN, RSV1–3, opcode, MASK, 7/16/64-bit payload length,
  4-byte masking key.
- Valid opcodes: continuation `0x0`, text `0x1`, binary `0x2`, close `0x8`,
  ping `0x9`, pong `0xA`; reserved non-control `0x3–0x7` and control
  `0xB–0xF` are rejected with protocol error `1002`.
- RSV2/RSV3 must be zero. RSV1 is accepted only when permessage-deflate is
  negotiated and only on a first text/binary data frame; continuation and
  control frames with RSV1 are rejected.
- Control frames must have FIN=1 and payload length ≤125; ping payloads are
  echoed in pong frames.
- Masking direction is enforced: client→server frames must have MASK=1;
  server→client frames must have MASK=0. Server-side send helpers emit
  unmasked frames; client-side helpers draw a fresh per-frame key from OpenSSL
  `RAND_bytes` when `mask_seed == 0` (default), use a reproducible seed/counter
  only when a nonzero test seed is selected, or use an explicitly injected
  key. Payload lengths always use minimal encoding on send.
- Receive length rules: non-minimal 16-bit/64-bit encodings and a 64-bit length
  with the most-significant bit set are rejected by default
  (`err_non_minimal` / `err_protocol`); `allow_non_minimal` in `ws_options`
  enables lenient minimal-length acceptance for interoperability tests.
- `max_frame` and `max_message` (defaults 16 MiB and 64 MiB; 0 in options means
  default) reject oversized frames/messages with close code `1009`.
- Fragmentation: continuation frames require an active fragmented message;
  a new data frame while a message is fragmented is rejected; control frames
  may interleave; the final frame reassembles payloads into one
  `message_complete` event. Unmasked single-frame payloads are delivered as
  zero-copy string views; masked frames are unmasked into a new string.
- Masking implementation: `src/mask.anl` provides a zero-key fast path, an
  in-place `bytes` path (`bytes.xor_pattern_unchecked` with a 32-byte-aligned
  middle span; short split edges use 8-byte unchecked word XORs with a direct
  16-byte fast path, selected from the cached buffer base alignment), 8-byte
  and u32-vector legacy copy paths, and a u8x32 SIMD comparison path; tests
  cross-check all paths, including odd offsets, short edge lengths and bounds
  errors.
- Frame hot paths validate ranges once and then use unchecked string/bytes
  primitives (`str.byte_at_unchecked`, `str.load_u64_le_unchecked`,
  `str.load_u32_le_unchecked`, `bytes.store_u64_le_unchecked`,
  `bytes.slice_to_string_unchecked`, `bytes.copy_from_str_unchecked`) for
  header parsing and fixed-buffer frame writes.
- Close payloads (`parse_close_payload`): empty payload is valid and reports
  code `1005` (no status code present); length 1 is invalid; length ≥2 carries
  a big-endian code and UTF-8 reason. Valid received/sendable codes are
  `1000–1003`, `1007–1014`, `3000–4999`; `1004`, `1005`, `1006`, `1015`,
  `0–999`, `1016–2999` and `≥5000` are rejected/send-invalid. Invalid close
  code or length returns protocol error (`1002` reply); invalid UTF-8 reason
  returns invalid-payload error (`1007` reply).

## 3. UTF-8 (RFC 3629 / RFC 6455 §5.6, §7.4.1)

`src/utf8val.anl` implements strict UTF-8 validation:

- rejects overlong encodings, UTF-16 surrogate code points, code points above
  U+10FFFF, unexpected continuation bytes and truncated sequences;
- accepts valid non-characters (e.g. U+FFFE/U+FFFF) and 2/3/4-byte boundaries
  (`C2 80`, `E0 A0 80`, `ED 9F BF`, `F0 90 80 80`, `F4 8F BF BF`);
- state is `(need, lo, hi, ok)` and is carried across fragments and TCP chunks;
- a 32-byte `u8x32` SIMD ASCII fast path (`simd.gt`/`movemask`) skips ASCII
  blocks; non-ASCII bytes use the scalar range DFA;
- text frame payload is validated before any `message_start`/`fragment` event
  is emitted, so whole-frame and split feeding produce identical event streams;
- partial-frame probe: while a text frame is still incomplete, available
  unmasked payload bytes are validated against a scratch copy of the message's
  UTF-8 state. An invalid byte fails the connection immediately, even before
  the frame is complete (Autobahn 6.4.3/6.4.4); the scratch state is discarded
  when the complete frame is processed normally;
- compressed text is validated after decompression on message completion.

## 4. Connection state machine and events

`src/conn.anl` exposes handle-based, closure-free APIs. State lives in a
`std.vec` of `u32` cells; the event queue is a separate `std.vec` with pinned
string ids (`str.pin`/`str.pinned`/`str.unpin`) so event payloads are zero-copy
spans. Events: `ev_message_start(1)`, `ev_fragment(2)`,
`ev_message_complete(3)`, `ev_ping(4)`, `ev_pong(5)`, `ev_close(6)`,
`ev_error(7)`. Flags carry FIN (`1`) and compressed (`2`) bits.

- `ws_recv`/`ws_recv_bytes` accept arbitrary chunking and retain incomplete
  trailing bytes in a reusable mutable buffer (appended in place, so chopped
  large frames avoid quadratic pending copies); they return the number of input
  bytes consumed.
- `ws_send_begin` / `ws_send_write` / `ws_send_end` provide incremental
  streaming send: fragments/compressed output are produced per write (or on
  end), without materialising the whole outgoing fragment string at once;
  `ws_conn_set_paused`/`ws_conn_paused` pause/resume receive feeding, and
  `ws_conn_timeout_close` is the sans-IO close-deadline hook.
- On `ping`, an `ev_ping` is queued; with `auto_pong` (default true) a pong
  frame is appended to the outbox returned by `ws_flush`/`ws_take_out`.
- On `close`, `ev_close` is queued with the code and reason; with
  `auto_close_reply` (default true) a close reply is queued (echoing a valid
  code, or an empty payload for code 1005) and the connection becomes `closed`.
  Frames after close are ignored (table 7.1.x behavior). `close_sent` state
  ignores non-close frames and still accepts a peer close.
- Protocol errors queue `ev_error` (code = `err_*` identifier), set state
  `failed`, and (when auto close is enabled and no close was sent) queue a close
  frame with the mapped status (`1002` protocol, `1007` invalid payload,
  `1009` too big).
- Outbox/flush: `ws_flush(h)` returns and clears queued auto-reply bytes.
- Event queue pins are released when events are consumed via `ws_next_event`;
  `ws_conn_free` releases pending/msg/out/event buffers and deflate contexts.

## 5. permessage-deflate (RFC 7692)

Implemented with raw DEFLATE/INFLATE streams from zlib through
`ffi/anwebsocket_bridge.c`; the bridge keeps per-connection `z_stream` contexts
when context takeover is negotiated and never reallocates AnLang buffers. The
deflate stream uses zlib `memLevel=4` and the library default compression
level 3 (explicit levels 0–9 pass through); `deflate.anl` exposes both whole-
message helpers and streaming chunk helpers (`deflate_stream_into`,
`inflate_stream_into`). All streams decode with an independent
system/Python zlib decoder (`tests/compression_test.py`).

- Negotiation (`negotiate_deflate_server` / `parse_deflate_response`):
  - accepts `permessage-deflate` offers with `server_no_context_takeover`,
    `client_no_context_takeover`, `server_max_window_bits=9..15` (value
    required) and `client_max_window_bits[=9..15]`; an offer requesting
    window bits 8 is rejected because zlib raw streams require at least 9
    (RFC 7692 allows 8..15, so this is a documented interoperability
    restriction; server options of 8 are rounded up to 9 before
    advertisement, direct connection options map 8 to 9, raw
    `anws_deflate_ctx_new`/`anws_inflate_ctx_new` clamp 8 to 9, and
    `anws_pmd_new` rejects 8);
  - rejects malformed/unknown parameters or duplicate parameters by ignoring
    that offer, selects the first valid offer from a comma-separated offer
    list, and supports quoted parameter values;
  - the server echoes `client_no_context_takeover` only when the client
    offered it (RFC 7692 §7.1.1.1); `server_no_context_takeover` is emitted
    when the server option is enabled or the client offered it;
    `server_max_window_bits` / `client_max_window_bits` values are included
    only when offered (or client bare `client_max_window_bits`), bounded by the
    client offer and server options;
  - client request parsing validates the response against the offered
    configuration (including explicit multi-offer lists), bounds requested
    window bits, and rejects unoffered extensions/parameters or multiple
    extension responses.
- Message format:
  - outgoing data messages are compressed as raw DEFLATE with
    `Z_SYNC_FLUSH`, the trailing `00 00 ff ff` is stripped, RSV1 is set on the
    first frame only, and compressed bytes may be fragmented by
    `auto_fragment_size`, `ws_send_text_frag` or streaming send;
  - incoming compressed messages are inflated incrementally per fragment: each
    frame feeds the persistent/per-message `z_stream`, emits decompressed
    `ev_fragment` data immediately (before a final fragment arrives), validates
    text UTF-8 incrementally, and appends the `00 00 ff ff` tail only on the
    final fragment. Output is bounded by `max_message` during inflation
    (decompression errors/bombs fail with `err_deflate` / close `1007`);
  - context takeover: when no-context params are false, compressor and
    inflater `z_stream`s persist across messages (`ws_conn_new` /
    `ws_conn_apply_handshake`); when true, fresh contexts are created per
    message;
  - empty messages: the bridge issues a `Z_NO_FLUSH` step before
    `Z_SYNC_FLUSH` on empty input so zlib emits `00 00 00 ff ff`, which strips
    to the RFC 7692 `00` payload even in a persistent context.

## 6. Autobahn|Testsuite coverage

The reference cases under
`/home/zwy/projects/wsrpc-refs/autobahn/autobahntestsuite/autobahntestsuite/case/`
were read and ported as wire-level vectors in `tests/autobahn_test.py` and the
compression matrices in `tests/autobahn_matrix.py`. The upstream Python
Autobahn runner (`autobahntestsuite`/`wstest`, crossbar/twisted) is **not
installed** in this workspace and the read-only source checkout has no built
runner; therefore compliance is verified by these wire-level ports plus the
logic, compression, split and fuzz suites, not by the upstream runner.

`tests/autobahn_test.py` (32 case groups, 177 assertions, all passing):

| Category | Coverage |
| --- | --- |
| 1.x text/binary echo | lengths 0,125,126,127,128,65535,65536; 997-byte chops |
| 2.x ping/pong | payload echo, 125/126 limits, octet chops, unsolicited pong ignored |
| 3.x reserved bits | all RSV1/2/3 combinations on data/control frames |
| 4.x reserved opcodes | 0x3–0x7 and 0xB–0xF |
| 5.x fragmentation | control-frame fragmentation, interleaved ping, continuation errors, second data frame, 5.19/5.20 |
| 6.x UTF-8 | empty frames, valid multi-byte splits, invalid unfragmented/1-octet, fail-fast fragments/chops |
| 7.x close | 7.1.1–7.1.6, 7.3.1–7.3.6, 7.5.1, 7.7.x valid codes, 7.9.x invalid codes, 7.13.1–7.13.2 undefined close codes (5000/65535; strict reject with 1002 reply accepted informationally) |
| 9.x scale | 9.1/9.2 64 KiB/256 KiB/1 MiB unfragmented text+binary; 9.3/9.4 4 MiB fragmented (64 KiB and 1 MiB chunks); 9.5/9.6 1 MiB chopped (256/2048-byte chops); 9.7/9.8 1000-message text/binary RTT echo matrix for sizes 0/16/64/256/1024/4096; 9.9 bounded 1024×4 KiB fragmented stream (upstream case is disabled/infinite); max_frame/max_message/non-minimal/64-bit-MSB limits |
| 10.x auto-fragment | 10.1.1 65536 bytes fragmented at 1300; receive and send frame counts |
| 12.x/13.x compression | `tests/compression_test.py` (13 checks) plus the full matrix below |

`tests/autobahn_matrix.py` is a complete wire-level port of the upstream
`case12_x_x.py` compression matrices using the C ABI connection layer on the
server side and an external raw zlib context plus the C ABI frame builder on
the client side:

- **12.x**: 5 testdata files (`data1.json`, `lena512.bmp`, `pg2229.txt`,
  `data1.html`, `10.1.1.105.5439.pdf`) × 18 `MSG_SIZES` entries = **90 cases**,
  1000 messages per case (message lengths 16..131072, including auto-fragment
  256/1024/4096/32768).
- **13.x**: 7 permessage-deflate negotiation groups (default, no-context,
  window bits 9/9, 15/15, no-context+9/9, no-context+15/15, and the multi-offer
  fallback list) × 18 `MSG_SIZES` = **126 cases**, 1000 messages per case.
- Total: **216 cases / 216,000 messages**. Each case runs in a fresh forked
  child process (`ANWS_MATRIX_JOBS`, default 2) so its AnLang runtime memory
  is released when the case ends; run under `ulimit -v 3000000` (peak single-
  case RSS observed ~0.76 GiB (795,692 KiB), no cgroup OOM).  Set `ANWS_MATRIX_COUNT=N` for a
  reduced-count smoke run. Rerun after the connection-layer rework:
  `autobahn_matrix: 216 passed, 0 failed (216 cases, 216000 messages)` under
  the same 3 GiB ulimit; raw output in `results/autobahn-matrix-final.txt`.

Additional vectors in `tests/vectors_test.py` (165 checks):

- handshake accept example, server/client handshake matrix, error statuses,
  deflate offer/response negotiation (including multi-offer selection,
  window-bits-8 rejection and server subprotocol preference order), and
  malformed offers;
- mgk25 UTF-8 test sequences (valid/invalid) via the CLI `utf8` command;
- valid/invalid close code matrix, empty/1-byte close payload, invalid close
  reason;
- RFC 6455 §5.7 masked `Hello` example and masking roundtrips over mask keys,
  lengths and phases.

`tests/split_test.py` feeds representative streams through every single cut
point, byte-wise chunks, all three-chunk splits for short streams and random
multi-chunk splits (5227 split sessions) and requires identical events, state
and auto-reply bytes; the same sessions are replayed through `recv-bytes`.
`tests/fuzz_test.py` runs random/mutated/valid streams (9 checks, 2930
streams). `tests/logic_test.anl` exercises the AnLang API directly, including
streaming send, streaming inflate/send chunks, CSPRNG keys/mask override,
pause/resume and close timeout. `tests/conn_extra_test.py` adds 61
connection-layer streaming/compression-bomb/close/window-bits, direct-path
inline reuse/control/close/error, large streaming compaction and no-context
multi-message checks.
`tests/e2e_transport.py` drives both C ABI connection endpoints over real
loopback TCP and TLS sockets (16 checks: Upgrade handshake, compressed large
echo, 40 KiB streaming binary echo, ping/pong, close) with Python supplying
only the transport; the library itself remains sans-IO. `build/logic_test` and
`build/capi_c_smoke` pass under Valgrind memcheck (`--leak-check=no
--error-exitcode=99`, no invalid accesses; re-run after the connection fast
paths with 0 errors); an `anws_close_parse` lifetime bug was found and fixed. An ASan-instrumented library build is not part of
this toolchain; memcheck covers the native checks.

## 7. Known limitations and non-goals

- No sockets, TCP/TLS, HTTP server, event loop or timers (the library is
  sans-IO; close deadlines are advanced by the host via `anws_conn_tick` /
  `ws_conn_timeout_close`). Only the `permessage-deflate` extension is
  implemented (no `x-webkit-deflate-frame` or other extensions).
- Handshake parsing is HTTP/1.1 only; HTTP/2 extended CONNECT and proxy
  handshakes are out of scope. Request bodies/extra pipelined HTTP bytes after
  the header block are not interpreted (the handshake result reports
  `header_len`).
- The header parser requires `Host` (HTTP/1.1) and rejects obs-fold and bare
  LF; it does not accept HTTP/1.0 upgrades.
- Window bits 8 in permessage-deflate negotiation is rejected (offer not
  accepted; C ABI `anws_pmd_new` returns 0) because zlib raw streams require
  9..15; a server option of 8 is rounded up to 9 before being advertised,
  direct connection numeric options map 8 to 9, and raw zlib context
  constructors clamp supplied window bits to 9..15. This is a documented
  deviation from RFC 7692's 8..15 range.
- Client mask keys default to CSPRNG (`RAND_bytes`); a nonzero `mask_seed` is
  an explicit reproducible test mode and must not be used in production.
- Events use zero-copy spans into connection-owned core/reassembly buffers;
  if the buffer is about to be reused while an event is still queued, or for
  the AnLang `ws_recv_bytes` path, payloads are copied to owned/pinned
  storage. Applications that never poll events still accumulate queued event
  records (and any detached copies) until polled/free.
- The connection layer now shares one core allocation for small buffers and
  defers single-frame outbound materialization to `anws_conn_out_read`, so its
  C ABI overhead is much lower than before; connection feature lanes still do
  more work than the raw frame parse/build reference (ratios are reported
  honestly in `docs/C_API.md`/`docs/BENCHMARKS.md`).
- The FFI bridge relies on the current AnLang `bytes` handle layout
  `{data, len, cap}` (24 bytes) and does not grow those buffers. Binding
  regressions are caught by `ffi-check`/tests against the pinned toolchain.
- The upstream Autobahn runner was attempted but is Python 2.7-only on this
  host (no Python 2, docker shim lacks run); the full 12.x/13.x corpus is
  covered by the wire-level port above. Real loopback TCP and TLS transport is
  exercised via `tests/e2e_transport.py` with Python supplying sockets/ssl; no
  WebSocket server or transport is bundled inside the library itself.

## 8. C ABI coverage

The C ABI shared library (`src/capi.anl`, `include/anwebsocket.h`,
`docs/C_API.md`) exports 103 `anws_` symbols covering the frame-level API and
the connection layer without changing AnLang semantics:

- Frame parser (one-shot and reusable context), frame builder, in-place mask,
  UTF-8 validators, close helpers, raw zlib/PMD contexts and external-zlib
  checks as previously documented.
- Connection layer: CSPRNG (`anws_random_bytes`, `anws_client_key_generate`),
  server/client handshake parse/generate and validation
  (`anws_handshake_*`, `anws_hs_*`, explicit multi-offer list, subprotocol
  preference, 101/error responses, unoffered-parameter rejection), per-connection
  options, event polling, automatic ping-pong/close, fragmentation/reassembly,
  message-level UTF-8, pause/resume, close timeout tick, mask-key injection and
  streaming send (`anws_conn_send_begin/write/end`, `ANWS_RC_AGAIN`
  backpressure).
- Streaming raw compression chunks (`anws_deflate_ctx_compress_chunk`,
  `anws_inflate_ctx_decompress_chunk`) and incremental compressed messages in
  the connection layer (partial fragment events before the final frame).
- `tests/capi_smoke.py` (**953 checks**, including 181 ported
  Autobahn/vector cases, connection-layer handshake/events/streaming/pmd and
  incremental-inflate regressions) and `tests/capi_c_smoke.c` (**145 checks**)
  pass, covering C11 header/ABI usage, error codes, ownership/two-phase copies
  and end-to-end client/server handshake + streaming compressed echo.
- `include/anwebsocket.h` remains backward compatible with the previous frame
  API symbols and signatures; new symbols use the `anws_` prefix and existing
  callers compile unchanged.

Zero-copy views rely on the documented `{data, len, cap}` bytes handle layout.
The shared library remains single-threaded per handle; see `docs/C_API.md` for
runtime threading/isolation notes.
