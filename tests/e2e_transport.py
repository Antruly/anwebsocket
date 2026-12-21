#!/usr/bin/env python3
"""Real loopback TCP / TLS end-to-end test for the anwebsocket C ABI.

The library is sans-IO; this harness supplies the transport (POSIX loopback
sockets in Python) and drives the public C ABI connection layer on both ends:
Upgrade handshake, unmasked/masked framing, reassembly, UTF-8 validation,
ping/pong, permessage-deflate negotiation and compressed echo, close
handshake.  TLS is supplied by Python's ssl module around the same socket;
the WebSocket bytes are produced and consumed by libanwebsocket.
"""
import ctypes
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from capi_smoke import (Capi, ConnOptions, ServerOptions, ClientOptions,
                        Event, LIB, u8p, szp)

FAIL = 0
PASS = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def conn_opts(role, deflate=False, noctx=False, max_msg=0):
    o = ConnOptions()
    o.max_frame = 0
    o.max_message = max_msg
    o.auto_fragment_size = 0
    o.close_timeout_ms = 5000
    o.role = role
    o.flags = 1 | 2 | 8  # auto pong, auto close, validate utf8
    o.mask_seed = 1 if role == 1 else 0
    o.client_max_window_bits = 15
    o.server_max_window_bits = 15
    return o


class Peer:
    """One C ABI connection handle with socket/outbox/event helpers."""

    def __init__(self, c, role, sock, hs=None, opts=None):
        self.c = c
        self.role = role
        self.sock = sock
        self.opts = opts or conn_opts(role)
        self.conn = c.lib.anws_conn_new(ctypes.byref(self.opts))
        if self.conn <= 0:
            raise RuntimeError("anws_conn_new failed")
        if hs is not None:
            rc = c.lib.anws_conn_apply_handshake(self.conn, hs)
            if rc != 0:
                raise RuntimeError("apply_handshake failed %d" % rc)

    def close(self):
        if self.conn > 0:
            self.c.lib.anws_conn_free(self.conn)
            self.conn = 0

    def drain_out(self):
        while True:
            n = ctypes.c_size_t(0)
            rc = self.c.lib.anws_conn_out_read(self.conn, None, 0,
                                               ctypes.byref(n))
            if n.value == 0:
                return
            if rc != -3:
                raise RuntimeError("out size query rc=%d" % rc)
            buf = ctypes.create_string_buffer(n.value)
            rc = self.c.lib.anws_conn_out_read(
                self.conn, ctypes.cast(buf, u8p), n.value, ctypes.byref(n))
            if rc != 0:
                raise RuntimeError("out_read rc=%d" % rc)
            self.sock.sendall(buf.raw[:n.value])

    def feed(self, data):
        if not data:
            return
        p = ctypes.c_char_p(data)
        used = ctypes.c_size_t(0)
        rc = self.c.lib.anws_conn_feed(self.conn, ctypes.cast(p, u8p),
                                       len(data), ctypes.byref(used))
        if rc != 0 or used.value != len(data):
            raise RuntimeError("feed rc=%d used=%d/%d" %
                               (rc, used.value, len(data)))

    def events(self):
        out = []
        ev = Event()
        while self.c.lib.anws_conn_has_event(self.conn) == 1:
            rc = self.c.lib.anws_conn_poll_event(self.conn, ctypes.byref(ev))
            if rc != 1:
                raise RuntimeError("poll_event rc=%d" % rc)
            pl = (ctypes.string_at(ev.payload, ev.payload_len)
                  if ev.payload_len else b"")
            rs = (ctypes.string_at(ev.reason, ev.reason_len)
                  if ev.reason_len else b"")
            out.append((ev.kind, ev.opcode, ev.code, ev.flags, pl, rs))
        return out

    def send_text(self, data):
        p = ctypes.c_char_p(data)
        rc = self.c.lib.anws_conn_send_text(self.conn,
                                            ctypes.cast(p, u8p), len(data))
        if rc != 0:
            raise RuntimeError("send_text rc=%d" % rc)
        self.drain_out()

    def send_binary(self, data):
        p = ctypes.c_char_p(data)
        rc = self.c.lib.anws_conn_send_binary(self.conn,
                                              ctypes.cast(p, u8p), len(data))
        if rc != 0:
            raise RuntimeError("send_binary rc=%d" % rc)
        self.drain_out()

    def send_ping(self, data):
        p = ctypes.c_char_p(data)
        rc = self.c.lib.anws_conn_send_ping(self.conn,
                                            ctypes.cast(p, u8p), len(data))
        if rc != 0:
            raise RuntimeError("send_ping rc=%d" % rc)
        self.drain_out()

    def send_stream(self, opcode, chunks):
        if self.c.lib.anws_conn_send_begin(self.conn, opcode) != 0:
            raise RuntimeError("send_begin failed")
        for i, ch in enumerate(chunks):
            p = ctypes.c_char_p(ch)
            used = ctypes.c_size_t(0)
            rc = self.c.lib.anws_conn_send_write(
                self.conn, ctypes.cast(p, u8p), len(ch), ctypes.byref(used))
            if rc != 0 or used.value != len(ch):
                raise RuntimeError("send_write rc=%d used=%d" %
                                   (rc, used.value))
            self.drain_out()
        if self.c.lib.anws_conn_send_end(self.conn) != 0:
            raise RuntimeError("send_end failed")
        self.drain_out()

    def send_close(self, code=1000, reason=b"bye"):
        p = ctypes.c_char_p(reason)
        rc = self.c.lib.anws_conn_send_close(
            self.conn, code, ctypes.cast(p, u8p), len(reason))
        if rc != 0:
            raise RuntimeError("send_close rc=%d" % rc)
        self.drain_out()

    def pump(self, deadline, want_complete=None):
        """Receive until a complete message (optional), close, or deadline."""
        got = None
        while time.monotonic() < deadline:
            self.drain_out()
            for e in self.events():
                if e[0] == 7:
                    raise RuntimeError("connection error event code=%d" % e[2])
                if e[0] == 3:
                    got = e[4]
                    if self.role == 0:
                        # server echoes application data messages
                        if e[1] == 1:
                            self.send_text(e[4])
                        else:
                            self.send_binary(e[4])
                if e[0] == 6:
                    return got, True
            if want_complete is not None and got is not None:
                return got, False
            if want_complete is None and got is not None:
                return got, False
            self.sock.settimeout(0.02)
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                continue
            except ssl.SSLWantReadError:
                continue
            if not data:
                return got, False
            self.feed(data)
        return got, False


def make_cert(tmpdir):
    cert = os.path.join(tmpdir, "cert.pem")
    key = os.path.join(tmpdir, "key.pem")
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=localhost",
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


def run_transport(c, use_tls, tmpdir):
    label = "tls" if use_tls else "tcp"
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    srv.settimeout(10)
    errs = []
    done = threading.Event()

    # Server handshake options (permessage-deflate offered/allowed).
    sopt = ServerOptions()
    sopt.max_header_bytes = 65536
    sopt.enable_deflate = 1
    sopt.no_context_takeover = 0
    sopt.server_max_window_bits = 15
    sopt.client_max_window_bits = 15

    def server_thread():
        peer = None
        try:
            raw, _ = srv.accept()
            raw.settimeout(10)
            if use_tls:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(*make_cert(tmpdir))
                conn_sock = ctx.wrap_socket(raw, server_side=True)
            else:
                conn_sock = raw
            req = b""
            while b"\r\n\r\n" not in req:
                chunk = conn_sock.recv(4096)
                if not chunk:
                    raise RuntimeError("server: EOF during handshake")
                req += chunk
            head, rest = req.split(b"\r\n\r\n", 1)
            head += b"\r\n\r\n"
            rp = ctypes.c_char_p(head)
            hs = c.lib.anws_handshake_server(ctypes.cast(rp, u8p), len(head),
                                             ctypes.byref(sopt))
            if hs <= 0 or c.lib.anws_hs_ok(hs) != 1:
                raise RuntimeError("server handshake failed")
            resp = c.hs_str(hs, 0)
            conn_sock.sendall(resp)
            hs_deflate = c.lib.anws_hs_deflate(hs) == 1
            peer = Peer(c, 0, conn_sock, hs=hs)
            c.lib.anws_hs_free(hs)
            hs = 0
            check(hs_deflate, "%s server negotiated permessage-deflate" % label)
            if rest:
                peer.feed(rest)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not done.is_set():
                peer.drain_out()
                evs = peer.events()
                closed = False
                for e in evs:
                    if e[0] == 7:
                        raise RuntimeError("server error event %d" % e[2])
                    if e[0] == 3:
                        if e[1] == 1:
                            peer.send_text(e[4])
                        else:
                            peer.send_binary(e[4])
                    if e[0] == 6:
                        closed = True
                if closed:
                    peer.drain_out()
                    break
                peer.sock.settimeout(0.02)
                try:
                    data = peer.sock.recv(65536)
                except socket.timeout:
                    continue
                except ssl.SSLWantReadError:
                    continue
                if not data:
                    break
                peer.feed(data)
            if peer is not None:
                peer.close()
            conn_sock.close()
        except Exception as exc:  # pragma: no cover - reported below
            errs.append(exc)
            try:
                srv.close()
            except OSError:
                pass

    th = threading.Thread(target=server_thread, daemon=True)
    th.start()

    # Client: real TCP/TLS connect, C ABI client handshake + connection.
    co = ClientOptions()
    host = b"127.0.0.1"
    target = b"/e2e"
    co.host = host
    co.host_len = len(host)
    co.target = target
    co.target_len = len(target)
    co.offer_deflate = 1
    co.client_no_context_takeover = 0
    co.server_no_context_takeover = 0
    co.client_max_window_bits = 15
    co.server_max_window_bits = 15
    req_hs = c.lib.anws_handshake_client_request(None, 0, ctypes.byref(co))
    check(req_hs > 0 and c.lib.anws_hs_ok(req_hs) == 1,
          "%s client request generated" % label)
    req = c.hs_str(req_hs, 0)
    key = c.hs_str(req_hs, 3)
    raw = socket.create_connection(("127.0.0.1", port), timeout=10)
    raw.settimeout(10)
    if use_tls:
        cctx = ssl._create_unverified_context()
        cli_sock = cctx.wrap_socket(raw, server_hostname="localhost")
    else:
        cli_sock = raw
    cli_sock.sendall(req)
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = cli_sock.recv(4096)
        if not chunk:
            raise RuntimeError("client: EOF during handshake")
        resp += chunk
    head, rest = resp.split(b"\r\n\r\n", 1)
    head += b"\r\n\r\n"
    hp = ctypes.c_char_p(head)
    kp = ctypes.c_char_p(key)
    resp_hs = c.lib.anws_handshake_client_parse(
        ctypes.cast(hp, u8p), len(head), ctypes.cast(kp, u8p), len(key),
        ctypes.byref(co))
    check(resp_hs > 0 and c.lib.anws_hs_ok(resp_hs) == 1 and
          c.lib.anws_hs_deflate(resp_hs) == 1,
          "%s client parse 101 + pmd" % label)
    cli = Peer(c, 1, cli_sock, hs=resp_hs)
    c.lib.anws_hs_free(req_hs)
    c.lib.anws_hs_free(resp_hs)
    if rest:
        cli.feed(rest)

    # Text echo (small) over real transport.
    msg = b"hello over real " + label.encode() + b" socket"
    cli.send_text(msg)
    got, _ = cli.pump(time.monotonic() + 5, want_complete=True)
    check(got == msg, "%s text echo" % label)

    # Compressed large text echo (repeated JSON-ish payload).
    big = (b'{"transport":"%s","payload":"abcdefghij"}' % label.encode()) * 700
    cli.send_text(big)
    got, _ = cli.pump(time.monotonic() + 8, want_complete=True)
    check(got == big, "%s compressed large text echo" % label)

    # Binary echo via streaming send (4 KiB chunks).
    blob = bytes((i * 37 + 11) & 0xff for i in range(40000))
    cli.send_stream(2, [blob[i:i + 4096] for i in range(0, len(blob), 4096)])
    got, _ = cli.pump(time.monotonic() + 8, want_complete=True)
    check(got == blob, "%s streaming binary echo" % label)

    # Ping/pong (server auto-pong).
    cli.send_ping(b"ping-" + label.encode())
    seen_pong = False
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not seen_pong:
        cli.drain_out()
        for e in cli.events():
            if e[0] == 5 and e[4] == b"ping-" + label.encode():
                seen_pong = True
            if e[0] == 7:
                raise RuntimeError("client error %d" % e[2])
        if not seen_pong:
            cli_sock.settimeout(0.05)
            try:
                data = cli_sock.recv(65536)
            except socket.timeout:
                continue
            except ssl.SSLWantReadError:
                continue
            if not data:
                break
            cli.feed(data)
    check(seen_pong, "%s ping/pong" % label)

    # Close handshake; client reaches closed state.
    cli.send_close(1000, b"bye-" + label.encode())
    closed = False
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not closed:
        cli.drain_out()
        for e in cli.events():
            if e[0] == 6 and e[2] == 1000:
                closed = True
            if e[0] == 7:
                raise RuntimeError("client close error %d" % e[2])
        if c.lib.anws_conn_state(cli.conn) == 2:
            closed = True
        if not closed:
            cli_sock.settimeout(0.05)
            try:
                data = cli_sock.recv(65536)
            except socket.timeout:
                continue
            except ssl.SSLWantReadError:
                continue
            if not data:
                break
            cli.feed(data)
    check(closed and c.lib.anws_conn_state(cli.conn) == 2,
          "%s close handshake state=closed" % label)
    done.set()
    cli.close()
    cli_sock.close()
    srv.close()
    th.join(timeout=5)
    if errs:
        raise errs[0]


def main():
    if not os.path.exists(LIB):
        raise SystemExit("missing %s (run `make lib`)" % LIB)
    if not shutil.which("openssl"):
        raise SystemExit("openssl CLI required to generate ephemeral TLS cert")
    c = Capi(LIB)
    with tempfile.TemporaryDirectory(prefix="anws-e2e-") as td:
        run_transport(c, False, td)
        run_transport(c, True, td)
    print("e2e_transport: %d passed, %d failed (loopback TCP + TLS)" %
          (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
