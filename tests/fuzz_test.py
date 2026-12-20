#!/usr/bin/env python3
"""Randomized mutation and property tests for the protocol layer.

Every mutated or random byte stream must be handled without crashing, with
well-formed events and auto-reply frames, and must satisfy basic state-machine
invariants (no events after error, valid UTF-8 on delivered text messages).
"""
import os
import random
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wslib import (frame, frame_binary, frame_close, frame_ping, frame_pong,
                   frame_text, hx, mask_bytes, run_cli, run_sessions, unhex)

KEY = b"\x37\xfa\x21\x3d"
PASS = 0
FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def parse_server_frames(data):
    """Strictly parse unmasked frames produced by the server side."""
    out = []
    i = 0
    while i < len(data):
        if i + 2 > len(data):
            raise ValueError("truncated header")
        b0, b1 = data[i], data[i + 1]
        if b1 & 0x80:
            raise ValueError("server frame masked")
        op = b0 & 0x0f
        fin = bool(b0 & 0x80)
        l7 = b1 & 0x7f
        i += 2
        if l7 == 126:
            if i + 2 > len(data):
                raise ValueError("truncated 126 length")
            plen = struct.unpack("!H", data[i:i + 2])[0]
            if plen < 126:
                raise ValueError("non-minimal 126")
            i += 2
        elif l7 == 127:
            if i + 8 > len(data):
                raise ValueError("truncated 127 length")
            plen = struct.unpack("!Q", data[i:i + 8])[0]
            if plen <= 65535:
                raise ValueError("non-minimal 127")
            i += 8
        else:
            plen = l7
        if i + plen > len(data):
            raise ValueError("truncated payload")
        payload = data[i:i + plen]
        i += plen
        if op >= 8 and (not fin or plen > 125):
            raise ValueError("bad control frame")
        if op == 8:
            if plen == 1:
                raise ValueError("close payload len 1")
            if plen >= 2:
                code = struct.unpack("!H", payload[:2])[0]
                if not ((1000 <= code <= 1003) or (1007 <= code <= 1014) or (3000 <= code <= 4999)):
                    raise ValueError("bad close code %d" % code)
                payload[2:].decode("utf-8")
        out.append((op, fin, payload))
    return out


def validate_results(results, label):
    bad = 0
    for idx, r in enumerate(results):
        try:
            state = r["state"]
            evs = r["evs"]
            assert state in (0, 2, 3), "bad state %r" % state
            seen_error = False
            for e in evs:
                assert 1 <= e["kind"] <= 7, "bad event kind %r" % e
                assert e["opcode"] in (0, 1, 2, 8, 9, 10), "bad event opcode %r" % e
                if e["kind"] == 3 and e["opcode"] == 1:
                    e["payload"].decode("utf-8")
                if seen_error:
                    raise AssertionError("event after error: %r" % evs)
                if e["kind"] == 7:
                    seen_error = True
            if seen_error:
                assert state == 3, "error event but state %r" % state
            parse_server_frames(r["out"])
        except Exception as ex:
            bad += 1
            if bad <= 5:
                print("  invariant violation %s #%d: %s result=%r" % (label, idx, ex, r))
    check(bad == 0, "%s: %d invariant violations" % (label, bad))


def mutate(rnd, data):
    b = bytearray(data)
    mode = rnd.randrange(6)
    if mode == 0 and b:
        for _ in range(rnd.randint(1, 4)):
            i = rnd.randrange(len(b))
            b[i] ^= 1 << rnd.randrange(8)
    elif mode == 1 and b:
        del b[rnd.randrange(len(b)):rnd.randrange(len(b)) + rnd.randint(1, 4)]
    elif mode == 2:
        pos = rnd.randrange(len(b) + 1)
        b[pos:pos] = bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 6)))
    elif mode == 3 and b:
        b = b[:rnd.randrange(len(b) + 1)]
    elif mode == 4 and len(b) >= 2:
        b[0] = rnd.randrange(256)
        b[1] = rnd.randrange(256)
    elif mode == 5 and len(b) >= 4:
        # random length field near a boundary
        b[1] = (b[1] & 0x80) | rnd.choice([125, 126, 127, 0x7f])
        pos = rnd.randrange(len(b))
        b[pos] = rnd.randrange(256)
    return bytes(b)


def main():
    rnd = random.Random(20261220)
    bases = [
        frame_text("hello"),
        frame_text("hello", rsv1=True),
        frame_binary(bytes(range(64))),
        frame_text("frag", fin=False) + frame(0, b"ment", mask=KEY),
        frame_ping(b"ping") + frame_pong(b"pong"),
        frame_close(1000, b"bye"),
        frame_close(raw_payload=b"x"),
        frame(3, b"x", mask=KEY),
        frame(1, b"a", mask=KEY, length_override=(126, struct.pack("!H", 1))),
        bytes.fromhex("818537fa213d7f9f4d5158"),
    ]
    # raw random byte streams
    raw_sessions = [("", [bytes(rnd.randrange(256) for _ in range(rnd.randint(0, 300)))])
                    for _ in range(600)]
    results = run_sessions(raw_sessions)
    validate_results(results, "random")
    bresults = run_sessions(raw_sessions, "recv-bytes")
    validate_results(bresults, "random-bytes")
    bdiff = 0
    for r, br in zip(results, bresults):
        key_r = ([(e["kind"], e["opcode"], e["code"], e["flags"], e["payload"], e["reason"])
                  for e in r["evs"]], r["state"], r["out"])
        key_b = ([(e["kind"], e["opcode"], e["code"], e["flags"], e["payload"], e["reason"])
                  for e in br["evs"]], br["state"], br["out"])
        if key_r != key_b:
            bdiff += 1
    check(bdiff == 0, "random: %d recv-bytes differences" % bdiff)

    # mutated valid frames
    mut_sessions = []
    for _ in range(1200):
        data = rnd.choice(bases)
        for _ in range(rnd.randint(1, 3)):
            data = mutate(rnd, data)
        mut_sessions.append(("", [data]))
    results = run_sessions(mut_sessions)
    validate_results(results, "mutation")

    # mutated with non-minimal/option variations
    opt_sessions = []
    for _ in range(300):
        data = mutate(rnd, rnd.choice(bases))
        opts = rnd.choice(["nonminimal=1", "auto_pong=0", "auto_close=0", "utf8=0",
                           "max_frame=32", "max_message=32"])
        opt_sessions.append((opts, [data]))
    results = run_sessions(opt_sessions)
    validate_results(results, "options")

    # random valid frame sequences: check messages round-trip as events
    valid_sessions = []
    expected = []
    for _ in range(150):
        parts = []
        exp = []
        for _ in range(rnd.randint(1, 4)):
            kind = rnd.randrange(4)
            if kind in (0, 1):
                n = rnd.randint(0, 400)
                payload = bytes((rnd.randrange(32, 127)) for _ in range(n))
                op = rnd.choice([1, 2])
                f = frame_text(payload) if op == 1 else frame_binary(payload)
                parts.append(f)
                exp.append((op, payload))
            elif kind == 2:
                payload = bytes(rnd.randrange(256) for _ in range(rnd.randint(0, 125)))
                parts.append(frame_ping(payload))
            else:
                payload = bytes(rnd.randrange(256) for _ in range(rnd.randint(0, 20)))
                parts.append(frame_pong(payload))
        valid_sessions.append(("", [b"".join(parts)]))
        expected.append(exp)
    results = run_sessions(valid_sessions)
    validate_results(results, "valid-seq")
    bad = 0
    for idx, (r, exp) in enumerate(zip(results, expected)):
        got = [(e["opcode"], e["payload"]) for e in r["evs"] if e["kind"] == 3]
        if got != exp or r["state"] != 0:
            bad += 1
            if bad <= 3:
                print("  valid-seq mismatch #%d: %r != %r state=%r" % (idx, got, exp, r["state"]))
    check(bad == 0, "valid frame sequences: %d mismatches" % bad)

    # fragmented random messages with arbitrary fragment boundaries
    frag_sessions = []
    frag_exp = []
    for _ in range(80):
        msg = bytes(rnd.randrange(32, 127) for _ in range(rnd.randint(0, 500)))
        op = rnd.choice([1, 2])
        frames = []
        pos = 0
        first = True
        if len(msg) == 0:
            frames.append(frame(op, b"", fin=True, mask=KEY))
        while pos < len(msg):
            take = min(len(msg) - pos, rnd.randint(1, 40))
            part = msg[pos:pos + take]
            pos += take
            fin = pos >= len(msg)
            if first:
                frames.append(frame(op, part, fin=fin, mask=KEY))
                first = False
            else:
                frames.append(frame(0, part, fin=fin, mask=KEY))
        frag_sessions.append(("", [b"".join(frames)]))
        frag_exp.append((op, msg))
    results = run_sessions(frag_sessions)
    validate_results(results, "frag-messages")
    bad = 0
    for idx, (r, exp) in enumerate(zip(results, frag_exp)):
        got = [(e["opcode"], e["payload"]) for e in r["evs"] if e["kind"] == 3]
        if got != [exp] or r["state"] != 0:
            bad += 1
    check(bad == 0, "fragmented random messages: %d mismatches" % bad)

    print("fuzz_test: %d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
