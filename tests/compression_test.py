#!/usr/bin/env python3
"""permessage-deflate (RFC 7692) tests: negotiation params and wire roundtrips."""
import os
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wslib import frame, frame_text, hx, run_cli, unhex

PASS = 0
FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def parse_evs(lines):
    evs = []
    for l in lines:
        if l.startswith("EV "):
            parts = l.split(" ")
            evs.append((int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4]),
                        unhex(parts[5] if len(parts) > 5 else ""),
                        unhex(parts[6] if len(parts) > 6 else "")))
    return evs


def parse_frames(lines):
    return [unhex(l.split()[1]) for l in lines if l.startswith("FRAME ")]


def parse_state(lines):
    for l in lines:
        if l.startswith("STATE "):
            return int(l.split()[1])
    return None


def frame_payload(wire):
    """Return the (unmasked) payload of a single-frame client->server message."""
    b0, b1 = wire[0], wire[1]
    pos = 2
    n = b1 & 0x7F
    if n == 126:
        n = int.from_bytes(wire[2:4], "big")
        pos = 4
    elif n == 127:
        n = int.from_bytes(wire[2:10], "big")
        pos = 10
    if b1 & 0x80:
        key = wire[pos:pos + 4]
        pos += 4
        body = wire[pos:pos + n]
        return bytes(x ^ key[i & 3] for i, x in enumerate(body))
    return wire[pos:pos + n]


def opt_args(deflate=True, cnc=True, snc=True, cwb=15, swb=15, frag=0, maxm=0, maxf=0):
    s = "deflate=%d cnc=%d snc=%d cwb=%d swb=%d frag=%d" % (
        1 if deflate else 0, 1 if cnc else 0, 1 if snc else 0, cwb, swb, frag)
    if maxm:
        s += " max_message=%d" % maxm
    if maxf:
        s += " max_frame=%d" % maxf
    return s


def roundtrip(payloads, binary=False, cnc=True, snc=True, cwb=15, swb=15, frag=0):
    opts = opt_args(True, cnc, snc, cwb, swb, frag)
    send_cmd = "send-binary" if binary else "send-text"
    gen = ["open 1 1 " + opts] + ["%s 1 %s" % (send_cmd, hx(p)) for p in payloads]
    lines = run_cli(gen)
    cframes = parse_frames(lines)
    if len(cframes) != len(payloads) or any(len(f) == 0 for f in cframes):
        return False, "client produced %d frames (payloads %d)" % (len(cframes), len(payloads))
    srv = ["open 0 0 " + opts]
    srv += ["recv 0 " + hx(f) for f in cframes]
    srv += ["%s 0 %s" % (send_cmd, hx(p)) for p in payloads]
    srv += ["events 0", "state 0", "flush 0"]
    slines = run_cli(srv)
    sevs = parse_evs(slines)
    completed = [e[4] for e in sevs if e[0] == 3]
    if completed != payloads:
        return False, "server events mismatch: got %d" % len(completed)
    if any(e[0] == 7 for e in sevs) or parse_state(slines) != 0:
        return False, "server error/state: %r" % sevs
    sframes = parse_frames(slines)
    if len(sframes) != len(payloads):
        return False, "server frames mismatch"
    cli = ["open 1 1 " + opts]
    cli += ["recv 1 " + hx(f) for f in sframes]
    cli += ["events 1", "state 1", "flush 1"]
    clines = run_cli(cli)
    cevs = parse_evs(clines)
    ccompleted = [e[4] for e in cevs if e[0] == 3]
    if ccompleted != payloads:
        return False, "client events mismatch: got %d" % len(ccompleted)
    if any(e[0] == 7 for e in cevs) or parse_state(clines) != 0:
        return False, "client error/state: %r" % cevs
    return True, "ok"


def test_roundtrips():
    small = [b"hello", b"hello hello hello", b"", b"a" * 16, b"A" * 1024]
    ok, msg = roundtrip(small)
    check(ok, "text small/no-context: " + msg)
    # External (Python/system zlib) decode of client compressed frames verifies
    # the default level-3 raw DEFLATE stream and RFC 7692 00 00 ff ff tail.
    ext_payloads = [b"external zlib interop payload " * 9, b"B" * 1024]
    gen = run_cli(["open 1 1 " + opt_args()] +
                  ["send-text 1 " + hx(p) for p in ext_payloads])
    cflags = parse_frames(gen)
    ext_ok = len(cflags) == len(ext_payloads)
    for p, wire in zip(ext_payloads, cflags):
        if not ext_ok:
            break
        try:
            dec = zlib.decompressobj(-15)
            out = dec.decompress(frame_payload(wire) + b"\x00\x00\xff\xff")
            out += dec.flush()
            if out != p:
                ext_ok = False
        except zlib.error:
            ext_ok = False
    check(ext_ok, "external zlib decodes default-level compressed frames")
    ok, msg = roundtrip(small, cnc=False, snc=False)
    check(ok, "text small/context-takeover: " + msg)
    ok, msg = roundtrip([bytes((i * 7) & 0xff for i in range(n)) for n in (1, 17, 257, 4096, 65536)], binary=True)
    check(ok, "binary sizes/no-context: " + msg)
    ok, msg = roundtrip([b'{"key":"value","n":%d}' % i * (10 + i % 17) for i in range(20)], cnc=False, snc=False)
    check(ok, "JSON-ish 20 messages/context-takeover: " + msg)
    ok, msg = roundtrip([b"B" * n for n in (16, 64, 256, 1024, 4096, 16384, 65536)],
                        cnc=True, snc=True, frag=256)
    check(ok, "auto-fragment 256/no-context: " + msg)
    ok, msg = roundtrip([b"window bits test " * 80, b"window bits test " * 160],
                        cnc=False, snc=False, cwb=9, swb=9)
    check(ok, "window bits 9/9: " + msg)
    ok, msg = roundtrip([b"window bits test " * 80] * 5, cnc=True, snc=True, cwb=9, swb=15)
    check(ok, "window bits 9/15: " + msg)
    # Autobahn 12.x-like loop (reduced count) over mixed text/binary payloads
    loop_payloads = [b"".join(b"line %d: " % j + b"x" * 64 + b"\n" for j in range(1 + i % 8))
                     for i in range(50)]
    ok, msg = roundtrip(loop_payloads, cnc=False, snc=False, frag=256)
    check(ok, "50-message compressed loop: " + msg)


def test_invalid_and_limits():
    # Corrupt raw deflate payload with RSV1 set must fail with 1007/deflate error
    bad = frame(1, b"\xff\xff\xff\xff", rsv1=True, mask=b"\x37\xfa\x21\x3d")
    lines = run_cli(["open 0 0 " + opt_args(), "recv 0 " + hx(bad), "events 0", "state 0", "flush 0"])
    evs = parse_evs(lines)
    check(any(e[0] == 7 for e in evs) and parse_state(lines) == 3, "corrupt deflate rejected: %r" % evs)
    # Inflate output cap (bomb protection)
    gen = run_cli(["open 1 1 " + opt_args(), "send-binary 1 " + hx(b"\x00" * (200 * 1024))])
    cframes = parse_frames(gen)
    lines = run_cli(["open 0 0 " + opt_args(maxm=50000), "recv 0 " + hx(cframes[0]),
                     "events 0", "state 0", "flush 0"])
    evs = parse_evs(lines)
    check(any(e[0] == 7 for e in evs) and parse_state(lines) == 3, "inflate max_message enforced")
    # Extension disabled: RSV1 is a protocol error even if frame otherwise compressed
    lines = run_cli(["open 0 0 deflate=0", "recv 0 " + hx(cframes[0]), "events 0", "state 0"])
    evs = parse_evs(lines)
    check(any(e[0] == 7 and e[2] == 6 for e in evs), "RSV1 rejected without negotiation")
    # Text compressed with invalid UTF-8 after decompression must fail
    gen = run_cli(["open 1 1 " + opt_args(), "send-binary 1 " + hx(b"\xed\xa0\x80")])
    cframes = parse_frames(gen)
    # Flip opcode to text while keeping compressed payload: build from binary frame
    raw = bytearray(cframes[0])
    raw[0] = (raw[0] & 0xF0) | 0x1
    lines = run_cli(["open 0 0 " + opt_args(), "recv 0 " + hx(bytes(raw)),
                     "events 0", "state 0", "flush 0"])
    evs = parse_evs(lines)
    check(any(e[0] == 7 and e[2] == 2 for e in evs), "compressed invalid UTF-8 rejected")


def main():
    test_roundtrips()
    test_invalid_and_limits()
    print("compression_test: %d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
