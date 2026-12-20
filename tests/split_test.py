#!/usr/bin/env python3
"""Split invariance: feeding the same byte stream in any chunking produces the
same events, state and auto-reply bytes."""
import os
import random
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wslib import (frame, frame_binary, frame_close, frame_ping, frame_pong,
                   frame_text, hx, run_cli, run_sessions, unhex)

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


def summary(res):
    return ([(e["kind"], e["opcode"], e["code"], e["flags"], e["payload"], e["reason"])
             for e in res["evs"]], res["state"], res["out"])


def test_stream(name, opts, stream):
    total = 0
    sessions = [(opts, [stream])]
    # byte-wise
    sessions.append((opts, [stream[i:i + 1] for i in range(len(stream))]))
    # every single cut
    for k in range(1, len(stream)):
        sessions.append((opts, [stream[:k], stream[k:]]))
    # every two-cut split for shorter streams
    if len(stream) <= 96:
        for a in range(1, len(stream)):
            for b in range(a + 1, len(stream)):
                sessions.append((opts, [stream[:a], stream[a:b], stream[b:]]))
    # random multi-chunk splits
    rnd = random.Random(12345 + len(stream))
    for _ in range(25):
        n = len(stream)
        cuts = sorted(rnd.sample(range(1, n), min(rnd.randint(1, 6), max(1, n - 1)))) if n > 1 else []
        chunks = []
        prev = 0
        for c in cuts + [n]:
            chunks.append(stream[prev:c])
            prev = c
        sessions.append((opts, chunks))
    results = run_sessions(sessions)
    base = summary(results[0])
    bad = 0
    for idx, r in enumerate(results[1:], 1):
        if summary(r) != base:
            bad += 1
            if bad <= 3:
                print("  mismatch %s #%d: %r != %r" % (name, idx, summary(r), base))
    check(bad == 0, "%s: %d/%d splits differ" % (name, bad, len(sessions) - 1))
    # The in-place bytes-handle receive path must produce identical results.
    bresults = run_sessions(sessions, "recv-bytes")
    bbase = summary(bresults[0])
    bbad = 0
    for idx, r in enumerate(bresults):
        if summary(r) != base:
            bbad += 1
            if bbad <= 3:
                print("  recv-bytes mismatch %s #%d: %r != %r" % (name, idx, summary(r), base))
    if bbase != base:
        bbad += 1
    check(bbad == 0, "%s: %d/%d recv-bytes sessions differ" % (name, bbad, len(sessions)))
    return len(sessions) - 1


def main():
    global PASS, FAIL
    streams = []

    # 1. mixed valid traffic ending in close
    s = (frame_text("Hello") + frame_ping(b"ping!") +
         frame_text("frag1", fin=False) + frame(0, b"frag2", mask=KEY) +
         frame_pong(b"unsolicited") +
         frame_binary(bytes(range(64))) +
         frame_close(1000, b"bye"))
    streams.append(("mixed+close", "", s))

    # 2. valid multi-byte UTF-8 across fragments and frame boundaries
    msg = "héllo — κόσμε — 日本語 — \U0001F600".encode()
    parts = [msg[:3], msg[3:7], msg[7:11], msg[11:14], msg[14:]]
    s = b"".join([frame_text(parts[0], fin=False)] +
                 [frame(0, p, fin=(i == len(parts) - 2), mask=KEY)
                  for i, p in enumerate(parts[1:])])
    streams.append(("utf8-fragments", "", s))

    # 3. invalid UTF-8 partial frame fail-fast
    bad = b"\xce\xba\xe1\xbd\xb9\xcf\x83\xce\xbc\xce\xb5\xf4\x90\x80\x80edited"
    streams.append(("utf8-invalid", "", frame_text(bad)))

    # 4. invalid close payload
    streams.append(("close-invalid", "", frame_close(raw_payload=b"x")))

    # 5. non-minimal length and reserved opcode
    nm = frame(1, b"a", mask=KEY, length_override=(126, struct.pack("!H", 1)))
    streams.append(("nonminimal", "", nm))
    streams.append(("reserved-op", "", frame(5, b"abc", mask=KEY) + frame_ping(b"x")))

    # 6. permessage-deflate frame + close
    gen = run_cli(["open 1 1 deflate=1 cnc=1 snc=1",
                   "send-text 1 " + hx(b"compressed payload " * 20)])
    cframes = [unhex(l.split()[1]) for l in gen if l.startswith("FRAME ")]
    streams.append(("deflate", "deflate=1 cnc=1 snc=1", cframes[0] + frame_close(1000)))

    # 7. incomplete trailing frame stays pending without error
    whole = frame_binary(bytes((i * 7) & 0xff for i in range(300))) + frame_ping(b"last")
    streams.append(("incomplete-tail", "", whole[:-3]))

    # 8. fragmented message interrupted by close
    streams.append(("frag-close", "", frame_text("abc", fin=False) + frame_close(1000) +
                    frame(0, b"def", mask=KEY)))

    # 9. ping payload 125 with control frame max and octet-unsafe boundaries
    streams.append(("ping125", "", frame_ping(bytes(range(125))) + frame_text("ok")))

    total_splits = 0
    for name, opts, stream in streams:
        total_splits += test_stream(name, opts, stream)
    print("split_test: %d passed, %d failed (%d split sessions)" % (PASS, FAIL, total_splits))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
