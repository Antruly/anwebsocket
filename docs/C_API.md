# anwebsocket C ABI

anwebsocket ships a C ABI shared library (`build/libanwebsocket.so`) for C,
C++, Python and other runtimes that need RFC 6455 frame parsing/building,
masking, UTF-8 validation, close payload helpers and RFC 7692
permessage-deflate message compression without embedding the AnLang
toolchain. The wrapper lives in [`src/capi.anl`](../src/capi.anl)
(`(module anwebsocket.capi)`); public declarations are in
[`include/anwebsocket.h`](../include/anwebsocket.h). All 62 exported symbols
use the `anws_` prefix.

Scope: Linux ELF x86-64 (System V ABI), 64-bit `size_t`/`uint64_t`. The parser
and reusable parser context use the same `parse_frame` validation as the
AnLang API; frame building writes the RFC 6455 header directly into the caller
buffer and copies/masks the payload without temporary allocations (`bytes` view
helpers, cross-checked byte-for-byte against `wslib.frame` and the CLI
encoder); UTF-8 validation runs `utf8val`'s strict SIMD validator over a
zero-copy view of the caller buffer; close-payload and compression helpers wrap
`parse_close_payload`/`encode_close_payload` and `deflate.anl`/the bridge. The
layer adds opaque handles, caller-buffer copies where documented and error
names. It performs no socket, TCP, event-loop or server work.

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
hidden; `nm -D --defined-only build/libanwebsocket.so` lists only the 62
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
- C input buffers are never retained after a call returns; the caller may
  immediately reuse or free them. Output bytes are copied into caller buffers
  except for the explicit pointer accessors above.
- Arbitrary positive integer handles are not validated; passing a non-handle,
  corrupted handle or freed handle is undefined behavior. Pointer arguments
  must be valid for the lengths passed.

### Caller-buffer copy contract

`anws_result_payload_copy`, `anws_close_parse` (reason),
`anws_close_build`, `anws_error_name` and `anws_pmd_extension_header` use the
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

These wrap `deflate.anl`/the zlib bridge directly. Deflate window bits are
clamped by the bridge to 9..15 (window bits 8 negotiates but is effectively
9); `level` outside 0..9 maps to the library default level 3. Compress runs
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
otherwise streams persist across messages. Window bits must be 8..15
(`anws_pmd_new` returns 0 otherwise; 8 is clamped to 9 by zlib); level outside
0..9 uses the default level 3. Compression strips the sync-flush tail;
decompression appends it and bounds output by `max_out` (0 = 64 MiB).

The output buffer is owned by the context and exposed by
`anws_pmd_output_ptr/len` until the next compress/decompress call or free; the
context returns `ANWS_RC_OK` or an `ANWS_RC_*`/`ANWS_RC_DEFLATE` error (on error
the last output length is 0). `anws_pmd_extension_header` builds the
`Sec-WebSocket-Extensions` value in libuvcpp's order:
`permessage-deflate`, then `; client_no_context_takeover`,
`; server_no_context_takeover` (when flags are set), then
`; client_max_window_bits=N` / `; server_max_window_bits=N` when not 15.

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

The C ABI intentionally does not expose handshake parsing/generation or the
AnLang connection state machine (`conn.anl`); it is the frame-level surface a
parser replacement needs.

## Threading and runtime isolation

Like the anhttp1/anjson C ABIs, each handle (`anws_parser`, `anws_pctx`,
`anws_utf8_ctx`, `anws_result`, zlib/PMD contexts) is an independent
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
- `tests/capi_c_smoke.c`: C11 header/ABI compile and smoke test for the
  one-shot and reusable context APIs (101 checks).
- Both suites pass: `capi_smoke: 736 passed, 0 failed`;
  `capi_c_smoke: 101 checks PASS`.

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
`text_utf8_1k/64k`, 4 KiB `permessage_deflate_4k`). The reported run used
`PASSES=3 ROUNDS=9` (27 samples per lane, alternating order), `taskset -c 0`,
median/min ns per operation; host load average was `5.94 5.33 5.30` at start
and `6.43 5.52 5.37` at end. Ir is collected with Callgrind
`--collect-atstart=no --toggle-collect=<measured helper>` and `LD_BIND_NOW=1`
(parse: one 64-frame block divided by 64; deflate: 10 calls divided by 10 to
exclude one-time lazy zlib child-context setup). `make bench-capi` reports the
same columns plus median/min and per-workload target verdicts.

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

| workload | unit | old C ABI median/min ns | new C ABI median/min ns | ref median/min ns | old ref/anws | new ref/new | old Ir | new Ir | ref Ir | ref |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| mask_unmask_1k | bytes | 61.38 / 50.61 | - | 457.63 / 363.60 | 7.46x | 7.46x | 411 | 411 | 2530 | uvcpp |
| mask_unmask_64k | bytes | 2722.32 / 2137.83 | - | 28168.31 / 22494.86 | 10.35x | 10.35x | 18555 | 18555 | 155746 | uvcpp |
| frame_parse_small | frames | 114.20 / 101.18 | 28.36 / 25.03 | 65.72 / 59.37 | 0.58x | 2.32x | 1384 | 334 | 713 | uvcpp |
| frame_build_256 | frames | - | 19.36 / 17.11 | 110.72 / 99.26 | - | 5.72x | - | 265 | 993 | uvcpp |
| text_utf8_1k | bytes | 18.51 / 15.84 | 19.32 / 18.01 | 67.80 / 59.21 | 3.66x | 3.51x | 256 | 272 | 672 | uws |
| text_utf8_64k | bytes | 1234.00 / 1089.89 | 1230.50 / 1107.27 | 2654.63 / 2314.94 | 2.15x | 2.16x | 7816 | 7832 | 40992 | uws |
| permessage_deflate_4k | messages | 7875.47 / 6865.32 | - | 7632.19 / 7123.61 | 0.97x | 0.97x | 46010 | 46010 | 43923 | zlib |

Ratios are `ref / anws` (values below 1x mean the C ABI lane is slower).
Target verdicts for the reusable/fast lanes: `frame_parse_small` 2.32x
(>=2.0x PASS, Ir 334 vs 713 = 2.13x), `frame_build_256` 5.72x (>=2.0x PASS,
Ir 265 vs 993 = 3.75x), `text_utf8_1k` 3.51x (>=2.0x PASS, Ir 272 vs 672 =
2.47x), `text_utf8_64k` 2.16x (>=1.0x PASS, Ir 7832 vs 40992 = 5.23x), mask
7.46x/10.35x (PASS, unchanged). `permessage_deflate_4k` is 0.97x wall time
and 46010 vs 43923 Ir (+4.75% vs direct zlib): zlib's DEFLATE+INFLATE core is
95.5% of the Ir count, so even a zero-cost wrapper caps at ~1.05x relative to
the same zlib settings; reaching 2x would require changing zlib or the
workload. The C ABI avoids staging copies for deflate input via a stack
`{data,len,cap}` view and direct output capacity reuse; inflate still copies
the compressed message once to append the RFC 7692 `00 00 ff ff` tail.

The build/UTF-8/payload paths use the documented `bytes` handle layout to
construct zero-copy string views over caller memory; no C bridge functions
were added or changed, and no compiler/stdlib/read-only reference sources were
modified. These are C-to-library microbenchmarks, not HttpArena or full
libuvcpp end-to-end results; no libuvcpp/HttpArena integration was modified or
run.

## Limitations and not verified

- Only Linux ELF x86-64 is built; Windows/macOS/arm64 depend on the toolchain.
- The C ABI is frame-level: no handshake, connection state machine, message
  reassembly, UTF-8 text-frame policy or auto ping/pong/close replies. Callers
  combine parser results with the UTF-8/close/build/mask helpers.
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
  inflate output is bounded by `max_out` (64 MiB default) and window bits 8 is
  clamped to 9. Compression output pointers are valid only until the next
  context call/free.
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
