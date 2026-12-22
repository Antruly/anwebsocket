# anwebsocket C ABI

anwebsocket ships a C ABI shared library (`build/libanwebsocket.so`) for C,
C++, Python and other runtimes that need RFC 6455 frame parsing/building,
masking, UTF-8 validation, close payload helpers, RFC 7692 permessage-deflate
compression, HTTP Upgrade handshakes and the full connection state machine
without embedding the AnLang toolchain. The wrapper lives in
[`src/capi.anl`](../src/capi.anl) (`(module anwebsocket.capi)`); public
declarations are in [`include/anwebsocket.h`](../include/anwebsocket.h). All
103 exported symbols use the `anws_` prefix.

Scope: Linux ELF x86-64 (System V ABI), 64-bit `size_t`/`uint64_t`. The parser
and reusable parser context use the same `parse_frame` validation as the
AnLang API; frame building writes the RFC 6455 header directly into the caller
buffer and copies/masks the payload without temporary allocations (`bytes` view
helpers, cross-checked byte-for-byte against `wslib.frame` and the CLI
encoder); UTF-8 validation runs `utf8val`'s strict SIMD validator over a
zero-copy view of the caller buffer; close-payload and compression helpers wrap
`parse_close_payload`/`encode_close_payload`, `deflate.anl`/the bridge,
`handshake.anl` (Upgrade request/response, subprotocols, permessage-deflate
negotiation) and `conn.anl` (messages/fragments/UTF-8/auto ping-pong/close,
streaming send, pause/resume and close-timeout tick). The layer adds opaque
handles, caller-buffer copies where documented and error names. It performs
no socket, TCP, event-loop or server work; the host moves outbox bytes to its
transport and feeds received bytes back.

## Build and link

```sh
make lib          # builds build/libanwebsocket.so
make capi-smoke   # runs tests/capi_smoke.py (ctypes)
make capi-test    # capi-smoke + build + C11 smoke (tests/capi_c_smoke.c)
make bench-capi   # optional C ABI microbenchmark (not an HttpArena result)
```

With a custom toolchain or CPU profile:

```sh
make lib ANLANGC=/path/to/anlangc ANLANG_STD=/path/to/std
make lib CPU=baseline
make capi-test CC=clang
```

`make lib` runs `scripts/build_lib.sh`. Unlike `anlangc build --shared` (used
by modules without FFI bindings), anwebsocket needs its OpenSSL/zlib FFI
bridge, so the script:

1. compiles `ffi/anwebsocket_bridge.c` with `clang -O3 -fPIC
   -fvisibility=hidden` into `build/anwebsocket_bridge_pic.o`;
2. emits LLVM IR with `anlangc --cpu <CPU> ffi-emit-llvm
   ffi/x86_64-linux.anlabi ffi/anwebsocket.anlbind src/capi.anl`;
3. links with `clang -O3 [-march=...] -shared -fPIC -x ir ... -x none
   <bridge_pic.o> <libanlangrt.a> -Wl,-z,defs -lz -lcrypto -ldl -lm -lpthread`.

`RUNTIME_LIB` can override the runtime archive probe (next to `anlangc`,
`build/libanlangrt.a`, or the workspace compiler build). The bridge symbols are
hidden; `nm -D --defined-only build/libanwebsocket.so` lists only the 103
`anws_*` ABI functions and `ldd` depends on `libc.so.6`, `libm.so.6`,
`libz.so.1` and `libcrypto.so.3` (the AnLang runtime is linked statically).

Link from C/C++:

```sh
cc -std=c11 -Iinclude app.c -Lbuild -lanwebsocket -Wl,-rpath,'$ORIGIN' -o app
```

From Python use `ctypes.CDLL("build/libanwebsocket.so")`; the C++ header has
`extern "C"` guards. The default `CPU ?= native` build uses host SIMD
instructions; use `make lib CPU=baseline` for a portable x86-64 library.

## Handles, ownership and lifetimes

Handles are opaque `int64_t` values holding native AnLang handles (64-bit
pointers; never truncate to 32 bits). They are single-threaded objects and must
not be used concurrently from multiple threads.

- `anws_parser` owns buffered partial input and at most one untaken result
  handle. `anws_parser_free()` releases everything; `anws_parser_reset()`
  clears buffered bytes, error state and any untaken result while keeping the
  max-frame/role/flags configuration. `parser <= 0` is a no-op for free.
- `anws_pctx` (created by `anws_ctx_new/_new_ex`, returned as `anws_pctx`, a
  64-bit opaque handle) owns one reusable pending-input buffer, one reusable
  unmasked-payload buffer and the last result snapshot. Buffers only grow when
  the working set grows; steady-state frames allocate nothing. `anws_ctx_free`
  releases everything (`<= 0` no-op); `anws_ctx_reset` clears pending bytes,
  sticky error state and the stored result while keeping buffers and
  configuration. The handle is single-threaded like the other handles.
- `anws_utf8_ctx` is a reusable UTF-8 validation handle. It keeps no per-call
  buffers: validation uses a zero-copy view of the caller buffer and the same
  strict SIMD validator as the one-shot call. It is single-threaded and
  `<= 0` is a no-op for free.
- `anws_parser_execute()` copies consumed input. On `ANWS_FRAME_READY`, call
  `anws_parser_take_result()` to transfer an `anws_result` handle to the
  caller; it returns `0` when no result is ready and `-1` for an invalid
  parser. Calling `execute` again, `reset`, or `free` without taking a ready
  result releases that result. Results must be released with
  `anws_result_free()`.
- `anws_result` owns a private copy of the unmasked payload and frame
  metadata. Accessors and `anws_result_payload_ptr()` are valid until
  `anws_result_free()`. The payload pointer is `NULL` for an empty payload or
  invalid handle. `anws_result_header_len/payload_len/frame_len` return 0 and
  signed flag/opcode accessors return -1 for invalid handles.
- AnLang compression context handles (`anws_deflate_ctx_*`,
  `anws_inflate_ctx_*`, `anws_pmd_*`) own zlib streams and reusable
  input/output buffers. `*_output_ptr()` references context-owned memory valid
  until the next compress/decompress call on the same context or its free; a
  0-length output returns `NULL`. `anws_pmd_free`/`*_ctx_free` are no-ops for
  `<= 0`.
- `anws_hs` (handshake result) owns string fields (response, target, origin,
  key, accept, protocol, extensions) and is released with `anws_hs_free`.
  Accessors return copied/carrier-owned data; `anws_hs_copy` uses the
  two-phase buffer contract. It is single-threaded; `anws_hs_free` is a no-op
  for `<= 0` or an already-freed handle.
- `anws_conn` owns the protocol state machine, event queue, outbox, receive
  and reassembly buffers, zlib streams and (lazily) two copied-event scratch
  buffers. State, a small event ring, a small inline receive buffer and a
  small inline outbox share one core allocation; larger traffic promotes to
  heap buffers. `anws_conn_poll_event` returns pointers either directly into
  connection-owned spans (zero-copy for ordinary frames/reassembled messages)
  or into the copied-event scratch buffers; they are valid until the next
  feed, a poll that materializes a copied fallback payload, or
  `anws_conn_free` (NULL when the length is 0). `anws_conn_out_read` drains
  the outbox (single-frame sends are materialized directly into the caller
  buffer); `anws_conn_free` releases everything and is a no-op for `<= 0`
  handles (do not free an already-freed handle). A connection is
  single-threaded like every other handle.
- C input buffers are never retained after a call returns; the caller may
  immediately reuse or free them. Output bytes are copied into caller buffers
  except for the explicit pointer accessors above.
- Arbitrary positive integer handles are not validated; passing a non-handle,
  corrupted handle or freed handle is undefined behavior. Pointer arguments
  must be valid for the lengths passed.

### Caller-buffer copy contract

`anws_result_payload_copy`, `anws_close_parse` (reason),
`anws_close_build`, `anws_error_name`, `anws_pmd_extension_header`,
`anws_hs_copy`, `anws_client_key_generate` and `anws_conn_out_read` use the
same two-phase semantics as the anhttp1/anjson C ABIs:

1. `out_len` must be non-NULL (or `reason_len` for `anws_close_parse`); it
   receives the byte length excluding an optional trailing NUL.
2. `out == NULL && cap == 0` is a size query. Non-empty data returns
   `ANWS_RC_BUFFER_TOO_SMALL` with `*out_len = required`; empty data returns
   `ANWS_RC_OK` with `*out_len = 0`.
3. `out == NULL && cap > 0` returns `ANWS_RC_INVALID_ARGUMENT`.
4. `cap < len` returns `ANWS_RC_BUFFER_TOO_SMALL`, sets `*out_len = len` and
   leaves `out` untouched.
5. `cap >= len` writes `len` bytes. If `cap >= len + 1`, a trailing NUL is also
   written at `out[len]` (not included in `*out_len`).
6. Bytes may contain embedded NUL; always trust `*out_len`.

## Constants and return codes

`anws_status` is returned by `anws_parser_execute`:

| Value | Constant | Meaning |
| ---: | --- | --- |
| 0 | `ANWS_NEED_MORE` | input accepted, no complete frame yet |
| 1 | `ANWS_FRAME_READY` | one complete frame ready; take its result handle |
| 2 | `ANWS_ERROR` | protocol/header error; see `anws_parser_error()` |

Operation return codes (`anws_rc`):

| Value | Constant | Meaning |
| ---: | --- | --- |
| 0 | `ANWS_RC_OK` | success |
| -1 | `ANWS_RC_INVALID_ARGUMENT` | bad handle/argument |
| -2 | `ANWS_RC_NO_MEMORY` | allocation failure |
| -3 | `ANWS_RC_BUFFER_TOO_SMALL` | `cap` too small; required length reported |
| -4 | `ANWS_RC_DEFLATE` | zlib compress/decompress error or `max_out` exceeded |
| -5 | `ANWS_RC_AGAIN` | outbox backpressure in `anws_conn_send_write`; drain and retry |

Protocol error identifiers (`anws_error`, same values as `model.anl` `err_*`):
`0 none`, `1 protocol`, `2 invalid UTF-8`, `3 frame too big`, `4 message too
big`, `5 invalid close payload`, `6 invalid reserved bits`, `7 invalid opcode`,
`8 masking rule violated`, `9 non-minimal length`, `10 invalid fragmentation`,
`11 invalid control frame`, `12 deflate error`, `13 connection closed`,
`14 need more data`. `anws_error_name(code, ...)` copies a human-readable name
for 0..14 (`"unknown error"` otherwise).

Roles are `ANWS_ROLE_SERVER = 0` (incoming client frames must be masked) and
`ANWS_ROLE_CLIENT = 1` (incoming server frames must be unmasked). Parser flags
are `ANWS_PARSER_ALLOW_RSV1 = 1` and `ANWS_PARSER_ALLOW_NON_MINIMAL = 2`.
Opcodes are `0` continuation, `1` text, `2` binary, `8` close, `9` ping,
`10` pong. Frame builder RSV bits are `ANWS_RSV1 = 1`, `ANWS_RSV2 = 2`,
`ANWS_RSV3 = 4`.

## Incremental frame parsing

```c
anws_parser anws_parser_new(uint64_t max_frame_size);
anws_parser anws_parser_new_ex(uint64_t max_frame_size, uint32_t role,
                               uint32_t flags);
void anws_parser_free(anws_parser parser);
int64_t anws_parser_reset(anws_parser parser);
uint64_t anws_parser_max_frame_size(anws_parser parser);
int64_t anws_parser_error(anws_parser parser);
int64_t anws_parser_execute(anws_parser parser, const uint8_t *data,
                            size_t len, size_t *out_consumed);
anws_result anws_parser_take_result(anws_parser parser);
```

`anws_parser_new(max_frame_size)` is the strict server parser (`role=0`,
`flags=0`). `max_frame_size` is a per-frame payload limit; `0` means unlimited.
As in `parse_frame`, the limit is checked when the frame header (including any
mask key) is complete; an oversized frame yields `ANWS_ERROR` with
`ANWS_ERR_FRAME_TOO_BIG` without waiting for payload bytes.

`anws_parser_execute(parser, data, len, out_consumed)` (out_consumed optional)
returns one frame at a time:

- `ANWS_NEED_MORE`: the parser copied all `len` bytes into its pending buffer
  and `*out_consumed == len`.
- `ANWS_FRAME_READY`: one complete frame was parsed; `*out_consumed` is the
  number of bytes of this call consumed for that frame. Remaining caller bytes
  are not consumed: loop with `data + consumed` / `len - consumed` to drain
  multiple frames from one input buffer.
- `ANWS_ERROR`: a header/protocol error was found; `*out_consumed = len` for
  the call that triggered the error (bytes are discarded), `anws_parser_error`
  holds the protocol code, and further calls return `ANWS_ERROR` with
  `*out_consumed = 0` until `anws_parser_reset()` or free.
- Negative returns are `ANWS_RC_INVALID_ARGUMENT` (invalid handle, `NULL` data
  with `len > 0`, `len > 1 << 48`) or `ANWS_RC_NO_MEMORY`.

Arbitrary chunking is supported: byte-wise feeds, extended 16/64-bit lengths,
mask keys split across chunks, control frames, fragments and multiple frames in
one buffer. The parser operates on frames only; fragmentation reassembly,
UTF-8 text validation, close-payload processing and ping/pong policy remain
caller responsibilities (see the helper APIs below).

`anws_result` accessors:

```c
void anws_result_free(anws_result result);
int64_t anws_result_fin(anws_result result);
int64_t anws_result_rsv1(anws_result result);
int64_t anws_result_rsv2(anws_result result);
int64_t anws_result_rsv3(anws_result result);
int64_t anws_result_opcode(anws_result result);
int64_t anws_result_masked(anws_result result);
int64_t anws_result_header_len(anws_result result);
uint64_t anws_result_payload_len(anws_result result);
uint64_t anws_result_frame_len(anws_result result);
int64_t anws_result_mask_key(anws_result result, uint8_t *out);
const uint8_t *anws_result_payload_ptr(anws_result result);
int64_t anws_result_payload_copy(anws_result result, uint8_t *out,
                                 size_t cap, size_t *out_len);
```

`fin`/`rsv1-3`/`masked` return 0 or 1; `opcode` returns the 4-bit opcode;
`mask_key` copies the four wire-order (k0..k3) key bytes (zeros when
unmasked); `frame_len` is the wire size consumed (`header_len + payload_len`);
`payload` is the unmasked payload copy owned by the result.

### Reusable parser context

The one-shot `anws_parser_*` API keeps its existing copy-per-execute and
result-handle semantics. For per-frame latency and zero steady-state
allocation, use the reusable context API:

```c
typedef struct anws_frame_info {
    uint64_t fin;
    uint64_t rsv1;
    uint64_t rsv2;
    uint64_t rsv3;
    uint64_t opcode;
    uint64_t masked;
    uint64_t header_len;
    uint64_t payload_len;
    uint64_t frame_len;
    uint64_t mask_key;      /* wire-order key in the low 32 bits */
    const uint8_t *payload; /* context-owned copy, NULL when payload_len == 0 */
} anws_frame_info;

anws_pctx anws_ctx_new(uint64_t max_frame_size);
anws_pctx anws_ctx_new_ex(uint64_t max_frame_size, uint32_t role,
                          uint32_t flags);
void anws_ctx_free(anws_pctx ctx);
int64_t anws_ctx_reset(anws_pctx ctx);
uint64_t anws_ctx_max_frame_size(anws_pctx ctx);
int64_t anws_ctx_error(anws_pctx ctx);
int64_t anws_ctx_feed(anws_pctx ctx, const uint8_t *data, size_t len,
                      size_t *out_consumed);
int64_t anws_ctx_step(anws_pctx ctx, anws_frame_info *out,
                      size_t *out_consumed);
int64_t anws_ctx_info(anws_pctx ctx, anws_frame_info *out);
const uint8_t *anws_ctx_payload_ptr(anws_pctx ctx);
int64_t anws_ctx_payload_copy(anws_pctx ctx, uint8_t *out, size_t cap,
                              size_t *out_len);
int64_t anws_ctx_mask_key(anws_pctx ctx, uint8_t *out);
```

`anws_ctx_new(max_frame_size)` is the strict server parser (`role=0`,
`flags=0`); `anws_ctx_new_ex` accepts the same role/flag values as
`anws_parser_new_ex`. `max_frame_size` is checked once the complete frame
header (including any mask key) is buffered, before payload bytes are awaited,
matching the one-shot parser.

- `anws_ctx_feed(ctx, data, len, out_consumed)` appends a copy of
  `data[0..len)` to the context's reusable pending buffer (`*out_consumed` is
  `len` on success; optional). Partial trailing frames are preserved and
  compacted on the next feed. It returns `ANWS_RC_OK` (0) or a negative
  `ANWS_RC_*` error. In the sticky error state it accepts no bytes and returns
  `ANWS_RC_OK` with `*out_consumed = 0` until reset/free.
- `anws_ctx_step(ctx, out, out_consumed)` parses at most one frame from the
  pending buffer:
  - `ANWS_NEED_MORE` (0): not enough bytes for a complete frame; the bytes stay
    pending and `*out_consumed = 0`.
  - `ANWS_FRAME_READY` (1): one frame was removed from the pending buffer,
    its payload was copied (and unmasked when masked) into the context's
    reusable payload buffer, `*out_consumed = frame_len`, and `out` (if
    non-NULL) is filled with the snapshot. Multiple frames from one feed are
    drained by calling `step` until `ANWS_NEED_MORE`.
  - `ANWS_ERROR` (2): a header/protocol error was found; pending bytes are
    discarded, `*out_consumed` is the discarded byte count on the transition
    and 0 on subsequent calls, `anws_ctx_error()` holds the `ANWS_ERR_*` code,
    and the error is sticky until `anws_ctx_reset()`.
  - Negative returns are `ANWS_RC_INVALID_ARGUMENT` / `ANWS_RC_NO_MEMORY`.
- `anws_ctx_info(ctx, out)` fills the snapshot of the most recently completed
  frame (returns `-1` if no frame is ready or `out` is NULL); scalar/pointer
  accessors mirror `anws_result_*`: `anws_ctx_payload_ptr` (NULL for an empty
  payload or before a frame), `anws_ctx_payload_copy` (same two-phase buffer
  semantics), `anws_ctx_mask_key` (4 wire-order bytes into `out[4]`).
- Lifetime: `anws_ctx_feed` never retains the caller buffer. The payload
  pointer in `anws_frame_info` / `anws_ctx_payload_ptr()` refers to
  context-owned memory valid until the next `anws_ctx_feed`, `anws_ctx_step`,
  `anws_ctx_reset` or `anws_ctx_free` on the same context. The payload is a
  private unmasked copy; callers may modify or free their input immediately
  after `feed` returns.
- As with the one-shot API, arbitrary positive handles are not validated
  beyond the magic check; corrupted/freed handles are undefined behavior.

## Frame building and masking

```c
uint64_t anws_frame_wire_size(size_t payload_len, bool masked);
int64_t anws_build_frame(uint8_t *out, size_t cap, uint32_t opcode, bool fin,
                         uint32_t rsv_bits, const uint8_t *payload,
                         size_t payload_len, const uint8_t *mask_key);
int64_t anws_mask_inplace(uint8_t *data, size_t len, const uint8_t key[4],
                          size_t offset);
```

`anws_frame_wire_size` returns the frame size (2/4/10-byte header plus 4 mask
bytes when requested plus payload) or 0 on overflow. `anws_build_frame` builds
one frame with minimal length encoding: `mask_key == NULL` produces an unmasked
server-style frame; non-NULL points to four key bytes and masks the payload.
`rsv_bits` sets RSV1/2/3 independently (ORed into byte 0). It returns the
written byte count (> 0) or `ANWS_RC_INVALID_ARGUMENT` / `ANWS_RC_NO_MEMORY` /
`ANWS_RC_BUFFER_TOO_SMALL`.

The builder is allocation-free: it validates the arguments, writes the header
(including the optional wire-order mask key) directly into `out`, then copies
the payload with a zero-copy view of the caller's payload and applies the
4-byte mask with the SIMD pattern XOR helper (`bytes.copy_from_str_unchecked`
+ `bytes.xor_pattern_unchecked` over the documented `{data,len,cap}` bytes
layout; the input and output pointers may be unaligned). No temporary
payload/serialisation buffers or handles are allocated. For RSV1=0 and matching
opcode/fin the output is byte-identical to `conn_encode_frame`/`encode_frame`
(covered by tests against the CLI frame output, including masked client frames
and an unaligned output/payload/key matrix).

`anws_mask_inplace` XORs caller memory in place with a repeating 4-byte key;
`offset` is the starting byte offset in the key cycle. It uses the
raw-pointer word path in `src/mask.anl` (8-byte aligned 4x-unrolled XOR, no
input copy, no allocation). It returns `ANWS_RC_OK` or
`ANWS_RC_INVALID_ARGUMENT` (null data/key with `len > 0`).

## UTF-8 validation

```c
int64_t anws_utf8_validate(const uint8_t *data, size_t len);
int64_t anws_utf8_validate_ex(const uint8_t *data, size_t len,
                              size_t *bad_offset);
```

Uses `utf8val.anl` strict RFC 3629 validation. Return `1` for complete valid
UTF-8, `0` for invalid/incomplete input, `ANWS_RC_INVALID_ARGUMENT` for `NULL`
data with `len > 0` (or oversized input), and `ANWS_RC_NO_MEMORY` on
allocation failure. `anws_utf8_validate_ex` stores `feed_bytes`'s absolute
`bad_off` (0 when valid or when the input is only a truncated trailing
sequence).

Validation is zero-copy and allocation-free in steady state: a stack
`bytes`-handle mirror over caller memory supplies a zero-copy string view to
`feed_bytes`' SIMD ASCII fast path (the caller buffer is never retained or
modified). The reusable context API is identical in semantics:

```c
anws_utf8_ctx anws_utf8_ctx_new(void);
void anws_utf8_ctx_free(anws_utf8_ctx ctx);
int64_t anws_utf8_ctx_validate(anws_utf8_ctx ctx, const uint8_t *data,
                               size_t len);
int64_t anws_utf8_ctx_validate_ex(anws_utf8_ctx ctx, const uint8_t *data,
                                  size_t len, size_t *bad_offset);
```

## Close payloads

```c
int64_t anws_close_parse(const uint8_t *data, size_t len, uint16_t *out_code,
                         uint8_t *reason, size_t cap, size_t *reason_len);
int64_t anws_close_build(uint32_t code, const uint8_t *reason,
                         size_t reason_len, uint8_t *out, size_t cap,
                         size_t *out_len);
```

`anws_close_parse` applies `parse_close_payload`: empty payload is valid and
reports code `1005`; length 1 returns `ANWS_ERR_INVALID_CLOSE` (5); a code
outside 1000–1003/1007–1014/3000–4999 returns 5; invalid UTF-8 reason returns
`ANWS_ERR_INVALID_UTF8` (2). On success the reason is copied with the
caller-buffer contract; on a protocol error `reason_len` is 0 and the positive
error code is returned. Negative returns are `ANWS_RC_*`.

`anws_close_build` matches `encode_close_payload`: code 0 yields an empty
payload (reason ignored); otherwise the payload is the 2-byte big-endian code
followed by reason bytes, copied with the two-phase buffer contract.

## Raw DEFLATE/INFLATE contexts

```c
anws_ctx anws_deflate_ctx_new(uint32_t window_bits, int32_t level);
void anws_deflate_ctx_free(anws_ctx ctx);
int64_t anws_deflate_ctx_compress(anws_ctx ctx, const uint8_t *data,
                                  size_t len);
uint64_t anws_deflate_ctx_output_len(anws_ctx ctx);
const uint8_t *anws_deflate_ctx_output_ptr(anws_ctx ctx);

anws_ctx anws_inflate_ctx_new(uint32_t window_bits);
void anws_inflate_ctx_free(anws_ctx ctx);
int64_t anws_inflate_ctx_decompress(anws_ctx ctx, const uint8_t *data,
                                    size_t len, uint64_t max_out);
uint64_t anws_inflate_ctx_output_len(anws_ctx ctx);
const uint8_t *anws_inflate_ctx_output_ptr(anws_ctx ctx);
```

These wrap `deflate.anl`/the zlib bridge directly. Window bits must be 9..15
(`anws_deflate_ctx_new`/`anws_inflate_ctx_new` return 0 otherwise; zlib raw
streams cannot honor an 8-bit window); `level` outside 0..9 maps to the
library default level 3. Compress runs
`Z_SYNC_FLUSH`, then strips the trailing `00 00 ff ff` (RFC 7692 §7.2.3.4);
decompress appends `00 00 ff ff` before `Z_SYNC_FLUSH` inflate. Inputs are
copied into context staging buffers; output stays in the context and is
exposed by pointer/length until the next call/free. A message length above
512 MiB is rejected with `ANWS_RC_INVALID_ARGUMENT` (zlib's `uInt` chunk
limit). `max_out == 0` selects the 64 MiB default; exceeding `max_out` or
invalid compressed data returns `ANWS_RC_DEFLATE` with output length 0.

Context takeover is the default: reuse one context across messages. For
no-context-takeover semantics create a fresh context per message (or use
`anws_pmd_*`).

## permessage-deflate context

```c
anws_pmd anws_pmd_new(bool is_server, bool client_no_context_takeover,
                      bool server_no_context_takeover,
                      uint32_t client_max_window_bits,
                      uint32_t server_max_window_bits, int32_t level);
void anws_pmd_free(anws_pmd pmd);
int64_t anws_pmd_compress(anws_pmd pmd, const uint8_t *data, size_t len);
int64_t anws_pmd_decompress(anws_pmd pmd, const uint8_t *data, size_t len,
                            uint64_t max_out);
uint64_t anws_pmd_output_len(anws_pmd pmd);
const uint8_t *anws_pmd_output_ptr(anws_pmd pmd);
int64_t anws_pmd_extension_header(anws_pmd pmd, uint8_t *out, size_t cap,
                                  size_t *out_len);
```

This mirrors libuvcpp's compression integration and uses RFC 7692 direction
rules: `client_*`/`server_*` describe the two sides; `is_server` selects own vs
peer window bits and no-context flags. Compression uses the own-side window
bits; decompression uses the peer-side window bits. A no-context flag on the
relevant side recreates that direction's zlib stream for each message;
otherwise streams persist across messages. Window bits must be 9..15
(`anws_pmd_new` returns 0 otherwise; negotiation rejects window-bits 8
offers/responses, and a server option of 8 is rounded up to 9 before it is
advertised; raw `anws_deflate_ctx_new`/`anws_inflate_ctx_new` clamp supplied
window bits to 9..15); level outside 0..9 uses the default level 3. Compression strips the sync-flush tail;
decompression appends it and bounds output by `max_out` (0 = 64 MiB).

The output buffer is owned by the context and exposed by
`anws_pmd_output_ptr/len` until the next compress/decompress call or free; the
context returns `ANWS_RC_OK` or an `ANWS_RC_*`/`ANWS_RC_DEFLATE` error (on error
the last output length is 0). `anws_pmd_extension_header` builds the
`Sec-WebSocket-Extensions` value in libuvcpp's order:
`permessage-deflate`, then `; client_no_context_takeover`,
`; server_no_context_takeover` (when flags are set), then
`; client_max_window_bits=N` / `; server_max_window_bits=N` when not 15.

## CSPRNG and handshakes

```c
int64_t anws_random_bytes(uint8_t *out, size_t len);
int64_t anws_client_key_generate(uint8_t *out, size_t cap, size_t *out_len);

typedef int64_t anws_hs;
anws_hs anws_handshake_server(const uint8_t *request, size_t request_len,
                              const anws_server_options *opts);
anws_hs anws_handshake_client_request(const uint8_t *key, size_t key_len,
                                      const anws_client_options *opts);
anws_hs anws_handshake_client_parse(const uint8_t *response, size_t response_len,
                                    const uint8_t *key, size_t key_len,
                                    const anws_client_options *opts);
void anws_hs_free(anws_hs hs);
int64_t anws_hs_ok(anws_hs hs);
int64_t anws_hs_error(anws_hs hs);
int64_t anws_hs_http_status(anws_hs hs);
int64_t anws_hs_deflate(anws_hs hs);
int64_t anws_hs_server_no_context_takeover(anws_hs hs);
int64_t anws_hs_client_no_context_takeover(anws_hs hs);
int64_t anws_hs_server_max_window_bits(anws_hs hs);
int64_t anws_hs_client_max_window_bits(anws_hs hs);
int64_t anws_hs_header_len(anws_hs hs);
int64_t anws_hs_copy(anws_hs hs, uint32_t field, uint8_t *out, size_t cap,
                     size_t *out_len);
```

`anws_random_bytes` fills caller memory from OpenSSL `RAND_bytes`; it returns
0 on success and `ANWS_RC_INVALID_ARGUMENT` on null/oversized input or RNG
failure. `anws_client_key_generate` produces a fresh 24-character Base64
RFC 6455 key (16 random bytes). `anws_handshake_client_request` with
`key == NULL && key_len == 0` also generates a fresh CSPRNG key; pass an
explicit key to reproduce a request.

Options structs use fixed documented offsets (see the header): zero-initialize
and/or use the inline `anws_*_options_default()` helpers. Server options carry
`max_header_bytes`, a comma-separated `subprotocols` preference list,
`enable_deflate`, `no_context_takeover` and optional window bounds. Client
options carry `host`, `target`, optional `origin`, offered subprotocol list,
the permessage-deflate offer flags/window bits, and an optional raw
`extensions` offer list (comma-separated offers) which takes precedence and is
matched by `anws_handshake_client_parse`. The server selects the first
preference that the client offered; a response with more than one extension,
an unoffered parameter, an invalid accept/subprotocol or a non-101 status fails
with `anws_hs_ok() == 0` and an `anws_hs_error()` code. `anws_hs_copy` fields
are `ANWS_HS_FIELD_RESPONSE(0)`, `TARGET(1)`, `ORIGIN(2)`, `KEY(3)`,
`ACCEPT(4)`, `PROTOCOL(5)`, `EXTENSIONS(6)`; `anws_hs_header_len` reports the
HTTP header byte count consumed.

## Connection layer

```c
typedef int64_t anws_conn;
anws_conn anws_conn_new(const anws_conn_options *opts);
void anws_conn_free(anws_conn conn);
int64_t anws_conn_apply_handshake(anws_conn conn, anws_hs hs);
int64_t anws_conn_state(anws_conn conn);          /* 0 open, 1 close_sent, 2 closed, 3 failed */
int64_t anws_conn_feed(anws_conn conn, const uint8_t *data, size_t len,
                       size_t *out_consumed);
int64_t anws_conn_has_event(anws_conn conn);
int64_t anws_conn_poll_event(anws_conn conn, anws_event *out);
uint64_t anws_conn_out_len(anws_conn conn);
int64_t anws_conn_out_read(anws_conn conn, uint8_t *out, size_t cap,
                           size_t *out_len);
int64_t anws_conn_send_text(anws_conn conn, const uint8_t *data, size_t len);
int64_t anws_conn_send_binary(anws_conn conn, const uint8_t *data, size_t len);
int64_t anws_conn_send_ping(anws_conn conn, const uint8_t *data, size_t len);
int64_t anws_conn_send_pong(anws_conn conn, const uint8_t *data, size_t len);
int64_t anws_conn_send_close(anws_conn conn, uint32_t code,
                             const uint8_t *reason, size_t reason_len);
int64_t anws_conn_send_close_ex(anws_conn conn, uint32_t code,
                                const uint8_t *reason, size_t reason_len,
                                uint64_t timeout_ms, uint64_t now_ms);
int64_t anws_conn_tick(anws_conn conn, uint64_t now_ms);
int64_t anws_conn_set_mask_key(anws_conn conn, const uint8_t key[4]);
int64_t anws_conn_pause(anws_conn conn);
int64_t anws_conn_resume(anws_conn conn);
int64_t anws_conn_is_paused(anws_conn conn);
int64_t anws_conn_send_begin(anws_conn conn, uint32_t opcode);
int64_t anws_conn_send_write(anws_conn conn, const uint8_t *data, size_t len,
                             size_t *out_consumed);
int64_t anws_conn_send_end(anws_conn conn);
```

`anws_conn_options` flags are `ANWS_CONN_AUTO_PONG(1)`,
`ANWS_CONN_AUTO_CLOSE(2)`, `ANWS_CONN_ALLOW_NON_MINIMAL(4)`,
`ANWS_CONN_VALIDATE_UTF8(8)`, `ANWS_CONN_PERMESSAGE_DEFLATE(16)`,
`ANWS_CONN_CLIENT_NO_CONTEXT(32)` and `ANWS_CONN_SERVER_NO_CONTEXT(64)`.
`role` is `ANWS_ROLE_SERVER(0)` or `ANWS_ROLE_CLIENT(1)`; `max_frame` /
`max_message` 0 select 16 MiB / 64 MiB; `auto_fragment_size` fragments
outgoing frames; `close_timeout_ms` defaults to 5000. `mask_seed == 0`
(the default) draws each client masking key from OpenSSL `RAND_bytes`
production CSPRNG; a nonzero seed selects a reproducible test PRNG, and
`anws_conn_set_mask_key` injects one explicit 4-byte key for the next client
frame. `anws_conn_apply_handshake` applies negotiated permessage-deflate
parameters (enabled/no-context/window bits); without it, set
`ANWS_CONN_PERMESSAGE_DEFLATE` and the no-context flags in the options.

- `anws_conn_feed` accepts arbitrary chunking, buffers incomplete frames
  internally in a reusable mutable buffer and returns consumed bytes in
  `*out_consumed` (0 when paused). Reassembly, UTF-8 validation across
  fragments/partial frames, ping→pong/close replies and protocol-error state
  transitions match the AnLang connection API.
- Events (`anws_event.kind`): `1 message_start`, `2 fragment`,
  `3 message_complete`, `4 ping`, `5 pong`, `6 close`, `7 error`; `opcode` is
  the RFC opcode, `code` is the close code or `anws_error` code, `flags` bit 0
  FIN and bit 1 compressed. `message_start`/`fragment`/`message_complete`
  carry message payload; `close` carries `reason`; ping/pong carry payload.
  Poll until `anws_conn_has_event() == 0`.
- Outgoing frames accumulate in the connection outbox; read with
  `anws_conn_out_read` using the two-phase copy contract. A too-small buffer
  returns `ANWS_RC_BUFFER_TOO_SMALL` and leaves the outbox intact.
- Streaming send: `anws_conn_send_begin(opcode 1 or 2)`,
  `anws_conn_send_write` (chunks may be arbitrary; emits frames once the
  pending fragment buffer exceeds `auto_fragment_size` or 16384 bytes,
  appending them to the outbox) and `anws_conn_send_end` (final fragment,
  including compressed sync-flush output with the RFC 7692 tail stripped).
  Outbox bytes must be drained between writes; when the outbox reaches
  1 MiB `send_write` returns `ANWS_RC_AGAIN` without consuming the chunk.
  Compression uses the negotiated context; no-context streams create a fresh
  compressor per message.
- `anws_conn_pause` makes `feed` consume 0 bytes; `resume` re-enables it.
  `anws_conn_send_close_ex(..., timeout_ms, now_ms)` records a close deadline
  and `anws_conn_tick(now_ms)` promotes `close_sent(1)` to `closed(2)` and
  returns 1 when the deadline has elapsed.

## Streaming compression chunks

```c
int64_t anws_deflate_ctx_compress_chunk(anws_ctx ctx, const uint8_t *data,
                                        size_t len, bool finish);
int64_t anws_inflate_ctx_decompress_chunk(anws_ctx ctx, const uint8_t *data,
                                          size_t len, uint64_t max_out,
                                          bool finish);
```

These operate on existing `anws_deflate_ctx_*` / `anws_inflate_ctx_*` handles.
`compress_chunk(..., finish=false)` runs `Z_NO_FLUSH`; `finish=true` runs
`Z_SYNC_FLUSH` and strips the trailing `00 00 ff ff`. `decompress_chunk`
inflates one compressed fragment incrementally; `finish=true` appends the
RFC 7692 tail, and `max_out` bounds this call's output (0 = 64 MiB default).
Returns `ANWS_RC_OK`, `ANWS_RC_DEFLATE` on zlib error/max_out, or
`ANWS_RC_INVALID_ARGUMENT`. The connection layer uses the same streaming
inflate path per compressed fragment.

## Streaming / libuvcpp adapter notes

A libuvcpp `uvcpp_ws_parser` replacement maps as follows:

- **Parser setup:** `anws_parser_new(max_frame_size)` for server role, or
  `anws_parser_new_ex(max_frame_size, ANWS_ROLE_CLIENT, flags)` for the server
  parser; OR flags with `ANWS_PARSER_ALLOW_RSV1` when permessage-deflate is
  negotiated and `ANWS_PARSER_ALLOW_NON_MINIMAL` only for lenient tests.
  Note the anwebsocket parser enforces RFC 6455 mask direction, while the
  current libuvcpp parser accepts either mask bit; use the role matching the
  endpoint.
- **Feed:** loop `anws_parser_execute(parser, data + off, len - off, &used)`;
  advance `off += used` on `ANWS_FRAME_READY`; on each ready frame call
  `anws_parser_take_result(parser)`, read accessors, and `anws_result_free()`.
  `ANWS_NEED_MORE` ends the feed; `ANWS_ERROR` maps to the caller's error
  callback using `anws_parser_error()` / `anws_error_name()`. Call reset (or
  free/new) to recover. Lower-overhead alternative: `anws_ctx_feed(ctx, data,
  len, NULL)` once per receive buffer, then loop `anws_ctx_step(ctx, &info,
  &used)` reading `info.payload`/`info.payload_len` until `ANWS_NEED_MORE`
  (the payload pointer is valid until the next feed/step on the context).
- **Build:** `anws_frame_wire_size` + `anws_build_frame`, passing
  `mask_key == NULL` for server frames and a 4-byte key for client frames.
- **Masking:** `anws_mask_inplace(data, len, key, offset)` works directly on
  the caller's receive/fragment buffer with the same offset semantics as
  `uvcpp_ws_parser::mask_inplace`.
- **UTF-8:** `anws_utf8_validate` / `_ex` for complete message payloads (the
  parser does not reassemble fragmented messages or validate text UTF-8).
- **Compression:** `anws_pmd_new` with negotiated role/no-context/window-bits
  parameters provides `compress`/`decompress` and `extension_header`; feed
  complete messages only (RSV1 appears on the first frame). For contexts
  without role parameters use `anws_deflate_ctx_*` / `anws_inflate_ctx_*`.
- **Close:** `anws_close_parse` / `anws_close_build` cover close payload
  code/reason validation and construction; `encode_close_payload` semantics are
  preserved.

The C ABI now also exposes handshake parsing/generation and the connection
state machine (`anws_conn_*`); the frame-level APIs above remain available for
hosts that want to drive framing directly with their own reassembly or event
policy.

## Threading and runtime isolation

Like the anhttp1/anjson C ABIs, each handle (`anws_parser`, `anws_pctx`,
`anws_utf8_ctx`, `anws_result`, `anws_hs`, `anws_conn`, zlib/PMD contexts) is an independent
single-threaded object, but the underlying AnLang runtime uses process-global
allocation state without a lock. Concurrent calls from multiple threads must be synchronized
externally with a mutex, or each thread must run an isolated runtime (for
example load the shared library into a fresh namespace with
`dlmopen(LM_ID_NEWLM, "libanwebsocket.so", RTLD_NOW | RTLD_LOCAL)`, or use
separate copies of the `.so` in separate namespaces). The C ABI layer has no
mutable global state beyond the AnLang runtime and does not guard it. Do not
share a parser, result, zlib or PMD handle across threads. Runtime isolation
via `dlmopen` is documented but not exercised by the test suite; verify it in
the target process.

## Tests

- `tests/capi_smoke.py` (ctypes): parser roles/flags, all opcodes, fragmentation
  frames, 7/16/64-bit lengths, masking, RSV/opcode/control/non-minimal/64-bit
  MSB/max-frame errors, byte-wise and every-single-cut split feeding,
  multiple-frame consumed loops, buffer-too-small/size-query semantics, close
  payloads, frame-builder byte equality with `wslib.frame` and the CLI
  encoding path, an unaligned output/payload/key-pointer build matrix, mask
  vectors, UTF-8 vectors, raw deflate/inflate and PMD roundtrips with context
  takeover/no-context, external Python zlib decode, corrupt-input/max-out
  errors and 181 ported Autobahn/vector cases.
- Reusable context coverage: `anws_ctx_*` invalid handles/config, byte-wise
  partial feeds, multi-frame drain/consumed accounting, every-cut split
  invariance, 16/64-bit lengths, empty payload NULL pointer, roles/flags,
  sticky errors, header-time `max_frame_size` error without payload, reset,
  payload copy/mask-key/info snapshots; `anws_utf8_ctx_*` over all UTF-8
  vectors, bad-offset reporting, scratch reuse across sizes and SIMD-boundary
  cases.
- Connection-layer coverage: CSPRNG bytes/keys, generated and explicit client
  keys, server/client handshake parsing and generation (subprotocol preference,
  multiple permessage-deflate offers, explicit raw offer lists with zeroed
  generic options, response parameter/window validation, 101/405 errors),
  connection events/outbox two-phase reads, auto ping/pong/close, protocol
  errors, streaming send with fragmentation and `ANWS_RC_AGAIN` backpressure,
  pause/resume, close deadline tick, injected mask keys, context
  takeover/no-takeover compressed streaming echo, cumulative inflate limit and
  incremental compressed fragment events before the final frame.
- `tests/capi_c_smoke.c`: C11 header/ABI compile and smoke test for the
  one-shot, reusable context, handshake, connection and streaming APIs (145
  checks).
- Both suites pass: `capi_smoke: 953 passed, 0 failed`;
  `capi_c_smoke: 145 checks PASS`. Valgrind memcheck
  (`--leak-check=no --error-exitcode=99`) on `build/logic_test` and
  `build/capi_c_smoke` reports no invalid reads/writes (an `anws_close_parse`
  use-after-free found this way was fixed).
- Extra connection/streaming/security coverage in `tests/conn_extra_test.py`
  (61 checks): compressed streaming takeover/no-context at 112 KiB with
  incremental fragments, streaming compressed bomb rejected by `max_message`,
  two messages in one feed, interleaved ping during fragmented message,
  invalid UTF-8 across fragments, multi-offer window-bit fallback, window-bit
  8 policy, CSPRNG mask-key variation and deferred outbox size/too-small
  preservation; direct-path inline-arena reuse with queued events detached,
  direct frame + partial-tail fallback, direct ping/pong/close and close_sent
  close replies, direct invalid-UTF-8/close errors, 150 KiB streamed roundtrip
  across the 64 KiB in-place pending compaction threshold, and no-context pmd
  independent multi-message decode/echo.
- Real loopback transport coverage in `tests/e2e_transport.py` (16 checks):
  both ends of the C ABI connection layer driven over real `127.0.0.1` TCP
  sockets and over TLS (Python `ssl` around the same sockets), including
  Upgrade handshake, permessage-deflate large compressed echo, 40 KiB
  streaming binary echo, ping/pong and close handshake. The library remains
  sans-IO; the test supplies only the transport and socket pump.
- Upstream Autobahn runner status: the PyPI `autobahntestsuite` 25.10.1
  source was downloaded and inspected, but it is Python 2.7-only (`except
  Exception, e` fails under Python 3.12), no Python 2 interpreter is present,
  and the local `docker` shim does not implement `run`/`version`; the runner
  was therefore not executed. Compliance evidence remains the full wire-level
  Autobahn port and compression matrices described in
  [docs/COMPLIANCE.md](COMPLIANCE.md).

## Microbenchmark (not an HttpArena result)

`make bench-capi` builds `tests/bench/bench_capi.cpp` and runs
`tests/bench/bench_capi.py`. It compares:

- `anws` one-shot C ABI calls (`anws_parser_execute` + result handle,
  `anws_utf8_validate`, `anws_build_frame`, `anws_mask_inplace`,
  `anws_pmd_*`), including documented copies/result allocation where used;
- `anws_ctx` reusable parser/UTF-8 context lanes (`anws_ctx_feed` +
  `anws_ctx_step` with `anws_frame_info`; `anws_utf8_ctx_validate`), one input
  copy per feed into context scratch and no per-frame allocation; build uses
  the allocation-free `anws_build_frame` fast path;
- `uvcpp`: libuvcpp's `src/web/uvcpp_ws_parser.cpp` compiled into the harness
  (read-only reference) for mask/parse/build;
- `uws`: uWebSockets `protocol::isValidUtf8` from the read-only reference
  checkout for UTF-8;
- `zlib`: direct zlib raw deflate/inflate with persistent contexts at the same
  level 3 / memLevel 4 settings as the bridge for 4 KiB message roundtrips.

Workloads reuse the repository message shapes (`mask_unmask_1k/64k`,
64-frame `frame_parse_small`, masked 256-byte `frame_build_256`,
`text_utf8_1k/64k`, 4 KiB `permessage_deflate_4k`). The full-feature lanes add
server/client handshake parse+generate, connection-layer text echo (1 KiB/64
KiB), fragmented 64 KiB reassembly, auto ping/pong, close handshake, compressed
connection echo with context takeover vs no-takeover, and streaming send
(4 KiB chunks) vs one-shot 64 KiB send, each compared with a matching
frame-layer or alternate-mode lane in the same harness. The reported run used
`PASSES=3 ROUNDS=9` (27 samples per lane, alternating order), `taskset -c 0`,
median/min ns per operation; host load average was `11.00 10.82 10.27` at
start and `10.42 10.69 10.27` at end (`powersave` governor, pinned core 0;
concurrent host load inflates absolute wall times, so same-run ratios and Ir
are the primary signals; raw samples and environment/hash metadata are in
`results/bench-capi-raw.json`, `results/bench-capi-raw.csv` and
`results/bench-capi-env.txt`). Ir is collected with Callgrind
`--collect-atstart=no --toggle-collect=<measured helper>` and `LD_BIND_NOW=1`
(parse: one 64-frame block divided by 64; deflate/connection-pmd: 10 calls
divided by 10 and handshake: 5000 calls divided by 5000 to exclude one-time
lazy zlib/OpenSSL/AnLang initialization). `make bench-capi` reports the same
columns plus median/min and per-workload target verdicts.

### Historical baseline (before reusable context/fast paths)

The previous `make bench-capi` table (one-shot lanes, 9 alternating rounds,
median ns/op, Callgrind Ir/op without `LD_BIND_NOW` and with cold lazy
PLT/context setup) is retained for comparison:

| workload | unit | anws ns/op | ref ns/op | ref/anws | anws Ir/op | ref Ir/op | ref |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| mask_unmask_1k | bytes | 59.73 | 471.17 | 7.89x | 1137 | 2530 | uvcpp |
| mask_unmask_64k | bytes | 2965.09 | 30213.62 | 10.19x | 19281 | 155746 | uvcpp |
| frame_parse_small | frames | 119.60 | 71.68 | 0.60x | 1493 | 726 | uvcpp |
| frame_build_256 | frames | 134.71 | 115.14 | 0.85x | 7153 | 993 | uvcpp |
| text_utf8_1k | bytes | 82.10 | 56.66 | 0.69x | 4927 | 672 | uws |
| text_utf8_64k | bytes | 3286.28 | 3344.17 | 1.02x | 77934 | 40992 | uws |
| permessage_deflate_4k | messages | 8170.05 | 7647.62 | 0.94x | 96750 | 70353 | zlib |

### Result (3 passes x 9 rounds, 27 samples/lane, core 0)

| workload | unit | old/anws median/min ns | new median/min ns | ref median/min ns | old ref/anws | new ref/new | new Ir | ref Ir | ref |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| mask_unmask_1k | bytes | 63.11 / 48.22 | - | 539.67 / 489.70 | 8.55x | 8.55x | 411 | 2530 | uvcpp |
| mask_unmask_64k | bytes | 3925.76 / 2823.61 | - | 33880.64 / 29779.54 | 8.63x | 8.63x | 18555 | 155746 | uvcpp |
| frame_parse_small | frames | 130.34 / 122.05 | 32.32 / 29.79 | 77.41 / 72.36 | 0.59x | 2.40x | 341 | 713 | uvcpp |
| frame_build_256 | frames | - | 22.28 / 19.97 | 124.01 / 115.93 | - | 5.57x | 265 | 993 | uvcpp |
| text_utf8_1k | bytes | 22.42 / 20.10 | 28.01 / 21.06 | 69.21 / 62.55 | 3.09x | 2.47x | 288 | 672 | uws |
| text_utf8_64k | bytes | 1442.84 / 1267.80 | 1445.07 / 1257.79 | 3239.38 / 2773.25 | 2.25x | 2.24x | 7848 | 40992 | uws |
| permessage_deflate_4k | messages | 8892.89 / 8186.55 | - | 8791.80 / 8069.50 | 0.99x | 0.99x | 46015 | 43923 | zlib |
| handshake_server | handshakes | - | 4409.81 / 4149.25 | - | - | - | 27813 | - | - |
| handshake_client | handshakes | - | 5816.27 / 5291.80 | - | - | - | 34895 | - | - |
| conn_echo_1k | messages | - | 179.04 / 165.92 | 249.81 / 227.31 | - | 1.40x | 1633 | 3216 | frame |
| conn_echo_64k | messages | - | 7406.81 / 6213.54 | 11156.91 / 10328.51 | - | 1.51x | 33587 | 161945 | frame |
| conn_fragment_64k | messages | - | 10521.49 / 9266.10 | 14488.79 / 13074.91 | - | 1.38x | 88536 | 200053 | frame |
| conn_ping_pong | messages | - | 72.74 / 66.82 | 134.78 / 121.08 | - | 1.85x | 859 | 2124 | frame |
| conn_close | handshakes | - | 174.66 / 142.78 | 315.24 / 280.88 | - | 1.80x | 1772 | 4012 | frame |
| conn_pmd_takeover_4k | messages | - | 20780.42 / 17114.65 | 18344.04 / 16006.33 | - | 0.88x | 96690 | 154364 | noctx |
| conn_pmd_noctx_4k | messages | - | 18090.85 / 16064.50 | 18362.94 / 17145.76 | - | 1.02x | 154364 | 96690 | takeover |
| stream_send_64k | messages | - | 8408.97 / 7849.64 | 8142.83 / 7655.43 | - | 0.97x | 129556 | 142756 | oneshot |

Raw output is kept in `results/bench-capi-final.txt`, with 27-sample raw data
in `results/bench-capi-raw.json` / `results/bench-capi-raw.csv` and
environment/CPU/build hashes in `results/bench-capi-env.txt` (host load
`11.00 10.82 10.27` -> `10.42 10.69 10.27`, `powersave` governor, pinned core
0; the concurrent load inflates absolute wall times compared with the earlier
quieter report, so same-run reference ratios and Callgrind Ir are the primary
signals). Ratios are `ref / new` (below 1x means the new lane is slower).
Frame lanes vs references: `frame_parse_small` 2.40x (Ir 341 vs 713 = 2.09x),
`frame_build_256` 5.57x (Ir 265 vs 993 = 3.75x), `text_utf8_1k` 2.47x
(Ir 288 vs 672 = 2.33x), `text_utf8_64k` 2.24x (Ir 7848 vs 40992 = 5.22x),
mask 8.55x/8.63x, `permessage_deflate_4k` 0.99x wall (Ir 46015 vs 43923,
+4.8% vs direct zlib; zlib's DEFLATE+INFLATE core is ~95% of the Ir, at the
zlib floor). All frame-lane targets are met.

Handshake lanes have no standalone uWS/libuvcpp handshake reference (both
reference stacks integrate handshake parsing into their HTTP parser), so they
are reported as absolute latency and Ir only: server parse+response generate
4.41 us median / 27,813 Ir, client request generate+response parse 5.82 us /
34,895 Ir. No cross-stack ratio is claimed.

Connection-layer changes in this round (direct one-pass frame pump, fused
chunked copy/unmask via `bytes.xor_pattern_unchecked` with a scratch pattern
in the core arena, inline payload arena, ASCII fast-path UTF-8 checks, batched
event records with inlined tail capacity, raw C-ABI event polling, packed
outbox descriptor, chunked copy paths, in-place streaming pending compaction,
direct control/close processing and reset-based no-context zlib stream reuse)
reduce Ir per operation vs the previous round: `conn_echo_1k` 3345 -> 1633
(2.05x lower), `conn_echo_64k` 146,129 -> 33,587 (4.35x), `conn_fragment_64k`
173,932 -> 88,536 (1.96x), `conn_ping_pong` 1298 -> 859 (1.51x), `conn_close`
2013 -> 1772 (1.14x), `stream_send_64k` 186,944 -> 129,556 (1.44x), takeover
103,163 -> 96,690 (1.07x) and no-context 178,572 -> 154,364 (1.16x). Same-run
wall ratios vs references are 1.40x/1.51x/1.38x/1.85x/1.80x for
echo1k/echo64/fragment/ping/close, 0.88x/1.02x for takeover/no-context
(alternate-mode references are reciprocal by construction) and 0.97x for
streaming vs one-shot.

**The requested >=2x connection-lane wall multiple was not reached** for
echo/fragment/ping/close. Those lanes require an owned unmasked payload copy
plus the caller outbox copy, and the frame references perform the same copies;
the connection work reduces to per-event/parser/allocator overhead. Ir ratios
reach 2x for echo64/fragment/ping/close (echo1k 1.97x), but wall ratios remain
1.38x-1.85x. Fusing copy+XOR into one vector pass would remove one memory pass,
but AnLang's raw-pointer contract forbids `noalias`, so user loops lower to
scalar word loops; the vectorized primitives `bytes.copy_from_str_unchecked`
and `bytes.xor_pattern_unchecked` act on one buffer at a time (two passes).
Compressed lanes are zlib-bound: the lane 6 one-roundtrip floor is 46,015 Ir,
so two roundtrips floor at 92,030 Ir; takeover is 96,690 Ir (1.05x floor) and
no-context 154,364 Ir because no-context deflate/inflate must reset stream
state (hash-table reset) per message and independently recompress each
message; both wall modes are ~18-21 us, near 2x the lane 6 8.89 us floor.
`stream_send_64k` performs the same three 64 KiB copies as one-shot send and
now has lower Ir (129,556 vs 142,756) with comparable wall (0.97x); a
streaming message cannot be 2x faster than one-shot send through the same
copy path. These are reported as honest misses/gaps rather than parity
claims. Raw samples, environment/CPU/hash metadata and test output are kept
in `results/`.

The build/UTF-8/payload paths use the documented `bytes` handle layout to
construct zero-copy string views over caller memory; no compiler/stdlib/
read-only reference sources were modified. These are C-to-library
microbenchmarks, not HttpArena or full libuvcpp end-to-end results; no
libuvcpp/HttpArena integration was modified or run.

## Limitations and not verified

- Only Linux ELF x86-64 is built; Windows/macOS/arm64 depend on the toolchain.
- The C ABI is sans-IO: it provides handshakes, the connection state machine
  and transport-agnostic feed/drain, but no sockets, TCP/TLS, HTTP server or
  event loop; `tests/e2e_transport.py` drives it over real Python sockets/TLS
  loopback. Connection feature lanes retain higher cost than raw frame
  parse/build for the API-required copies and events; measured ratios are
  reported above.
- `anws_parser_execute` copies the remaining call bytes into the parser
  staging handle and `anws_result` owns a payload copy; results never alias
  caller memory. The reusable `anws_ctx_feed` copies the input once per feed
  into the context pending buffer, and `anws_ctx_step` copies/unmasks the
  payload into the context payload buffer; the payload pointer aliases
  context-owned memory until the next feed/step/reset/free.
- `anws_utf8_validate`/`_ex` and `anws_utf8_ctx_*` are zero-copy over the
  caller buffer (no input copy and no allocation in steady state);
  `anws_build_frame` is allocation-free and writes directly to `out`;
  `anws_mask_inplace` is zero-copy but uses raw-pointer 8-byte word XOR rather
  than the bytes-handle AVX2 helper.
- Compression messages are limited to 512 MiB per call (zlib `uInt` boundary);
  inflate output is bounded by `max_out` (64 MiB default); window bits 8 is
  rejected by PMD/negotiation (server option 8 is rounded up to 9; direct
  connection numeric options map 8 to 9; raw zlib context constructors clamp
  to 9..15). Compression output pointers are valid only until the next context
  call/free.
- Arbitrary positive handles are not validated; corrupted/freed handles and
  mismatched pointer/length arguments are undefined behavior.
- Multi-threaded runtime isolation (`dlmopen`/separate `.so` namespaces) is
  documented but not covered by tests; all C ABI tests run single-threaded.
- Zero-copy views and the deflate input mirror rely on the documented AnLang
  `bytes` handle header layout `{data, len, cap}` (24 bytes); `ffi-check` and
  the C ABI test suites cover the pinned toolchain, but a layout change would
  require updating `src/capi.anl`.
- The libuvcpp/uWS/zlib reference microbenchmark is not a replacement for an
  end-to-end libuvcpp/HttpArena measurement; those were not run here.
