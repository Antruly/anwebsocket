"""Shared helpers for anwebsocket Python test suites (no third-party deps)."""
import os
import struct
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.environ.get("ANWS_CLI", os.path.join(ROOT, "build", "anwebsocket"))

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def run_cli(lines):
    if isinstance(lines, str):
        lines = lines.splitlines()
    data = ("\n".join(lines) + "\n").encode()
    p = subprocess.run([CLI], input=data, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("CLI failed rc=%d: %r" % (p.returncode, p.stderr[:400]))
    return p.stdout.decode().splitlines()


def hx(b):
    if isinstance(b, str):
        b = b.encode()
    return b.hex()


def unhex(s):
    return bytes.fromhex(s) if s else b""


def mask_bytes(data, key, phase=0):
    if isinstance(data, str):
        data = data.encode()
    out = bytearray(len(data))
    for i, b in enumerate(data):
        out[i] = b ^ key[(i + phase) % 4]
    return bytes(out)


def frame(opcode=1, payload=b"", fin=True, rsv1=False, rsv2=False, rsv3=False,
          mask=None, length_override=None, key_override=None, mask_key=None):
    """Build a frame.  `mask` is a bytes key or None; key_override lets tests
    emit a MASK bit with a custom/absent key for negative tests."""
    if isinstance(payload, str):
        payload = payload.encode()
    b0 = (0x80 if fin else 0) | (0x40 if rsv1 else 0) | (0x20 if rsv2 else 0) | (0x10 if rsv3 else 0) | (opcode & 0x0f)
    masked = mask is not None or key_override is not None
    if mask_key is None:
        mask_key = mask if mask is not None else b"\x37\xfa\x21\x3d"
    n = len(payload)
    if length_override is not None:
        l7, ext = length_override
    elif n < 126:
        l7, ext = n, b""
    elif n <= 0xffff:
        l7, ext = 126, struct.pack("!H", n)
    else:
        l7, ext = 127, struct.pack("!Q", n)
    b1 = (0x80 if masked else 0) | l7
    head = bytes([b0, b1]) + ext
    if masked:
        key = key_override if key_override is not None else mask_key
        head += key
        if key_override is not None and len(key) != 4:
            return head + payload
        body = mask_bytes(payload, key)
    else:
        body = payload
    return head + body


def frame_text(txt, fin=True, mask=True, **kw):
    key = kw.pop("mask_key", b"\x37\xfa\x21\x3d") if mask else None
    return frame(1, txt, fin=fin, mask=(key if mask else None), mask_key=key, **kw)


def frame_binary(data, fin=True, mask=True, **kw):
    key = kw.pop("mask_key", b"\x37\xfa\x21\x3d") if mask else None
    return frame(2, data, fin=fin, mask=(key if mask else None), mask_key=key, **kw)


def frame_close(code=None, reason=b"", fin=True, mask=True, raw_payload=None, **kw):
    if raw_payload is not None:
        payload = raw_payload
    elif code is None:
        payload = b""
    else:
        payload = struct.pack("!H", code) + (reason.encode() if isinstance(reason, str) else reason)
    key = kw.pop("mask_key", b"\x37\xfa\x21\x3d") if mask else None
    kw.setdefault("fin", fin)
    return frame(8, payload, mask=(key if mask else None), mask_key=key, **kw)


def frame_ping(payload=b"", mask=True, **kw):
    key = kw.pop("mask_key", b"\x37\xfa\x21\x3d") if mask else None
    kw.setdefault("fin", True)
    return frame(9, payload, mask=(key if mask else None), mask_key=key, **kw)


def frame_pong(payload=b"", mask=True, **kw):
    key = kw.pop("mask_key", b"\x37\xfa\x21\x3d") if mask else None
    kw.setdefault("fin", True)
    return frame(10, payload, mask=(key if mask else None), mask_key=key, **kw)


def parse_events(lines, start=None):
    """Return list of event dicts from CLI output lines, and index after END."""
    evs = []
    i = 0 if start is None else start
    while i < len(lines):
        line = lines[i]
        if line == "END":
            return evs, i + 1
        if line.startswith("EV "):
            parts = line.split(" ")
            evs.append({
                "kind": int(parts[1]),
                "opcode": int(parts[2]),
                "code": int(parts[3]),
                "flags": int(parts[4]),
                "payload": unhex(parts[5]),
                "reason": unhex(parts[6]),
            })
        i += 1
    raise AssertionError("missing END in CLI output: %r" % (lines,))


def run_sessions(sessions, recv_cmd="recv"):
    """Run many independent recv-only server sessions in one CLI process.

    sessions: list of (opts_string, [chunk_bytes, ...]).
    Returns a list of dicts with keys evs/state/out.
    """
    cmds = []
    for opts, chunks in sessions:
        cmds.append("open 0 0 " + opts)
        for c in chunks:
            cmds.append("%s 0 %s" % (recv_cmd, hx(c)))
        cmds.append("events 0")
        cmds.append("state 0")
        cmds.append("flush 0")
    lines = run_cli(cmds)
    results = []
    i = 0
    for _ in sessions:
        assert i < len(lines) and lines[i] == "OK", "expected OK at %d: %r" % (i, lines[i:i + 3])
        i += 1
        while i < len(lines) and lines[i].startswith("RECV"):
            i += 1
        evs = []
        while i < len(lines) and lines[i] != "END":
            assert lines[i].startswith("EV "), "expected EV: %r" % lines[i]
            parts = lines[i].split(" ")
            evs.append({
                "kind": int(parts[1]), "opcode": int(parts[2]),
                "code": int(parts[3]), "flags": int(parts[4]),
                "payload": unhex(parts[5] if len(parts) > 5 else ""),
                "reason": unhex(parts[6] if len(parts) > 6 else ""),
            })
            i += 1
        assert i < len(lines) and lines[i] == "END"
        i += 1
        assert lines[i].startswith("STATE "), "expected STATE: %r" % lines[i]
        state = int(lines[i].split()[1])
        i += 1
        assert lines[i].startswith("OUT "), "expected OUT: %r" % lines[i]
        parts = lines[i].split(" ")
        out = unhex(parts[1]) if len(parts) > 1 else b""
        i += 1
        results.append({"evs": evs, "state": state, "out": out})
    assert i == len(lines), "trailing CLI output: %r" % lines[i:]
    return results


def _evs_key(evs):
    return [(e["kind"], e["opcode"], e["code"], e["flags"], e["payload"], e["reason"])
            for e in evs]
