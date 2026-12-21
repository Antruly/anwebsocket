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
  match; only an offered protocol can be selected) and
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
  (16-byte payload), requires the caller to supply the key (randomness is the
  caller's responsibility in a sans-IO library), and emits the HTTP request with
  `Host`, `Upgrade`, `Connection`, `Sec-WebSocket-Key`, `Sec-WebSocket-Version:
  13`, optional `Origin`, protocol list and permessage-deflate offer;
- `handshake_client_parse_opts(resp, key, opts)` requires `HTTP/1.1 101`, a
  single `Sec-WebSocket-Accept` equal to the expected value, token checks on
  `Upgrade`/`Connection`, a returned subprotocol that was offered, and an
  extension response that was offered and parses as permessage-deflate. Non-101
  statuses report `hs_err_status` with the parsed HTTP status.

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
  unmasked frames; client-side helpers mask with a per-frame key derived from
  `mask_seed`/counter. Payload lengths always use minimal encoding on send.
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

- `ws_recv` accepts arbitrary chunking and buffers incomplete trailing bytes
  as a pinned slice; it returns the number of input bytes consumed.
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
deflate stream uses zlib `memLevel=4` (a cache-friendly hash-table tradeoff)
and the library default compression level 3 (zlib "fast" configuration);
`zlib_deflate_new(window_bits, level)` maps negative levels to that default and
passes explicit 0–9 through unchanged. Inflate can write directly into a
pre-sized output `bytes` handle's capacity in one bridge call. The benchmark
`deflate_into`/`inflate_into` path uses one FFI call per direction with no
per-call copies or allocations; `decompress_message` normally uses one direct
inflate call into a guessed capacity and falls back to the reusable context
buffer plus one reserve/copy (three FFI calls) for highly compressible
messages. Level 3 output is roughly 10–15% larger on 4 KiB text/JSON than
level 6 (steady-state benchmark payload 41 vs 28 stripped bytes); all streams
decode with an independent system/Python zlib decoder (covered by
`tests/compression_test.py`).

- Negotiation (`negotiate_deflate_server` / `parse_deflate_response`):
  - accepts `permessage-deflate` offers with `server_no_context_takeover`,
    `client_no_context_takeover`, `server_max_window_bits=8..15` (value
    required) and `client_max_window_bits[=8..15]`;
  - rejects malformed/unknown parameters or duplicate parameters by ignoring
    that offer, selects the first valid offer, and supports quoted parameter
    values;
  - server response includes `server_no_context_takeover` and
    `client_no_context_takeover` when `no_context_takeover` is enabled, and
    includes `server_max_window_bits` / `client_max_window_bits` values only
    when offered, bounded by the client's offer and server options;
  - client request offers the negotiated parameters; client response parsing
    validates the extension was offered, bounds requested window bits and
    rejects unoffered extensions/multiple extension responses.
  - Window bits 8 is accepted in negotiation but zlib's raw `deflateInit2`
    requires at least 9, so the bridge clamps 8→9 (documented deviation;
    effective window 9).
- Message format:
  - outgoing data messages are compressed as one raw DEFLATE stream with
    `Z_SYNC_FLUSH`, the trailing `00 00 ff ff` is stripped, RSV1 is set on the
    first frame only, and the compressed bytes may be fragmented by
    `auto_fragment_size` or `ws_send_text_frag`;
  - incoming compressed messages accumulate fragments and append the
    `00 00 ff ff` tail before inflate on the final frame; text is UTF-8
    validated after decompression; output is bounded by `max_message`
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
were read and ported as wire-level vectors in `tests/autobahn_test.py`. The
upstream Autobahn runner (crossbar/autobahntestsuite environment) was **not
executed** in this workspace; compliance is verified by the ported vectors plus
the logic, split and fuzz suites.

Ported cases (115 named Autobahn cases, 160 assertions, all passing):

| Category | Cases ported | Notes |
| --- | ---: | --- |
| 1.x text/binary echo | 16 (1.1.1–1.1.8, 1.2.1–1.2.8) | lengths 0,125,126,127,128,65535,65536; 997-byte chops |
| 2.x ping/pong | 11 (2.1–2.11) | payload echo, 125/126 limits, octet chops, unsolicited pong ignored |
| 3.x reserved bits | 7 (3.1–3.7) | all RSV1/2/3 combinations on data/control frames |
| 4.x reserved opcodes | 10 (4.1.1–4.1.5, 4.2.1–4.2.5) | 0x3–0x7 and 0xB–0xF |
| 5.x fragmentation | 20 (5.1–5.20) | control-frame fragmentation, interleaved ping, continuation errors, second data frame, 5.19/5.20 |
| 6.x UTF-8 | 13 (6.1.1–6.4.4) | empty frames, valid multi-byte splits, invalid unfragmented/1-octet, fail-fast fragments/chops |
| 7.x close | 37 (7.1.1–7.1.6, 7.3.1–7.3.6, 7.5.1, 7.7.x 13 codes, 7.9.x 9 codes, 7.13.1–7.13.2) | payload lengths, codes, invalid UTF-8, post-close frames |
| 9.x scale | subset | 64 KiB/256 KiB/1 MiB unfragmented text+binary, 4 MiB fragmented (64 KiB and 1 MiB chunks), 1 MiB chopped (256/2048-byte chops), max_frame/max_message/non-minimal/64-bit-MSB limits; not all 9.3–9.6 payload/chop combinations |
| 10.x auto-fragment | 1 (10.1.1) | 65536 bytes fragmented at 1300; receive and send frame counts |
| 12.x/13.x compression | reduced set | `tests/compression_test.py` (13 checks): negotiation params, context takeover/no-takeover, empty/binary/large messages, 256-byte auto-fragment, window bits 9/15, reduced 50-message loop, external system/Python zlib decode of default-level frames, corrupt deflate, inflate cap, RSV1 without negotiation, compressed invalid UTF-8 (not the full 5-dataset × 18-size × 1000-message matrix) |

Additional vectors in `tests/vectors_test.py` (161 checks):

- handshake accept example, server/client handshake matrix, error statuses,
  deflate offer/response negotiation and malformed offers;
- mgk25 UTF-8 test sequences (valid/invalid) via the CLI `utf8` command;
- valid/invalid close code matrix, empty/1-byte close payload, invalid close
  reason;
- RFC 6455 §5.7 masked `Hello` example and masking roundtrips over mask keys,
  lengths and phases.

`tests/split_test.py` feeds representative streams through every single cut
point, byte-wise chunks, all three-chunk splits for short streams and random
multi-chunk splits (5227 split sessions; the deflate test stream is one byte
longer at the level-3 default, adding 40 exhaustive splits compared with the
round-3 level-6 stream) and requires identical events, state and auto-reply
bytes; the same sessions are replayed through `recv-bytes` (caller-owned
mutable `bytes` handle, in-place unmask) and cached replies.
`tests/fuzz_test.py` runs 600 random byte streams (plus a matching `recv-bytes`
pass), 1200 mutated valid frames, 300 mutated streams under option
variations, 150 valid random frame sequences and 80 random fragmented messages,
checking state, UTF-8 validity of text events, event ordering and well-formed
server frames. `tests/logic_test.anl` exercises the AnLang API directly (UTF-8
state machine, masking variants including in-place `bytes` APIs and short
edge lengths, framing, handshake, connection state, errors, split feeding,
deflate default/explicit levels and context takeover, direct/fallback
reusable-buffer spans, `ws_conn_apply_handshake`, limits).

## 7. Known limitations and non-goals

- No sockets, TCP/TLS, HTTP server, event loop, timers, threads or
  `permessage-deflate` extension negotiation beyond the `permessage-deflate`
  extension itself (no `x-webkit-deflate-frame`).
- Handshake parsing is HTTP/1.1 only; HTTP/2 extended CONNECT and proxy
  handshakes are out of scope. Request bodies/extra pipelined HTTP bytes after
  the header block are not interpreted (the handshake result reports
  `header_len`).
- The header parser requires `Host` (HTTP/1.1) and rejects obs-fold and bare
  LF; it does not accept HTTP/1.0 upgrades.
- Extension negotiation accepts only one `permessage-deflate` offer/response
  and does not implement extension parameters for other extensions.
- Incoming compressed messages are inflated only when the final fragment
  arrives (fragments are accumulated first); this preserves the
  `max_message` bound but does not stream-inflate incrementally.
- Window bits 8 negotiates but is clamped to 9 by zlib.
- Client mask keys are deterministic from `mask_seed` for testability; a real
  client should provide a CSPRNG seed per connection.
- The event queue pins payload strings until consumed; applications that never
  call `ws_next_event` accumulate pins until `ws_conn_free`.
- The FFI bridge relies on the current AnLang `bytes` handle layout
  `{data, len, cap}` (24 bytes) and does not grow those buffers. Binding
  regressions are caught by `ffi-check`/tests against the pinned toolchain.
- Upstream Autobahn runner, Python `websockets` differential and the full
  12.x/13.x 1000-message corpus were not run here (see §6).

## 8. C ABI coverage

The C ABI shared library (`src/capi.anl`, `include/anwebsocket.h`,
`docs/C_API.md`) exposes the frame-level protocol layer without changing the
AnLang semantics:

- Incremental parsing uses `parse_frame` (roles, RSV1/non-minimal flags,
  mask-direction, control-frame, reserved-opcode, non-minimal-length and
  64-bit-MSB checks). The one-shot parser copies the call bytes and the
  unmasked payload into an owned result handle; the reusable
  `anws_ctx_new/feed/step` context copies each feed once into a reusable
  pending buffer and copies/unmasks each payload into a reusable payload
  buffer with no steady-state per-frame allocation. `max_frame_size` is
  enforced when the complete frame header (including any mask key) is
  available, matching `parse_frame`; tests feed only an oversized header to
  verify the error precedes payload delivery. Reusable-context tests cover
  byte-wise feeds, multi-frame consumed accounting, every-cut split
  invariance, sticky errors and reset.
- Frame building uses the RFC 6455 minimal-length/minimal-rule header logic
  and masking semantics validated against `encode_frame`/`conn_encode_frame`:
  `anws_build_frame` writes the header directly into the caller buffer, views
  the payload zero-copy and applies the mask with the bytes-handle SIMD XOR
  pattern helper (no temporary allocations); tests compare built bytes with
  `wslib.frame` and the CLI output for masked/unmasked frames, RSV bits,
  lengths 0..70000 and an unaligned output/payload/key matrix.
- `anws_mask_inplace` uses the raw-pointer word-XOR path in `src/mask.anl` and
  is cross-checked against the Python reference for zero/arbitrary keys,
  lengths 0..1000 and key-cycle offsets on unaligned buffers.
- `anws_utf8_validate`/`_ex` and `anws_utf8_ctx_validate`/`_ex` use
  `utf8val.feed_bytes` (strict RFC 3629 with `bad_off` reporting) over a
  zero-copy view of caller memory and are checked against the `UTF8_VECTORS`
  corpus and SIMD-block boundary cases.
- `anws_close_parse`/`_build` use `parse_close_payload`/`encode_close_payload`
  (empty/1-byte payload rules, valid/invalid close codes, UTF-8 reason,
  code-0 empty build).
- `anws_deflate_ctx_*`/`anws_inflate_ctx_*` and `anws_pmd_*` wrap the same
  zlib raw streams (`Z_SYNC_FLUSH`, 00 00 ff ff strip/append, context
  takeover/no-context-takeover, bounded inflate); tests decode C ABI streams
  with an independent Python zlib object and compare compressed frames with
  the existing CLI connection compression path.
- `tests/capi_smoke.py` (736 checks, including 181 ported Autobahn/vector
  cases, reusable parser/UTF-8 context coverage and every-single-cut split
  invariance) and `tests/capi_c_smoke.c` (101 checks) pass. The C ABI is
  frame-level only: handshake and connection state machine APIs remain
  AnLang-only; parser feeds copy input into parser/context buffers, while
  UTF-8 validation and frame building read caller buffers directly as
  documented. Zero-copy views rely on the documented `{data, len, cap}` bytes
  handle layout.
