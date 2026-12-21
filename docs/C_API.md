# anwebsocket C ABI

anwebsocket ships a C ABI shared library (`build/libanwebsocket.so`) for C,
C++, Python and other runtimes that need RFC 6455 frame parsing/building,
masking, UTF-8 validation, close payload helpers and RFC 7692
permessage-deflate message compression without embedding the AnLang
toolchain. The wrapper lives in [`src/capi.anl`](../src/capi.anl)
(`(module anwebsocket.capi)`); public declarations are in
[`include/anwebsocket.h`](../include/anwebsocket.h). All 46 exported symbols
use the `anws_` prefix.

Scope: Linux ELF x86-64 (System V ABI), 64-bit `size_t`/`uint64_t`. The parser
uses the same `parse_frame`, `append_frame_string`, `mask_inplace_raw`,
`utf8val`, close-payload and `deflate.anl`/bridge paths as the AnLang API; this
layer adds opaque handles, input copies, caller-buffer copies and error names.
It performs no socket, TCP, event-loop or server work.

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
hidden; `nm -D --defined-only build/libanwebsocket.so` lists only the 46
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
`ANWS_RC_BUFFER_TOO_SMALL`. For RSV1=0 and matching opcode/fin the output is
byte-identical to `conn_encode_frame`/`encode_frame` (covered by tests against
the CLI frame output, including masked client frames).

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
sequence). The C ABI copies the input into an AnLang `bytes` handle before
validation; there is no raw-pointer string view primitive in the current
AnLang runtime, so this call includes one input copy.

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
  free/new) to recover.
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

Like the anhttp1/anjson C ABIs, each handle is an independent single-threaded
object, but the underlying AnLang runtime uses process-global allocation state
without a lock. Concurrent calls from multiple threads must be synchronized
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
  encoding path, mask vectors, UTF-8 vectors, raw deflate/inflate and PMD
  roundtrips with context takeover/no-context, external Python zlib decode,
  corrupt-input/max-out errors and 181 ported Autobahn/vector cases.
- `tests/capi_c_smoke.c`: C11 header/ABI compile and smoke test (65 checks).
- Both suites pass: `capi_smoke: 559 passed, 0 failed`;
  `capi_c_smoke: 65 checks PASS`.

## Microbenchmark (not an HttpArena result)

`make bench-capi` builds `tests/bench/bench_capi.cpp` and runs
`tests/bench/bench_capi.py`. It compares:

- `anws` C ABI calls, including the documented input copies and handle
  allocation/free;
- `uvcpp`: libuvcpp's `src/web/uvcpp_ws_parser.cpp` compiled into the harness
  (read-only reference) for mask/parse/build;
- `uws`: uWebSockets `protocol::isValidUtf8` from the read-only reference
  checkout for UTF-8;
- `zlib`: direct zlib raw deflate/inflate with persistent contexts at the same
  level 3 / memLevel 4 settings as the bridge for 4 KiB message roundtrips.

The workloads reuse the repository message shapes (`mask_unmask_1k/64k`,
64-frame `frame_parse_small`, masked 256-byte `frame_build_256`,
`text_utf8_1k/64k`, 4 KiB `permessage_deflate_4k`). Nine alternating rounds
pinned to core 0, median ns/op; host load and frequency vary, so ratios and
Callgrind Ir/op are the stable comparisons. Ir is collected with
`--collect-atstart=no --toggle-collect=<measured helper>` (parse: one 64-frame
block divided by 64).

| workload | unit | anws ns/op | ref ns/op | ref/anws | anws Ir/op | ref Ir/op | ref |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| mask_unmask_1k | bytes | 59.73 | 471.17 | 7.89x | 1137 | 2530 | uvcpp |
| mask_unmask_64k | bytes | 2965.09 | 30213.62 | 10.19x | 19281 | 155746 | uvcpp |
| frame_parse_small | frames | 119.60 | 71.68 | 0.60x | 1493 | 726 | uvcpp |
| frame_build_256 | frames | 134.71 | 115.14 | 0.85x | 7153 | 993 | uvcpp |
| text_utf8_1k | bytes | 82.10 | 56.66 | 0.69x | 4927 | 672 | uws |
| text_utf8_64k | bytes | 3286.28 | 3344.17 | 1.02x | 77934 | 40992 | uws |
| permessage_deflate_4k | messages | 8170.05 | 7647.62 | 0.94x | 96750 | 70353 | zlib |

Ratios are `ref / anws` (values below 1x mean the C ABI lane is slower).
Interpretation:

- Masking is 8–10x faster than libuvcpp's per-byte scalar loop because the C
  ABI uses the word-XOR raw-pointer path; it is still slower than the
  bytes-handle AVX2 path used by the AnLang API (an extra alias-free SIMD
  primitive for raw pointers is a missing compiler feature).
- Frame parse and build pay the C ABI input copy plus result handle
  allocation/free; mask/parse/build Ir includes those copies. Parse is ~2x
  slower and build ~15% slower in Ir per frame; the underlying AnLang
  `parse_frame`/`encode_frame` remains the same fast path.
- UTF-8 pays one input copy (no raw-pointer string view in the compiler);
  `text_utf8_64k` ns is close to uWS despite ~2x Ir.
- Deflate C ABI overhead is ~10–15% over direct zlib with the same settings;
  its Ir includes the staging-buffer copies and PMD handle dispatch.

These are C-to-library microbenchmarks, not HttpArena or full libuvcpp
end-to-end results; no libuvcpp/HttpArena integration was modified or run.

## Limitations and not verified

- Only Linux ELF x86-64 is built; Windows/macOS/arm64 depend on the toolchain.
- The C ABI is frame-level: no handshake, connection state machine, message
  reassembly, UTF-8 text-frame policy or auto ping/pong/close replies. Callers
  combine parser results with the UTF-8/close/build/mask helpers.
- `anws_parser_execute` copies consumed bytes into the parser staging handle
  and `anws_result` owns a payload copy; results never alias caller memory.
  Per-call input copies are the main C ABI overhead versus the zero-copy
  AnLang API.
- `anws_utf8_validate` copies its input before validation; `anws_mask_inplace`
  is zero-copy but uses raw-pointer 8-byte word XOR rather than the bytes-handle
  AVX2 helper.
- Compression messages are limited to 512 MiB per call (zlib `uInt` boundary);
  inflate output is bounded by `max_out` (64 MiB default) and window bits 8 is
  clamped to 9. Compression output pointers are valid only until the next
  context call/free.
- Arbitrary positive handles are not validated; corrupted/freed handles and
  mismatched pointer/length arguments are undefined behavior.
- Multi-threaded runtime isolation (`dlmopen`/separate `.so` namespaces) is
  documented but not covered by tests; all C ABI tests run single-threaded.
- The libuvcpp/uWS/zlib reference microbenchmark is not a replacement for an
  end-to-end libuvcpp/HttpArena measurement; those were not run here.
