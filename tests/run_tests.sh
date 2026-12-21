#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
make build
./build/logic_test
python3 tests/vectors_test.py
python3 tests/autobahn_test.py
python3 tests/compression_test.py
python3 tests/split_test.py
python3 tests/fuzz_test.py
make capi-test
make conn-extra-test
make e2e-transport-test
if [ -x build/bench_uws ] && [ -x build/bench_anwebsocket ]; then
  echo "bench binaries present; run make bench for 3x15 alternating timings"
else
  echo "bench: skipped (run make build-bench)"
fi
