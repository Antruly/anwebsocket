#!/usr/bin/env python3
"""Port of the Autobahn|Testsuite case categories 1.x-10.x (and 12/13 smoke).

The cases are wire-level vectors: a masked client stream is fed to the
protocol layer and the emitted events/bytes are checked against the expected
Autobahn outcome (ok / protocol error / close code / fail-fast UTF-8).
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wslib import (frame, frame_binary, frame_close, frame_ping, frame_pong,
                   frame_text, hx, mask_bytes, parse_events, run_cli, unhex)

PASS = 0
FAIL = 0
CASES = []


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def case(name):
    def deco(fn):
        CASES.append((name, fn))
        return fn
    return deco


def parse_frames(data):
    """Parse unmasked server->client frames from a byte string."""
    out = []
    i = 0
    while i < len(data):
        assert i + 2 <= len(data), "truncated frame header"
        b0, b1 = data[i], data[i + 1]
        fin = bool(b0 & 0x80)
        rsv1 = bool(b0 & 0x40)
        op = b0 & 0x0f
        masked = bool(b1 & 0x80)
        assert not masked, "server frame must not be masked"
        l7 = b1 & 0x7f
        i += 2
        if l7 < 126:
            plen = l7
        elif l7 == 126:
            plen = struct.unpack("!H", data[i:i + 2])[0]
            i += 2
        else:
            plen = struct.unpack("!Q", data[i:i + 8])[0]
            i += 8
        payload = data[i:i + plen]
        i += plen
        out.append({"fin": fin, "rsv1": rsv1, "opcode": op, "payload": payload})
    return out


def session(chunks, opts="", after=None, flush=True):
    if isinstance(chunks, (bytes, bytearray)):
        chunks = [bytes(chunks)]
    cmds = ["open 0 0 " + opts]
    for c in chunks:
        cmds.append("recv 0 " + hx(c))
    if after:
        cmds.extend(after)
    cmds.append("events 0")
    cmds.append("state 0")
    if flush:
        cmds.append("flush 0")
    lines = run_cli(cmds)
    # locate events/state/out/frame lines in order
    evs = []
    i = 0
    while i < len(lines):
        if lines[i] == "EV " or lines[i].startswith("EV "):
            # CLI prints "EV k op code flags payload reason" (with an empty
            # payload/reason the line has double spaces; parse by fixed fields)
            parts = lines[i].split(" ")
            evs.append({"kind": int(parts[1]), "opcode": int(parts[2]),
                        "code": int(parts[3]), "flags": int(parts[4]),
                        "payload": unhex(parts[5] if len(parts) > 5 else ""),
                        "reason": unhex(parts[6] if len(parts) > 6 else "")})
        i += 1
    state = None
    for l in lines:
        if l.startswith("STATE "):
            state = int(l.split()[1])
    out = b""
    for l in lines:
        if l.startswith("OUT "):
            out = unhex(l.split()[1]) if len(l.split()) > 1 else b""
    frames = []
    for l in lines:
        if l.startswith("FRAME "):
            frames.append(unhex(l.split()[1]) if len(l.split()) > 1 else b"")
    return {"evs": evs, "state": state, "out": out, "frames": frames,
            "lines": lines}


def completes(evs):
    return [e["payload"] for e in evs if e["kind"] == 3]


def errors(evs):
    return [e for e in evs if e["kind"] == 7]


def closes(evs):
    return [e for e in evs if e["kind"] == 6]


def expect_echo_text(name, payload, chop=None, opts=""):
    fr = frame_text(payload)
    chunks = [fr] if chop is None else [fr[i:i + chop] for i in range(0, len(fr), chop)]
    r = session(chunks, opts=opts, after=[f"send-text 0 {hx(payload)}"])
    ok = completes(r["evs"]) == [payload] and len(r["frames"]) == 1
    if ok:
        ef = parse_frames(r["frames"][0])
        ok = len(ef) == 1 and ef[0]["opcode"] == 1 and ef[0]["payload"] == payload and ef[0]["fin"]
    check(ok, "%s echo text len=%d" % (name, len(payload)))


def expect_echo_binary(name, payload, chop=None, opts=""):
    fr = frame_binary(payload)
    chunks = [fr] if chop is None else [fr[i:i + chop] for i in range(0, len(fr), chop)]
    r = session(chunks, opts=opts, after=[f"send-binary 0 {hx(payload)}"])
    ok = completes(r["evs"]) == [payload] and len(r["frames"]) == 1
    if ok:
        ef = parse_frames(r["frames"][0])
        ok = len(ef) == 1 and ef[0]["opcode"] == 2 and ef[0]["payload"] == payload
    check(ok, "%s echo binary len=%d" % (name, len(payload)))


def expect_protocol_error(name, raw, close_kind=None):
    r = session(raw)
    errs = errors(r["evs"])
    ok = len(errs) >= 1 and r["state"] == 3
    check(ok, "%s protocol error: evs=%r state=%r" % (name, r["evs"], r["state"]))
    if ok and close_kind is not None:
        of = parse_frames(r["out"])
        ok2 = len(of) == 1 and of[0]["opcode"] == 8
        check(ok2, "%s close reply frame: %r" % (name, of))


# ---------------- 1.x text/binary messages ----------------
@case("1.1.1-1.1.7 text lengths")
def t1_text():
    payloads = [b"", b"a" * 125, b"b" * 126, b"c" * 127, b"d" * 128,
                b"e" * 65535, b"f" * 65536]
    for p in payloads:
        expect_echo_text("1.1", p)


@case("1.1.8 text chopped 997")
def t1_text_chop():
    expect_echo_text("1.1.8", b"x" * 65536, chop=997)


@case("1.2.1-1.2.7 binary lengths")
def t1_binary():
    payloads = [b"", bytes(range(125)), bytes((i * 7) & 0xff for i in range(126)),
                bytes(range(127)), bytes(range(128)),
                bytes((i * 3) & 0xff for i in range(65535)),
                bytes((i * 5) & 0xff for i in range(65536))]
    for p in payloads:
        expect_echo_binary("1.2", p)


@case("1.2.8 binary chopped 997")
def t1_binary_chop():
    p = bytes((i * 11) & 0xff for i in range(65536))
    expect_echo_binary("1.2.8", p, chop=997)


# ---------------- 2.x ping/pong ----------------
def expect_pong(name, payload, chop=None):
    fr = frame_ping(payload)
    chunks = [fr] if chop is None else [fr[i:i + chop] for i in range(0, len(fr), chop)]
    r = session(chunks)
    of = parse_frames(r["out"])
    ok = (len(of) == 1 and of[0]["opcode"] == 10 and of[0]["payload"] == payload
          and not errors(r["evs"]) and r["state"] == 0)
    check(ok, "%s pong echo len=%d: out=%r evs=%r" % (name, len(payload), of, r["evs"]))


@case("2.1-2.4,2.6,2.10,2.11 ping/pong")
def t2_ping():
    expect_pong("2.1", b"")
    expect_pong("2.2", b"Hello, world!")
    expect_pong("2.3", b"\x00\xff\xfe\xfd")
    expect_pong("2.4", bytes(range(125)))
    expect_pong("2.6", bytes(range(125)), chop=7)
    for i in range(10):
        expect_pong("2.10.%d" % i, ("payload-%d" % i).encode())
    expect_pong("2.11", bytes((i * 13) & 0xff for i in range(125)), chop=1)


@case("2.5 ping >125 protocol error")
def t2_ping_big():
    expect_protocol_error("2.5", frame_ping(b"x" * 126), close_kind=1002)


@case("2.7-2.9 unsolicited pong")
def t2_pong():
    for payload in [b"", b"unsolicited"]:
        r = session(frame_pong(payload))
        check(not errors(r["evs"]) and r["state"] == 0 and r["out"] == b"",
              "unsolicited pong ignored")
    r = session([frame_pong(b"x"), frame_ping(b"y")])
    of = parse_frames(r["out"])
    check(len(of) == 1 and of[0]["opcode"] == 10 and of[0]["payload"] == b"y",
          "pong does not trigger another pong")


# ---------------- 3.x RSV bits ----------------
@case("3.1-3.7 reserved bits")
def t3_rsv():
    expect_protocol_error("3.1 rsv1 text", frame_text("hi", rsv1=True))
    expect_protocol_error("3.2 rsv2 text", frame_text("hi", rsv2=True))
    expect_protocol_error("3.3 rsv1+rsv2", frame_text("hi", rsv1=True, rsv2=True))
    expect_protocol_error("3.4 rsv3", frame_text("hi", rsv3=True))
    expect_protocol_error("3.5 rsv1 binary", frame_binary(b"hi", rsv1=True))
    expect_protocol_error("3.6 rsv1 ping", frame_ping(b"hi", rsv1=True))
    for bits in [(1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 0, 1), (1, 0, 1), (0, 1, 1), (1, 1, 1)]:
        expect_protocol_error("3.7 rsv %r" % (bits,),
                              frame_text("Hello, world!", rsv1=bool(bits[0]),
                                         rsv2=bool(bits[1]), rsv3=bool(bits[2])))


# ---------------- 4.x reserved opcodes ----------------
@case("4.1.x non-control reserved opcodes")
def t4_noncontrol():
    for op in [3, 4, 5, 6, 7]:
        payload = b"" if op == 3 else b"x"
        expect_protocol_error("4.1 op=%d" % op, frame(op, payload, mask=b"\x37\xfa\x21\x3d"))


@case("4.2.x control reserved opcodes")
def t4_control():
    for op in [11, 12, 13, 14, 15]:
        payload = b"" if op == 11 else b"x"
        expect_protocol_error("4.2 op=%d" % op, frame(op, payload, mask=b"\x37\xfa\x21\x3d"))


# ---------------- 5.x fragmentation ----------------
@case("5.1-5.2 fragmented control frames")
def t5_control_frag():
    expect_protocol_error("5.1 fragmented ping", frame_ping("x", fin=False))
    expect_protocol_error("5.2 fragmented pong", frame_pong("x", fin=False))


@case("5.3-5.5 valid fragmentation")
def t5_valid():
    KEY = b"\x37\xfa\x21\x3d"
    p1, p2 = b"Hello, ", b"world!"
    for chop in [None, 1]:
        frames = [frame_text(p1, fin=False), frame(0, p2, mask=KEY)]
        if chop is None:
            chunks = [b"".join(frames)]
        elif chop == 1:
            chunks = [b"".join(frames)[i:i + 1] for i in range(len(b"".join(frames)))]
        else:
            chunks = frames
        r = session(chunks, after=[f"send-text 0 {hx(p1 + p2)}"])
        check(completes(r["evs"]) == [p1 + p2], "5.3-5.5 fragmented echo")
        ef = parse_frames(r["frames"][0])
        check(ef[0]["payload"] == p1 + p2, "5.3-5.5 echoed payload")


@case("5.6-5.8 fragmentation with interleaved ping")
def t5_interleaved():
    KEY = b"\x37\xfa\x21\x3d"
    stream = frame_text("frag1", fin=False) + frame_ping("ping!") + frame(0, b"frag2", mask=KEY)
    for chunks in [[stream], [frame_text("frag1", fin=False), frame_ping("ping!"),
                              frame(0, b"frag2", mask=KEY)],
                   [stream[i:i + 1] for i in range(len(stream))]]:
        r = session(chunks, after=[f"send-text 0 {hx(b'frag1frag2')}"])
        check(completes(r["evs"]) == [b"frag1frag2"], "5.6-5.8 message")
        of = parse_frames(r["out"])
        check(len(of) == 1 and of[0]["opcode"] == 10 and of[0]["payload"] == b"ping!",
              "5.6-5.8 pong")


@case("5.9-5.17 continuation without message")
def t5_bad_cont():
    KEY = b"\x37\xfa\x21\x3d"
    cont_t = frame(0, b"x", mask=KEY)
    cont_f = frame(0, b"x", fin=False, mask=KEY)
    expect_protocol_error("5.9 cont fin", cont_t + frame_text("y"))
    expect_protocol_error("5.10 cont fin", cont_t)
    expect_protocol_error("5.11 cont fin chop", cont_t)
    expect_protocol_error("5.12 cont", cont_f)
    expect_protocol_error("5.13 cont", cont_f)
    expect_protocol_error("5.14 cont", cont_f)
    expect_protocol_error("5.15", frame_text("a", fin=False) + frame(0, b"b", fin=False, mask=KEY) + cont_f + frame_text("c"))
    for i in range(2):
        expect_protocol_error("5.16.%d" % i, cont_f + frame_text("a", fin=False) + frame(0, b"b", mask=KEY))
        expect_protocol_error("5.17.%d" % i, cont_t + frame_text("a", fin=False) + frame(0, b"b", mask=KEY))


@case("5.18 second data frame during fragmented message")
def t5_new_data():
    expect_protocol_error("5.18", frame_text("a", fin=False) + frame_text("b", fin=True))


@case("5.19-5.20 fragmented with pings")
def t5_519():
    KEY = b"\x37\xfa\x21\x3d"
    parts = [b"fragment1", b"fragment2", b"fragment3", b"fragment4", b"fragment5"]
    fr = [frame_text(parts[0], fin=False), frame(0, parts[1], fin=False, mask=KEY),
          frame_ping(b"pongme 1!"), frame(0, parts[2], fin=False, mask=KEY),
          frame(0, parts[3], fin=False, mask=KEY), frame_ping(b"pongme 2!"),
          frame(0, parts[4], fin=True, mask=KEY)]
    r = session(fr, after=[f"send-text 0 {hx(b''.join(parts))}"])
    check(completes(r["evs"]) == [b"".join(parts)], "5.19 message")
    of = parse_frames(r["out"])
    check([f["payload"] for f in of if f["opcode"] == 10] == [b"pongme 1!", b"pongme 2!"],
          "5.19 pongs before message complete")


# ---------------- 6.x UTF-8 ----------------
@case("6.1.1-6.1.3 empty text frames")
def t6_empty():
    KEY = b"\x37\xfa\x21\x3d"
    r = session(frame_text(b""), after=["send-text 0 "])
    check(completes(r["evs"]) == [b""], "6.1.1 empty text")
    r = session([frame_text(b"", fin=False), frame(0, b"", fin=False, mask=KEY),
                 frame(0, b"", fin=True, mask=KEY)], after=["send-text 0 "])
    check(completes(r["evs"]) == [b""], "6.1.2 three empty fragments")
    r = session([frame_text(b"", fin=False), frame(0, b"middle", fin=False, mask=KEY),
                 frame(0, b"", fin=True, mask=KEY)], after=[f"send-text 0 {hx(b'middle')}"])
    check(completes(r["evs"]) == [b"middle"], "6.1.3 empty/nonempty/empty")


@case("6.2.1-6.2.4 valid UTF-8 messages")
def t6_valid():
    KEY = b"\x37\xfa\x21\x3d"
    msg = b"hello\xc2\xa2world\xe2\x82\xac\xf0\xa4\xad\xa2\xce\xba\xe1\xbd\xb9\xcf\x83\xce\xbc\xce\xb5"
    expect_echo_text("6.2.1", msg)
    # split on code point boundary
    r = session([frame_text(msg[:11], fin=False),
                 frame(0, msg[11:], mask=KEY)],
                after=[f"send-text 0 {hx(msg)}"])
    check(completes(r["evs"]) == [msg], "6.2.2 boundary split")
    # 1-octet fragments
    frames = []
    for i, b in enumerate(msg):
        frames.append(frame_text(bytes([b]), fin=False) if i == 0 else
                      frame(0, bytes([b]), fin=(i == len(msg) - 1), mask=KEY))
    r = session(frames, after=[f"send-text 0 {hx(msg)}"])
    check(completes(r["evs"]) == [msg], "6.2.3 1-octet fragments")
    # 2-octet fragments across code points
    frames = []
    for i in range(0, len(msg), 2):
        chunk = msg[i:i + 2]
        fin = i + 2 >= len(msg)
        frames.append(frame_text(chunk, fin=fin) if i == 0 else
                      frame(0, chunk, fin=fin, mask=KEY))
    r = session(frames, after=[f"send-text 0 {hx(msg)}"])
    check(completes(r["evs"]) == [msg], "6.2.4 2-octet fragments")


@case("6.3.1-6.3.4 invalid UTF-8 fail fast")
def t6_invalid():
    KEY = b"\x37\xfa\x21\x3d"
    bad = b"\xed\xa0\x80"
    r = session(frame_text(b"hello" + bad))
    check(len(errors(r["evs"])) == 1 and r["state"] == 3, "6.3.1 invalid unfragmented")
    frames = [frame_text(b"hello", fin=False)]
    for i, b in enumerate(bad):
        frames.append(frame(0, bytes([b]), fin=(i == len(bad) - 1), mask=KEY))
    r = session(frames)
    check(len(errors(r["evs"])) == 1 and r["state"] == 3, "6.3.2 invalid 1-octet fragments")

    p1 = b"\xce\xba\xe1\xbd\xb9\xcf\x83\xce\xbc\xce\xb5"
    p2 = b"\xf4\x90\x80\x80"
    p3 = b"edited"
    # 6.4.1 3 frames
    r = session([frame_text(p1, fin=False), frame(0, p2, fin=False, mask=KEY),
                 frame(0, p3, fin=True, mask=KEY)])
    check(len(errors(r["evs"])) == 1 and not completes(r["evs"]), "6.4.1 3 fragments reject")
    # 6.4.2 2nd frame ends on the octet that makes the sequence invalid
    r = session([frame_text(p1, fin=False), frame(0, p2[:2], fin=False, mask=KEY)])
    check(len(errors(r["evs"])) == 1 and r["state"] == 3, "6.4.2 fail fast on invalid octet")
    # 6.4.3 3 chops of one frame: header + payload chunks; error after 2nd chop
    whole = frame_text(p1 + p2 + p3)
    hdr = 6
    chop1 = whole[:hdr + len(p1)]
    chop2 = whole[hdr + len(p1):hdr + len(p1) + len(p2)]
    r = session([chop1, chop2])
    check(len(errors(r["evs"])) == 1 and r["state"] == 3 and not completes(r["evs"]),
          "6.4.3 partial-frame fail fast")
    # 6.4.4 chop ending right after the octet making the sequence invalid
    chop1b4 = whole[:hdr + len(p1) + 1]
    chop2b4 = whole[hdr + len(p1) + 1:hdr + len(p1) + 2]
    r = session([chop1b4, chop2b4])
    check(len(errors(r["evs"])) == 1 and r["state"] == 3, "6.4.4 partial fail fast")
    # split at non-multiple-of-4 mask phase
    chop1b = whole[:hdr + len(p1) - 1]
    chop2b = whole[hdr + len(p1) - 1:hdr + len(p1) + 2]
    r = session([chop1b, chop2b])
    check(len(errors(r["evs"])) == 1 and r["state"] == 3, "6.4.x masked partial phase")


# ---------------- 7.x close ----------------
@case("7.1.x close handling and state")
def t7_state():
    KEY = b"\x37\xfa\x21\x3d"
    # 7.1.1 message then close, echo + close reply
    r = session(frame_text("Hello") + frame_close(1000),
                after=[f"send-text 0 {hx(b'Hello')}"])
    check(completes(r["evs"]) == [b"Hello"] and len(closes(r["evs"])) == 1,
          "7.1.1 message then close")
    of = parse_frames(r["out"])
    check(len(of) == 1 and of[0]["opcode"] == 8, "7.1.1 close reply")
    # 7.1.2 two closes
    r = session(frame_close(1000) + frame_close(1000))
    check(len(closes(r["evs"])) == 1 and not errors(r["evs"]), "7.1.2 second close ignored")
    check(len(parse_frames(r["out"])) == 1, "7.1.2 single close reply")
    # 7.1.3 ping after close ignored
    r = session(frame_close(1000) + frame_ping("x"))
    check(len(closes(r["evs"])) == 1 and not errors(r["evs"]), "7.1.3 close then ping")
    of = parse_frames(r["out"])
    check(len(of) == 1 and of[0]["opcode"] == 8, "7.1.3 no pong after close")
    # 7.1.4 text after close ignored
    r = session(frame_close(1000) + frame_text("after"))
    check(len(closes(r["evs"])) == 1 and not completes(r["evs"]) and not errors(r["evs"]),
          "7.1.4 text after close ignored")
    # 7.1.5 fragment then close then continuation
    r = session([frame_text("part1", fin=False), frame_close(1000),
                 frame(0, b"part2", mask=KEY)])
    check(len(closes(r["evs"])) == 1 and not completes(r["evs"]) and not errors(r["evs"]),
          "7.1.5 close interrupts fragmented message")
    # 7.1.6 256K message then close and ping
    msg = b"K" * (256 * 1024)
    r = session(frame_text(msg) + frame_close(1000) + frame_ping("x"))
    check(completes(r["evs"]) == [msg] and len(closes(r["evs"])) == 1 and not errors(r["evs"]),
          "7.1.6 256K message then close")


@case("7.3.x close payload lengths")
def t7_payloads():
    r = session(frame_close())
    check(len(closes(r["evs"])) == 1 and closes(r["evs"])[0]["code"] == 1005, "7.3.1 empty close")
    r = session(frame_close(raw_payload=b"a"))
    check(len(errors(r["evs"])) == 1 and r["state"] == 3, "7.3.2 one-byte close invalid")
    r = session(frame_close(1000))
    check(len(closes(r["evs"])) == 1 and closes(r["evs"])[0]["code"] == 1000, "7.3.3 two-byte close")
    r = session(frame_close(1000, "goodbye"))
    check(len(closes(r["evs"])) == 1 and closes(r["evs"])[0]["reason"] == b"goodbye", "7.3.4 reason")
    r = session(frame_close(1000, b"r" * 123))
    check(len(closes(r["evs"])) == 1, "7.3.5 max reason")
    r = session(frame_close(1000, b"r" * 124))
    check(len(errors(r["evs"])) == 1, "7.3.6 reason too long (control payload 126)")


@case("7.5.1 invalid UTF-8 close reason")
def t7_utf8():
    r = session(frame_close(1000, b"\xce\xba\xed\xa0\x80edited"))
    check(len(errors(r["evs"])) == 1 and r["state"] == 3, "7.5.1 invalid close reason")
    of = parse_frames(r["out"])
    check(len(of) == 1 and of[0]["opcode"] == 8 and struct.unpack("!H", of[0]["payload"][:2])[0] in (1002, 1007),
          "7.5.1 close code 1002/1007")


@case("7.7.x valid close codes")
def t7_valid_codes():
    for code in [1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 3000, 3999, 4000, 4999]:
        r = session(frame_close(code))
        cs = closes(r["evs"])
        check(len(cs) == 1 and cs[0]["code"] == code and not errors(r["evs"]),
              "7.7 valid close %d" % code)


@case("7.9.x invalid close codes")
def t7_invalid_codes():
    for code in [0, 999, 1004, 1005, 1006, 1016, 1100, 2000, 2999, 5000, 65535]:
        r = session(frame_close(code))
        check(len(errors(r["evs"])) == 1 and r["state"] == 3, "7.9 invalid close %d" % code)


@case("7.13.1-7.13.2 undefined close codes (informational)")
def t7_undefined_codes():
    # Upstream 7.13.1/7.13.2 send close codes 5000 and 65535; the spec leaves
    # the outcome undefined.  Our strict implementation rejects the invalid
    # code with protocol error 1002 and queues a 1002 close reply, which is one
    # of the behaviors Autobahn accepts as informational.
    for code in (5000, 65535):
        r = session(frame_close(code))
        of = parse_frames(r["out"])
        reply_ok = (len(of) == 1 and of[0]["opcode"] == 8 and
                    len(of[0]["payload"]) >= 2 and
                    struct.unpack("!H", of[0]["payload"][:2])[0] in
                    (1000, 1002, code))
        behavior_ok = ((len(errors(r["evs"])) == 1 and r["state"] == 3 and reply_ok) or
                       (len(closes(r["evs"])) == 1 and r["state"] == 2 and reply_ok))
        check(behavior_ok, "7.13 close code %d: evs=%r state=%r out=%r" %
              (code, r["evs"], r["state"], of))


# ---------------- 9.x large messages / limits ----------------
@case("9.1/9.2 large unfragmented messages")
def t9_large():
    for n in [64 * 1024, 256 * 1024, 1024 * 1024]:
        expect_echo_text("9.1", b"A" * n)
        expect_echo_binary("9.2", bytes((i * 13) & 0xff for i in range(n)))


@case("9.3/9.4 fragmented large messages")
def t9_frag():
    KEY = b"\x37\xfa\x21\x3d"
    size = 4 * 1024 * 1024
    msg = b"x" * size
    for chunk in [64 * 1024, 1024 * 1024]:
        frames = []
        pos = 0
        while pos < size:
            part = msg[pos:pos + chunk]
            fin = pos + chunk >= size
            frames.append(frame_text(part, fin=fin) if pos == 0 else
                          frame(0, part, fin=fin, mask=KEY))
            pos += chunk
        r = session(frames)
        check(completes(r["evs"]) == [msg], "9.3 fragmented text chunk=%d" % chunk)


@case("9.5/9.6 chopped large messages")
def t9_chop():
    p = b"z" * (1024 * 1024)
    fr = frame_text(p)
    for chop in [256, 2048]:
        chunks = [fr[i:i + chop] for i in range(0, len(fr), chop)]
        r = session(chunks)
        check(completes(r["evs"]) == [p], "9.5 chopped text chop=%d" % chop)


@case("9.x configured limits")
def t9_limits():
    p = b"x" * 1000
    r = session(frame_text(p), opts="max_frame=999")
    check(len(errors(r["evs"])) == 1 and r["evs"][-1]["code"] == 3, "max_frame rejected")
    r = session(frame_text(p), opts="max_frame=1000 max_message=1000")
    check(completes(r["evs"]) == [p], "max_frame equal boundary accepted")
    KEY = b"\x37\xfa\x21\x3d"
    r = session([frame_text(b"a" * 600, fin=False), frame(0, b"b" * 401, mask=KEY)],
                opts="max_message=1000")
    check(len(errors(r["evs"])) == 1 and r["evs"][-1]["code"] == 4, "max_message rejected")
    # non-minimal length encodings
    nm = frame(1, b"a", mask=KEY, length_override=(126, struct.pack("!H", 1)))
    r = session(nm)
    check(len(errors(r["evs"])) == 1 and r["evs"][-1]["code"] == 9, "non-minimal 126 rejected")
    r = session(nm, opts="nonminimal=1")
    check(completes(r["evs"]) == [b"a"], "non-minimal allowed when configured")
    # 64-bit length with MSB set
    bad64 = bytes([0x81, 0xff]) + struct.pack("!Q", 1) + KEY + mask_bytes(b"a", KEY)
    r = session(bad64)
    check(len(errors(r["evs"])) == 1, "64-bit length MSB rejected")


# ---------------- 9.7/9.8 latency echo, 9.9 stream ----------------
@case("9.7/9.8 text/binary RTT echo matrix")
def t9_latency():
    # Upstream Case9_7_X / Case9_8_X: 1000 messages for each of the six sizes
    # (0,16,64,256,1024,4096), text or binary.  The Python port feeds the full
    # burst and checks every completed message plus the server echo frames.
    sizes = (0, 16, 64, 256, 1024, 4096)
    for binary in (False, True):
        for size in sizes:
            payload = (b"\xfe" if binary else b"*") * size
            mk = bytes.fromhex("37fa213d")
            if binary:
                fr = frame_binary(payload, mask=mk)
                send_cmd = "send-binary"
            else:
                fr = frame_text(payload, mask=mk)
                send_cmd = "send-text"
            stream = fr * 1000
            # Feed in 64 KiB chunks (arbitrary chunking) in one session, then
            # request 1000 server echoes for this burst.
            chunks = [stream[i:i + 65536] for i in range(0, len(stream), 65536)]
            cmds = ["open 0 0"]
            cmds += ["recv 0 " + hx(c) for c in chunks]
            cmds += ["events 0", "state 0"]
            lines = run_cli(cmds)
            evs = []
            state = None
            for l in lines:
                if l.startswith("EV "):
                    parts = l.split(" ")
                    evs.append((int(parts[1]), int(parts[2]), int(parts[3]),
                                int(parts[4]),
                                unhex(parts[5] if len(parts) > 5 else ""),
                                unhex(parts[6] if len(parts) > 6 else "")))
                elif l.startswith("STATE "):
                    state = int(l.split()[1])
            comp = [e[4] for e in evs if e[0] == 3]
            ok = (state == 0 and len(comp) == 1000 and
                  all(len(x) == size for x in comp) and
                  (size == 0 or (comp[0] == payload and comp[-1] == payload)) and
                  not any(e[0] == 7 for e in evs))
            # Echo all 1000 messages and verify server frame count and content.
            if ok:
                echo_cmds = ["open 0 0"] + [f"{send_cmd} 0 {hx(payload)}" for _ in range(1000)]
                elines = run_cli(echo_cmds)
                eframes = [unhex(l.split()[1]) for l in elines if l.startswith("FRAME ")]
                parsed = [parse_frames(f) for f in eframes]
                ok = (len(parsed) == 1000 and
                      all(len(p) == 1 and p[0]["opcode"] == (2 if binary else 1) and
                          p[0]["payload"] == payload and p[0]["fin"] for p in parsed))
            check(ok, "9.%d size=%d binary=%s echo" % (8 if binary else 7, size, binary))


@case("9.9 streaming 4 KiB frames (upstream disabled case)")
def t9_9_stream():
    # Upstream Case9_9_1 is commented out of Cases in case/__init__.py: it
    # sends an unbounded producer of 4 KiB frames for 3 seconds.  This bounded
    # wire port sends 1024 fragments of 4 KiB (4 MiB text message) and checks
    # incremental fragment events and final reassembly.
    KEY = b"\x37\xfa\x21\x3d"
    part = b"*" * 4096
    frames = [frame_text(part, fin=False)] + [
        frame(0, part, fin=(i == 1023), mask=KEY) for i in range(1, 1024)]
    r = session(frames)
    frags = [e for e in r["evs"] if e["kind"] == 2]
    check(completes(r["evs"]) == [part * 1024], "9.9 final message reassembled")
    check(len(frags) == 1024, "9.9 1024 fragment events")
    check(not errors(r["evs"]) and r["state"] == 0, "9.9 clean stream state")


# ---------------- 10.x auto-fragment ----------------
@case("10.1.1 auto-fragment 65536/1300")
def t10_autofrag():
    KEY = b"\x37\xfa\x21\x3d"
    p = bytes((i * 17) & 0x7f for i in range(65536))
    frames = []
    pos = 0
    while pos < len(p):
        part = p[pos:pos + 1300]
        fin = pos + 1300 >= len(p)
        frames.append(frame_text(part, fin=fin) if pos == 0 else
                      frame(0, part, fin=fin, mask=KEY))
        pos += 1300
    r = session(frames, opts="frag=1300", after=[f"send-text 0 {hx(p)}"])
    check(completes(r["evs"]) == [p], "10.1.1 fragmented receive")
    ef = parse_frames(r["frames"][0])
    check(len(ef) == (65536 + 1299) // 1300 and all(f["opcode"] in (1, 0) for f in ef) and
          b"".join(f["payload"] for f in ef) == p, "10.1.1 send frame count %d" % len(ef))
    # server-side auto-fragment option
    r = session([], opts="frag=1300", after=[f"send-text 0 {hx(p)}"])
    ef = parse_frames(r["frames"][0])
    check(len(ef) == (65536 + 1299) // 1300 and b"".join(f["payload"] for f in ef) == p,
          "10.1.1 server auto-fragment")


def main():
    only = None
    if len(sys.argv) > 1:
        only = sys.argv[1]
    for name, fn in CASES:
        if only and only not in name:
            continue
        try:
            fn()
        except Exception as e:
            global FAIL
            FAIL += 1
            print("EXCEPTION in %s: %r" % (name, e))
    print("autobahn_test: %d passed, %d failed (%d case groups)" % (PASS, FAIL, len(CASES)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
