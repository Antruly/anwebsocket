#!/usr/bin/env python3
"""Protocol vectors: RFC 6455 examples, handshake matrix, UTF-8, close codes."""
import base64
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wslib import (CLI, GUID, frame, frame_text, frame_binary, frame_close,
                   frame_ping, frame_pong, hx, mask_bytes, parse_events, run_cli,
                   unhex)

PASS = 0
FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def kv(line):
    parts = line.split()
    out = {"tag": parts[0]}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k] = v
    return out


def accept_of(key):
    import hashlib
    return base64.b64encode(hashlib.sha1(key.encode() + GUID).digest()).decode()


BASE_KEY = "dGhlIHNhbXBsZSBub25jZQ=="


def req_bytes(**over):
    """Return an HTTP upgrade request with optional overrides/removals."""
    lines = [
        ("GET /chat HTTP/1.1", True),
        ("Host: server.example.com", True),
        ("Upgrade: websocket", True),
        ("Connection: Upgrade", True),
        ("Sec-WebSocket-Key: " + BASE_KEY, True),
        ("Sec-WebSocket-Version: 13", True),
    ]
    for k, v in over.items():
        if k == "request_line":
            lines[0] = (v, True)
        elif k == "host":
            lines[1] = (v, True)
        elif k == "upgrade":
            lines[2] = ("Upgrade: " + v, True)
        elif k == "connection":
            lines[3] = ("Connection: " + v, True)
        elif k == "key":
            lines[4] = ("Sec-WebSocket-Key: " + v, True)
        elif k == "version":
            lines[5] = ("Sec-WebSocket-Version: " + v, True)
        elif k == "extra":
            lines.extend((x, True) for x in v)
        elif k == "drop":
            lines = [x for x in lines if not x[0].lower().startswith(v.lower())]
        elif k == "eol":
            pass
    eol = over.get("eol", "\r\n")
    return (eol.join(x[0] for x in lines) + eol + eol).encode()


def hs_server(raw, **opts):
    cmd = "hs-server " + hx(raw)
    for k, v in opts.items():
        cmd += " %s=%s" % (k, v)
    return kv(run_cli([cmd])[0])


def test_accept():
    out = run_cli(["accept " + BASE_KEY])
    check(out == [accept_of(BASE_KEY)], "RFC 6455 accept example: %r" % out)
    check(out == ["s3pPLMBiTxaQ9kYGzzhZRbK+xOo="], "RFC 6455 documented accept value")


def test_server_handshake():
    r = hs_server(req_bytes())
    check(r["ok"] == "true" and r["status"] == "101" and r["err"] == "0", "basic 101")
    check(r["accept"] == accept_of(BASE_KEY), "accept header value")
    resp = unhex(r["resp"])
    check(resp.startswith(b"HTTP/1.1 101 Switching Protocols\r\n"), "status line")
    check(b"Upgrade: websocket\r\n" in resp and b"Connection: Upgrade\r\n" in resp, "upgrade headers")
    check(("Sec-WebSocket-Accept: " + accept_of(BASE_KEY)).encode() in resp, "accept in response")

    # Case-insensitive names/values and token lists
    raw = req_bytes(
        upgrade="WebSocket",
        connection="keep-alive, Upgrade",
        extra=["sec-websocket-protocol: chat, superchat", "origin: http://example.com"],
    )
    r = hs_server(raw, subproto=hx("chat"))
    check(r["ok"] == "true" and unhex(r["proto"]) == b"chat", "token list + subprotocol")
    resp = unhex(r["resp"])
    check(b"Sec-WebSocket-Protocol: chat\r\n" in resp, "selected subprotocol")
    # Unoffered subprotocol must not be selected
    r = hs_server(raw, subproto=hx("other"))
    check(r["ok"] == "true" and unhex(r["proto"]) == b"", "unoffered subprotocol ignored")

    # Errors and statuses
    cases = [
        (req_bytes(request_line="POST /chat HTTP/1.1"), "405", "3", "method"),
        (req_bytes(request_line="GET /chat HTTP/1.0"), "400", "4", "http version"),
        (req_bytes(version="8"), "426", "5", "websocket version"),
        (req_bytes(drop="Sec-WebSocket-Version"), "426", "5", "missing version"),
        (req_bytes(drop="Sec-WebSocket-Key"), "400", "8", "missing key"),
        (req_bytes(key="short"), "400", "8", "short key"),
        (req_bytes(key="!!!!!!!!!!!!!!!!!!!!!!=="), "400", "8", "bad base64 key"),
        (req_bytes(drop="Host"), "400", "9", "missing host"),
        (req_bytes(upgrade="h2c"), "400", "6", "wrong upgrade token"),
        (req_bytes(connection="keep-alive"), "400", "7", "missing connection upgrade"),
        (req_bytes(extra=["Sec-WebSocket-Key: " + BASE_KEY]), "400", "8", "duplicate key"),
        (req_bytes(extra=["Sec-WebSocket-Version: 13"]), "426", "5", "duplicate version"),
        (req_bytes(extra=["Bad Header"]), "400", "10", "missing colon"),
        (req_bytes(extra=[" folded: x"]), "400", "10", "obs-fold rejected"),
        (req_bytes(eol="\n"), "0", "1", "bare LF is incomplete/no CRLF"),
    ]
    for raw, status, err, name in cases:
        r = hs_server(raw)
        check(r["ok"] == "false" and r["status"] == status and r["err"] == err,
              "reject %s: %r" % (name, r))
    hdr = hs_server(req_bytes(version="8"))
    check(b"Sec-WebSocket-Version: 13\r\n" in unhex(hdr["resp"]), "426 advertises version 13")
    # partial input
    r = hs_server(req_bytes()[:-2])
    check(r["ok"] == "false" and r["err"] == "1", "partial request")
    # oversized header
    big = req_bytes(extra=["X-Big: " + "a" * 70000])
    r = hs_server(big)
    check(r["ok"] == "false" and r["status"] == "431", "oversized header")


def test_deflate_negotiation():
    base = req_bytes(extra=["Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits"])
    r = hs_server(base, deflate=1, noctx=1)
    check(r["ok"] == "true" and r["deflate"] == "true", "deflate accepted")
    ext = unhex(r["ext"]).decode()
    check(ext.startswith("permessage-deflate"), "ext name")
    # RFC 7692 7.1.1.1: a server must not return client_no_context_takeover
    # unless the client offered it; server_no_context_takeover may be returned
    # unilaterally by the server.
    check("server_no_context_takeover" in ext and
          "client_no_context_takeover" not in ext,
          "no-context params: " + ext)
    check("client_max_window_bits=15" in ext, "client_max_window_bits echoed")
    r = hs_server(req_bytes(extra=[
        "Sec-WebSocket-Extensions: permessage-deflate; client_no_context_takeover; "
        "client_max_window_bits"]), deflate=1, noctx=0)
    ext2 = unhex(r["ext"]).decode()
    check(r["deflate"] == "true" and "client_no_context_takeover" in ext2 and
          "server_no_context_takeover" not in ext2,
          "offered client_no_context_takeover echoed: " + ext2)
    # Window bits 8 is rejected by negotiation (zlib raw streams require 9..15).
    r = hs_server(req_bytes(extra=[
        "Sec-WebSocket-Extensions: permessage-deflate; server_max_window_bits=8"]),
        deflate=1)
    check(r["ok"] == "true" and r["deflate"] == "false",
          "window bits 8 offer rejected")
    # disabled server ignores offer
    r = hs_server(base, deflate=0)
    check(r["deflate"] == "false" and r["ext"] == "", "deflate disabled")
    # window bit limits
    raw = req_bytes(extra=["Sec-WebSocket-Extensions: permessage-deflate; server_max_window_bits=10; client_max_window_bits"])
    r = hs_server(raw, deflate=1, noctx=1, swb=9, cwb=12)
    ext = unhex(r["ext"]).decode()
    check("server_max_window_bits=9" in ext, "server_max_window_bits minimized: " + ext)
    check("client_max_window_bits=12" in ext, "client_max_window_bits applied: " + ext)
    # invalid offer ignored, handshake still succeeds
    raw = req_bytes(extra=["Sec-WebSocket-Extensions: permessage-deflate; server_max_window_bits=99"])
    r = hs_server(raw, deflate=1)
    check(r["ok"] == "true" and r["deflate"] == "false", "invalid extension offer ignored")
    # multiple offers: first valid selected
    raw = req_bytes(extra=["Sec-WebSocket-Extensions: unknown-ext, permessage-deflate"])
    r = hs_server(raw, deflate=1)
    check(r["deflate"] == "true", "second offer selected")
    # multiple pmd offers: skip malformed/unsatisfiable, pick first valid
    raw = req_bytes(extra=[
        "Sec-WebSocket-Extensions: permessage-deflate; server_max_window_bits=99, "
        "permessage-deflate; server_max_window_bits=10, "
        "permessage-deflate; server_max_window_bits=15"])
    r = hs_server(raw, deflate=1, noctx=0, swb=15)
    extm = unhex(r["ext"]).decode()
    check(r["deflate"] == "true" and "server_max_window_bits=10" in extm,
          "multiple pmd offers pick first valid: " + extm)
    # server subprotocol preference list picks first offered preference
    raw = req_bytes(extra=["Sec-WebSocket-Protocol: chat, superchat, other"])
    r = hs_server(raw, subproto=hx("missing, superchat, chat"))
    check(r["ok"] == "true" and unhex(r["proto"]) == b"superchat",
          "subprotocol preference order")
    # no offer header
    r = hs_server(req_bytes(), deflate=1)
    check(r["ok"] == "true" and r["deflate"] == "false", "no offer -> no extension")


def test_client_handshake():
    out = run_cli(["hs-req key=" + BASE_KEY + " host=" + hx("example.com") +
                   " target=" + hx("/chat") + " protocols=" + hx("chat") +
                   " deflate=1"])
    r = kv(out[0])
    check(r["ok"] == "true" and r["accept"] == accept_of(BASE_KEY), "client request ok")
    req = unhex(r["resp"])
    check(req.startswith(b"GET /chat HTTP/1.1\r\n"), "client request line")
    check(b"Host: example.com\r\n" in req, "host header")
    check(b"Sec-WebSocket-Key: " + BASE_KEY.encode() + b"\r\n" in req, "key header")
    check(b"Sec-WebSocket-Version: 13\r\n" in req, "version header")
    check(b"Sec-WebSocket-Protocol: chat\r\n" in req, "protocol offer")
    check(b"Sec-WebSocket-Extensions: permessage-deflate" in req, "extension offer")

    # Server accepts the generated request, client verifies the response.
    hs = hs_server(req, subproto=hx("chat"), deflate=1, noctx=1)
    check(hs["ok"] == "true", "server accepts client request")
    resp = unhex(hs["resp"])
    out = run_cli(["hs-resp key=" + BASE_KEY + " resp=" + hx(resp) +
                   " protocols=" + hx("chat") + " deflate=1"])
    r = kv(out[0])
    check(r["ok"] == "true" and r["deflate"] == "true", "client parses 101: %r" % r)
    check(unhex(r["proto"]) == b"chat", "negotiated protocol")
    check(r["snc"] == "true" and r["cnc"] == "true", "negotiated no-context")

    # Wrong accept value
    bad = resp.replace(accept_of(BASE_KEY).encode(), b"AAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    r = kv(run_cli(["hs-resp key=" + BASE_KEY + " resp=" + hx(bad) + " protocols=" + hx("chat") + " deflate=1"])[0])
    check(r["ok"] == "false" and r["err"] == "12", "wrong accept rejected")
    # Wrong status
    bad = resp.replace(b"101 Switching Protocols", b"200 OK", 1)
    r = kv(run_cli(["hs-resp key=" + BASE_KEY + " resp=" + hx(bad) + " protocols=" + hx("chat") + " deflate=1"])[0])
    check(r["ok"] == "false" and r["err"] == "11" and r["status"] == "200", "non-101 rejected")
    # Unrequested protocol
    r = kv(run_cli(["hs-resp key=" + BASE_KEY + " resp=" + hx(resp) + " protocols=" + hx("other") + " deflate=1"])[0])
    check(r["ok"] == "false" and r["err"] == "13", "unrequested protocol rejected")
    # Extension without offer
    r = kv(run_cli(["hs-resp key=" + BASE_KEY + " resp=" + hx(resp) + " protocols=" + hx("chat")])[0])
    check(r["ok"] == "false" and r["err"] == "14", "unrequested extension rejected")
    # Invalid client key
    r = kv(run_cli(["hs-req key=not-a-key"])[0])
    check(r["ok"] == "false" and r["err"] == "8", "invalid client key rejected")


# Autobahn 6.x UTF-8 sequences (mgk25 corpus).  (valid, bytes)
UTF8_VECTORS = [
    (True, b"hello$world"), (True, b"hello\xc2\xa2world"),
    (True, b"hello\xe2\x82\xacworld"), (True, b"hello\xf0\xa4\xad\xa2world"),
    (True, b"\xce\xba\xe1\xbd\xb9\xcf\x83\xce\xbc\xce\xb5"),
    (True, b"\x00"), (True, b"\xc2\x80"), (True, b"\xe0\xa0\x80"), (True, b"\xf0\x90\x80\x80"),
    (False, b"\xf8\x88\x80\x80\x80"), (False, b"\xfc\x84\x80\x80\x80\x80"),
    (True, b"\x7f"), (True, b"\xdf\xbf"), (True, b"\xef\xbf\xbf"), (True, b"\xf4\x8f\xbf\xbf"),
    (False, b"\xf7\xbf\xbf\xbf"), (False, b"\xfb\xbf\xbf\xbf\xbf"), (False, b"\xfd\xbf\xbf\xbf\xbf\xbf"),
    (True, b"\xed\x9f\xbf"), (True, b"\xee\x80\x80"), (True, b"\xef\xbf\xbd"), (False, b"\xf4\x90\x80\x80"),
    (False, b"\x80"), (False, b"\xbf"), (False, b"\x80\xbf"), (False, b"\x80\xbf\x80"),
    (False, b"\xfe"), (False, b"\xff"), (False, b"\xfe\xfe\xff\xff"),
    (False, b"\xc0\xaf"), (False, b"\xe0\x80\xaf"), (False, b"\xf0\x80\x80\xaf"),
    (False, b"\xc1\xbf"), (False, b"\xe0\x9f\xbf"), (False, b"\xf0\x8f\xbf\xbf"),
    (False, b"\xc0\x80"), (False, b"\xe0\x80\x80"), (False, b"\xf0\x80\x80\x80"),
    (False, b"\xed\xa0\x80"), (False, b"\xed\xad\xbf"), (False, b"\xed\xae\x80"),
    (False, b"\xed\xaf\xbf"), (False, b"\xed\xb0\x80"), (False, b"\xed\xbe\x80"), (False, b"\xed\xbf\xbf"),
    (False, b"\xed\xa0\x80\xed\xb0\x80"), (False, b"\xed\xa0\x80\xed\xbf\xbf"),
    (True, b"\xef\xbf\xbe"), (True, b"\xef\xbf\xbf"),
    (True, b"\xf0\x9f\xbf\xbf"), (True, b"\xf4\x8f\xbf\xbf"),
    (True, b"\xef\xbf\xb9"), (True, b"\xef\xbf\xba"), (True, b"\xef\xbf\xbb"), (True, b"\xef\xbf\xbc"),
    (False, b"\xdf"), (False, b"\xef\xbf"), (False, b"\xf0\x80\x80"),
    (False, b"\xc2"), (False, b"\xe2\x82"), (False, b"\xf0\x9f\x92"),
]


def test_utf8():
    cmds = ["utf8 " + hx(b) for _, b in UTF8_VECTORS]
    outs = run_cli(cmds)
    for (exp, b), got in zip(UTF8_VECTORS, outs):
        check(got == ("true" if exp else "false"), "utf8 %r expected %s got %s" % (b, exp, got))
    # Boundaries around all codepoint ranges
    valid = [b"\xc2\x80", b"\xdf\xbf", b"\xe0\xa0\x80", b"\xed\x9f\xbf",
             b"\xee\x80\x80", b"\xef\xbf\xbf", b"\xf0\x90\x80\x80", b"\xf4\x8f\xbf\xbf"]
    invalid = [b"\xc0\x80", b"\xc1\xbf", b"\xe0\x9f\xbf", b"\xed\xa0\x80",
               b"\xed\xbf\xbf", b"\xf0\x8f\xbf\xbf", b"\xf4\x90\x80\x80", b"\xf5\x80\x80\x80"]
    outs = run_cli(["utf8 " + hx(b) for b in valid + invalid])
    for i, got in enumerate(outs):
        check(got == ("true" if i < len(valid) else "false"), "utf8 boundary %d" % i)


def test_close_codes():
    valid = [1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 3000, 3999, 4000, 4999]
    invalid = [0, 999, 1004, 1005, 1006, 1015, 1016, 1100, 2000, 2999, 5000, 65535]
    for code in valid:
        out = run_cli(["open 0 0", "recv 0 " + hx(frame_close(code)), "events 0"])
        evs, _ = parse_events(out, 2)
        check(len(evs) == 1 and evs[0]["kind"] == 6 and evs[0]["code"] == code,
              "valid close code %d: %r" % (code, evs))
    for code in invalid:
        out = run_cli(["open 0 0", "recv 0 " + hx(frame_close(code)), "events 0"])
        evs, _ = parse_events(out, 2)
        check(len(evs) == 1 and evs[0]["kind"] == 7, "invalid close code %d: %r" % (code, evs))
    # Empty close payload valid (code 1005 reported), 1-byte invalid
    out = run_cli(["open 0 0", "recv 0 " + hx(frame_close()), "events 0"])
    evs, _ = parse_events(out, 2)
    check(len(evs) == 1 and evs[0]["kind"] == 6 and evs[0]["code"] == 1005, "empty close")
    out = run_cli(["open 0 0", "recv 0 " + hx(frame_close(raw_payload=b"x")), "events 0"])
    evs, _ = parse_events(out, 2)
    check(len(evs) == 1 and evs[0]["kind"] == 7, "one-byte close invalid")
    # Invalid UTF-8 reason
    out = run_cli(["open 0 0", "recv 0 " + hx(frame_close(1000, b"\xed\xa0\x80")), "events 0"])
    evs, _ = parse_events(out, 2)
    check(len(evs) == 1 and evs[0]["kind"] == 7 and evs[0]["code"] == 2, "invalid close reason utf8")


def test_masking_vectors():
    # RFC 6455 section 5.7 masked "Hello" example
    masked = bytes.fromhex("818537fa213d7f9f4d5158")
    out = run_cli(["open 0 0", "recv 0 " + hx(masked), "events 0"])
    evs, _ = parse_events(out, 2)
    check(len(evs) == 3 and evs[2]["payload"] == b"Hello", "RFC 6455 masked Hello example: %r" % evs)
    # All mask key phases with payloads of every length 0..80
    cmds = ["open 0 0"]
    exp = []
    for key in [b"\x00\x00\x00\x00", b"\x37\xfa\x21\x3d", b"\xff\xee\xdd\xcc", b"\x01\x02\x03\x04"]:
        for n in list(range(0, 40)) + [63, 64, 65, 127, 128, 129, 255, 256, 257, 1000]:
            payload = bytes((i * 37 + 11) & 0xff for i in range(n))
            cmds.append("recv 0 " + hx(frame_binary(payload, mask=key)))
            exp.append(payload)
    cmds.append("events 0")
    outs = run_cli(cmds)
    evs, _ = parse_events(outs, 2 + len(exp))
    completes = [e["payload"] for e in evs if e["kind"] == 3]
    check(completes == exp, "masked binary roundtrip lengths and keys")


def main():
    test_accept()
    test_server_handshake()
    test_deflate_negotiation()
    test_client_handshake()
    test_utf8()
    test_close_codes()
    test_masking_vectors()
    print("vectors_test: %d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
