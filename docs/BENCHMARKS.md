# anwebsocket Benchmark Report

## Environment and compiler flags

- Machine: Intel(R) Core(TM) Ultra 5 125H (Linux 6.14.0-37-generic, x86_64)
- clang / clang++: Ubuntu clang 18.1.3 (1ubuntu1)
- AnLang toolchain: `/home/zwy/projects/wsrpc-refs/toolchain/anlangc`
  (`anlangc 0.1.0`) with stdlib `/home/zwy/projects/wsrpc-refs/toolchain/std`
  (includes the primitive v3 in-place `bytes` APIs)
- Runtime archive: `/home/zwy/projects/AnLangCode/build/libanlangrt.a`
  (probed by `scripts/build_anl.sh`)
- OpenSSL `libcrypto.so.3` and zlib 1.3 (system)
- Python 3.14.9, Valgrind 3.22.0 / callgrind, GNU time (`/usr/bin/time`)

Binary compilation parameters (`make build-bench`):

| Binary | Source | Flags |
| --- | --- | --- |
| `build/bench_uws` | `tests/bench/bench_uws.cpp` + uWebSockets `src/WebSocketProtocol.h` (unmodified, read-only reference) | `clang++ -O3 -march=native -std=c++17 -lz`; `tests/bench/libusockets.h` supplies only `LIBUS_RECV_BUFFER_LENGTH` |
| `build/bench_anwebsocket` | `tests/bench/bench_anwebsocket.anl` | `anlangc --cpu native ffi-emit-llvm` + `clang -O3 -march=native` (via `scripts/build_anl.sh`) |
| `build/bench_anwebsocket_baseline` | same | same, `--cpu baseline`, `clang -O3` (no `-march`) |

Both AnLang binaries include the FFI bridge (`ffi/anwebsocket_bridge.c`,
compiled with `clang -O3`) and link `libcrypto`, `zlib`, `libdl`, `libm` and the
AnLang runtime archive.

`scripts/build_anl.sh` was fixed in this round: previously the release branch
replaced the CPU flags array with `-O3` only, so the documented
`-march=native` was silently dropped and the old "native" and "baseline"
columns were effectively identical. Native now really targets the host
(AVX2); baseline uses the baseline x86-64 target.

## Workloads and harness rules

All workloads are protocol-layer equivalents of the HttpArena WebSocket echo
profiles (`echo-ws`, `echo-ws-pipeline`, `echo-ws-limited`, payload sizes
512/4096/16384 bytes via `gcannon --ws`). HttpArena measures full network
servers; anwebsocket is a sans-IO layer, so the harness excludes sockets, TCP
and the event loop and measures only frame parsing/generation, masking,
UTF-8 validation, reassembly and compression work.

| idx | Workload | Input / unit | uWS harness | AnLang harness |
| ---: | --- | --- | --- | --- |
| 0 | `mask_unmask_1k` | 1024-byte payload, in-place mask/unmask | `unmaskImprecise8<0>` in place over a 32-slot ring of buffers | `mask_inplace_pat` (`bytes.xor_pattern`) in place over a 32-slot ring, fixed 4-byte pattern |
| 1 | `mask_unmask_64k` | 65536-byte payload | same over a 4-slot ring | same over a 4-slot ring |
| 2 | `frame_parse_small` | 64 mixed masked frames (text + ping) per 576-byte block; 512000 frames | `WebSocketProtocol<true>::consume` (unmask + callback copy) over a ring of 64 copies | `parse_frame` zero-copy over a ring of 64 blocks |
| 3 | `text_utf8_1k` | 1024-byte ASCII text | `uWS::protocol::isValidUtf8` over a 64-block ring + compiler barrier | `validate_range` (bytes-range validator, no slice copy) over 32 distinct blocks |
| 4 | `text_utf8_64k` | 65536-byte ASCII text | same | same over 4 distinct blocks |
| 5 | `echo_roundtrip_1k` | 1024-byte masked text frame -> unmask -> UTF-8 validate -> unmasked text frame | `consume` + `formatMessage<true>` into output buffer, ring restored per wrap | `parse_frame` + copy masked payload into reused output bytes buffer + in-place XOR there + `valid` + plain frame header (`write_frame_range_at`) |
| 6 | `echo_roundtrip_64k` | 65536-byte version | same | same |
| 7 | `fragment_reassembly_64k` | 64 x 1 KiB masked text fragments -> 64 KiB message | `consume` with Impl `memcpy`ing fragments into a contiguous buffer, ring restored per wrap | `parse_frame` per fragment + `bytes.copy_from_str` (`memmove`) into a reused 64 KiB message buffer + in-place `bytes.xor_pattern` at the destination offset |
| 8 | `permessage_deflate_4k` | 4096-byte ASCII, raw deflate + inflate with persistent contexts | direct zlib `deflate`/`inflate` on the same stream, payload in a vector, reused output buffers (no uWS `PerMessageDeflate` wrapper) | `deflate_into`/`inflate_into` through the FFI bridge with persistent `z_stream`s and reused `bytes` handles; `inflate_copy` copies the zlib context output into the AnLang output buffer |

Important fairness notes:

1. **Both sides are in-place now.** AnLang uses mutable `bytes` handles with
   `bytes.xor_pattern` (functionally identical to the old `mask_copy` result,
   with the same compatibility APIs still exported). Both mask harnesses rotate
   through a ring of buffers so the optimizer cannot promote the in-place
   buffer into registers across outer iterations. The uWS mask harness was
   changed from a single buffer to a ring for exactly this reason; on a single
   buffer clang specialised the constant 1024-byte length and kept part of the
   buffer live in ymm registers across the 40000 outer iterations, which
   measured register shuffling rather than L1 load/store bandwidth. Ring ring
   contents do not need restoring for the mask workload (it evaluates XOR in
   place and folds one byte into the sink).
2. **uWS `consume` mutates its input** (it shifts unmasked payloads left over
   the frame header). The uWS echo and fragment harnesses rotate through
   restored copies and restore the ring once per wrap, so the per-iteration
   restore memcpy is amortized to one frame/stream copy per operation.
   AnLang's echo/fragment harness leaves its input ring read-only: it copies
   the masked payload into the destination buffer and unmasks in place there,
   so the same one copy + one XOR is performed without mutating/restoring the
   input. This is the protocol-layer design used by the new `bytes` APIs.
3. **uWS `consume` does not validate data-frame UTF-8** in this standalone
   protocol harness. The AnLang echo harness still runs `valid` on every text
   message (the library default), so the echo numbers include extra work on
   the AnLang side. The AnLang fragment harness does not add a separate
   post-reassembly validation (matching the uWS harness scope); the connection
   state machine still validates fragments incrementally in `conn.anl`.
4. **uWS parse-small includes unmask + `Impl::handleFragment` copy**, while the
   AnLang `parse_frame` workload is a pure zero-copy header/payload span parse.
5. **UTF-8 validation** uses distinct blocks plus a compiler memory barrier in
   C++ (and distinct blocks/range offsets in AnLang) so the pure validator is
   not hoisted out of the timing loop. Both now validate ranges without
   copying (`isValidUtf8(ptr, n)` vs `validate_range(ring, off, n)`).
6. **`permessage_deflate_4k`** uses the same zlib library from C++ directly
   versus the AnLang FFI bridge. The AnLang path includes the bridge call and
   the `inflate_copy` copy out of the bridge-owned zlib output buffer; it
   avoids per-message `z_stream` init and per-message input copies using
   reusable handles.
7. Warmup runs inside each binary (10–20% of iterations, minimum 20) before the
   timed region. The driver runs the three binaries in alternating forward/
   reverse order.
8. **RSS measurement**: the driver runs each binary once per workload in a
   fresh process with `BENCH_INDEX=<idx>` under GNU `/usr/bin/time -f %M`, so
   the reported peak RSS (`ru_maxrss`, KiB) covers only that workload's process,
   not the Python parent. The harness binaries also accept `BENCH_INDEX` to run
   one workload; it is unset during timing runs.

## Measurement protocol

- CPU pinning: `taskset -c 2` (the driver accepts `BENCH_CPU`; core 2 was the
  least-loaded P-core at run time because other background load was present on
  cores 0–7). Both tools alternate on the same pinned core.
- `REPEATS=3 ROUNDS=15 BENCH_CPU=2 ./tests/bench/run_bench.sh` = 45 samples per
  tool/workload, alternating order. Reported value is median / min; MB/s is
  `payload_bytes / anwebsocket_native_median_ns * 1000` (decimal MB/s) and the
  ratio column is `uws_median_ns / anwebsocket_native_median_ns` (throughput
  ratio; >1 means anwebsocket is faster).
- The full run is stored by the driver as JSON followed by this Markdown table
  (JSON includes `rss_kb` for all three binaries).

## Final results (3 × 15 alternating rounds, median / min)

| Workload | Unit | uWS median/min | anwebsocket native median/min | anwebsocket baseline median/min | native throughput | native / uWS | uWS RSS KiB | anwebsocket native RSS KiB | baseline RSS KiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| mask_unmask_1k | ns/op | 14.283 / 11.296 | 18.154 / 15.405 | 15.254 / 12.891 | 56406.3 MB/s | 0.79x | 3720 | 3344 | 3380 |
| mask_unmask_64k | ns/op | 1407.580 / 1204.220 | 1356.504 / 1165.448 | 1331.326 / 1119.356 | 48312.4 MB/s | 1.04x | 4008 | 3636 | 3636 |
| frame_parse_small | ns/frame | 7.788 / 6.637 | 3.512 / 2.998 | 3.541 / 2.946 | 3.51 ns/frame | 2.22x | 3820 | 3200 | 3200 |
| text_utf8_1k | ns/op | 49.092 / 41.859 | 16.077 / 13.770 | 14.527 / 12.475 | 63694.8 MB/s | 3.05x | 3860 | 3344 | 3344 |
| text_utf8_64k | ns/op | 2152.682 / 1899.105 | 693.303 / 608.007 | 975.412 / 826.951 | 94527.3 MB/s | 3.10x | 7516 | 3636 | 3776 |
| echo_roundtrip_1k | ns/op | 73.398 / 61.282 | 58.045 / 49.380 | 64.323 / 55.199 | 17641.4 MB/s | 1.26x | 3720 | 3200 | 3252 |
| echo_roundtrip_64k | ns/op | 6108.915 / 5202.273 | 4231.587 / 3595.062 | 4616.281 / 3940.688 | 15487.3 MB/s | 1.44x | 4868 | 4340 | 4496 |
| fragment_reassembly_64k | ns/op | 6478.663 / 5404.900 | 2507.262 / 2105.775 | 2872.700 / 2335.275 | 26138.5 MB/s | 2.58x | 5760 | 5372 | 5504 |
| permessage_deflate_4k | ns/op | 15307.920 / 13071.220 | 15281.105 / 13054.962 | 15272.438 / 13306.558 | 268.0 MB/s | 1.00x | 3968 | 3496 | 3520 |

Corresponding uWS throughput for context: masking ~72 GB/s (1 KiB) and
~47 GB/s (64 KiB), UTF-8 ~21–30 GB/s, echo ~14.0 GB/s (1 KiB) / ~10.7 GB/s
(64 KiB), fragment reassembly ~10.1 GB/s, and direct zlib deflate/inflate
~268 MB/s.

Native vs baseline: native AVX2 wins on 64 KiB UTF-8 (~1.4×), echo and
fragmentation, while the baseline SSE codegen is slightly faster (about 6–16%)
on the 1 KiB mask and 1 KiB UTF-8 loops because LLVM splits the 32-byte
`u8x32` XOR into two 16-byte xmm operations with better per-iteration ILP than
the single-accumulator ymm loop; the 64 KiB mask difference is small. This is
a code-generation detail of the `bytes.xor_pattern` primitive, not a different
algorithm.

RSS is measured as peak process RSS per workload. AnLang native is lower than
uWS on every workload in this run (about 0.3–3.9 MiB lower; uWS's 64 KiB UTF-8
ring is the largest difference); baseline RSS is within a few tens of KiB of
native.

## Target assessment

- **Stage 1** (every workload >= 1.0× uWebSockets, target 1.2×+, functional/
  compliance aligned with Autobahn 160 pass): **8 of 9 workloads meet >=1.0×**
  (deflate is at parity 1.00×, mask 64 KiB 1.04×; parse, both UTF-8 sizes,
  echo 1 KiB/64 KiB and fragment reassembly meet or exceed 1.2×). **Not fully
  achieved** because `mask_unmask_1k` remains 0.79× (0.73× on minimum). The
  connection/state-machine tests, Autobahn 160/160 and all other suites pass.
- **Stage 2** (30% beyond the top HttpArena leaderboard implementations):
  **not achieved / not measured**. No top HttpArena framework (Proa, ntex,
  tako, dusty, etc.) was built or run here; those numbers are end-to-end
  network-client scores over real HTTP/WebSocket stacks and are not directly
  comparable to a sans-IO protocol microbenchmark. Locally, echo 64 KiB
  (1.44×), fragment reassembly (2.58×), parse (2.22×) and UTF-8 (3.05–3.10×)
  are above the 1.3× local uWS target, while masking 1 KiB, masking 64 KiB and
  raw deflate are not.

## Bottleneck analysis (callgrind / microbenchmark / objdump)

Masking (`bytes.xor_pattern`, primitive v3): the primitive now emits a 32-byte
AVX2 `vpxor` memory-operand plus `vmovdqu` store loop. For a constant 1 KiB
length LLVM fully unrolls it to 32 `vpxor`+store pairs plus per-call handle/
length/pattern validation. uWebSockets' `unmaskImprecise8<0>` is a template
with a constant length in the C++ harness; clang emits 32 unrolled pairs using
four independent ymm accumulators and no bounds checks. Microbenchmarks on the
same 1 KiB ring show ~14–16 ns for uWS vs ~18–21 ns for the AnLang primitive
(median 0.79×); on 64 KiB both are bandwidth-bound and reach parity/above
(1.04×). This is a primitive/compiler scheduling gap, not an algorithmic one.
Missing language primitive: an unchecked in-place XOR over a `bytes` span with
hoisted handle/range validation and multi-accumulator unrolling (or a raw
u8x32 load/xor/store API), and/or hoisting `bytes.xor_pattern` validation out
of loops. The primitive is in `toolchain/std` and the compiler is not modified
here.

UTF-8 validation: the ASCII fast path uses four `simd.load_str32_unchecked`
loads per 128 bytes, reduces them with two `simd.or` operations and one
`simd.movemask`; on a non-ASCII block it locates the first high-bit byte with
`ctz`. This reaches ~64 GB/s at 1 KiB and ~95 GB/s at 64 KiB, 3.0–3.1× ahead of
uWS's 16-byte Kuhn loop while preserving the incremental `(need, lo, hi)` state
for mixed UTF-8 and split chunks.

Echo/fragment: per-frame allocations and the old per-byte/u32-vector mask copy
were removed. Echo copies the masked payload into a reused fixed-size `bytes`
buffer with `bytes.copy_from_str` (emits `llvm.memmove`), masks in place there,
validates the UTF-8 view, and writes a plain frame header; fragment reassembly
does one `memmove` per fragment into a reusable message buffer and XORs in
place at the destination offset. The remaining cost is the unavoidable one
copy + one XOR + (for echo) one AVX2 UTF-8 validation pass. `bytes.append_str`
uses the runtime's 16-byte SIMD copy helper, so the pre-sized buffer APIs use
`bytes.copy_from_str` and `write_frame_range_at` instead.

Framing: `key_from_header` now uses `str.load_u32_le` + `bswap_u32`, 64-bit
payload lengths use `str.load_u64_le` + `bswap_u64`, and the hot helpers are
inlined; `parse_frame` is 2.2× faster than the uWS `consume` harness (which also
unmasks and copies payloads).

Deflate: both paths call the same zlib raw streams. The AnLang path uses
persistent `z_stream`s and reusable `bytes` staging handles (`deflate_into`,
`inflate_into`) with no per-message init or input copies, but still pays two
FFI call boundaries and copies the inflated bytes from the bridge's zlib
context into an AnLang bytes handle (`anws_inflate_copy`) because the bridge
may not grow/reallocate AnLang-owned buffers. That leaves it at parity
(1.00×) with direct zlib in C++.

### Useful compiler/runtime primitives (not modified here)

1. **Unchecked in-place mask over a bytes span with hoisted validation /
   multi-accumulator unrolling**: would remove the ~25% 1 KiB masking gap and
   the per-call bounds branches. A direct `bytes` vector-store primitive would
   also let AnLang scheduling match uWebSockets' four-way unroll.
2. **Const/immutable-string input to FFI zlib** or a bridge output-buffer
   primitive that writes within a pre-sized caller capacity without growing:
   would remove the `inflate_copy` output copy and make deflate slightly ahead
   of the direct C++ baseline.
3. **Growable/pre-sized bytes length setter** (`bytes.set_len` without
   reallocating) would allow `bytes.copy_from_str`-class memcpy appends in hot
   paths where only `append_str`'s fixed copy helper exists today.

## Reproduce

```sh
make build-bench
REPEATS=3 ROUNDS=15 BENCH_CPU=2 ./tests/bench/run_bench.sh
```

The runner prints the JSON samples and Markdown table. `BENCH_CPU` selects the
taskset core (default 0); `NO_TASKSET=1` disables core pinning. `BENCH_INDEX=0`
.. `8` runs a single workload (used for the RSS pass).

Callgrind evidence for the old copy-based masking path was produced with:

```sh
make build-cg
valgrind --tool=callgrind --callgrind-out-file=build/cg.out ./build/cg_bench
callgrind_annotate --auto=no build/cg.out
```

`tests/bench/bench_cg.anl` is the small harness used for instruction counts
(500 × 1 KiB `mask_copy` plus 200 × 1 KiB parse/unmask/validate/encode
iterations). The new primitive v3 path is measured by `bench_anwebsocket` and
the objdump/microbenchmark evidence described above.
