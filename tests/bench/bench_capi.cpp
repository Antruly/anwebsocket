/* C ABI microbenchmark: anwebsocket C ABI vs libuvcpp's own WebSocket parser
 * (frame parse/build/mask), uWebSockets UTF-8 validation, and direct zlib.
 *
 * This is a C ABI microbenchmark, not an HttpArena end-to-end result.  The
 * anws lane calls the one-shot public C ABI in include/anwebsocket.h (input
 * copies and result-handle allocation); the anws_ctx lane calls the reusable
 * parser/UTF-8 context APIs (one input copy per feed into context scratch and
 * no per-frame allocation).  The libuvcpp lane compiles its read-only
 * uvcpp_ws_parser.cpp directly into this harness.
 */
#include "anwebsocket.h"

#include <web/uvcpp_ws_parser.h>
#include <WebSocketProtocol.h>
#include <zlib.h>

#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

static volatile uint64_t g_sink = 0;

static uint64_t now_ns() {
    using namespace std::chrono;
    return (uint64_t)duration_cast<nanoseconds>(
               steady_clock::now().time_since_epoch())
        .count();
}

static void print_entry(int idx, const char *tool, uint64_t iters,
                        uint64_t ns) {
    printf("entry %d tool %s iters %llu ns %llu\n", idx, tool,
           (unsigned long long)iters, (unsigned long long)ns);
}

static std::vector<uint8_t> pattern(size_t n, int ascii, uint64_t seed) {
    std::vector<uint8_t> v(n);
    for (size_t i = 0; i < n; ++i) {
        uint64_t x = ((uint64_t)i * 37u + seed + 11u) & 0xffu;
        if (ascii) x = 32u + (x & 63u);
        v[i] = (uint8_t)x;
    }
    return v;
}

static void build_masked_frame(std::vector<uint8_t> &out, int opcode,
                               const uint8_t *payload, size_t n, bool fin,
                               const uint8_t key[4]) {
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
        for (int i = 7; i >= 0; --i)
            out.push_back((uint8_t)(((uint64_t)n >> (i * 8)) & 0xff));
    }
    out.insert(out.end(), key, key + 4);
    size_t base = out.size();
    out.resize(base + n);
    for (size_t i = 0; i < n; ++i) out[base + i] = payload[i] ^ key[i & 3];
}

/* ---- workload 0/1: in-place mask/unmask ---- */

extern "C" __attribute__((noinline)) uint64_t run_anws_mask(
    uint8_t **slots, unsigned nslots, size_t n, const uint8_t key[4],
    uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        uint8_t *p = slots[i & (nslots - 1)];
        anws_mask_inplace(p, n, key, 0);
        sink += p[n - 1];
    }
    return sink;
}

extern "C" __attribute__((noinline)) uint64_t run_uvcpp_mask(
    uint8_t **slots, unsigned nslots, size_t n, const uint8_t key[4],
    uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        uint8_t *p = slots[i & (nslots - 1)];
        uvcpp::uvcpp_ws_parser::mask_inplace((char *)p, n, key, 0);
        sink += p[n - 1];
    }
    return sink;
}

/* ---- workload 2: parse 64 mixed small frames ---- */

extern "C" __attribute__((noinline)) uint64_t run_anws_parse(
    anws_parser parser, uint8_t **slots, unsigned nslots, size_t len,
    uint64_t blocks) {
    uint64_t sink = 0;
    for (uint64_t b = 0; b < blocks; ++b) {
        const uint8_t *data = slots[b & (nslots - 1)];
        size_t off = 0;
        while (off < len) {
            size_t consumed = 0;
            int64_t st = anws_parser_execute(parser, data + off, len - off,
                                             &consumed);
            if (st != ANWS_FRAME_READY || consumed == 0) return ~sink;
            off += consumed;
            anws_result r = anws_parser_take_result(parser);
            if (r <= 0) return ~sink;
            sink ^= anws_result_payload_len(r);
            sink += (uint64_t)anws_result_opcode(r);
            anws_result_free(r);
        }
    }
    return sink;
}

extern "C" __attribute__((noinline)) uint64_t run_anws_ctx_parse(
    anws_pctx ctx, uint8_t **slots, unsigned nslots, size_t len,
    uint64_t blocks) {
    uint64_t sink = 0;
    for (uint64_t b = 0; b < blocks; ++b) {
        const uint8_t *data = slots[b & (nslots - 1)];
        if (anws_ctx_reset(ctx) != ANWS_RC_OK) return ~sink;
        size_t consumed = 0;
        if (anws_ctx_feed(ctx, data, len, &consumed) != ANWS_RC_OK ||
            consumed != len)
            return ~sink;
        for (;;) {
            anws_frame_info info;
            size_t used = 0;
            int64_t st = anws_ctx_step(ctx, &info, &used);
            if (st == ANWS_NEED_MORE) {
                if (used != 0) return ~sink;
                break;
            }
            if (st != ANWS_FRAME_READY || used == 0) return ~sink;
            sink ^= info.payload_len;
            sink += info.opcode;
        }
    }
    return sink;
}

extern "C" __attribute__((noinline)) uint64_t run_uvcpp_parse(
    uvcpp::uvcpp_ws_parser *parser, uint8_t **slots, unsigned nslots,
    size_t len, uint64_t blocks) {
    uint64_t sink = 0;
    for (uint64_t b = 0; b < blocks; ++b) {
        const uint8_t *data = slots[b & (nslots - 1)];
        parser->reset();
        size_t off = 0;
        while (off < len) {
            size_t consumed = parser->execute((const char *)(data + off),
                                              len - off);
            if (consumed == 0) return ~sink;
            off += consumed;
            if (parser->get_state() == uvcpp::ws_parser_state::COMPLETE) {
                const uvcpp::uvcpp_ws_frame &fr =
                    parser->get_current_frame();
                sink ^= (uint64_t)fr.payload.size();
                sink += (uint64_t)(uint8_t)fr.opcode;
                parser->reset();
            } else if (parser->get_state() ==
                       uvcpp::ws_parser_state::PARSE_ERROR) {
                return ~sink;
            }
        }
    }
    return sink;
}

/* ---- workload 3: build masked frame ---- */

extern "C" __attribute__((noinline)) uint64_t run_anws_build(
    uint8_t *out, size_t cap, const uint8_t *payload, size_t len,
    const uint8_t key[4], uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        int64_t w = anws_build_frame(out, cap, ANWS_OPCODE_BINARY, true, 0,
                                     payload, len, key);
        if (w > 0) sink += out[0] + (uint64_t)w;
    }
    return sink;
}

extern "C" __attribute__((noinline)) uint64_t run_uvcpp_build(
    char *out, const uvcpp::uvcpp_ws_frame *frame, uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        size_t w = uvcpp::uvcpp_ws_parser::build_frame(out, *frame);
        if (w > 0) sink += (uint8_t)out[0] + (uint64_t)w;
    }
    return sink;
}

/* ---- workload 4/5: UTF-8 validation ---- */

extern "C" __attribute__((noinline)) uint64_t run_anws_utf8(
    uint8_t **slots, unsigned nslots, size_t n, uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        uint8_t *p = slots[i & (nslots - 1)];
        sink += (uint64_t)anws_utf8_validate(p, n);
    }
    return sink;
}

extern "C" __attribute__((noinline)) uint64_t run_anws_utf8_ctx(
    anws_utf8_ctx ctx, uint8_t **slots, unsigned nslots, size_t n,
    uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        uint8_t *p = slots[i & (nslots - 1)];
        sink += (uint64_t)anws_utf8_ctx_validate(ctx, p, n);
    }
    return sink;
}

extern "C" __attribute__((noinline)) uint64_t run_uws_utf8(
    uint8_t **slots, unsigned nslots, size_t n, uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        uint8_t *p = slots[i & (nslots - 1)];
        sink += (uint64_t)uWS::protocol::isValidUtf8(p, n);
    }
    return sink;
}

/* ---- workload 6: permessage-deflate compress + decompress ---- */

extern "C" __attribute__((noinline)) uint64_t run_anws_deflate(
    anws_pmd srv, anws_pmd cli, const uint8_t *payload, size_t len,
    uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        if (anws_pmd_compress(srv, payload, len) != ANWS_RC_OK) return ~sink;
        size_t clen = (size_t)anws_pmd_output_len(srv);
        const uint8_t *cptr = anws_pmd_output_ptr(srv);
        if (anws_pmd_decompress(cli, cptr, clen, 0) != ANWS_RC_OK)
            return ~sink;
        sink ^= clen + anws_pmd_output_len(cli);
    }
    return sink;
}

struct ZlibState {
    z_stream def;
    z_stream inf;
    std::vector<uint8_t> cbuf;
    std::vector<uint8_t> ibuf;
};

extern "C" __attribute__((noinline)) uint64_t run_zlib_deflate(
    ZlibState *zs, const uint8_t *payload, size_t len, uint64_t iters) {
    uint64_t sink = 0;
    for (uint64_t i = 0; i < iters; ++i) {
        zs->def.next_in = (Bytef *)payload;
        zs->def.avail_in = (uInt)len;
        zs->def.next_out = zs->cbuf.data();
        zs->def.avail_out = (uInt)zs->cbuf.size();
        uLong before = zs->def.total_out;
        int rc = deflate(&zs->def, Z_SYNC_FLUSH);
        if (rc != Z_OK && rc != Z_BUF_ERROR) return ~sink;
        size_t clen = (size_t)(zs->def.total_out - before);
        if (clen < 4) return ~sink;
        zs->inf.next_in = zs->cbuf.data();
        zs->inf.avail_in = (uInt)clen;
        zs->inf.next_out = zs->ibuf.data();
        zs->inf.avail_out = (uInt)zs->ibuf.size();
        rc = inflate(&zs->inf, Z_SYNC_FLUSH);
        if (rc != Z_OK && rc != Z_BUF_ERROR) return ~sink;
        size_t ilen = zs->ibuf.size() - zs->inf.avail_out;
        sink ^= (clen - 4) + ilen;
    }
    return sink;
}

int main(int argc, char **argv) {
    int only = -1;
    const char *mode = "anws";
    int64_t iters_arg = -1;
    int64_t warm_arg = -1;
    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--only") && i + 1 < argc)
            only = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--mode") && i + 1 < argc)
            mode = argv[++i];
        else if (!strcmp(argv[i], "--iters") && i + 1 < argc)
            iters_arg = atoll(argv[++i]);
        else if (!strcmp(argv[i], "--warmup") && i + 1 < argc)
            warm_arg = atoll(argv[++i]);
    }

    const uint8_t key[4] = {0x37, 0xfa, 0x21, 0x3d};

    /* 0/1: mask/unmask ring */
    for (int idx = 0; idx < 2; ++idx) {
        if (only >= 0 && only != idx) continue;
        size_t n = idx == 0 ? 1024 : 65536;
        unsigned slots_n = idx == 0 ? 32 : 4;
        bool anws = !strcmp(mode, "anws");
        bool uvcpp = !strcmp(mode, "uvcpp");
        if (!anws && !uvcpp) continue;
        std::vector<std::vector<uint8_t>> ring(
            slots_n, std::vector<uint8_t>(n + 64));
        auto src = pattern(n, 0, 5);
        for (auto &r : ring) memcpy(r.data(), src.data(), n);
        std::vector<uint8_t *> slots(slots_n);
        for (unsigned i = 0; i < slots_n; ++i) slots[i] = ring[i].data();
        uint64_t def_iters = idx == 0 ? 30000 : 600;
        uint64_t iters = iters_arg > 0 ? (uint64_t)iters_arg : def_iters;
        uint64_t warm = warm_arg >= 0 ? (uint64_t)warm_arg : iters / 10 + 1;
        uint64_t sink = 0;
        if (anws) {
            sink ^= run_anws_mask(slots.data(), slots_n, n, key, warm);
            uint64_t t0 = now_ns();
            sink ^= run_anws_mask(slots.data(), slots_n, n, key, iters);
            uint64_t t1 = now_ns();
            g_sink = sink;
            print_entry(idx, mode, iters, t1 - t0);
        } else {
            sink ^= run_uvcpp_mask(slots.data(), slots_n, n, key, warm);
            uint64_t t0 = now_ns();
            sink ^= run_uvcpp_mask(slots.data(), slots_n, n, key, iters);
            uint64_t t1 = now_ns();
            g_sink = sink;
            print_entry(idx, mode, iters, t1 - t0);
        }
    }

    /* 2: parse mixed small frames */
    if (only < 0 || only == 2) {
        bool anws = !strcmp(mode, "anws");
        bool anws_ctx_mode = !strcmp(mode, "anws_ctx");
        bool uvcpp = !strcmp(mode, "uvcpp");
        if (anws || anws_ctx_mode || uvcpp) {
            std::vector<uint8_t> frames, f;
            const uint8_t hello[] = {'h', 'e', 'l', 'l', 'o'};
            const uint8_t ping[] = {'p'};
            for (int i = 0; i < 64; ++i) {
                if (i & 1)
                    build_masked_frame(f, 9, ping, sizeof(ping), true, key);
                else
                    build_masked_frame(f, 1, hello, sizeof(hello), true, key);
                frames.insert(frames.end(), f.begin(), f.end());
            }
            const unsigned copies = 64;
            std::vector<std::vector<uint8_t>> ring(
                copies, std::vector<uint8_t>(frames.size() + 16));
            for (auto &r : ring) {
                memcpy(r.data(), frames.data(), frames.size());
            }
            std::vector<uint8_t *> rslots(copies);
            for (unsigned i = 0; i < copies; ++i) rslots[i] = ring[i].data();
            uint64_t def_ops = 512000; /* frames */
            uint64_t ops = iters_arg > 0 ? (uint64_t)iters_arg : def_ops;
            uint64_t blocks = (ops + 63) / 64;
            uint64_t warm_blocks = warm_arg >= 0 ? (uint64_t)warm_arg
                                                  : blocks / 10 + 1;
            if (anws) {
                anws_parser p = anws_parser_new_ex(0, ANWS_ROLE_SERVER, 0);
                if (p <= 0) return 2;
                uint64_t sink = 0;
                sink ^= run_anws_parse(p, rslots.data(), copies,
                                       frames.size(), warm_blocks);
                uint64_t t0 = now_ns();
                sink ^= run_anws_parse(p, rslots.data(), copies,
                                       frames.size(), blocks);
                uint64_t t1 = now_ns();
                anws_parser_free(p);
                g_sink = sink;
                print_entry(2, mode, blocks * 64, t1 - t0);
            } else if (anws_ctx_mode) {
                anws_pctx p = anws_ctx_new_ex(0, ANWS_ROLE_SERVER, 0);
                if (p <= 0) return 2;
                uint64_t sink = 0;
                sink ^= run_anws_ctx_parse(p, rslots.data(), copies,
                                           frames.size(), warm_blocks);
                uint64_t t0 = now_ns();
                sink ^= run_anws_ctx_parse(p, rslots.data(), copies,
                                           frames.size(), blocks);
                uint64_t t1 = now_ns();
                anws_ctx_free(p);
                g_sink = sink;
                print_entry(2, mode, blocks * 64, t1 - t0);
            } else {
                uvcpp::uvcpp_ws_parser p;
                uint64_t sink = 0;
                sink ^= run_uvcpp_parse(&p, rslots.data(), copies,
                                        frames.size(), warm_blocks);
                uint64_t t0 = now_ns();
                sink ^= run_uvcpp_parse(&p, rslots.data(), copies,
                                        frames.size(), blocks);
                uint64_t t1 = now_ns();
                g_sink = sink;
                print_entry(2, mode, blocks * 64, t1 - t0);
            }
        }
    }

    /* 3: build a masked frame */
    if (only < 0 || only == 3) {
        bool anws = !strcmp(mode, "anws");
        bool uvcpp = !strcmp(mode, "uvcpp");
        if (anws || uvcpp) {
            size_t n = 256;
            auto payload = pattern(n, 1, 3);
            std::vector<uint8_t> out(n + 32);
            uint64_t def_iters = 200000;
            uint64_t iters = iters_arg > 0 ? (uint64_t)iters_arg : def_iters;
            uint64_t warm = warm_arg >= 0 ? (uint64_t)warm_arg : iters / 10 + 1;
            if (anws) {
                uint64_t sink = 0;
                sink ^= run_anws_build(out.data(), out.size(), payload.data(),
                                       n, key, warm);
                uint64_t t0 = now_ns();
                sink ^= run_anws_build(out.data(), out.size(), payload.data(),
                                       n, key, iters);
                uint64_t t1 = now_ns();
                g_sink = sink;
                print_entry(3, mode, iters, t1 - t0);
            } else {
                uvcpp::uvcpp_ws_frame frame;
                frame.fin = true;
                frame.rsv1 = false;
                frame.opcode = uvcpp::ws_opcode::BINARY;
                frame.masked = true;
                memcpy(frame.mask_key, key, 4);
                frame.payload.set_data((const char *)payload.data(), n);
                if (uvcpp::uvcpp_ws_parser::calc_frame_size(frame) >
                    out.size())
                    return 2;
                uint64_t sink = 0;
                sink ^= run_uvcpp_build((char *)out.data(), &frame, warm);
                uint64_t t0 = now_ns();
                sink ^= run_uvcpp_build((char *)out.data(), &frame, iters);
                uint64_t t1 = now_ns();
                g_sink = sink;
                print_entry(3, mode, iters, t1 - t0);
            }
        }
    }

    /* 4/5: UTF-8 validation */
    for (int which = 0; which < 2; ++which) {
        int idx = 4 + which;
        if (only >= 0 && only != idx) continue;
        size_t n = which == 0 ? 1024 : 65536;
        bool anws = !strcmp(mode, "anws");
        bool anws_ctx_mode = !strcmp(mode, "anws_ctx");
        bool uws = !strcmp(mode, "uws");
        if (!anws && !anws_ctx_mode && !uws) continue;
        unsigned slots_n = which == 0 ? 32 : 4;
        std::vector<std::vector<uint8_t>> ring(
            slots_n, std::vector<uint8_t>(n));
        for (unsigned c = 0; c < slots_n; ++c) {
            auto p = pattern(n, 1, c);
            p[0] = (uint8_t)('a' + (c % 26));
            ring[c] = std::move(p);
        }
        std::vector<uint8_t *> slots(slots_n);
        for (unsigned i = 0; i < slots_n; ++i) slots[i] = ring[i].data();
        uint64_t def_iters = which == 0 ? 80000 : 1200;
        uint64_t iters = iters_arg > 0 ? (uint64_t)iters_arg : def_iters;
        uint64_t warm = warm_arg >= 0 ? (uint64_t)warm_arg : iters / 10 + 1;
        uint64_t sink = 0;
        if (anws) {
            sink ^= run_anws_utf8(slots.data(), slots_n, n, warm);
            uint64_t t0 = now_ns();
            sink ^= run_anws_utf8(slots.data(), slots_n, n, iters);
            uint64_t t1 = now_ns();
            g_sink = sink;
            print_entry(idx, mode, iters, t1 - t0);
        } else if (anws_ctx_mode) {
            anws_utf8_ctx uc = anws_utf8_ctx_new();
            if (uc <= 0) return 2;
            uint64_t sink2 = 0;
            sink2 ^= run_anws_utf8_ctx(uc, slots.data(), slots_n, n, warm);
            uint64_t t0 = now_ns();
            sink2 ^= run_anws_utf8_ctx(uc, slots.data(), slots_n, n, iters);
            uint64_t t1 = now_ns();
            anws_utf8_ctx_free(uc);
            g_sink = sink2;
            print_entry(idx, mode, iters, t1 - t0);
        } else {
            sink ^= run_uws_utf8(slots.data(), slots_n, n, warm);
            uint64_t t0 = now_ns();
            sink ^= run_uws_utf8(slots.data(), slots_n, n, iters);
            uint64_t t1 = now_ns();
            g_sink = sink;
            print_entry(idx, mode, iters, t1 - t0);
        }
    }

    /* 6: permessage-deflate compress+decompress (4 KiB ASCII) */
    if (only < 0 || only == 6) {
        bool anws = !strcmp(mode, "anws");
        bool zlibm = !strcmp(mode, "zlib");
        if (anws || zlibm) {
            auto payload = pattern(4096, 1, 13);
            uint64_t def_iters = 400;
            uint64_t iters = iters_arg > 0 ? (uint64_t)iters_arg : def_iters;
            uint64_t warm = warm_arg >= 0 ? (uint64_t)warm_arg : iters / 10 + 1;
            if (anws) {
                anws_pmd srv = anws_pmd_new(true, false, false, 15, 15, -1);
                anws_pmd cli = anws_pmd_new(false, false, false, 15, 15, -1);
                if (srv <= 0 || cli <= 0) return 2;
                uint64_t sink = 0;
                sink ^= run_anws_deflate(srv, cli, payload.data(), payload.size(),
                                         warm);
                uint64_t t0 = now_ns();
                sink ^= run_anws_deflate(srv, cli, payload.data(), payload.size(),
                                         iters);
                uint64_t t1 = now_ns();
                anws_pmd_free(srv);
                anws_pmd_free(cli);
                g_sink = sink;
                print_entry(6, mode, iters, t1 - t0);
            } else {
                ZlibState zs;
                memset(&zs.def, 0, sizeof(zs.def));
                memset(&zs.inf, 0, sizeof(zs.inf));
                zs.cbuf.resize(8192);
                zs.ibuf.resize(8192);
                if (deflateInit2(&zs.def, 3, Z_DEFLATED, -15, 4,
                                 Z_DEFAULT_STRATEGY) != Z_OK)
                    return 2;
                if (inflateInit2(&zs.inf, -15) != Z_OK) return 2;
                uint64_t sink = 0;
                sink ^= run_zlib_deflate(&zs, payload.data(), payload.size(),
                                         warm);
                uint64_t t0 = now_ns();
                sink ^= run_zlib_deflate(&zs, payload.data(), payload.size(),
                                         iters);
                uint64_t t1 = now_ns();
                deflateEnd(&zs.def);
                inflateEnd(&zs.inf);
                g_sink = sink;
                print_entry(6, mode, iters, t1 - t0);
            }
        }
    }
    return 0;
}
