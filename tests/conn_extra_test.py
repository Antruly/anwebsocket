#!/usr/bin/env python3
"""Extra connection-layer, streaming, compression and close/error tests."""
import ctypes
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from capi_smoke import (Capi, ConnOptions, ServerOptions, ClientOptions,
                        LIB, u8p, szp)
from wslib import (frame, frame_binary, frame_text, frame_ping,
                   frame_pong, frame_close)

PASS = 0
FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def opts(role, deflate=False, noctx=False, frag=0, max_msg=0, seed=1):
    o = ConnOptions()
    o.max_frame = 0
    o.max_message = max_msg
    o.auto_fragment_size = frag
    o.close_timeout_ms = 1000
    o.role = role
    o.flags = 1 | 2 | 8
    if deflate:
        o.flags |= 16
        if noctx:
            o.flags |= 32 | 64
    o.mask_seed = seed
    o.client_max_window_bits = 15
    o.server_max_window_bits = 15
    return o


def pmd_handshake(c, noctx=False, swb=15, cwb=15, sopt_swb=15):
    co = ClientOptions()
    host, target = b"example.com", b"/"
    co.host = host
    co.host_len = len(host)
    co.target = target
    co.target_len = len(target)
    co.offer_deflate = 1
    co.client_no_context_takeover = 1 if noctx else 0
    co.server_no_context_takeover = 1 if noctx else 0
    co.client_max_window_bits = cwb
    co.server_max_window_bits = swb
    hq = c.lib.anws_handshake_client_request(None, 0, ctypes.byref(co))
    req = c.hs_str(hq, 0)
    key = c.hs_str(hq, 3)
    so = ServerOptions()
    so.max_header_bytes = 65536
    so.enable_deflate = 1
    so.no_context_takeover = 1 if noctx else 0
    so.server_max_window_bits = sopt_swb
    so.client_max_window_bits = 15
    rp = ctypes.c_char_p(req)
    hsr = c.lib.anws_handshake_server(ctypes.cast(rp, u8p), len(req),
                                      ctypes.byref(so))
    resp = c.hs_str(hsr, 0)
    pp = ctypes.c_char_p(resp)
    kp = ctypes.c_char_p(key)
    hcl = c.lib.anws_handshake_client_parse(
        ctypes.cast(pp, u8p), len(resp), ctypes.cast(kp, u8p), len(key),
        ctypes.byref(co))
    return hq, hsr, hcl


def conn_pair(c, role_opts_s, role_opts_c, hs_s=None, hs_c=None):
    s = c.lib.anws_conn_new(ctypes.byref(role_opts_s))
    cl = c.lib.anws_conn_new(ctypes.byref(role_opts_c))
    assert s > 0 and cl > 0
    if hs_s is not None:
        assert c.lib.anws_conn_apply_handshake(s, hs_s) == 0
    if hs_c is not None:
        assert c.lib.anws_conn_apply_handshake(cl, hs_c) == 0
    return s, cl


def send_stream(c, conn, opcode, chunks, check_rc=True):
    rc = c.lib.anws_conn_send_begin(conn, opcode)
    if check_rc:
        assert rc == 0, rc
    for ch in chunks:
        used = ctypes.c_size_t(0)
        p = ctypes.c_char_p(ch)
        rc = c.lib.anws_conn_send_write(
            conn, ctypes.cast(p, u8p), len(ch), ctypes.byref(used))
        if check_rc:
            assert rc == 0 and used.value == len(ch), (rc, used.value, len(ch))
        out = c.conn_out(conn)
        if out:
            yield out
    rc = c.lib.anws_conn_send_end(conn)
    if check_rc:
        assert rc == 0, rc
    out = c.conn_out(conn)
    if out:
        yield out


def test_streaming_pmd(c):
    for noctx in (False, True):
        hq, hsr, hcl = pmd_handshake(c, noctx=noctx)
        check(c.lib.anws_hs_deflate(hsr) == 1 and
              c.lib.anws_hs_deflate(hcl) == 1,
              "stream pmd handshake noctx=%d" % noctx)
        so = opts(0, deflate=True, noctx=noctx, frag=512)
        co = opts(1, deflate=True, noctx=noctx, frag=256)
        sc, cc = conn_pair(c, so, co, hsr, hcl)
        payload = (b'{"extra":"stream","n":12345}' * 4000)  # 112000 bytes
        complete = []
        frags = 0
        for wire in send_stream(c, cc, 1, [payload[i:i + 1700]
                                         for i in range(0, len(payload), 1700)]):
            check(c.conn_feed(sc, wire) == len(wire),
                  "stream pmd feed noctx=%d" % noctx)
            for ev in c.conn_events(sc):
                if ev[0] == 7:
                    check(False, "stream pmd error noctx=%d code=%d" %
                          (noctx, ev[2]))
                if ev[0] == 2:
                    frags += 1
                if ev[0] == 3:
                    complete.append(ev[4])
        check(complete == [payload] and frags >= 2,
              "stream pmd complete noctx=%d frags=%d" % (noctx, frags))
        # Echo back from server with a different chunking.
        got = []
        for wire in send_stream(c, sc, 1, [payload[i:i + 2000]
                                         for i in range(0, len(payload), 2000)]):
            c.conn_feed(cc, wire)
        for ev in c.conn_events(cc):
            if ev[0] == 3:
                got.append(ev[4])
        check(got == [payload], "stream pmd echo noctx=%d" % noctx)
        c.lib.anws_conn_free(sc)
        c.lib.anws_conn_free(cc)
        for h in (hq, hsr, hcl):
            c.lib.anws_hs_free(h)


def test_streaming_bomb(c):
    hq, hsr, hcl = pmd_handshake(c, noctx=False)
    so = opts(0, deflate=True, max_msg=40000)
    co = opts(1, deflate=True)
    sc, cc = conn_pair(c, so, co, hsr, hcl)
    payload = b"A" * 250000
    saw_err = False
    for wire in send_stream(c, cc, 2, [payload[i:i + 4096]
                                     for i in range(0, len(payload), 4096)]):
        c.conn_feed(sc, wire)
        for ev in c.conn_events(sc):
            if ev[0] == 7:
                saw_err = True
    check(saw_err and c.lib.anws_conn_state(sc) == 3,
          "streaming compressed max_message cap (bomb) rejected")
    c.lib.anws_conn_free(sc)
    c.lib.anws_conn_free(cc)
    for h in (hq, hsr, hcl):
        c.lib.anws_hs_free(h)


def test_direct_multi_and_control(c):
    so = opts(0)
    sc = c.lib.anws_conn_new(ctypes.byref(so))
    # Two complete messages in one feed exercise the direct input path.
    msg1 = b"first direct message"
    msg2 = b"second direct message"
    wire = (frame_text(msg1, mask=b"\x37\xfa\x21\x3d") +
            frame_binary(b"\x00\xff\x10", mask=b"\x01\x02\x03\x04"))
    c.conn_feed(sc, wire)
    evs = c.conn_events(sc)
    completes = [e[4] for e in evs if e[0] == 3]
    check(completes == [msg1, b"\x00\xff\x10"],
          "two messages in one feed (direct path): %r" % completes)
    # Interleaved ping in a fragmented message; auto pong preserved.
    frag_stream = (frame(1, b"abc", fin=False, mask=b"\x37\xfa\x21\x3d") +
                   frame_ping(b"p", mask=b"\x37\xfa\x21\x3d") +
                   frame(0, b"def", fin=True, mask=b"\x37\xfa\x21\x3d"))
    c.conn_feed(sc, frag_stream)
    evs = c.conn_events(sc)
    completes = [e[4] for e in evs if e[0] == 3]
    check(completes == [b"abcdef"], "fragmented message with ping: %r" % completes)
    pong = c.conn_out(sc)
    check(pong == b"\x8a\x01p", "auto pong payload/header: %r" % pong)
    # Invalid UTF-8 across fragments fails with error event and closes.
    bad = (frame(1, b"\xc3", fin=False, mask=b"\x37\xfa\x21\x3d") +
           frame(0, b"\x28", fin=True, mask=b"\x37\xfa\x21\x3d"))
    c.conn_feed(sc, bad)
    evs = c.conn_events(sc)
    check(any(e[0] == 7 and e[2] == 2 for e in evs) and
          c.lib.anws_conn_state(sc) == 3,
          "invalid UTF-8 across fragments error")
    c.lib.anws_conn_free(sc)


def test_multi_offer_and_window8(c):
    # Explicit multi-offer list: first offer window=8 rejected, second used.
    co = ClientOptions()
    host, target = b"example.com", b"/"
    co.host = host
    co.host_len = len(host)
    co.target = target
    co.target_len = len(target)
    offers = (b"permessage-deflate; server_max_window_bits=8, "
              b"permessage-deflate; server_max_window_bits=11; "
              b"client_max_window_bits=10")
    co.extensions = offers
    co.extensions_len = len(offers)
    hq = c.lib.anws_handshake_client_request(
        ctypes.cast(ctypes.c_char_p(b"dGhlIHNhbXBsZSBub25jZQ=="), u8p), 24,
        ctypes.byref(co))
    req = c.hs_str(hq, 0)
    so = ServerOptions()
    so.max_header_bytes = 65536
    so.enable_deflate = 1
    so.server_max_window_bits = 15
    so.client_max_window_bits = 15
    rp = ctypes.c_char_p(req)
    hsr = c.lib.anws_handshake_server(ctypes.cast(rp, u8p), len(req),
                                      ctypes.byref(so))
    check(c.lib.anws_hs_ok(hsr) == 1 and c.lib.anws_hs_deflate(hsr) == 1 and
          c.lib.anws_hs_server_max_window_bits(hsr) == 11 and
          c.lib.anws_hs_client_max_window_bits(hsr) == 10,
          "multi-offer skips window 8, selects 11/10")
    # Server option window bits 8 must never be advertised (zlib floor 9).
    so2 = ServerOptions()
    so2.max_header_bytes = 65536
    so2.enable_deflate = 1
    so2.server_max_window_bits = 8
    so2.client_max_window_bits = 8
    co2 = ClientOptions()
    co2.host = host
    co2.host_len = len(host)
    co2.target = target
    co2.target_len = len(target)
    co2.offer_deflate = 1
    co2.client_max_window_bits = 15
    co2.server_max_window_bits = 15
    hq2 = c.lib.anws_handshake_client_request(None, 0, ctypes.byref(co2))
    req2 = c.hs_str(hq2, 0)
    rp2 = ctypes.c_char_p(req2)
    hsr2 = c.lib.anws_handshake_server(ctypes.cast(rp2, u8p), len(req2),
                                       ctypes.byref(so2))
    check(c.lib.anws_hs_ok(hsr2) == 1 and c.lib.anws_hs_deflate(hsr2) == 1 and
          c.lib.anws_hs_server_max_window_bits(hsr2) >= 9 and
          c.lib.anws_hs_client_max_window_bits(hsr2) >= 9,
          "server window bits option 8 rounded to >=9")
    # Direct zlib context constructors clamp 8..15 to 9..15 / reject PMD 8.
    dc = c.lib.anws_deflate_ctx_new(8, -1)
    ic = c.lib.anws_inflate_ctx_new(8)
    check(dc > 0 and ic > 0, "raw zlib ctx accepts window bits 8 clamped to 9")
    c.lib.anws_deflate_ctx_free(dc)
    c.lib.anws_inflate_ctx_free(ic)
    check(c.lib.anws_pmd_new(True, False, False, 8, 15, -1) == 0,
          "pmd constructor rejects window bits 8")
    for h in (hq, hsr, hq2, hsr2):
        c.lib.anws_hs_free(h)


def test_mask_csprng_and_events(c):
    o = opts(1)
    o.mask_seed = 0
    conn = c.lib.anws_conn_new(ctypes.byref(o))
    keys = set()
    for i in range(6):
        payload = b"csprng mask key test"
        p = ctypes.c_char_p(payload)
        assert c.lib.anws_conn_send_text(conn, ctypes.cast(p, u8p),
                                         len(payload)) == 0
        wire = c.conn_out(conn)
        keys.add(wire[2:6])
    check(len(keys) == 6, "default mask keys differ across frames (CSPRNG)")
    # Descriptor size query / too-small preserves outbox; exact read clears.
    n = ctypes.c_size_t(0)
    p = ctypes.c_char_p(b"x" * 100)
    assert c.lib.anws_conn_send_binary(conn, ctypes.cast(p, u8p), 100) == 0
    wlen = c.lib.anws_conn_out_len(conn)
    check(wlen == 106, "deferred outbox length query %d" % wlen)
    small = ctypes.create_string_buffer(4)
    rc = c.lib.anws_conn_out_read(conn, ctypes.cast(small, u8p), 4,
                                  ctypes.byref(n))
    check(rc == -3 and n.value == wlen and c.lib.anws_conn_out_len(conn) == wlen,
          "too-small out_read preserves deferred outbox")
    wire = c.conn_out(conn)
    check(len(wire) == wlen and c.lib.anws_conn_out_len(conn) == 0,
          "deferred out_read drains")
    c.lib.anws_conn_free(conn)



def test_direct_inline_reuse_and_tail(c):
    KEY = b"\x37\xfa\x21\x3d"
    so = opts(0)
    sc = c.lib.anws_conn_new(ctypes.byref(so))
    # Several complete inline messages before polling exercise inline-arena
    # overwrite protection (queued spans are detached into owned copies).
    payloads = [b"", b"one", b"x" * 63, bytes(range(64)), b"m" * 1024]
    wire = b"".join(frame_text(p, mask=KEY) for p in payloads)
    check(c.conn_feed(sc, wire) == len(wire), "inline reuse feed consumed")
    evs = c.conn_events(sc)
    comp = [e[4] for e in evs if e[0] == 3]
    check(comp == payloads, "inline reuse preserves queued event spans")
    # Direct data frames followed by an incomplete tail transition to the
    # buffered receive path without losing ordering.
    fbeta = frame_text(b"beta", mask=KEY)
    mixed = frame_text(b"alpha", mask=KEY) + fbeta[:7]
    check(c.conn_feed(sc, mixed) == len(mixed), "direct+partial feed")
    evs = c.conn_events(sc)
    comp = [e[4] for e in evs if e[0] == 3]
    check(comp == [b"alpha"] and not any(e[0] == 7 for e in evs),
          "direct frame followed by partial tail")
    rest = fbeta[7:]
    check(c.conn_feed(sc, rest) == len(rest), "partial tail completion feed")
    evs = c.conn_events(sc)
    comp = [e[4] for e in evs if e[0] == 3]
    check(comp == [b"beta"], "partial tail completes next feed")
    c.lib.anws_conn_free(sc)


def test_direct_control_and_close(c):
    KEY = b"\x37\xfa\x21\x3d"
    so = opts(0)
    sc = c.lib.anws_conn_new(ctypes.byref(so))
    ping = frame_ping(b"ping!", mask=KEY)
    pong = frame_pong(b"pong!", mask=KEY)
    check(c.conn_feed(sc, ping + pong) == len(ping + pong),
          "direct ping+pong feed consumed")
    evs = c.conn_events(sc)
    check([e[0] for e in evs] == [4, 5] and
          evs[0][4] == b"ping!" and evs[1][4] == b"pong!",
          "direct ping/pong events: %r" % (evs,))
    check(c.conn_out(sc) == b"\x8a\x05ping!", "direct auto pong frame")
    # Close frame from open state: close event, auto close reply, closed state.
    cl = frame_close(1000, b"bye", mask=KEY)
    check(c.conn_feed(sc, cl) == len(cl), "direct close feed")
    evs = c.conn_events(sc)
    check(len(evs) == 1 and evs[0][0] == 6 and evs[0][2] == 1000 and
          evs[0][5] == b"bye", "direct close event: %r" % (evs,))
    check(c.lib.anws_conn_state(sc) == 2, "direct close state closed")
    reply = c.conn_out(sc)
    check(reply.startswith(b"\x88") and reply.endswith(b"\x03\xe8"),
          "direct close auto reply: %r" % (reply,))
    c.lib.anws_conn_free(sc)
    # Close reply received in close_sent state still surfaces close event.
    sc2 = c.lib.anws_conn_new(ctypes.byref(so))
    check(c.lib.anws_conn_send_close(sc2, 1000, b"bye", 3) == 0,
          "send close before peer reply")
    c.conn_out(sc2)
    check(c.conn_feed(sc2, cl) == len(cl), "close_sent feed close")
    evs = c.conn_events(sc2)
    check(len(evs) == 1 and evs[0][0] == 6 and evs[0][2] == 1000 and
          evs[0][5] == b"bye", "close_sent event: %r" % (evs,))
    check(c.lib.anws_conn_state(sc2) == 2, "close_sent state closed")
    c.lib.anws_conn_free(sc2)


def test_direct_errors(c):
    KEY = b"\x37\xfa\x21\x3d"
    so = opts(0)
    # Invalid UTF-8 in a complete direct text frame.
    sc = c.lib.anws_conn_new(ctypes.byref(so))
    bad = frame_text(b"ok\xff", mask=KEY)
    check(c.conn_feed(sc, bad) == len(bad), "invalid utf8 direct feed")
    evs = c.conn_events(sc)
    check(len(evs) == 1 and evs[0][0] == 7 and evs[0][2] == 2 and
          c.lib.anws_conn_state(sc) == 3,
          "invalid utf8 direct error event: %r" % (evs,))
    c.lib.anws_conn_free(sc)
    # One-byte close payload is invalid close (err_invalid_close = 5).
    sc2 = c.lib.anws_conn_new(ctypes.byref(so))
    badc = frame(8, b"x", mask=KEY)
    check(c.conn_feed(sc2, badc) == len(badc), "invalid close direct feed")
    evs = c.conn_events(sc2)
    check(len(evs) == 1 and evs[0][0] == 7 and evs[0][2] == 5 and
          c.lib.anws_conn_state(sc2) == 3,
          "invalid close direct error event: %r" % (evs,))
    c.lib.anws_conn_free(sc2)


def test_stream_large_roundtrip(c):
    # 150 KiB streamed in 3 KiB chunks crosses the in-place pending-buffer
    # compaction threshold (64 KiB) without allocation churn or loss.
    so = opts(0)
    co = opts(1)
    sender = c.lib.anws_conn_new(ctypes.byref(so))
    receiver = c.lib.anws_conn_new(ctypes.byref(co))
    payload = bytes((i * 29 + 7) & 0xff for i in range(150000))
    comp = []
    for wire in send_stream(c, sender, 2, [payload[i:i + 3000]
                                          for i in range(0, len(payload), 3000)]):
        if c.conn_feed(receiver, wire) != len(wire):
            check(False, "stream large feed consumed")
        for ev in c.conn_events(receiver):
            if ev[0] == 7:
                check(False, "stream large error %d" % ev[2])
            if ev[0] == 2:
                pass
            if ev[0] == 3:
                comp.append(ev[4])
    check(comp == [payload], "stream large 150 KiB roundtrip")
    c.lib.anws_conn_free(sender)
    c.lib.anws_conn_free(receiver)


def test_pmd_noctx_multi_message(c):
    hq, hsr, hcl = pmd_handshake(c, noctx=True)
    so = opts(0, deflate=True, noctx=True)
    co = opts(1, deflate=True, noctx=True)
    sc, cc = conn_pair(c, so, co, hsr, hcl)
    msgs = [b"A" * 4096, b"B" * 4096, b"A" * 4096]
    for m in msgs:
        p = ctypes.c_char_p(m)
        check(c.lib.anws_conn_send_text(cc, ctypes.cast(p, u8p), len(m)) == 0,
              "pmd noctx send")
        wire = c.conn_out(cc)
        check(c.conn_feed(sc, wire) == len(wire), "pmd noctx feed")
        evs = c.conn_events(sc)
        got = [e[4] for e in evs if e[0] == 3]
        check(got == [m] and not any(e[0] == 7 for e in evs),
              "pmd noctx independent message decode")
        p2 = ctypes.c_char_p(m)
        check(c.lib.anws_conn_send_text(sc, ctypes.cast(p2, u8p), len(m)) == 0,
              "pmd noctx echo send")
        wire2 = c.conn_out(sc)
        check(c.conn_feed(cc, wire2) == len(wire2), "pmd noctx echo feed")
        evs2 = c.conn_events(cc)
        got2 = [e[4] for e in evs2 if e[0] == 3]
        check(got2 == [m] and not any(e[0] == 7 for e in evs2),
              "pmd noctx independent echo decode")
    c.lib.anws_conn_free(sc)
    c.lib.anws_conn_free(cc)
    for h in (hq, hsr, hcl):
        c.lib.anws_hs_free(h)


def main():
    if not os.path.exists(LIB):
        raise SystemExit("missing %s (run `make lib`)" % LIB)
    c = Capi(LIB)
    test_streaming_pmd(c)
    test_streaming_bomb(c)
    test_direct_multi_and_control(c)
    test_multi_offer_and_window8(c)
    test_mask_csprng_and_events(c)
    test_direct_inline_reuse_and_tail(c)
    test_direct_control_and_close(c)
    test_direct_errors(c)
    test_stream_large_roundtrip(c)
    test_pmd_noctx_multi_message(c)
    print("conn_extra_test: %d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
