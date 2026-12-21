ANLANGC ?= /home/zwy/projects/wsrpc-refs/toolchain/anlangc
ANLANG_STD ?= /home/zwy/projects/wsrpc-refs/toolchain/std
ANLANG_INCLUDE_PATH := $(ANLANG_STD)
ANLANG_CLANG ?= $(CURDIR)/scripts/clang_o3.sh
ifeq ($(origin CC),default)
CC := clang
endif
ifeq ($(origin CXX),default)
CXX := clang++
endif
CPU ?= native
UWS_DIR ?= /home/zwy/projects/wsrpc-refs/uwebsockets
LIBUVCPP_DIR ?= /home/zwy/projects/libuvcpp
LIBUVCPP_INC ?= $(LIBUVCPP_DIR)/build-1130/include
AUTOBAHN_DIR ?= /home/zwy/projects/wsrpc-refs/autobahn
export ANLANG_INCLUDE_PATH ANLANG_CLANG

BUILD := build
BUILD_ANL := ./scripts/build_anl.sh
BUILD_LIB := ./scripts/build_lib.sh

.PHONY: all build build-baseline build-bench build-cg build-lib check fmt test logic-test vectors-test \
        autobahn autobahn-matrix compression-test split-test fuzz-test bench lib capi-smoke capi-test bench-capi clean \
        conn-extra-test e2e-transport-test

all: build

prepare:
	@mkdir -p $(BUILD)

build: prepare
	$(BUILD_ANL) src/main.anl $(BUILD)/anwebsocket $(CPU)
	$(BUILD_ANL) tests/logic_test.anl $(BUILD)/logic_test $(CPU)

build-baseline: prepare
	$(BUILD_ANL) tests/bench/bench_anwebsocket.anl $(BUILD)/bench_anwebsocket_baseline baseline

build-cg: prepare
	$(BUILD_ANL) tests/bench/bench_cg.anl $(BUILD)/cg_bench $(CPU)

build-bench: prepare
	$(CXX) -O3 -march=native -std=c++17 -I$(UWS_DIR)/src -Itests/bench \
	  tests/bench/bench_uws.cpp -lz -o $(BUILD)/bench_uws
	$(BUILD_ANL) tests/bench/bench_anwebsocket.anl $(BUILD)/bench_anwebsocket $(CPU)
	$(BUILD_ANL) tests/bench/bench_anwebsocket.anl $(BUILD)/bench_anwebsocket_baseline baseline

check: prepare
	@for f in src/model.anl src/crypto.anl src/utf8val.anl src/mask.anl \
	          src/frame.anl src/deflate.anl src/handshake.anl src/conn.anl \
	          src/main.anl src/capi.anl tests/logic_test.anl tests/bench/bench_anwebsocket.anl; do \
	  $(ANLANGC) ffi-check ffi/x86_64-linux.anlabi ffi/anwebsocket.anlbind "$$f" || exit 1; \
	done

fmt: prepare
	@for f in src/*.anl tests/*.anl tests/bench/*.anl; do \
	  $(ANLANGC) fmt "$$f" "$(BUILD)/fmt_$$(basename $$f)" || exit 1; \
	done

logic-test: build
	./$(BUILD)/logic_test

vectors-test: build
	python3 tests/vectors_test.py

autobahn: build
	python3 tests/autobahn_test.py

autobahn-matrix: lib build
	python3 tests/autobahn_matrix.py

compression-test: build
	python3 tests/compression_test.py

split-test: build
	python3 tests/split_test.py

fuzz-test: build
	python3 tests/fuzz_test.py

test: build logic-test vectors-test autobahn compression-test split-test fuzz-test

bench: build-bench
	REPEATS=3 ROUNDS=15 ./tests/bench/run_bench.sh

lib: $(BUILD)/libanwebsocket.so

$(BUILD)/libanwebsocket.so: src/capi.anl include/anwebsocket.h $(wildcard src/*.anl) ffi/anwebsocket.anlbind ffi/x86_64-linux.anlabi ffi/anwebsocket_bridge.c | prepare
	$(BUILD_LIB) $@ $(CPU)

capi-smoke: lib build
	python3 tests/capi_smoke.py

conn-extra-test: lib prepare
	python3 tests/conn_extra_test.py

e2e-transport-test: lib prepare
	python3 tests/e2e_transport.py

capi-test: capi-smoke
	@if command -v $(CC) >/dev/null 2>&1; then \
		$(CC) -std=c11 -O2 -Wall -Wextra -Werror -Iinclude tests/capi_c_smoke.c \
			-L$(BUILD) -lanwebsocket -Wl,-rpath,'$$ORIGIN' -lz -o $(BUILD)/capi_c_smoke && \
		./$(BUILD)/capi_c_smoke; \
	else \
		echo "capi-test: C compiler '$(CC)' not found; skipped C smoke"; \
	fi

bench-capi: lib prepare
	@if [ -f "$(LIBUVCPP_DIR)/src/web/uvcpp_ws_parser.cpp" ] && [ -f "$(UWS_DIR)/src/WebSocketProtocol.h" ]; then \
		$(CXX) -O3 -g -march=native -std=c++17 -Iinclude -I$(LIBUVCPP_DIR)/src \
			-I$(LIBUVCPP_INC) -I$(UWS_DIR)/src -Itests/bench \
			tests/bench/bench_capi.cpp $(LIBUVCPP_DIR)/src/web/uvcpp_ws_parser.cpp \
			$(LIBUVCPP_DIR)/src/uvcpp/uvcpp_buf.cpp \
			-L$(BUILD) -lanwebsocket -Wl,-rpath,'$$ORIGIN' -lz -o $(BUILD)/bench_capi && \
		python3 tests/bench/bench_capi.py; \
	else \
		echo "bench-capi: skipped (libuvcpp or uWebSockets reference sources not found)"; \
	fi

clean:
	rm -rf $(BUILD)
