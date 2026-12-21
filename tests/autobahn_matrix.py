#!/usr/bin/env python3
"""Full port of the Autobahn|Testsuite 12.x/.13.x compression matrices.

* 12.x: 5 testdata files x 18 MSG_SIZES entries = 90 cases, 1000 messages each.
* 13.x: 7 permessage-deflate negotiation groups x 18 MSG_SIZES = 126 cases,
  1000 messages each.

Upstream case12_x_x.py drives the suite over a live WebSocket connection.  This
port uses the C ABI connection layer for the testee server side (HTTP Upgrade
negotiation, permessage-deflate receive/echo, event polling) and an external
raw zlib context plus the C ABI frame builder for the client side.  It is a
wire-level port, not the upstream Python Autobahn runner (which is not
installed in this workspace).
"""
import ctypes
import hashlib
import multiprocessing
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capi_smoke
from capi_smoke import (Capi, ClientOptions, ServerOptions, ConnOptions,
                        Event, u8p, szp)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.environ.get("ANWEBSOCKET_LIB",
                     os.path.join(ROOT, "build", "libanwebsocket.so"))
AUTOBAHN_DIR = os.environ.get(
    "AUTOBAHN_DIR", "/home/zwy/projects/wsrpc-refs/autobahn")
TESTDATA = os.path.join(AUTOBAHN_DIR, "autobahntestsuite",
                        "autobahntestsuite", "testdata")

MSG_SIZES = [
    (16, 1000, 60, 0),
    (64, 1000, 60, 0),
    (256, 1000, 120, 0),
    (1024, 1000, 240, 0),
    (4096, 1000, 480, 0),
    (8192, 1000, 480, 0),
    (16384, 1000, 480, 0),
    (32768, 1000, 480, 0),
    (65536, 1000, 480, 0),
    (131072, 1000, 480, 0),
    (8192, 1000, 480, 256),
    (16384, 1000, 480, 256),
    (32768, 1000, 480, 256),
    (65536, 1000, 480, 256),
    (131072, 1000, 480, 256),
    (131072, 1000, 480, 1024),
    (131072, 1000, 480, 4096),
    (131072, 1000, 480, 32768),
]

# Same order as WS_COMPRESSION_TESTDATA_KEYS in upstream case12_x_x.py.
DATASETS = [
    ("json_data1", "data1.json", False),
    ("lena512", "lena512.bmp", True),
    ("gutenberg_faust", "pg2229.txt", True),
    ("html_data1", "data1.html", False),
    ("ooms", "10.1.1.105.5439.pdf", True),
]

# 13.x negotiation groups: (client offer header, server options dict).
DEFLATE_GROUPS = [
    ("permessage-deflate",
     dict(enable_deflate=1, no_context_takeover=0)),
    ("permessage-deflate; server_no_context_takeover; client_no_context_takeover",
     dict(enable_deflate=1, no_context_takeover=0)),
    ("permessage-deflate; server_max_window_bits=9; client_max_window_bits=9",
     dict(enable_deflate=1, no_context_takeover=0, swb=15, cwb=15)),
    ("permessage-deflate; server_max_window_bits=15; client_max_window_bits=15",
     dict(enable_deflate=1, no_context_takeover=0, swb=15, cwb=15)),
    ("permessage-deflate; server_no_context_takeover; client_no_context_takeover; "
     "server_max_window_bits=9; client_max_window_bits=9",
     dict(enable_deflate=1, no_context_takeover=1, swb=15, cwb=15)),
    ("permessage-deflate; server_no_context_takeover; client_no_context_takeover; "
     "server_max_window_bits=15; client_max_window_bits=15",
     dict(enable_deflate=1, no_context_takeover=1, swb=15, cwb=15)),
    ("permessage-deflate; server_no_context_takeover; client_no_context_takeover; "
     "server_max_window_bits=9; client_max_window_bits=9, "
     "permessage-deflate; server_no_context_takeover; client_no_context_takeover; "
     "server_max_window_bits=15; client_max_window_bits=15, "
     "permessage-deflate",
     dict(enable_deflate=1, no_context_takeover=1, swb=15, cwb=15)),
]

PASS = 0
FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def load_dataset(fname, binary):
    path = os.path.join(TESTDATA, fname)
    raw = open(path, "rb").read()
    if binary:
        return raw
    return raw.decode("utf-8")


def header_info(wire):
    """Parse one unmasked server frame header; return (rsv1, opcode, off, plen)."""
    b0, b1 = wire[0], wire[1]
    op = b0 & 0x0f
    rsv1 = 1 if (b0 & 0x40) else 0
    masked = b1 & 0x80
    if masked:
        raise ValueError("server frame masked")
    n = b1 & 0x7f
    off = 2
    if n == 126:
        n = int.from_bytes(wire[2:4], "big")
        off = 4
    elif n == 127:
        n = int.from_bytes(wire[2:10], "big")
        off = 10
    return rsv1, op, off, n


def run_case(c, dataset, binary, LEN, count, auto_frag, offer, sopts):
    # Handshake: client request -> server parse -> client parse validation.
    co = ClientOptions()
    co.host = b"localhost"
    co.host_len = 9
    co.target = b"/"
    co.target_len = 1
    co.extensions = offer.encode()
    co.extensions_len = len(offer)
    href = c.lib.anws_handshake_client_request(None, 0, ctypes.byref(co))
    if c.lib.anws_hs_ok(href) != 1:
        c.lib.anws_hs_free(href)
        return False, "client request failed"
    req = c.hs_str(href, 0)
    key = c.hs_str(href, 3)
    so = ServerOptions()
    so.max_header_bytes = 65536
    so.subprotocols = None
    so.subprotocols_len = 0
    so.enable_deflate = sopts.get("enable_deflate", 1)
    so.no_context_takeover = sopts.get("no_context_takeover", 0)
    so.server_max_window_bits = sopts.get("swb", 15)
    so.client_max_window_bits = sopts.get("cwb", 15)
    rp = ctypes.c_char_p(req)
    hsr = c.lib.anws_handshake_server(ctypes.cast(rp, u8p), len(req),
                                      ctypes.byref(so))
    if c.lib.anws_hs_ok(hsr) != 1 or c.lib.anws_hs_deflate(hsr) != 1:
        c.lib.anws_hs_free(href)
        c.lib.anws_hs_free(hsr)
        return False, "server negotiation failed"
    resp = c.hs_str(hsr, 0)
    rpp = ctypes.c_char_p(resp)
    kp = ctypes.c_char_p(key)
    hcl = c.lib.anws_handshake_client_parse(
        ctypes.cast(rpp, u8p), len(resp), ctypes.cast(kp, u8p), len(key),
        ctypes.byref(co))
    if c.lib.anws_hs_ok(hcl) != 1 or c.lib.anws_hs_deflate(hcl) != 1:
        c.lib.anws_hs_free(href)
        c.lib.anws_hs_free(hsr)
        c.lib.anws_hs_free(hcl)
        return False, "client negotiation parse failed"
    c_noctx = c.lib.anws_hs_client_no_context_takeover(hcl)
    s_noctx = c.lib.anws_hs_server_no_context_takeover(hcl)
    c_wb = c.lib.anws_hs_client_max_window_bits(hcl)
    s_wb = c.lib.anws_hs_server_max_window_bits(hcl)
    if c_wb < 9 or c_wb > 15 or s_wb < 9 or s_wb > 15:
        c.lib.anws_hs_free(href)
        c.lib.anws_hs_free(hsr)
        c.lib.anws_hs_free(hcl)
        return False, "negotiated window bits out of range"
    # Server connection with default flags (auto pong/close/UTF-8).
    opt = ConnOptions()
    opt.role = 0
    opt.flags = 1 | 2 | 8
    opt.mask_seed = 0
    opt.close_timeout_ms = 5000
    opt.client_max_window_bits = 15
    opt.server_max_window_bits = 15
    sconn = c.lib.anws_conn_new(ctypes.byref(opt))
    if sconn <= 0 or c.lib.anws_conn_apply_handshake(sconn, hsr) != 0:
        c.lib.anws_conn_free(sconn)
        c.lib.anws_hs_free(href)
        c.lib.anws_hs_free(hsr)
        c.lib.anws_hs_free(hcl)
        return False, "server conn init failed"

    L = c.lib
    # External client compressor / server-echo inflater contexts.
    def_ctx = None if c_noctx else L.anws_deflate_ctx_new(c_wb, -1)
    inf_ctx = None if s_noctx else L.anws_inflate_ctx_new(s_wb)
    if (not c_noctx and not def_ctx) or (not s_noctx and not inf_ctx):
        c.lib.anws_conn_free(sconn)
        c.lib.anws_hs_free(href)
        c.lib.anws_hs_free(hsr)
        c.lib.anws_hs_free(hcl)
        return False, "zlib context init failed"

    opcode = 2 if binary else 1
    ds_len = len(dataset)
    rx_ptr = 0
    ev = Event()
    mask_ctr = 0
    failed = None
    for mi in range(count):
        # Build message exactly like upstream sendOne().
        if LEN > 0:
            idx_to = (rx_ptr + LEN) % ds_len
            if idx_to > rx_ptr:
                piece = dataset[rx_ptr:idx_to]
            else:
                piece = dataset[rx_ptr:] + dataset[:idx_to]
            rx_ptr = idx_to
        else:
            piece = b"" if binary else ""
        if binary:
            msg = piece if isinstance(piece, bytes) else piece.encode()
        else:
            msg = piece.encode("utf-8") if isinstance(piece, str) else piece
            if len(piece) != LEN:
                failed = "text char length mismatch"
                break
        # Client compress (fresh context for no-context, persistent otherwise).
        if c_noctx:
            dctx = L.anws_deflate_ctx_new(c_wb, -1)
            if not dctx:
                failed = "deflate ctx new"
                break
        else:
            dctx = def_ctx
        mp = ctypes.c_char_p(msg) if msg else None
        rc = L.anws_deflate_ctx_compress(dctx, ctypes.cast(mp, u8p),
                                         len(msg))
        if rc != 0:
            if c_noctx:
                L.anws_deflate_ctx_free(dctx)
            failed = "client compress failed"
            break
        clen = L.anws_deflate_ctx_output_len(dctx)
        cptr = L.anws_deflate_ctx_output_ptr(dctx)
        comp = ctypes.string_at(cptr, clen) if clen else b""
        if c_noctx:
            L.anws_deflate_ctx_free(dctx)
        # Build client frames (auto-fragment compressed payload if configured).
        if auto_frag and len(comp) > auto_frag:
            pieces = [comp[i:i + auto_frag]
                      for i in range(0, len(comp), auto_frag)]
        else:
            pieces = [comp]
        wire_parts = []
        for fi, part in enumerate(pieces):
            mask_ctr += 1
            k = bytes(((mask_ctr * 37 + 11) & 0xff,
                       (mask_ctr * 59 + 23) & 0xff,
                       (mask_ctr * 83 + 41) & 0xff,
                       (mask_ctr * 17 + 7) & 0xff))
            op = opcode if fi == 0 else 0
            rsv = 1 if fi == 0 else 0
            fin = fi == len(pieces) - 1
            wire_parts.append(c.build(op, fin, rsv, part, k))
        wire = b"".join(wire_parts)
        # Feed server and check its events.
        wp = ctypes.c_char_p(wire) if wire else None
        used = ctypes.c_size_t(0)
        rc = L.anws_conn_feed(sconn, ctypes.cast(wp, u8p), len(wire),
                              ctypes.byref(used))
        if rc != 0 or used.value != len(wire):
            failed = "server feed failed rc=%d used=%d" % (rc, used.value)
            break
        complete = False
        ok_msg = False
        nfrag = 0
        while L.anws_conn_has_event(sconn) == 1:
            prc = L.anws_conn_poll_event(sconn, ctypes.byref(ev))
            if prc != 1:
                failed = "event poll failed"
                break
            if ev.kind == 1:
                continue
            if ev.kind == 2:
                nfrag += 1
                continue
            if ev.kind == 7:
                failed = "server error event code=%d" % ev.code
                break
            if ev.kind == 3:
                complete = True
                if ev.opcode != opcode or (ev.flags & 2) == 0:
                    failed = "complete flags/opcode"
                    break
                if ev.payload_len != len(msg):
                    failed = "complete length %d != %d" % (ev.payload_len,
                                                           len(msg))
                    break
                got = ctypes.string_at(ev.payload, ev.payload_len) if ev.payload_len else b""
                if got != msg:
                    failed = "complete payload mismatch"
                    break
                ok_msg = True
        if failed:
            break
        if not complete or not ok_msg:
            failed = "missing complete event"
            break
        # Server echoes the message through the connection compressor.
        if opcode == 1:
            rc = L.anws_conn_send_text(sconn, ctypes.cast(mp, u8p), len(msg))
        else:
            rc = L.anws_conn_send_binary(sconn, ctypes.cast(mp, u8p), len(msg))
        if rc != 0:
            failed = "server echo send failed"
            break
        olen = ctypes.c_size_t(0)
        L.anws_conn_out_read(sconn, None, 0, ctypes.byref(olen))
        if olen.value == 0:
            failed = "empty server echo outbox"
            break
        obuf = ctypes.create_string_buffer(olen.value)
        rc = L.anws_conn_out_read(sconn, ctypes.cast(obuf, u8p),
                                  olen.value, ctypes.byref(olen))
        if rc != 0:
            failed = "outbox read failed"
            break
        ewire = obuf.raw[:olen.value]
        try:
            rsv1, eop, eoff, eplen = header_info(ewire)
        except Exception as exc:
            failed = "echo frame header: %r" % (exc,)
            break
        if eop != opcode or rsv1 != 1 or eoff + eplen > len(ewire):
            failed = "echo frame invalid op=%d rsv1=%d plen=%d" % (
                eop, rsv1, eplen)
            break
        epay = ewire[eoff:eoff + eplen]
        if s_noctx:
            ictx = L.anws_inflate_ctx_new(s_wb)
            if not ictx:
                failed = "inflate ctx new"
                break
        else:
            ictx = inf_ctx
        ep = ctypes.c_char_p(epay) if epay else None
        rc = L.anws_inflate_ctx_decompress(ictx, ctypes.cast(ep, u8p),
                                           len(epay), len(msg) + 64)
        if rc != 0:
            if s_noctx:
                L.anws_inflate_ctx_free(ictx)
            failed = "echo inflate failed rc=%d" % rc
            break
        dlen = L.anws_inflate_ctx_output_len(ictx)
        dptr = L.anws_inflate_ctx_output_ptr(ictx)
        dec = ctypes.string_at(dptr, dlen) if dlen else b""
        if s_noctx:
            L.anws_inflate_ctx_free(ictx)
        if dec != msg:
            failed = "echo payload mismatch len %d != %d" % (dlen, len(msg))
            break
    if def_ctx:
        L.anws_deflate_ctx_free(def_ctx)
    if inf_ctx:
        L.anws_inflate_ctx_free(inf_ctx)
    L.anws_conn_free(sconn)
    c.lib.anws_hs_free(href)
    c.lib.anws_hs_free(hsr)
    c.lib.anws_hs_free(hcl)
    if failed:
        return False, failed
    return True, "ok"


_DATASETS = None
_CAPI = None


def _worker_init():
    global _CAPI
    _CAPI = Capi(LIB)


def _run_task(task):
    name, dname, size, cnt, frag, offer, sopts = task
    data, binflag = _DATASETS[dname]
    ok, msg = run_case(_CAPI, data, binflag, size, cnt, frag, offer, sopts)
    if ok:
        detail = "ok"
    else:
        detail = "%s %s len=%d frag=%d: %s" % (name, dname, size, frag, msg)
    return name, ok, detail, cnt


def _build_tasks(datasets, only, count_override):
    tasks = []
    for j, (dname, fn, binary) in enumerate(DATASETS, 1):
        for i, (size, count, _tmo, frag) in enumerate(MSG_SIZES, 1):
            name = "12.%d.%d" % (j, i)
            if only and only not in name:
                continue
            cnt = min(count, count_override) if count_override else count
            tasks.append((name, dname, size, cnt, frag,
                          "permessage-deflate",
                          dict(enable_deflate=1, no_context_takeover=0)))
    for j, (offer, sopts) in enumerate(DEFLATE_GROUPS, 1):
        for i, (size, count, _tmo, frag) in enumerate(MSG_SIZES, 1):
            name = "13.%d.%d" % (j, i)
            if only and only not in name:
                continue
            cnt = min(count, count_override) if count_override else count
            tasks.append((name, "json_data1", size, cnt, frag, offer, sopts))
    return tasks


def main():
    global _DATASETS
    if not os.path.exists(LIB):
        raise SystemExit("missing %s (run `make lib`)" % LIB)
    if not os.path.isdir(TESTDATA):
        raise SystemExit("missing Autobahn testdata directory %s" % TESTDATA)
    _DATASETS = {name: (load_dataset(fn, binary), binary)
                 for name, fn, binary in DATASETS}
    only = os.environ.get("ANWS_MATRIX_FILTER", "")
    count_override = int(os.environ.get("ANWS_MATRIX_COUNT", "0") or "0")
    jobs = max(1, int(os.environ.get("ANWS_MATRIX_JOBS", "2") or "2"))
    tasks = _build_tasks(_DATASETS, only, count_override)
    # Each case runs in a fresh child so per-case memory is released when the
    # case finishes (a single 1000-message large case can allocate several
    # hundred MiB inside the AnLang runtime).
    ctx = multiprocessing.get_context("fork")
    cases = 0
    messages = 0
    with ctx.Pool(processes=jobs, maxtasksperchild=1, initializer=_worker_init) as pool:
        for name, ok, detail, cnt in pool.imap_unordered(_run_task, tasks):
            check(ok, detail)
            cases += 1
            messages += cnt
    # Disable buffering concerns in cgroup-limited CI: children are gone now.
    print("autobahn_matrix: %d passed, %d failed (%d cases, %d messages)" %
          (PASS, FAIL, cases, messages))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
