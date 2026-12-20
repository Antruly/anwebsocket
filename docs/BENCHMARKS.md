# anwebsocket Benchmark Report

## Environment and compiler flags

- Machine: Intel(R) Core(TM) Ultra 5 125H (Linux 6.14.0-37-generic, x86_64)
- clang / clang++: Ubuntu clang 18.1.3 (1ubuntu1)
- AnLang toolchain: `/home/zwy/projects/wsrpc-refs/toolchain/anlangc`
  (`anlangc 0.1.0`) with stdlib `/home/zwy/projects/wsrpc-refs/toolchain/std`
- Runtime archive: `/home/zwy/projects/AnLangCode/build/libanlangrt.a`
  (probed by `scripts/build_anl.sh`)
- OpenSSL `libcrypto.so.3` and zlib 1.3 (system)
- Python 3.14.9, Valgrind 3.22.0 / callgrind

Binary compilation parameters (`make build-bench`):

| Binary | Source | Flags |
| --- | --- | --- |
| `build/bench_uws` | `tests/bench/bench_uws.cpp` + uWebSockets `src/WebSocketProtocol.h` (unmodified, read-only reference) | `clang++ -O3 -march=native -std=c++17 -lz`; `tests/bench/libusockets.h` supplies only `LIBUS_RECV_BUFFER_LENGTH` |
| `build/bench_anwebsocket` | `tests/bench/bench_anwebsocket.anl` | `anlangc --cpu native ffi-emit-llvm` + `clang -O3 -march=native` (via `scripts/build_anl.sh`) |
| `build/bench_anwebsocket_baseline` | same | same, `--cpu baseline`, `clang -O3` (no `-march`) |

Both AnLang binaries include the FFI bridge (`ffi/anwebsocket_bridge.c`,
compiled with `clang -O3`) and link `libcrypto`, `zlib`, `libdl`, `libm` and the
AnLang runtime archive.

## Workloads and harness rules

All workloads are protocol-layer equivalents of the HttpArena WebSocket echo
profiles (`echo-ws`, `echo-ws-pipeline`, `echo-ws-limited`, payload sizes
512/4096/16384 bytes via `gcannon --ws`). HttpArena measures full network
servers; anwebsocket is a sans-IO layer, so the harness excludes sockets, TCP
and the event loop and measures only frame parsing/generation, masking,
UTF-8 validation, reassembly and compression work.

| idx | Workload | Input / unit | uWS harness | AnLang harness |
| ---: | --- | --- | --- | --- |
| 0 | `mask_unmask_1k` | 1024-byte payload, mask/unmask copy | `unmaskImprecise8<0>` in place over an L1-resident buffer | `mask_copy` (u32-vector batch path, allocates result) |
| 1 | `mask_unmask_64k` | 65536-byte payload | same | same |
| 2 | `frame_parse_small` | 64 mixed masked frames (text + ping) per 576-byte block; 512000 frames | `WebSocketProtocol<true>::consume` (unmask + callback copy) over a ring of 64 copies | `parse_frame` zero-copy over a ring of 64 blocks |
| 3 | `text_utf8_1k` | 1024-byte ASCII text | `uWS::protocol::isValidUtf8` over a 64-block ring + compiler barrier | `utf8val.valid` (u8x32 ASCII fast path) over 32 distinct blocks |
| 4 | `text_utf8_64k` | 65536-byte ASCII text | same | same over 4 distinct blocks |
| 5 | `echo_roundtrip_1k` | 1024-byte masked text frame → unmask → UTF-8 validate → unmasked text frame | `consume` + `formatMessage<true>` into output buffer | `parse_frame` + `mask_copy` + `valid` + `encode_frame` (allocates output strings) |
| 6 | `echo_roundtrip_64k` | 65536-byte version | same | same |
| 7 | `fragment_reassembly_64k` | 64 × 1 KiB masked text fragments → 64 KiB message | `consume` with Impl `memcpy`ing fragments into a contiguous buffer | `parse_frame` + `mask_copy` + `bytes.append_str` + `take_string` |
| 8 | `permessage_deflate_4k` | 4096-byte ASCII, raw deflate + inflate with persistent contexts | direct zlib `deflate`/`inflate` on the same stream (no uWS `PerMessageDeflate` wrapper) | `compress_message` + `decompress_message` through FFI bridge with persistent `z_stream`s |

Important fairness notes:

1. **AnLang strings are immutable.** `mask_copy`/echo/fragment workloads must
   allocate and write a result buffer; uWS `unmaskImprecise8` masks in place in
   an L1-resident receive buffer and its echo path writes directly into a
   caller output buffer. The uWS in-place mask numbers therefore measure a
   cheaper operation than AnLang's immutable copy, which is unavoidable with
   the current AnLang `bytes` API.
2. **uWS `consume` mutates its input** (it shifts unmasked payloads left over
   the frame header). The harness rotates through 32/64 restored copies and
   restores the ring once per wrap, so the per-iteration memcpy cost is
   amortized to ~1/16–1/64 of the payload.
3. **uWS parse-small includes unmask + `Impl::handleFragment` copy**, while the
   AnLang `parse_frame` workload is a pure zero-copy header/payload span parse.
4. **UTF-8 validation** uses distinct blocks plus a compiler memory barrier in
   C++ (and distinct slices in AnLang) so the pure validator is not hoisted out
   of the timing loop.
5. **`permessage_deflate_4k`** uses the same zlib library from C++ directly
   versus the AnLang FFI bridge; this isolates FFI/buffer-copy overhead rather
   than comparing uWS's full `PerMessageDeflate` integration.
6. Warmup runs inside each binary (10–20% of iterations, minimum 20) before the
   timed region. The driver runs the three binaries in alternating forward/
   reverse order.

## Measurement protocol

- CPU pinning: `taskset -c 0`.
- `REPEATS=3 ROUNDS=15 ./tests/bench/run_bench.sh` = 45 samples per
  tool/workload, alternating order. Reported value is median / min; MB/s is
  `payload_bytes / anwebsocket_native_median_ns * 1000` (decimal MB/s) and the
  ratio column is `uws_median_ns / anwebsocket_native_median_ns` (throughput
  ratio; >1 means anwebsocket is faster).
- The full run is stored by the driver as JSON followed by this Markdown table.

## Final results (3 × 15 alternating rounds, median / min)

| Workload | Unit | uWS median/min | anwebsocket native median/min | anwebsocket baseline median/min | native throughput | native / uWS |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| mask_unmask_1k | ns/op | 10.460 / 6.343 | 970.560 / 853.266 | 1000.832 / 862.777 | 1055.1 MB/s | 0.01x |
| mask_unmask_64k | ns/op | 1453.048 / 1293.392 | 59660.300 / 52918.558 | 60136.208 / 53275.780 | 1098.5 MB/s | 0.02x |
| frame_parse_small | ns/frame | 8.270 / 7.260 | 6.844 / 5.948 | 6.851 / 5.965 | 6.84 ns/frame | 1.21x |
| text_utf8_1k | ns/op | 51.046 / 45.379 | 74.194 / 64.588 | 74.705 / 64.574 | 13801.6 MB/s | 0.69x |
| text_utf8_64k | ns/op | 2679.765 / 2072.738 | 3663.872 / 3177.932 | 3692.395 / 3131.185 | 17887.1 MB/s | 0.73x |
| echo_roundtrip_1k | ns/op | 73.209 / 64.227 | 1750.701 / 1528.221 | 1750.602 / 1543.286 | 584.9 MB/s | 0.04x |
| echo_roundtrip_64k | ns/op | 6490.154 / 5681.619 | 101114.962 / 87337.163 | 102767.894 / 87860.125 | 648.1 MB/s | 0.06x |
| fragment_reassembly_64k | ns/op | 6803.021 / 5886.717 | 81465.369 / 71913.594 | 86665.000 / 72910.081 | 804.5 MB/s | 0.08x |
| permessage_deflate_4k | ns/op | 16364.955 / 14353.427 | 18613.640 / 16499.827 | 18893.472 / 16631.882 | 220.1 MB/s | 0.88x |

Corresponding uWS throughput for context: masking ~98 GB/s (1 KiB) and
~45 GB/s (64 KiB), UTF-8 ~20–25 GB/s, echo ~14.0 GB/s (1 KiB) / ~10.1 GB/s
(64 KiB), fragment reassembly ~9.6 GB/s, and direct zlib deflate/inflate
~250 MB/s.

The native and baseline columns are nearly identical on most workloads (noise
and allocator-dominated memory traffic); SIMD ASCII validation does benefit
slightly from native code generation in the 1 KiB UTF-8 case, while the
64 KiB case is memory-bound.

## Target assessment

- **Stage 1** (functional compliance + substantially faster than standard
  implementations such as uWebSockets, target ≥1.5–2× or as close as possible):
  **not achieved**. Functional tests pass, and `frame_parse_small` is 1.21×
  faster in the protocol-layer harness (zero-copy parse vs uWS
  unmask+callback copy). UTF-8 validation is 0.69–0.73× and deflate is 0.88×;
  masking (0.01–0.02×), echo roundtrip (0.04–0.06×) and fragmented
  reassembly (0.08×) are far below uWS.
- **Stage 2** (30% beyond the top leaderboard implementations):
  **not achieved**. No top HttpArena framework (Proa, ntex, tako, dusty, etc.)
  was built or run here; those numbers are end-to-end network-client scores
  with different runtimes and server stacks, so they are not directly
  comparable to a sans-IO protocol microbenchmark. The local uWS baseline
  already shows the gap stated above.

## Bottleneck analysis

Callgrind on a small AnLang harness (500 × 1 KiB `mask_copy` calls plus 200 ×
1 KiB parse/unmask/validate/encode echo iterations):

- total program instructions: **8,035,751 Ir**;
- `anwebsocket__mask__mask_copy`: **6,433,077 Ir (80.06%)** for 700 KiB of
  masked output, i.e. **~9,190 Ir per 1 KiB call (~9.0 Ir/byte)**;
- `malloc`/`free` internals account for another ~6–7% (output strings and
  `std.vec` allocations per call);
- `encode_frame` is ~0.76% (60,740 Ir / 200 calls ≈ 304 Ir per frame).

The dominant cost is that AnLang exposes no mutable byte store or unchecked
write primitive for `bytes`/`string`. Every masked byte must flow through
`bytes.append_u8`/`vec.push_u32`/`vec.append_u32_4` with handle/capacity checks,
followed by a SIMD truncating `vec.slice_to_string_u32` conversion and
allocator traffic. The u32-vector batch path replaced the earlier 8-byte
`bytes.append_u8` loop and improved masked throughput from ~0.8 GB/s to
~1.1 GB/s, but it cannot reach memcpy-class bandwidth without a byte-store
primitive.

Memory traffic explains the remaining gaps:

- **Echo/fragment**: parse is zero-copy, but unmasking allocates a new string,
  reassembly copies fragments into a `bytes` builder and then converts it to a
  string, and frame generation copies again — roughly 2–3× the payload in
  writes per message versus uWS's in-place unmask + one output copy. At
  ~0.6–0.8 GB/s this is dominated by the same per-byte store/check path.
- **UTF-8 validation**: `utf8val.feed_bytes` already skips ASCII in 32-byte
  `u8x32` blocks and is memory-bandwidth-bound at ~14–18 GB/s; uWS's
  `isValidUtf8` uses two 64-bit half-blocks and reaches ~20–25 GB/s. The
  missing unchecked SIMD load (`simd.load_str32_unchecked` is not exposed by
  the pinned `anlangc` parser) and the bounds check in `simd.load_str32` cost
  ~27–31%.
- **Deflate**: the AnLang path goes through the FFI bridge for each message
  plus bytes-handle input/output copies; direct zlib in C++ is ~1.1× faster.
  UTF-8/parse overhead is absent from this workload; the gap is bridge/handle
  overhead, not compression ratio.

### Useful compiler/runtime primitives (not modified here)

1. **Mutable byte buffer / unchecked byte store** (or unchecked
   `bytes.append_u32_4` without per-call handle checks, or a `bytes.as_u8_vec`
   view): the single change that would lift masking, echo and reassembly by an
   order of magnitude.
2. **SIMD store / extract-32-to-bytes** primitive: `simd.xor` result currently
   has to be extracted byte-by-byte (`simd.extract`) or converted via the
   u32-vector path.
3. **Unchecked SIMD load** `simd.load_str32_unchecked(s, off)` in the public
   parser/validator (the toolchain has helpers in `std.simd`, but the pinned
   checker does not accept the unchecked Core form) to remove bounds branches
   from the UTF-8 ASCII fast path.
4. **Zero-copy string builder reuse / arena reset** for benchmarks and
   long-lived connections, so immutable-string allocation does not dominate
   repeated encode paths.

## Reproduce

```sh
make build-bench
REPEATS=3 ROUNDS=15 ./tests/bench/run_bench.sh
```

The runner prints the JSON samples and Markdown table. `NO_TASKSET=1` disables
core pinning. Callgrind evidence above was produced with:

```sh
make build-cg
valgrind --tool=callgrind --callgrind-out-file=build/cg.out ./build/cg_bench
callgrind_annotate --auto=no build/cg.out
```

`tests/bench/bench_cg.anl` is the small harness used for these instruction
counts (500 × 1 KiB `mask_copy` plus 200 × 1 KiB parse/unmask/validate/encode
iterations).
