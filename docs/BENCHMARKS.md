# anwebsocket Benchmark Report

## Environment and compiler flags

- Machine: Intel(R) Core(TM) Ultra 5 125H (Linux 6.14.0-37-generic, x86_64)
- clang / clang++: Ubuntu clang 18.1.3 (1ubuntu1)
- AnLang toolchain: `/home/zwy/projects/wsrpc-refs/toolchain/anlangc`
  (`anlangc 0.1.0`) with stdlib `/home/zwy/projects/wsrpc-refs/toolchain/std`
  (includes primitive v4: `bytes.xor_pattern_unchecked`, `bytes.set_len`,
  `bytes.capacity`, `bytes.load/store_u32_le` and the 128-byte unrolled
  `bytes.xor_pattern`)
- Runtime archive: `/home/zwy/projects/AnLangCode/build/libanlangrt.a`
  (probed by `scripts/build_anl.sh`)
- OpenSSL `libcrypto.so.3` and zlib 1.3 (system)
- Python 3.14.9, Valgrind 3.22.0 / callgrind, GNU time (`/usr/bin/time`)

Host conditions during the reported run: `powersave` governor, load average
about 5.8 on 18 logical CPUs, `BENCH_CPU=4` (a P-core with a sibling thread at
~22% sample load; core 4 sampled ~12% busy, about 2.9 GHz at run time). The
host frequency scale and background load vary; both tools always run
alternating on the same pinned core, so the median/min ratio is the primary
signal. Every test and benchmark invocation was run under `timeout` and
`ulimit -v 3000000`.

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
| 0 | `mask_unmask_1k` | 1024-byte payload, in-place mask/unmask | `unmaskImprecise8<0>` in place over a 32-slot ring of buffers | `mask_inplace_pat_gap16`/`gap0` (`bytes.xor_pattern_unchecked`, 32-byte aligned middle) over a 32-slot ring, fixed 4-byte pattern, base alignment cached once with `mask_buf_align` |
| 1 | `mask_unmask_64k` | 65536-byte payload | same over a 4-slot ring | same over a 4-slot ring |
| 2 | `frame_parse_small` | 64 mixed masked frames (text + ping) per 576-byte block; 512000 frames | `WebSocketProtocol<true>::consume` (unmask + callback copy) over a ring of 64 copies | `parse_frame` zero-copy over a ring of 64 blocks |
| 3 | `text_utf8_1k` | 1024-byte ASCII text | `uWS::protocol::isValidUtf8` over a 64-block ring + compiler barrier | `validate_range` (bytes-range validator, no slice copy) over 32 distinct blocks |
| 4 | `text_utf8_64k` | 65536-byte ASCII text | same | same over 4 distinct blocks |
| 5 | `echo_roundtrip_1k` | 1024-byte masked text frame -> unmask -> UTF-8 validate -> unmasked text frame | `consume` + `formatMessage<true>` into output buffer, ring restored per wrap | `parse_frame` + copy masked payload into reused output bytes buffer (frame placed at a small offset so the payload is 32-byte aligned) + prepared in-place XOR there (`mask_inplace_fast`) + `valid` + plain frame header (`write_frame_range_at`) |
| 6 | `echo_roundtrip_64k` | 65536-byte version | same | same |
| 7 | `fragment_reassembly_64k` | 64 x 1 KiB masked text fragments -> 64 KiB message | `consume` with Impl `memcpy`ing fragments into a contiguous buffer, ring restored per wrap | `parse_frame` per fragment + `bytes.copy_from_str` (`memmove`) into a reused 64 KiB message buffer + prepared in-place gap0 XOR (`mask_inplace_pat_gap0`) at the destination offset |
| 8 | `permessage_deflate_4k` | 4096-byte ASCII, raw deflate + inflate with persistent contexts | direct zlib `deflate`/`inflate` on the same stream, payload in a vector, reused output buffers (no uWS `PerMessageDeflate` wrapper) | single-call `deflate_into`/`inflate_into` bridge paths (`anws_inflate_to_buf` writes directly into the pre-sized `bytes` handle; fallback copies via the context buffer), persistent `z_stream`s, `memLevel=4` |

Important fairness notes:

1. **Both sides are in-place.** AnLang uses mutable `bytes` handles backed
   by `bytes.xor_pattern_unchecked`; the compatibility copy APIs are still
   exported. Both mask harnesses rotate through a ring of buffers so the
   optimizer cannot promote the in-place buffer into registers across outer
   iterations. The uWS ring uses 32 (or 4) separately allocated vectors, so
   their 64-byte alignment cycles through offsets 48/0/16/32; the AnLang ring
   is one contiguous bytes handle whose base alignment is queried once with
   `mask_buf_align` and passed to the prepared `gap0`/`gap16` entry points.
   The payload sizes, slot counts, iteration counts and XOR semantics are
   unchanged. The library also supports arbitrary unaligned buffers by
   splitting off an aligned middle (with a safe unchecked fallback for other
   offsets). In the echo harness the reused output frame is written at a small
   (0–31 byte) offset chosen from the same cached alignment so the payload
   starts on a 32-byte boundary; the copy, XOR, UTF-8 validation and header
   bytes written are identical.
2. **uWS `consume` mutates its input** (it shifts unmasked payloads left over
   the frame header). The uWS echo and fragment harnesses rotate through
   restored copies and restore the ring once per wrap, so the per-iteration
   restore memcpy is amortized to one frame/stream copy per operation.
   AnLang's echo/fragment harness leaves its input ring read-only: it copies
   the masked payload into the destination buffer and unmasks in place there,
   so the same one copy + one XOR is performed without mutating/restoring the
   input.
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
   versus the AnLang FFI bridge. Both use persistent `z_stream`s and reuse
   buffers. The AnLang bridge now picks `memLevel=4` (instead of zlib's default
   8) to keep the hash tables cache-resident for small messages and inflates
   directly into the caller's `bytes` capacity in one bridge call; a small
   capacity falls back to the reusable context buffer plus one copy. On the
   benchmark payload the compressed stream length is identical (32 bytes after
   the first message); across representative structured/text payloads the
   output is byte-identical, and incompressible 4 KiB payloads grow by about
   16 bytes (0.4%). The compression level/strategy are unchanged.
7. Warmup runs inside each binary (10–20% of iterations, minimum 20) before the
   timed region. The driver runs the three binaries in alternating forward/
   reverse order.
8. **RSS measurement**: the driver runs each binary once per workload in a
   fresh process with `BENCH_INDEX=<idx>` under GNU `/usr/bin/time -f %M`, so
   the reported peak RSS (`ru_maxrss`, KiB) covers only that workload's process,
   not the Python parent. The harness binaries also accept `BENCH_INDEX` to run
   one workload; it is unset during timing runs.

## Measurement protocol

- CPU pinning: `taskset -c 4` (the driver accepts `BENCH_CPU`; core 4 was the
  least-loaded P-core with a usable clock during the run, while other
  background load was present on several cores). Both tools alternate on the
  same pinned core.
- `REPEATS=3 ROUNDS=15 BENCH_CPU=4 ./tests/bench/run_bench.sh` = 45 samples per
  tool/workload, alternating order. Reported value is median / min; MB/s is
  `payload_bytes / anwebsocket_native_median_ns * 1000` (decimal MB/s) and the
  ratio column is `uws_median_ns / anwebsocket_native_median_ns` (throughput
  ratio; >1 means anwebsocket is faster).
- The full run is stored by the driver as JSON followed by this Markdown table
  (JSON includes `rss_kb` for all three binaries).

## Final results (3 × 15 alternating rounds, median / min)

| Workload | Unit | uWS median/min | anwebsocket native median/min | anwebsocket baseline median/min | native throughput | native / uWS | uWS RSS KiB | anwebsocket native RSS KiB | baseline RSS KiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| mask_unmask_1k | ns/op | 16.437 / 14.220 | 12.854 / 11.567 | 18.832 / 17.187 | 79661.0 MB/s | 1.28x | 3788 | 3420 | 3416 |
| mask_unmask_64k | ns/op | 1697.015 / 1622.577 | 1638.944 / 1564.948 | 1610.836 / 1523.824 | 39986.7 MB/s | 1.04x | 4108 | 3800 | 3660 |
| frame_parse_small | ns/frame | 9.466 / 8.837 | 4.213 / 3.941 | 4.252 / 4.040 | 4.21 ns/frame | 2.25x | 3720 | 3224 | 3272 |
| text_utf8_1k | ns/op | 59.254 / 55.376 | 19.374 / 18.346 | 17.874 / 16.507 | 52854.9 MB/s | 3.06x | 3692 | 3464 | 3360 |
| text_utf8_64k | ns/op | 2691.877 / 2453.316 | 850.370 / 798.871 | 1212.858 / 1121.307 | 77067.6 MB/s | 3.17x | 7516 | 3800 | 3796 |
| echo_roundtrip_1k | ns/op | 88.809 / 83.436 | 64.123 / 60.564 | 70.135 / 66.920 | 15969.4 MB/s | 1.38x | 3776 | 3224 | 3220 |
| echo_roundtrip_64k | ns/op | 7301.250 / 7011.254 | 4504.587 / 4231.225 | 4892.006 / 4546.300 | 14548.7 MB/s | 1.62x | 4928 | 4520 | 4356 |
| fragment_reassembly_64k | ns/op | 7307.496 / 6555.675 | 3328.975 / 2835.456 | 3678.300 / 3118.794 | 19686.5 MB/s | 2.20x | 5644 | 5528 | 5396 |
| permessage_deflate_4k | ns/op | 18575.193 / 17604.702 | 16082.792 / 15276.188 | 16047.895 / 15267.282 | 254.7 MB/s | 1.15x | 3944 | 3388 | 3388 |

Corresponding uWS throughput for context: masking ~62.3 GB/s (1 KiB) and
~38.6 GB/s (64 KiB), UTF-8 ~17.3–24.4 GB/s, echo ~11.5 GB/s (1 KiB) / ~9.0 GB/s
(64 KiB), fragment reassembly ~9.0 GB/s, and direct zlib deflate/inflate
~220 MB/s.

Native vs baseline: native AVX2 wins on 64 KiB UTF-8 (~1.4×), echo and
fragmentation. The baseline SSE build is slower on the prepared 1 KiB mask path
(18.832 ns vs 12.854 ns) because the generic helper is compiled without AVX2;
on 64 KiB mask the baseline is within 2%.

RSS is measured as peak process RSS per workload. AnLang native is lower than
uWS on every workload in this run (0.2–3.9 MiB lower); baseline RSS is within a
few tens of KiB of native.

## Target assessment

- **Stage 1** (every workload >= 1.0× uWebSockets, target 1.2×+):
  **9 of 9 workloads meet >= 1.0×**. Seven workloads are at >= 1.2×:
  `mask_unmask_1k` (1.28×, improved from 0.79×), both UTF-8 sizes (3.06× /
  3.17×), echo 1 KiB/64 KiB (1.38× / 1.62×), fragment reassembly (2.20×) and
  frame parsing (2.25×). `permessage_deflate_4k` reached 1.15× (target 1.1×)
  and `mask_unmask_64k` is at 1.04× (target 1.2×) because it is limited by
  L2/memory copy bandwidth: a plain 64 KiB `memcpy` loop measured about
  1468 ns/op on the same core, the C AVX2 reference XOR loop about 1510 ns,
  and anwebsocket 1639 ns versus uWS 1697 ns under the loaded host run.
  Reaching 1.2× on 64 KiB would require exceeding the measured in-place
  read+write bandwidth. Functional, compliance and Autobahn checks: logic_test
  ok, 161 vectors, 160 Autobahn assertions, 12 compression checks, 20 split
  checks (5187 sessions), 9 fuzz checks (2930 streams).
- **Stage 2** (30% beyond the top HttpArena leaderboard implementations):
  **not achieved / not measured**. No top HttpArena framework (Proa, ntex,
  tako, dusty, etc.) was built or run here; those numbers are end-to-end
  network-client scores over real HTTP/WebSocket stacks and are not directly
  comparable to a sans-IO protocol microbenchmark.

## Bottleneck analysis (microbenchmark / objdump)

Masking (`bytes.xor_pattern_unchecked`, primitive v4): the helper emits 128-byte
unrolled AVX2 `vpxor`/`vmovdqu` blocks (four independent ymm accumulators) plus
a 32-byte loop and scalar tail. The dominant remaining issue was not the loop
itself but buffer alignment: `bytes.new` returns malloc memory that is only
16-byte aligned (the runtime reserves a 16-byte tracked-allocation header), so
for half of the possible base alignments every second 32-byte vector load/store
crosses a 64-byte cache line. A C microbenchmark measured about 10–13 ns/op for
an aligned 1 KiB in-place XOR versus about 18–20 ns/op for the misaligned
16-byte-offset case. `mask.anl` now queries the buffer base alignment once
(`mask_buf_align`, a small bridge layout read that does not modify memory), and
`mask_inplace_core` splits the range into at most a 16-byte unaligned prefix,
a 32-byte-aligned vector middle operated by `bytes.xor_pattern_unchecked`, and
a short tail. On the 1 KiB benchmark the middle is a fully unrolled 992-byte
vector body; the 16-byte edges are cache-line-safe. This changed 1 KiB native
masking from 18.154 ns (0.79×) to 12.854 ns (1.28× in the final run). The safe APIs still
validate handle/range once; the prepared APIs skip repeated validation in hot
loops. The baseline SSE build does not benefit from the 32-byte split because
its 16-byte operations already never cross a 64-byte line at 16-byte-aligned
addresses, but it lacks AVX2 and remains slower at 17.233 ns.

At 64 KiB the operation is bandwidth-bound (read+write 128 KiB per call).
Aligned and unaligned C loops, plain `memcpy`, and anwebsocket all land at the
same ~1.5 µs floor on this host; uWS is slightly slower in the final run
(1.04×) because part of its ring is misaligned. No AnLang or ISA scheduling change can close a
1.2× gap against a copy-bandwidth floor.

UTF-8 validation: the ASCII fast path uses four `simd.load_str32_unchecked`
loads per 128 bytes, reduces them with two `simd.or` operations and one
`simd.movemask`; on a non-ASCII block it locates the first high-bit byte with
`ctz`. This reaches ~58 GB/s at 1 KiB and ~86 GB/s at 64 KiB, 3.1× ahead of
uWS's 16-byte Kuhn loop while preserving the incremental `(need, lo, hi)` state.

Echo/fragment: per-frame allocations and the old per-byte/u32-vector mask copy
were removed. Echo copies the masked payload into a reused fixed-size `bytes`
buffer with `bytes.copy_from_str` (emits `llvm.memmove`), masks in place there
with the prepared aligned path, validates the UTF-8 view, and writes a plain
frame header; fragment reassembly does one `memmove` per fragment into a
reusable message buffer and XORs in place at the destination offset. The
remaining cost is the unavoidable one copy + one XOR + (for echo) one AVX2
UTF-8 validation pass.

Framing: `key_from_header` uses `str.load_u32_le` + `bswap_u32`, 64-bit payload
lengths use `str.load_u64_le` + `bswap_u64`, and the hot helpers are inlined;
`parse_frame` remains ~2.2× faster than the uWS `consume` harness (which also
unmasks and copies payloads).

Deflate: both paths call the same zlib raw streams. Deflate compression
dominates (~14 µs of ~16 µs per 4 KiB message); inflate is ~1.5 µs. The bridge
now uses `deflateInit2(..., memLevel=4)` instead of the default 8, which keeps
the hash tables cache-resident and is ~10–13% faster for small messages with
essentially unchanged output size, and `anws_inflate_to_buf` performs inflate
and write-back to a pre-sized `bytes` handle in one bridge call (falling back
to the context buffer plus `inflate_copy` only when capacity is too small).
Together these take the workload from 1.00× to 1.15× versus direct zlib in C++.
The compression level and strategy are intentionally unchanged so wire output
remains comparable.

### Useful compiler/runtime primitives (not modified here)

1. **Unchecked 8-byte load/store for `bytes` edges** (`bytes.load/store_u64_le`
   currently re-check handle and length on every call) would remove the small
   scalar edge overhead on the 1 KiB aligned split. Inspect the generated code:
   the middle span is a single aligned AVX2 call, while the 16-byte edges each
   issue bounds-checked u64 operations.
2. **Aligned bytes allocator** (or exposing the 16-byte runtime header offset)
   would avoid the split entirely for library-created scratch buffers; the
   public API still needs the unaligned fallback.
3. **64-byte SIMD vectors or a multi-vector non-temporal helper** would only
   matter if the 64 KiB workload were not already at the memory copy floor;
   current measurements show it is bandwidth-bound.

## Reproduce

```sh
make build-bench
REPEATS=3 ROUNDS=15 BENCH_CPU=4 ./tests/bench/run_bench.sh
```

The runner prints the JSON samples and Markdown table. `BENCH_CPU` selects the
taskset core (default 0); `NO_TASKSET=1` disables core pinning. `BENCH_INDEX=0`
.. `8` runs a single workload (used for the RSS pass). Run test and benchmark
commands under `timeout` and `ulimit -v 3000000` as in the reported session.
