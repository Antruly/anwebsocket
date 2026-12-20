# Third-party notices

anwebsocket's own source is licensed under the [MIT License](LICENSE).
Third-party components retain their own licences and terms; nothing in this
repository relicenses them.

This file is an inventory with pointers, not a substitute for a licence text.
The authoritative licence for any dependency is the one distributed with it.

## Development-only references (not distributed)

The following projects are used only during development to compare behaviour or
benchmark performance. No source code from them is vendored or distributed in
this repository. `tests/bench/bench_uws.cpp` is a harness written for this
project that includes a separately obtained uWebSockets checkout at build time;
`tests/bench/libusockets.h` is a four-line stub containing only the receive
buffer length macro needed to compile `WebSocketProtocol.h` standalone.

| Component | Version used for validation | Location in workspace | Purpose | Licence |
| --- | --- | --- | --- | --- |
| uWebSockets | workspace snapshot (`WebSocketProtocol.h`) | `~/projects/wsrpc-refs/uwebsockets` | Benchmark comparison in `tests/bench/bench_uws.cpp`; protocol algorithm reference | Apache-2.0 |
| Autobahn\|Testsuite | workspace snapshot (`case/*.py`, `spec/`) | `~/projects/wsrpc-refs/autobahn` | Reference case definitions ported as wire-level vectors in `tests/autobahn_test.py` | Apache-2.0 |

The uWebSockets header is compiled directly from the read-only reference
checkout when `make build-bench` runs; its compiled code is not committed.

## Runtime dependencies

| Component | Purpose | Licence |
| --- | --- | --- |
| OpenSSL (`libcrypto`) | SHA-1 digest for the RFC 6455 `Sec-WebSocket-Accept` value via `ffi/anwebsocket_bridge.c` | Apache-2.0 (OpenSSL 3.x) |
| zlib (`libz`) | Raw DEFLATE/INFLATE streams for RFC 7692 permessage-deflate via the bridge | zlib License |

These shared libraries are linked dynamically by compiled binaries and are not
redistributed in this repository.

## Build and test tooling

Not distributed with this repository:

| Tool | Used for | Licence |
| --- | --- | --- |
| AnLang / AnLangCode (`anlangc`, standard library) | Compiling and checking `.anl` sources and generated IR | MIT |
| LLVM / clang | Native code generation and C/C++ benchmark compilation | Apache-2.0 with LLVM exceptions / Apache-2.0 |
| GNU Make, GNU libc, binutils | Build and test scripts | GPL / LGPL |
| Python 3 | Test harnesses and benchmark orchestration | PSF-2.0 |
| Valgrind / callgrind | Instruction-level profiling used for bottleneck analysis | GPL-2.0-or-later |

## System libraries

The compiled binaries link against the platform C library and math library
(`libc`, `libm`, `libdl`), libcrypto and zlib where required; these are not
redistributed here and their licences attach to the built binary and your
distribution.
