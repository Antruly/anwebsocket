# AGENTS.md

Guidance for agents working in this repository. Humans should read
[CONTRIBUTING.md](CONTRIBUTING.md) and [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## What this repository is

anwebsocket is a sans-IO WebSocket (RFC 6455) protocol layer written in AnLang.
It implements HTTP Upgrade handshakes (client and server), RFC 6455 frame
encoding/decoding, RFC 6455 masking, incremental UTF-8 validation, close/ping/
pong handling, fragmentation/reassembly and optional permessage-deflate
(RFC 7692). It performs **no socket, TCP, IO, event-loop or server work**.
SHA-1 and raw zlib streams are provided through the small C bridge under
`ffi/` (OpenSSL EVP and zlib); no hash function is implemented in this repo.

Sources live in `src/`:

- `model.anl` — constants, option/result/event types;
- `crypto.anl` — SHA-1 via OpenSSL EVP + std.codec Base64;
- `utf8val.anl` — streaming UTF-8 validator with SIMD ASCII fast path;
- `mask.anl` — masking/unmasking, u32-vector fast path and SIMD comparison;
- `frame.anl` — frame header/payload parsing, encoding, close payloads;
- `deflate.anl` — RFC 7692 raw DEFLATE/INFLATE wrappers over the bridge;
- `handshake.anl` — Upgrade parsing/generation, subprotocol and extension
  negotiation, client request/response verification;
- `conn.anl` — connection state machine, event queue, auto pong/close replies,
  fragmentation, limits and compression;
- `main.anl` — line-oriented test CLI.

Tests are in `tests/` (`logic_test.anl`, `vectors_test.py`,
`autobahn_test.py`, `compression_test.py`, `split_test.py`, `fuzz_test.py`)
and benchmarks in `tests/bench/`.

## Build and verify

```sh
make check
make build
./build/logic_test
python3 tests/vectors_test.py
python3 tests/autobahn_test.py
python3 tests/compression_test.py
python3 tests/split_test.py
python3 tests/fuzz_test.py
make build-bench
REPEATS=3 ROUNDS=15 ./tests/bench/run_bench.sh
```

`ANLANGC` defaults to `/home/zwy/projects/wsrpc-refs/toolchain/anlangc` and
`ANLANG_STD` to `/home/zwy/projects/wsrpc-refs/toolchain/std`. The build script
`scripts/build_anl.sh` runs `anlangc ffi-emit-llvm` with
`ffi/x86_64-linux.anlabi` and `ffi/anwebsocket.anlbind`, then links the C bridge with
clang, `-lz -lcrypto`, and the AnLang runtime archive (`RUNTIME_LIB`, probed
next to `anlangc`, `build/libanlangrt.a`, or the workspace compiler build).

## Rules

- Follow [CONTRIBUTING.md](CONTRIBUTING.md): Conventional Commits, tests and
  docs in the same change, no weakening tests, no tool/assistant names in
  commits, PR descriptions or docs.
- Never claim a validation ran if it did not. Paste commands and observed
  results, and say "not verified" or "skipped" where appropriate.
- Keep `docs/COMPLIANCE.md`, `docs/BENCHMARKS.md`, README tables/counts and the
  test output in sync.
- Do not change benchmark inputs, iteration counts or the measurement protocol
  to hide a gap. Record missing AnLang primitives and bottleneck evidence
  instead.
- Reference checkouts under `~/projects/wsrpc-refs/` are read-only. Never edit
  the compiler, standard library, uWebSockets or Autobahn references to make a
  test or benchmark pass.
- Do not commit `build/`, caches, reference sources or local absolute paths
  outside documented Makefile defaults.
- The C bridge may rely only on the documented `bytes` handle layout and must
  not grow or reallocate AnLang-owned buffers. Keep protocol logic (framing,
  UTF-8, masking, handshake, state machine) in AnLang.
