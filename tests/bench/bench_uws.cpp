/*
 * Benchmark harness for uWebSockets' standalone WebSocketProtocol.h.
 *
 * WebSocketProtocol.h is the high-performance frame codec/parser used by
 * uWebSockets (Apache-2.0).  The header is included unmodified from the
 * read-only reference checkout; this harness supplies the small Impl callback
 * interface it expects and measures the same protocol-layer workloads as
 * tests/bench/bench_anwebsocket.anl:
 *
 *   mask_unmask_1k / mask_unmask_64k : in-place unmask (unmaskImprecise8/4)
 *   frame_parse_small                : consume() over mixed small frames
 *   text_utf8_1k / text_utf8_64k     : uWS::protocol::isValidUtf8
 *   echo_roundtrip_1k / 64k          : consume masked frame + formatMessage
 *   fragment_reassembly_64k          : consume 64 x 1 KiB fragments into buffer
 *   permessage_deflate_4k            : zlib raw deflate/inflate one-shot loop
 *                                      (C++/zlib baseline; uWS PerMessageDeflate
 *                                      is not instantiated here)
 *
 * Input buffers are restored between iterations from a ring of copies so the
 * in-place unmasking/consume cost is measured without a per-iteration memcpy.
 */
#include <libusockets.h>
#include <WebSocketProtocol.h>

#include <zlib.h>

#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string_view>
#include <vector>

struct BenchUser {
    uint8_t *out = nullptr;
    size_t cap = 0;
    size_t len = 0;
    size_t frames = 0;
    size_t errors = 0;
};

struct BenchImpl {
    static bool setCompressed(uWS::WebSocketState<true> *, void *) { return false; }
    static void forceClose(uWS::WebSocketState<true> *, void *user,
                           std::string_view = {}) {
        ((BenchUser *)user)->errors++;
    }
    static bool refusePayloadLength(uint64_t, uWS::WebSocketState<true> *, void *) {
        return false;
    }
    static bool handleFragment(char *data, size_t length, unsigned int,
                               int opCode, bool, uWS::WebSocketState<true> *,
                               void *user) {
        BenchUser *b = (BenchUser *)user;
        b->frames++;
        if (opCode < 3 && b->out != nullptr) {
            if (b->len + length <= b->cap) {
                memcpy(b->out + b->len, data, length);
                b->len += length;
            }
        }
        return false;
    }
};

using WSProtocol = uWS::WebSocketProtocol<true, BenchImpl>;

/* Expose the protected in-place unmask helpers for the mask benchmark. */
struct MaskAccess : WSProtocol {
    static void unmask8(char *src, uint64_t mask, unsigned int len) {
        unmaskImprecise8<0>(src, mask, len);
    }
    static void unmask4(char *src, uint32_t mask, unsigned int len) {
        unmaskImprecise4<0>(src, mask, len);
    }
};

static volatile uint64_t g_sink = 0;

static uint64_t now_ns() {
    using namespace std::chrono;
    return (uint64_t)duration_cast<nanoseconds>(
               steady_clock::now().time_since_epoch())
        .count();
}

static void build_frame(std::vector<uint8_t> &out, int opcode,
                        const uint8_t *payload, size_t n, bool fin = true) {
    out.clear();
    out.push_back((uint8_t)((fin ? 0x80 : 0) | (opcode & 0x0f)));
    if (n < 126) {
        out.push_back((uint8_t)(0x80 | n));
    } else if (n <= 0xffff) {
        out.push_back(0x80 | 126);
        out.push_back((uint8_t)(n >> 8));
        out.push_back((uint8_t)n);
    } else {
        out.push_back(0x80 | 127);
        for (int i = 7; i >= 0; --i) out.push_back((uint8_t)(((uint64_t)n >> (i * 8)) & 0xff));
    }
    const uint8_t key[4] = {0x37, 0xfa, 0x21, 0x3d};
    out.insert(out.end(), key, key + 4);
    size_t base = out.size();
    out.resize(base + n);
    for (size_t i = 0; i < n; ++i) out[base + i] = payload[i] ^ key[i & 3];
}

static void print_entry(int idx, uint64_t iters, uint64_t ns) {
    printf("entry %d iters %llu ns %llu\n", idx, (unsigned long long)iters,
           (unsigned long long)ns);
}

static std::vector<uint8_t> pattern(size_t n, int ascii) {
    std::vector<uint8_t> v(n);
    for (size_t i = 0; i < n; ++i) {
        v[i] = ascii ? (uint8_t)(32 + (i * 37 + 11) % 95)
                     : (uint8_t)((i * 37 + 11) & 0xff);
    }
    return v;
}

int main() {
    const char *bench_index = getenv("BENCH_INDEX");
    int only = bench_index ? atoi(bench_index) : -1;
    /* 0, 1: in-place unmask 1 KiB / 64 KiB.  unmask8 writes 8-byte chunks
       one past the end, so keep extra padding. */
    for (int which = 0; which < 2; ++which) {
        if (only >= 0 && only != which) continue;
        size_t n = which == 0 ? 1024 : 65536;
        /* Rotate over a small ring of buffers so the optimizer cannot promote
           the in-place unmasked bytes into registers across outer iterations
           (which would measure register shuffling rather than L1 load/store
           bandwidth).  The ring contents do not need restoring: the workload
           evaluates XOR in place and only folds one byte into the sink. */
        const unsigned slots = which == 0 ? 32u : 4u;
        std::vector<std::vector<uint8_t>> ring(
            slots, std::vector<uint8_t>(n + 64));
        auto src = pattern(n, 0);
        for (unsigned c = 0; c < slots; ++c)
            memcpy(ring[c].data(), src.data(), n);
        uint64_t mask = 0x3d21fa37ULL | (0x3d21fa37ULL << 32);
        uint64_t outer = which == 0 ? 40000 : 600;
        uint64_t total = 0;
        /* warmup */
        for (uint64_t i = 0; i < outer / 10 + 1; ++i)
            MaskAccess::unmask8((char *)ring[i & (slots - 1)].data(), mask, (unsigned)n);
        uint64_t t0 = now_ns();
        for (uint64_t i = 0; i < outer; ++i) {
            unsigned slot = (unsigned)(i & (slots - 1));
            MaskAccess::unmask8((char *)ring[slot].data(), mask, (unsigned)n);
            total += ring[slot][n - 1];
        }
        uint64_t t1 = now_ns();
        g_sink = total;
        print_entry(which, outer, t1 - t0);
    }

    /* 2: mixed small frames parse.  64 frames per outer iteration. */
    if (only < 0 || only == 2) {
        std::vector<uint8_t> frames;
        std::vector<uint8_t> f;
        std::vector<uint8_t> hello = {'h', 'e', 'l', 'l', 'o'};
        std::vector<uint8_t> ping = {'p'};
        for (int i = 0; i < 64; ++i) {
            if (i & 1) build_frame(f, 9, ping.data(), ping.size());
            else build_frame(f, 1, hello.data(), hello.size());
            frames.insert(frames.end(), f.begin(), f.end());
        }
        const int copies = 64;
        std::vector<std::vector<uint8_t>> ring(copies,
                                               std::vector<uint8_t>(frames.size() + 64));
        for (int c = 0; c < copies; ++c)
            memcpy(ring[c].data(), frames.data(), frames.size());
        uint64_t outer = 8000;
        uint64_t total_frames = 0;
        BenchUser bu;
        for (int c = 0; c < 16; ++c) {
            uWS::WebSocketState<true> st;
            bu.frames = 0;
            WSProtocol::consume((char *)ring[c].data(), (unsigned)frames.size(), &st, &bu);
        }
        uint64_t t0 = now_ns();
        for (uint64_t it = 0; it < outer; ++it) {
            int slot = (int)((it + 16) % copies);
            if (slot == 0) {
                /* restore the ring once per wrap-around */
                for (int c = 0; c < copies; ++c)
                    memcpy(ring[c].data(), frames.data(), frames.size());
                slot = 0;
            }
            uWS::WebSocketState<true> st;
            bu.frames = 0;
            WSProtocol::consume((char *)ring[slot].data(), (unsigned)frames.size(), &st, &bu);
            total_frames += bu.frames;
        }
        uint64_t t1 = now_ns();
        if (total_frames == 0) printf("err\n");
        print_entry(2, outer * 64, t1 - t0);
    }

    /* 3, 4: UTF-8 validation of ASCII text.  A ring of distinct blocks plus a
       compiler barrier prevents the pure validator from being hoisted. */
    for (int which = 0; which < 2; ++which) {
        if (only >= 0 && only != 3 + which) continue;
        size_t n = which == 0 ? 1024 : 65536;
        const int copies = 64;
        std::vector<std::vector<uint8_t>> ring(copies, pattern(n, 1));
        for (int c = 0; c < copies; ++c) ring[c][0] = (uint8_t)('a' + (c % 26));
        uint64_t iters = which == 0 ? 120000 : 2500;
        uint64_t acc = 0;
        for (uint64_t i = 0; i < iters / 10 + 1; ++i)
            acc += uWS::protocol::isValidUtf8(ring[i & 63].data(), n);
        uint64_t t0 = now_ns();
        for (uint64_t i = 0; i < iters; ++i) {
            asm volatile("" ::: "memory");
            acc += uWS::protocol::isValidUtf8(ring[i & 63].data(), n);
        }
        uint64_t t1 = now_ns();
        g_sink = acc;
        print_entry(3 + which, iters, t1 - t0);
    }

    /* 5, 6: echo roundtrip: parse masked text frame, then format an unmasked
       text response from the received payload. */
    for (int which = 0; which < 2; ++which) {
        if (only >= 0 && only != 5 + which) continue;
        size_t n = which == 0 ? 1024 : 65536;
        auto payload = pattern(n, 1);
        std::vector<uint8_t> frame;
        build_frame(frame, 1, payload.data(), payload.size());
        const int copies = which == 0 ? 32 : 16;
        std::vector<std::vector<uint8_t>> ring(
            copies, std::vector<uint8_t>(frame.size() + 128));
        for (int c = 0; c < copies; ++c)
            memcpy(ring[c].data(), frame.data(), frame.size());
        std::vector<uint8_t> out(n + 128);
        BenchUser bu;
        bu.out = out.data();
        bu.cap = out.size();
        uint64_t iters = which == 0 ? 8000 : 260;
        uint64_t acc = 0;
        for (uint64_t it = 0; it < iters / 10 + 1; ++it) {
            uWS::WebSocketState<true> st;
            bu.len = 0;
            bu.errors = 0;
            WSProtocol::consume((char *)ring[it % copies].data(), (unsigned)frame.size(), &st, &bu);
            size_t m = uWS::protocol::formatMessage<true>((char *)out.data(), (const char *)bu.out, bu.len,
                                                         uWS::TEXT, bu.len, false, true);
            acc += m;
        }
        uint64_t t0 = now_ns();
        for (uint64_t it = 0; it < iters; ++it) {
            int slot = (int)((it + iters / 10 + 1) % copies);
            if (slot == 0) {
                for (int c = 0; c < copies; ++c)
                    memcpy(ring[c].data(), frame.data(), frame.size());
                slot = 0;
            }
            uWS::WebSocketState<true> st;
            bu.len = 0;
            bu.errors = 0;
            WSProtocol::consume((char *)ring[slot].data(), (unsigned)frame.size(), &st, &bu);
            size_t m = uWS::protocol::formatMessage<true>((char *)out.data(), (const char *)bu.out, bu.len,
                                                         uWS::TEXT, bu.len, false, true);
            acc += m + bu.errors;
        }
        uint64_t t1 = now_ns();
        g_sink = acc;
        print_entry(5 + which, iters, t1 - t0);
    }

    /* 7: fragmented 64 KiB message (64 x 1 KiB frames) reassembled by the
       Impl callback into a contiguous buffer. */
    if (only < 0 || only == 7) {
        size_t chunk = 1024, count = 64;
        auto payload = pattern(chunk * count, 1);
        std::vector<uint8_t> frames;
        std::vector<uint8_t> f;
        for (size_t i = 0; i < count; ++i) {
            bool fin = i + 1 == count;
            build_frame(f, i == 0 ? 1 : 0, payload.data() + i * chunk, chunk, fin);
            frames.insert(frames.end(), f.begin(), f.end());
        }
        const int copies = 32;
        std::vector<std::vector<uint8_t>> ring(
            copies, std::vector<uint8_t>(frames.size() + 128));
        for (int c = 0; c < copies; ++c)
            memcpy(ring[c].data(), frames.data(), frames.size());
        std::vector<uint8_t> out(chunk * count + 128);
        BenchUser bu;
        bu.out = out.data();
        bu.cap = out.size();
        uint64_t iters = 240;
        uint64_t acc = 0;
        for (uint64_t it = 0; it < iters / 10 + 1; ++it) {
            uWS::WebSocketState<true> st;
            bu.len = 0;
            bu.errors = 0;
            WSProtocol::consume((char *)ring[it % copies].data(), (unsigned)frames.size(), &st, &bu);
            acc += bu.len + bu.errors;
        }
        uint64_t t0 = now_ns();
        for (uint64_t it = 0; it < iters; ++it) {
            int slot = (int)((it + iters / 10 + 1) % copies);
            if (slot == 0) {
                for (int c = 0; c < copies; ++c)
                    memcpy(ring[c].data(), frames.data(), frames.size());
                slot = 0;
            }
            uWS::WebSocketState<true> st;
            bu.len = 0;
            bu.errors = 0;
            WSProtocol::consume((char *)ring[slot].data(), (unsigned)frames.size(), &st, &bu);
            acc += bu.len + bu.errors;
        }
        uint64_t t1 = now_ns();
        g_sink = acc;
        print_entry(7, iters, t1 - t0);
    }

    /* 8: raw deflate/inflate of a 4 KiB message with persistent contexts,
       using zlib directly (the same library the AnLang FFI bridge calls). */
    if (only < 0 || only == 8) {
        auto payload = pattern(4096, 1);
        z_stream def{}, inf{};
        deflateInit2(&def, Z_DEFAULT_COMPRESSION, Z_DEFLATED, -15, 8, Z_DEFAULT_STRATEGY);
        inflateInit2(&inf, -15);
        std::vector<uint8_t> cbuf(8192), ibuf(16384);
        uint64_t iters = 400;
        uint64_t acc = 0;
        auto one = [&]() {
            def.next_in = payload.data();
            def.avail_in = (uInt)payload.size();
            def.next_out = cbuf.data();
            def.avail_out = (uInt)cbuf.size();
            uLong before = def.total_out;
            deflate(&def, Z_SYNC_FLUSH);
            size_t clen = (size_t)(def.total_out - before);
            inf.next_in = cbuf.data();
            inf.avail_in = (uInt)clen;
            inf.next_out = ibuf.data();
            inf.avail_out = (uInt)ibuf.size();
            inflate(&inf, Z_SYNC_FLUSH);
            acc += ibuf.size() - inf.avail_out;
        };
        for (int i = 0; i < 20; ++i) one();
        uint64_t t0 = now_ns();
        for (uint64_t i = 0; i < iters; ++i) one();
        uint64_t t1 = now_ns();
        g_sink = acc;
        deflateEnd(&def);
        inflateEnd(&inf);
        print_entry(8, iters, t1 - t0);
    }

    return 0;
}
