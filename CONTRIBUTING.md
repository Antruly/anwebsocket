# Contributing to anwebsocket

anwebsocket welcomes focused bug fixes, RFC 6455/RFC 7692 compliance vectors,
handshake/UTF-8/framing test additions, documentation improvements and AnLang
SIMD/performance work that preserves the documented semantics. For changes to
the public API, error classification, extension negotiation or benchmark
methodology, open an issue or design discussion first.

anwebsocket follows the same AI-first, human-gate model as the AnLang
repositories: agents are first-class tools, but a human owner is responsible
for every change and its validation evidence.

## Development setup

Requirements:

- the AnLang toolchain (`anlangc` plus the standard library), typically from
  the workspace snapshot under `/home/zwy/projects/wsrpc-refs/toolchain/` or a
  checkout of [Antruly/AnLangCode](https://github.com/Antruly/AnLangCode) with
  its `anlang` submodule;
- `clang`/`clang++`, GNU Make, OpenSSL and zlib development libraries;
- Python 3 for the test harnesses;
- optional: the read-only uWebSockets reference checkout for `bench_uws.cpp`,
  and the Autobahn|Testsuite reference cases for vector provenance.

The Makefile accepts overrides:

```sh
make ANLANGC=/path/to/anlangc ANLANG_STD=/path/to/std check
make ANLANGC=/path/to/anlangc ANLANG_STD=/path/to/std build
./tests/run_tests.sh
make build-bench UWS_DIR=/path/to/uwebsockets
REPEATS=3 ROUNDS=15 ./tests/bench/run_bench.sh
```

Common checks:

```sh
make check                 # ffi-check all src modules, logic_test and bench
make build                 # build/anwebsocket (CLI) and build/logic_test
make test                  # logic + vectors + Autobahn port + compression + split + fuzz
make build-bench           # bench_uws, bench_anwebsocket, baseline
make bench                 # 3x15 alternating benchmark
```

`scripts/build_anl.sh` uses `anlangc ffi-emit-llvm` because the library wraps
OpenSSL SHA-1 and zlib through `ffi/`. `RUNTIME_LIB` can be passed explicitly if
the AnLang runtime archive is not next to `anlangc` or in `build/`.

## Reporting issues

Include the actual result, the shortest reproduction (bytes as hex, handshake
request or response, connection options such as `max_frame`, fragmentation or
permessage-deflate parameters), the AnLang compiler version (`anlangc --version`),
OS/architecture, clang version, and the event/state/out bytes observed. For
compliance issues, cite the RFC 6455 section or Autobahn case number.

Never claim that a test or benchmark ran if it did not; paste commands and
observed output, and mark skipped checks.

## Pull request rules

- One topic per PR. Keep commit subjects imperative and under about 72
  characters.
- Commit subjects and PR titles use Conventional Commits:
  `type(scope): imperative outcome`, for example
  `fix(conn): reject close payload of length one`.
  Allowed types: `feat`, `fix`, `docs`, `refactor`, `perf`, `test`, `build`,
  `ci`, `chore`, `revert`.
- Do not add assistant or tool names as co-authors in commits, PR bodies or
  documentation. Sign commits with your own identity.
- Do not weaken or delete a test to make a change pass. New behavior needs a
  regression test; changed expected vectors must be justified against RFC 6455,
  RFC 7692 or a documented compliance entry in `docs/COMPLIANCE.md`.
- Update `docs/COMPLIANCE.md` for behavior/coverage changes, and
  `docs/BENCHMARKS.md` plus README benchmark tables when performance numbers or
  the protocol change. Counts in the READMEs must match the test output.
- Do not commit build outputs, caches, reference checkouts, or local absolute
  paths outside the documented Makefile defaults.

## Validation expectations

Before requesting review, run the checks covering your change and record the
observed results:

- protocol/state-machine changes: `make check build` and
  `python3 tests/autobahn_test.py` / `tests/split_test.py` / `tests/fuzz_test.py`;
- handshake/UTF-8/close changes: `tests/vectors_test.py` and `logic_test`;
- compression changes: `tests/compression_test.py` and the handshake
  negotiation vectors;
- performance changes: `make bench` with the 3×15-round setting documented in
  `docs/BENCHMARKS.md`, plus callgrind/microbenchmark evidence when claiming a
  bottleneck change.

Reference directories under `~/projects/wsrpc-refs/` are read-only inputs. Do
not modify the compiler, standard library, uWebSockets or Autobahn checkouts to
make a test or benchmark pass; report missing compiler primitives in the
performance notes instead.

## AI contribution policy

- AI tools are allowed for code, tests, docs and review passes.
- A human owner must review the final diff, understand the change and edge
  cases, and be able to explain the validation evidence and remaining gaps.
- Agents act within the operator's authorization and never attest to human
  review or hide skipped checks. Disclose substantial AI assistance in the PR
  body so reviewers know how to read the evidence.
- The human owner remains accountable for the complete change.

## Licensing

By contributing, you agree that your contribution is licensed under the
project's [MIT License](LICENSE) and that you have the right to submit it,
including AI-assisted content you are responsible for. Development-only
references (uWebSockets, Autobahn|Testsuite) remain under their upstream
licences and are not redistributed here; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
