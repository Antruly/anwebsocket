#!/usr/bin/env python3
"""ctypes smoke/compliance test for the anwebsocket C ABI shared library."""
import ctypes
import os
import random
import struct
import subprocess
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wslib import (frame, frame_binary, frame_close, frame_ping, frame_pong,
                   frame_text, hx, mask_bytes, run_cli, unhex)
from vectors_test import UTF8_VECTORS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.environ.get("ANWEBSOCKET_LIB",
                     os.path.join(ROOT, "build", "libanwebsocket.so"))
CLI = os.environ.get("ANWEBSOCKET_BIN", os.path.join(ROOT, "build", "anwebsocket"))

PASS = 0
FAIL = 0
NOTES = []

KEY = b"\x37\xfa\x21\x3d"


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


u8p = ctypes.c_void_p
szp = ctypes.POINTER(ctypes.c_size_t)


class FrameInfo(ctypes.Structure):
    _fields_ = [
        ("fin", ctypes.c_uint64),
        ("rsv1", ctypes.c_uint64),
        ("rsv2", ctypes.c_uint64),
        ("rsv3", ctypes.c_uint64),
        ("opcode", ctypes.c_uint64),
        ("masked", ctypes.c_uint64),
        ("header_len", ctypes.c_uint64),
        ("payload_len", ctypes.c_uint64),
        ("frame_len", ctypes.c_uint64),
        ("mask_key", ctypes.c_uint64),
        ("payload", ctypes.c_void_p),
    ]


class ConnOptions(ctypes.Structure):
    _fields_ = [
        ("max_frame", ctypes.c_uint64),
        ("max_message", ctypes.c_uint64),
        ("auto_fragment_size", ctypes.c_uint64),
        ("close_timeout_ms", ctypes.c_uint64),
        ("role", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("mask_seed", ctypes.c_uint32),
        ("client_max_window_bits", ctypes.c_uint32),
        ("server_max_window_bits", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32),
    ]


class ServerOptions(ctypes.Structure):
    _fields_ = [
        ("max_header_bytes", ctypes.c_uint64),
        ("subprotocols", ctypes.c_char_p),
        ("subprotocols_len", ctypes.c_size_t),
        ("enable_deflate", ctypes.c_uint32),
        ("no_context_takeover", ctypes.c_uint32),
        ("server_max_window_bits", ctypes.c_uint32),
        ("client_max_window_bits", ctypes.c_uint32),
    ]


class ClientOptions(ctypes.Structure):
    _fields_ = [
        ("host", ctypes.c_char_p),
        ("host_len", ctypes.c_size_t),
        ("target", ctypes.c_char_p),
        ("target_len", ctypes.c_size_t),
        ("origin", ctypes.c_char_p),
        ("origin_len", ctypes.c_size_t),
        ("subprotocols", ctypes.c_char_p),
        ("subprotocols_len", ctypes.c_size_t),
        ("extensions", ctypes.c_char_p),
        ("extensions_len", ctypes.c_size_t),
        ("offer_deflate", ctypes.c_uint32),
        ("client_no_context_takeover", ctypes.c_uint32),
        ("server_no_context_takeover", ctypes.c_uint32),
        ("client_max_window_bits", ctypes.c_uint32),
        ("server_max_window_bits", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32),
    ]


class Event(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_uint32),
        ("opcode", ctypes.c_uint32),
        ("code", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("payload", u8p),
        ("payload_len", ctypes.c_size_t),
        ("reason", u8p),
        ("reason_len", ctypes.c_size_t),
    ]


class Capi:
    def __init__(self, path):
        self.lib = ctypes.CDLL(path)
        L = self.lib
        L.anws_parser_new.restype = ctypes.c_int64
        L.anws_parser_new.argtypes = [ctypes.c_uint64]
        L.anws_parser_new_ex.restype = ctypes.c_int64
        L.anws_parser_new_ex.argtypes = [ctypes.c_uint64, ctypes.c_uint32,
                                         ctypes.c_uint32]
        L.anws_parser_free.restype = None
        L.anws_parser_free.argtypes = [ctypes.c_int64]
        L.anws_parser_reset.restype = ctypes.c_int64
        L.anws_parser_reset.argtypes = [ctypes.c_int64]
        L.anws_parser_max_frame_size.restype = ctypes.c_uint64
        L.anws_parser_max_frame_size.argtypes = [ctypes.c_int64]
        L.anws_parser_error.restype = ctypes.c_int64
        L.anws_parser_error.argtypes = [ctypes.c_int64]
        L.anws_parser_execute.restype = ctypes.c_int64
        L.anws_parser_execute.argtypes = [ctypes.c_int64, u8p,
                                          ctypes.c_size_t, szp]
        L.anws_parser_take_result.restype = ctypes.c_int64
        L.anws_parser_take_result.argtypes = [ctypes.c_int64]
        L.anws_result_free.restype = None
        L.anws_result_free.argtypes = [ctypes.c_int64]
        for name in ("fin", "rsv1", "rsv2", "rsv3", "opcode", "masked"):
            fn = getattr(L, "anws_result_" + name)
            fn.restype = ctypes.c_int64
            fn.argtypes = [ctypes.c_int64]
        for name in ("header_len", "payload_len", "frame_len"):
            fn = getattr(L, "anws_result_" + name)
            fn.restype = ctypes.c_uint64
            fn.argtypes = [ctypes.c_int64]
        L.anws_result_mask_key.restype = ctypes.c_int64
        L.anws_result_mask_key.argtypes = [ctypes.c_int64, u8p]
        L.anws_result_payload_ptr.restype = u8p
        L.anws_result_payload_ptr.argtypes = [ctypes.c_int64]
        L.anws_result_payload_copy.restype = ctypes.c_int64
        L.anws_result_payload_copy.argtypes = [ctypes.c_int64, u8p,
                                               ctypes.c_size_t, szp]
        L.anws_frame_wire_size.restype = ctypes.c_uint64
        L.anws_frame_wire_size.argtypes = [ctypes.c_size_t, ctypes.c_bool]
        L.anws_build_frame.restype = ctypes.c_int64
        L.anws_build_frame.argtypes = [u8p, ctypes.c_size_t, ctypes.c_uint32,
                                       ctypes.c_bool, ctypes.c_uint32, u8p,
                                       ctypes.c_size_t, u8p]
        L.anws_mask_inplace.restype = ctypes.c_int64
        L.anws_mask_inplace.argtypes = [u8p, ctypes.c_size_t, u8p,
                                        ctypes.c_size_t]
        L.anws_utf8_validate.restype = ctypes.c_int64
        L.anws_utf8_validate.argtypes = [u8p, ctypes.c_size_t]
        L.anws_utf8_validate_ex.restype = ctypes.c_int64
        L.anws_utf8_validate_ex.argtypes = [u8p, ctypes.c_size_t, szp]
        L.anws_close_parse.restype = ctypes.c_int64
        L.anws_close_parse.argtypes = [u8p, ctypes.c_size_t, u8p, u8p,
                                       ctypes.c_size_t, szp]
        L.anws_close_build.restype = ctypes.c_int64
        L.anws_close_build.argtypes = [ctypes.c_uint32, u8p, ctypes.c_size_t,
                                       u8p, ctypes.c_size_t, szp]
        L.anws_error_name.restype = ctypes.c_int64
        L.anws_error_name.argtypes = [ctypes.c_int64, u8p, ctypes.c_size_t,
                                      szp]
        for pre in ("deflate_ctx", "inflate_ctx"):
            getattr(L, "anws_" + pre + "_new").restype = ctypes.c_int64
            getattr(L, "anws_" + pre + "_free").restype = None
            getattr(L, "anws_" + pre + "_free").argtypes = [ctypes.c_int64]
            fnl = getattr(L, "anws_" + pre + "_output_len")
            fnl.restype = ctypes.c_uint64
            fnl.argtypes = [ctypes.c_int64]
            fnp = getattr(L, "anws_" + pre + "_output_ptr")
            fnp.restype = u8p
            fnp.argtypes = [ctypes.c_int64]
        L.anws_deflate_ctx_new.argtypes = [ctypes.c_uint32, ctypes.c_int32]
        L.anws_deflate_ctx_compress.restype = ctypes.c_int64
        L.anws_deflate_ctx_compress.argtypes = [ctypes.c_int64, u8p,
                                                ctypes.c_size_t]
        L.anws_inflate_ctx_new.argtypes = [ctypes.c_uint32]
        L.anws_inflate_ctx_decompress.restype = ctypes.c_int64
        L.anws_inflate_ctx_decompress.argtypes = [ctypes.c_int64, u8p,
                                                 ctypes.c_size_t,
                                                 ctypes.c_uint64]
        L.anws_pmd_new.restype = ctypes.c_int64
        L.anws_pmd_new.argtypes = [ctypes.c_bool, ctypes.c_bool,
                                   ctypes.c_bool, ctypes.c_uint32,
                                   ctypes.c_uint32, ctypes.c_int32]
        L.anws_pmd_free.restype = None
        L.anws_pmd_free.argtypes = [ctypes.c_int64]
        L.anws_pmd_compress.restype = ctypes.c_int64
        L.anws_pmd_compress.argtypes = [ctypes.c_int64, u8p, ctypes.c_size_t]
        L.anws_pmd_decompress.restype = ctypes.c_int64
        L.anws_pmd_decompress.argtypes = [ctypes.c_int64, u8p,
                                          ctypes.c_size_t, ctypes.c_uint64]
        L.anws_pmd_output_len.restype = ctypes.c_uint64
        L.anws_pmd_output_len.argtypes = [ctypes.c_int64]
        L.anws_pmd_output_ptr.restype = u8p
        L.anws_pmd_output_ptr.argtypes = [ctypes.c_int64]
        L.anws_pmd_extension_header.restype = ctypes.c_int64
        L.anws_pmd_extension_header.argtypes = [ctypes.c_int64, u8p,
                                                ctypes.c_size_t, szp]
        L.anws_ctx_new.restype = ctypes.c_int64
        L.anws_ctx_new.argtypes = [ctypes.c_uint64]
        L.anws_ctx_new_ex.restype = ctypes.c_int64
        L.anws_ctx_new_ex.argtypes = [ctypes.c_uint64, ctypes.c_uint32,
                                      ctypes.c_uint32]
        L.anws_ctx_free.restype = None
        L.anws_ctx_free.argtypes = [ctypes.c_int64]
        L.anws_ctx_reset.restype = ctypes.c_int64
        L.anws_ctx_reset.argtypes = [ctypes.c_int64]
        L.anws_ctx_max_frame_size.restype = ctypes.c_uint64
        L.anws_ctx_max_frame_size.argtypes = [ctypes.c_int64]
        L.anws_ctx_error.restype = ctypes.c_int64
        L.anws_ctx_error.argtypes = [ctypes.c_int64]
        L.anws_ctx_feed.restype = ctypes.c_int64
        L.anws_ctx_feed.argtypes = [ctypes.c_int64, u8p, ctypes.c_size_t, szp]
        L.anws_ctx_step.restype = ctypes.c_int64
        L.anws_ctx_step.argtypes = [ctypes.c_int64, ctypes.POINTER(FrameInfo),
                                    szp]
        L.anws_ctx_info.restype = ctypes.c_int64
        L.anws_ctx_info.argtypes = [ctypes.c_int64, ctypes.POINTER(FrameInfo)]
        L.anws_ctx_payload_ptr.restype = u8p
        L.anws_ctx_payload_ptr.argtypes = [ctypes.c_int64]
        L.anws_ctx_payload_copy.restype = ctypes.c_int64
        L.anws_ctx_payload_copy.argtypes = [ctypes.c_int64, u8p,
                                            ctypes.c_size_t, szp]
        L.anws_ctx_mask_key.restype = ctypes.c_int64
        L.anws_ctx_mask_key.argtypes = [ctypes.c_int64, u8p]
        L.anws_utf8_ctx_new.restype = ctypes.c_int64
        L.anws_utf8_ctx_new.argtypes = []
        L.anws_utf8_ctx_free.restype = None
        L.anws_utf8_ctx_free.argtypes = [ctypes.c_int64]
        L.anws_utf8_ctx_validate.restype = ctypes.c_int64
        L.anws_utf8_ctx_validate.argtypes = [ctypes.c_int64, u8p,
                                             ctypes.c_size_t]
        L.anws_utf8_ctx_validate_ex.restype = ctypes.c_int64
        L.anws_utf8_ctx_validate_ex.argtypes = [ctypes.c_int64, u8p,
                                                ctypes.c_size_t, szp]
        self._init_conn_api()

    def _init_conn_api(self):
        L = self.lib
        L.anws_random_bytes.restype = ctypes.c_int64
        L.anws_random_bytes.argtypes = [u8p, ctypes.c_size_t]
        L.anws_client_key_generate.restype = ctypes.c_int64
        L.anws_client_key_generate.argtypes = [u8p, ctypes.c_size_t, szp]
        L.anws_handshake_server.restype = ctypes.c_int64
        L.anws_handshake_server.argtypes = [u8p, ctypes.c_size_t,
                                            ctypes.POINTER(ServerOptions)]
        L.anws_handshake_client_request.restype = ctypes.c_int64
        L.anws_handshake_client_request.argtypes = [u8p, ctypes.c_size_t,
                                                    ctypes.POINTER(ClientOptions)]
        L.anws_handshake_client_parse.restype = ctypes.c_int64
        L.anws_handshake_client_parse.argtypes = [
            u8p, ctypes.c_size_t, u8p, ctypes.c_size_t,
            ctypes.POINTER(ClientOptions)]
        L.anws_hs_free.restype = None
        L.anws_hs_free.argtypes = [ctypes.c_int64]
        for name in ("ok", "error", "http_status", "deflate",
                     "server_no_context_takeover",
                     "client_no_context_takeover",
                     "server_max_window_bits", "client_max_window_bits",
                     "header_len"):
            fn = getattr(L, "anws_hs_" + name)
            fn.restype = ctypes.c_int64
            fn.argtypes = [ctypes.c_int64]
        L.anws_hs_copy.restype = ctypes.c_int64
        L.anws_hs_copy.argtypes = [ctypes.c_int64, ctypes.c_uint32, u8p,
                                   ctypes.c_size_t, szp]
        L.anws_conn_new.restype = ctypes.c_int64
        L.anws_conn_new.argtypes = [ctypes.POINTER(ConnOptions)]
        L.anws_conn_free.restype = None
        L.anws_conn_free.argtypes = [ctypes.c_int64]
        L.anws_conn_apply_handshake.restype = ctypes.c_int64
        L.anws_conn_apply_handshake.argtypes = [ctypes.c_int64, ctypes.c_int64]
        L.anws_conn_state.restype = ctypes.c_int64
        L.anws_conn_state.argtypes = [ctypes.c_int64]
        L.anws_conn_feed.restype = ctypes.c_int64
        L.anws_conn_feed.argtypes = [ctypes.c_int64, u8p, ctypes.c_size_t, szp]
        L.anws_conn_has_event.restype = ctypes.c_int64
        L.anws_conn_has_event.argtypes = [ctypes.c_int64]
        L.anws_conn_poll_event.restype = ctypes.c_int64
        L.anws_conn_poll_event.argtypes = [ctypes.c_int64,
                                           ctypes.POINTER(Event)]
        L.anws_conn_out_len.restype = ctypes.c_uint64
        L.anws_conn_out_len.argtypes = [ctypes.c_int64]
        L.anws_conn_out_read.restype = ctypes.c_int64
        L.anws_conn_out_read.argtypes = [ctypes.c_int64, u8p,
                                         ctypes.c_size_t, szp]
        for name in ("send_text", "send_binary", "send_ping", "send_pong"):
            fn = getattr(L, "anws_conn_" + name)
            fn.restype = ctypes.c_int64
            fn.argtypes = [ctypes.c_int64, u8p, ctypes.c_size_t]
        L.anws_conn_send_close.restype = ctypes.c_int64
        L.anws_conn_send_close.argtypes = [ctypes.c_int64, ctypes.c_uint32,
                                           u8p, ctypes.c_size_t]
        L.anws_conn_send_close_ex.restype = ctypes.c_int64
        L.anws_conn_send_close_ex.argtypes = [
            ctypes.c_int64, ctypes.c_uint32, u8p, ctypes.c_size_t,
            ctypes.c_uint64, ctypes.c_uint64]
        L.anws_conn_tick.restype = ctypes.c_int64
        L.anws_conn_tick.argtypes = [ctypes.c_int64, ctypes.c_uint64]
        L.anws_conn_set_mask_key.restype = ctypes.c_int64
        L.anws_conn_set_mask_key.argtypes = [ctypes.c_int64, u8p]
        for name in ("pause", "resume", "is_paused", "send_end"):
            fn = getattr(L, "anws_conn_" + name)
            fn.restype = ctypes.c_int64
            fn.argtypes = [ctypes.c_int64]
        L.anws_conn_send_begin.restype = ctypes.c_int64
        L.anws_conn_send_begin.argtypes = [ctypes.c_int64, ctypes.c_uint32]
        L.anws_conn_send_write.restype = ctypes.c_int64
        L.anws_conn_send_write.argtypes = [ctypes.c_int64, u8p,
                                           ctypes.c_size_t, szp]
        L.anws_deflate_ctx_compress_chunk.restype = ctypes.c_int64
        L.anws_deflate_ctx_compress_chunk.argtypes = [
            ctypes.c_int64, u8p, ctypes.c_size_t, ctypes.c_bool]
        L.anws_inflate_ctx_decompress_chunk.restype = ctypes.c_int64
        L.anws_inflate_ctx_decompress_chunk.argtypes = [
            ctypes.c_int64, u8p, ctypes.c_size_t, ctypes.c_uint64,
            ctypes.c_bool]

    def hs_str(self, hs, field):
        n = ctypes.c_size_t(0)
        rc = self.lib.anws_hs_copy(hs, field, None, 0, ctypes.byref(n))
        if n.value == 0:
            assert rc == 0
            return b""
        assert rc == -3, rc
        buf = ctypes.create_string_buffer(n.value + 1)
        rc = self.lib.anws_hs_copy(hs, field, ctypes.cast(buf, u8p),
                                   n.value + 1, ctypes.byref(n))
        assert rc == 0
        return buf.raw[:n.value]

    def conn_out(self, conn):
        n = ctypes.c_size_t(0)
        rc = self.lib.anws_conn_out_read(conn, None, 0, ctypes.byref(n))
        if n.value == 0:
            assert rc == 0
            return b""
        assert rc == -3, rc
        buf = ctypes.create_string_buffer(n.value)
        rc = self.lib.anws_conn_out_read(conn, ctypes.cast(buf, u8p),
                                         n.value, ctypes.byref(n))
        assert rc == 0, rc
        return buf.raw[:n.value]

    def conn_feed(self, conn, data):
        if not data:
            return 0
        p = ctypes.c_char_p(bytes(data))
        used = ctypes.c_size_t(0xDEAD)
        rc = self.lib.anws_conn_feed(conn, ctypes.cast(p, u8p), len(data),
                                     ctypes.byref(used))
        assert rc == 0, rc
        return used.value

    def conn_events(self, conn):
        out = []
        ev = Event()
        while self.lib.anws_conn_has_event(conn) == 1:
            rc = self.lib.anws_conn_poll_event(conn, ctypes.byref(ev))
            assert rc == 1, rc
            pl = ctypes.string_at(ev.payload, ev.payload_len) if ev.payload_len else b""
            rs = ctypes.string_at(ev.reason, ev.reason_len) if ev.reason_len else b""
            assert (ev.payload_len == 0) or ev.payload
            assert (ev.reason_len == 0) or ev.reason
            out.append((ev.kind, ev.opcode, ev.code, ev.flags, pl, rs))
        return out

    @staticmethod
    def buf(data):
        if data is None:
            return None, 0
        if isinstance(data, str):
            data = data.encode()
        b = bytes(data)
        if len(b) == 0:
            return None, 0
        return ctypes.c_char_p(b), len(b)

    def parser_exec(self, p, data, out=None):
        ptr, n = self.buf(data)
        if out is None:
            out = ctypes.c_size_t(0xDEAD)
        rc = self.lib.anws_parser_execute(p, ptr, n, ctypes.byref(out))
        return rc, out.value

    def take(self, p):
        r = self.lib.anws_parser_take_result(p)
        if r <= 0:
            return None
        rec = {
            "fin": self.lib.anws_result_fin(r),
            "rsv1": self.lib.anws_result_rsv1(r),
            "rsv2": self.lib.anws_result_rsv2(r),
            "rsv3": self.lib.anws_result_rsv3(r),
            "opcode": self.lib.anws_result_opcode(r),
            "masked": self.lib.anws_result_masked(r),
            "header_len": self.lib.anws_result_header_len(r),
            "payload_len": self.lib.anws_result_payload_len(r),
            "frame_len": self.lib.anws_result_frame_len(r),
        }
        mbuf = ctypes.create_string_buffer(8)
        rc = self.lib.anws_result_mask_key(r, ctypes.cast(mbuf, u8p))
        rec["mask_key_rc"] = rc
        rec["mask_key"] = mbuf.raw[:4]
        plen = rec["payload_len"]
        pptr = self.lib.anws_result_payload_ptr(r)
        if plen:
            assert pptr, "payload ptr NULL for non-empty"
            rec["payload"] = ctypes.string_at(pptr, plen)
        else:
            assert not pptr, "payload ptr non-NULL for empty"
            rec["payload"] = b""
        self.lib.anws_result_free(r)
        return rec

    def ctx_feed(self, ctx, data):
        ptr, n = self.buf(data)
        out = ctypes.c_size_t(0xDEAD)
        rc = self.lib.anws_ctx_feed(ctx, ptr, n, ctypes.byref(out))
        return rc, out.value

    def ctx_step(self, ctx):
        info = FrameInfo()
        out = ctypes.c_size_t(0xDEAD)
        st = self.lib.anws_ctx_step(ctx, ctypes.byref(info), ctypes.byref(out))
        rec = None
        if st == 1:
            payload = b""
            if info.payload_len:
                assert info.payload, "ctx payload ptr NULL for non-empty"
                payload = ctypes.string_at(info.payload, info.payload_len)
            else:
                assert not info.payload, "ctx payload ptr non-NULL for empty"
            info2 = FrameInfo()
            ip = self.lib.anws_ctx_info(ctx, ctypes.byref(info2))
            assert ip == 0
            assert (info2.fin, info2.rsv1, info2.rsv2, info2.rsv3,
                    info2.opcode, info2.masked, info2.header_len,
                    info2.payload_len, info2.frame_len,
                    info2.mask_key & 0xffffffff, info2.payload) == (
                info.fin, info.rsv1, info.rsv2, info.rsv3, info.opcode,
                info.masked, info.header_len, info.payload_len,
                info.frame_len, info.mask_key & 0xffffffff, info.payload)
            rec = {
                "fin": info.fin, "rsv1": info.rsv1, "rsv2": info.rsv2,
                "rsv3": info.rsv3, "opcode": info.opcode,
                "masked": info.masked, "header_len": info.header_len,
                "payload_len": info.payload_len, "frame_len": info.frame_len,
                "mask_key": info.mask_key & 0xffffffff,
                "payload": payload,
            }
        return st, out.value, rec

    def parse_frames_from_chunks(self, chunks, max_frame=0, role=0, flags=0):
        p = self.lib.anws_parser_new_ex(max_frame, role, flags)
        assert p > 0
        frames = []
        errors = []
        for chunk in chunks:
            if isinstance(chunk, str):
                chunk = chunk.encode()
            off = 0
            while off < len(chunk):
                n = ctypes.c_size_t(0)
                ptr = ctypes.c_char_p(chunk[off:])
                rc = self.lib.anws_parser_execute(
                    p, ptr, len(chunk) - off, ctypes.byref(n))
                if rc == 1:
                    assert n.value > 0, ("no progress", off, len(chunk))
                    off += n.value
                    frames.append(self.take(p))
                    continue
                if rc == 0:
                    assert n.value == len(chunk) - off, (
                        "need_more consumed mismatch", n.value,
                        len(chunk) - off)
                    off = len(chunk)
                    break
                if rc == 2:
                    errors.append((self.lib.anws_parser_error(p), n.value))
                    off = len(chunk)
                    break
                raise AssertionError(("unexpected rc", rc))
        self.lib.anws_parser_free(p)
        return frames, errors

    def build(self, opcode, fin, rsv_bits, payload, mask_key=None):
        if isinstance(payload, str):
            payload = payload.encode()
        cap = self.lib.anws_frame_wire_size(len(payload), mask_key is not None)
        assert cap > 0
        out = ctypes.create_string_buffer(b"\xAA" * (cap + 8))
        pp = ctypes.c_char_p(payload) if payload else None
        kp = ctypes.c_char_p(mask_key) if mask_key is not None else None
        rc = self.lib.anws_build_frame(
            ctypes.cast(out, u8p), cap, opcode, bool(fin), rsv_bits, pp,
            len(payload), kp)
        assert rc == cap, ("build rc", rc, cap)
        return out.raw[:cap]

    def mask(self, data, key, offset=0, buf_off=0, pad=b""):
        start = buf_off + len(pad)
        raw = bytearray(b"\x00" * start) + bytearray(data) + bytearray(8)
        backing = (ctypes.c_uint8 * len(raw))(*raw)
        p = ctypes.cast(ctypes.addressof(backing) + start, u8p)
        k = (ctypes.c_uint8 * 4)(*key)
        rc = self.lib.anws_mask_inplace(p, len(data), ctypes.cast(k, u8p),
                                        offset)
        assert rc == 0
        return bytes(backing[start:start + len(data)])

    def pmd_output(self, pmd, kind):
        if kind == "pmd":
            ln = self.lib.anws_pmd_output_len(pmd)
            ptr = self.lib.anws_pmd_output_ptr(pmd)
        else:
            ln = getattr(self.lib, "anws_" + kind + "_output_len")(pmd)
            ptr = getattr(self.lib, "anws_" + kind + "_output_ptr")(pmd)
        if ln == 0:
            assert not ptr
            return b""
        assert ptr
        return ctypes.string_at(ptr, ln)


def test_parser_basic(c):
    # RFC 6455 section 5.7 masked Hello example.
    p = c.lib.anws_parser_new(0)
    check(p > 0 and c.lib.anws_parser_max_frame_size(p) == 0, "parser new")
    raw = bytes.fromhex("818537fa213d7f9f4d5158")
    n = ctypes.c_size_t(0xDEAD)
    rc = c.lib.anws_parser_execute(p, ctypes.c_char_p(raw), len(raw),
                                   ctypes.byref(n))
    check(rc == 1 and n.value == len(raw), "masked Hello frame ready")
    r = c.take(p)
    check(r["fin"] == 1 and r["rsv1"] == 0 and r["opcode"] == 1 and
          r["masked"] == 1 and r["payload"] == b"Hello" and
          r["payload_len"] == 5 and r["frame_len"] == 11 and
          r["header_len"] == 6 and r["mask_key"] == KEY and
          r["mask_key_rc"] == 0, "masked Hello fields")
    check(c.lib.anws_parser_take_result(p) == 0, "no second result")
    c.lib.anws_parser_free(p)

    # Unmasked server frame requires the client role.
    p = c.lib.anws_parser_new_ex(1024, 1, 0)
    check(c.lib.anws_parser_max_frame_size(p) == 1024, "new_ex max frame")
    rc, cons = c.parser_exec(p, b"\x81\x05hello")
    check(rc == 1 and cons == 7, "unmasked client-role parse")
    r = c.take(p)
    check(r["masked"] == 0 and r["payload"] == b"hello" and
          r["mask_key"] == b"\x00\x00\x00\x00" and r["header_len"] == 2,
          "unmasked fields")
    # masked rejected by client role
    rc, cons = c.parser_exec(p, frame_text("hi"))
    check(rc == 2 and c.lib.anws_parser_error(p) == 8,
          "client rejects masked")
    c.lib.anws_parser_reset(p)
    check(c.lib.anws_parser_error(p) == 0, "reset clears error")
    c.lib.anws_parser_free(p)

    p = c.lib.anws_parser_new(0)
    rc, cons = c.parser_exec(p, frame_text("hello", mask=None))
    check(rc == 2 and c.lib.anws_parser_error(p) == 8,
          "server rejects unmasked")
    c.lib.anws_parser_free(p)

    # All opcodes, plus fragmented data frames.
    for op, payload, fin in [
            (0, b"cont", True), (1, b"txt", True), (2, b"\x00\x01\xff", True),
            (8, struct.pack("!H", 1000) + b"bye", True), (9, b"ping", True),
            (10, b"pong", True), (1, b"part", False), (2, b"frag", False)]:
        fr = frame(op, payload, fin=fin, mask=KEY)
        frames, errs = c.parse_frames_from_chunks([fr])
        check(len(frames) == 1 and not errs and frames[0]["opcode"] == op and
              frames[0]["payload"] == payload and
              frames[0]["fin"] == (1 if fin else 0) and
              frames[0]["masked"] == 1, "opcode/fin %d %s" % (op, fin))
        # client role parses the unmasked direction too
        um = frame(op, payload, fin=fin, mask=None)
        frames2, errs2 = c.parse_frames_from_chunks([um], role=1)
        check(len(frames2) == 1 and not errs2 and
              frames2[0]["payload"] == payload and
              frames2[0]["masked"] == 0, "opcode unmasked %d" % op)

    # Invalid handles and no-ops.
    check(c.lib.anws_parser_reset(0) == -1, "reset invalid")
    check(c.lib.anws_parser_error(0) == -1, "error invalid")
    check(c.lib.anws_parser_max_frame_size(0) == 0, "maxframe invalid")
    check(c.lib.anws_parser_take_result(0) == -1, "take invalid")
    check(c.lib.anws_parser_execute(0, None, 0, None) == -1,
          "execute invalid")
    check(c.lib.anws_parser_new_ex(0, 2, 0) == 0, "bad role")
    check(c.lib.anws_parser_new_ex(0, 0, 4) == 0, "bad flags")
    c.lib.anws_parser_free(0)
    c.lib.anws_parser_free(-5)
    c.lib.anws_result_free(0)
    c.lib.anws_result_free(-7)
    check(c.lib.anws_result_fin(0) == -1 and c.lib.anws_result_rsv1(0) == -1 and
          c.lib.anws_result_opcode(0) == -1 and c.lib.anws_result_masked(0) == -1,
          "result invalid signed sentinels")
    check(c.lib.anws_result_payload_len(0) == 0 and
          c.lib.anws_result_frame_len(0) == 0 and
          c.lib.anws_result_header_len(0) == 0, "result invalid unsigned")
    check(not c.lib.anws_result_payload_ptr(0), "result invalid ptr NULL")
    nout = ctypes.c_size_t(0)
    check(c.lib.anws_result_mask_key(0, None) == -1, "mask_key null out")
    check(c.lib.anws_result_payload_copy(0, None, 0, ctypes.byref(nout)) == -1,
          "payload_copy invalid")

    # Result payload copy two-phase semantics.
    p = c.lib.anws_parser_new(0)
    rc, _ = c.parser_exec(p, frame_text("Hello"))
    check(rc == 1, "parse Hello for copy")
    r = c.lib.anws_parser_take_result(p)
    nout = ctypes.c_size_t(0xDEAD)
    check(c.lib.anws_result_payload_copy(r, None, 0, ctypes.byref(nout)) == -3 and
          nout.value == 5, "payload copy size query")
    small = ctypes.create_string_buffer(b"\xAA" * 8)
    check(c.lib.anws_result_payload_copy(
        r, ctypes.cast(small, u8p), 4, ctypes.byref(nout)) == -3 and
        nout.value == 5 and small.raw[0] == 0xAA, "payload copy too small")
    check(c.lib.anws_result_payload_copy(
        r, ctypes.cast(small, u8p), 5, ctypes.byref(nout)) == 0 and
        nout.value == 5 and small.raw[:6] == b"Hello\xAA",
        "payload copy exact cap no NUL")
    check(c.lib.anws_result_payload_copy(
        r, ctypes.cast(small, u8p), 6, ctypes.byref(nout)) == 0 and
        nout.value == 5 and small.raw[:6] == b"Hello\x00",
        "payload copy writes NUL")
    check(c.lib.anws_result_payload_copy(
        r, None, 4, ctypes.byref(nout)) == -1, "payload copy null out cap")
    check(c.lib.anws_result_payload_copy(
        r, ctypes.cast(small, u8p), 5, None) == -1, "payload copy null out_len")
    c.lib.anws_result_free(r)
    c.lib.anws_parser_free(p)


def test_parser_lengths_errors(c):
    lengths = [0, 1, 125, 126, 127, 128, 65535, 65536, 70000]
    for n in lengths:
        payload = bytes((i * 13 + 7) & 0xff for i in range(n))
        for mask in (KEY, None):
            fr = frame_binary(payload, mask=mask)
            role = 0 if mask is not None else 1
            frames, errs = c.parse_frames_from_chunks([fr], role=role)
            check(len(frames) == 1 and not errs and
                  frames[0]["payload"] == payload and
                  frames[0]["payload_len"] == n and
                  frames[0]["frame_len"] == len(fr) and
                  frames[0]["masked"] == (1 if mask is not None else 0),
                  "length %d masked=%s" % (n, mask is not None))

    # invalid opcodes
    for op in [3, 4, 5, 6, 7, 11, 12, 13, 14, 15]:
        frames, errs = c.parse_frames_from_chunks([frame(op, b"x", mask=KEY)])
        check(not frames and errs and errs[0][0] == 7,
              "reserved opcode %d" % op)
    # reserved bits
    for kw, code in [({"rsv2": True}, 6), ({"rsv3": True}, 6),
                     ({"rsv1": True}, 6)]:
        frames, errs = c.parse_frames_from_chunks(
            [frame(1, b"x", mask=KEY, **kw)])
        check(not frames and errs and errs[0][0] == code,
              "rsv reject %r" % kw)
    frames, errs = c.parse_frames_from_chunks(
        [frame(1, b"x", mask=KEY, rsv1=True)], flags=1)
    check(len(frames) == 1 and frames[0]["rsv1"] == 1,
          "rsv1 allowed for text")
    frames, errs = c.parse_frames_from_chunks(
        [frame(2, b"x", mask=KEY, rsv1=True)], flags=1)
    check(len(frames) == 1 and frames[0]["rsv1"] == 1,
          "rsv1 allowed for binary")
    for op in (0, 8, 9, 10):
        frames, errs = c.parse_frames_from_chunks(
            [frame(op, b"\x00" if op == 8 else b"", mask=KEY, rsv1=True)],
            flags=1)
        check(not frames and errs and errs[0][0] == 6,
              "rsv1 rejected on opcode %d" % op)

    # control frame rules
    frames, errs = c.parse_frames_from_chunks(
        [frame(9, b"p" * 126, mask=KEY)])
    check(not frames and errs and errs[0][0] == 11, "control payload >125")
    frames, errs = c.parse_frames_from_chunks(
        [frame(10, b"p", fin=False, mask=KEY)])
    check(not frames and errs and errs[0][0] == 11, "fragmented control")
    frames, errs = c.parse_frames_from_chunks(
        [frame(9, b"p" * 125, mask=KEY)])
    check(len(frames) == 1 and frames[0]["payload"] == b"p" * 125,
          "control payload 125 accepted")

    # non-minimal lengths
    nm = frame(1, b"a", mask=KEY, length_override=(126, struct.pack("!H", 1)))
    frames, errs = c.parse_frames_from_chunks([nm])
    check(not frames and errs and errs[0][0] == 9, "non-minimal 126")
    frames, errs = c.parse_frames_from_chunks([nm], flags=2)
    check(len(frames) == 1 and frames[0]["payload"] == b"a",
          "non-minimal allowed")
    nm64 = frame(1, b"a", mask=KEY, length_override=(127, struct.pack("!Q", 1)))
    frames, errs = c.parse_frames_from_chunks([nm64])
    check(not frames and errs and errs[0][0] == 9, "non-minimal 127")
    # 64-bit length with MSB set
    bad64 = bytes([0x81, 0xff]) + struct.pack("!Q", 1 << 63) + KEY
    frames, errs = c.parse_frames_from_chunks([bad64])
    check(not frames and errs and errs[0][0] == 1, "64-bit MSB protocol err")

    # max_frame checked once the header is available (without payload)
    p = c.lib.anws_parser_new(999)
    hdr = bytes([0x82, 0x80 | 126]) + struct.pack("!H", 1000) + KEY
    rc, cons = c.parser_exec(p, hdr)
    check(rc == 2 and cons == len(hdr) and
          c.lib.anws_parser_error(p) == 3, "max_frame at header")
    rc, cons = c.parser_exec(p, b"x")
    check(rc == 2 and cons == 0, "parser error sticky")
    c.lib.anws_parser_reset(p)
    fr1000 = frame_binary(b"x" * 1000, mask=KEY)
    rc, cons = c.parser_exec(c.lib.anws_parser_new(1000), fr1000)
    check(rc == 1, "max_frame boundary accepted")
    c.lib.anws_parser_free(p)
    # max_frame=0 unlimited
    frames, errs = c.parse_frames_from_chunks(
        [frame_binary(b"y" * 100000, mask=KEY)], max_frame=0)
    check(len(frames) == 1 and len(frames[0]["payload"]) == 100000,
          "max_frame 0 unlimited")

    # byte-by-byte feeding
    stream = (frame_text("hel") + frame_ping(b"p") + frame_binary(b"\x00\xff") +
              frame_close(1001, b"bye"))
    frames, errs = c.parse_frames_from_chunks([bytes([b]) for b in stream])
    check(len(frames) == 4 and not errs and
          [f["opcode"] for f in frames] == [1, 9, 2, 8] and
          frames[0]["payload"] == b"hel" and frames[3]["payload"][:2] ==
          struct.pack("!H", 1001), "byte-wise feed")

    # one input with multiple frames: consumed loop
    p = c.lib.anws_parser_new(0)
    off = 0
    got = []
    while off < len(stream):
        n = ctypes.c_size_t(0)
        rc = c.lib.anws_parser_execute(
            p, ctypes.c_char_p(stream[off:]), len(stream) - off,
            ctypes.byref(n))
        check(rc == 1 and n.value > 0, "multi-frame execute step")
        off += n.value
        got.append(c.take(p))
    check(off == len(stream) and len(got) == 4 and
          [f["opcode"] for f in got] == [1, 9, 2, 8], "multi-frame loop")
    # trailing partial then completion across calls
    part = frame_binary(b"z" * 300, mask=KEY)
    rc, cons = c.parser_exec(p, part[:10])
    check(rc == 0 and cons == 10, "partial keep")
    rc, cons = c.parser_exec(p, part[10:])
    check(rc == 1 and cons == len(part) - 10, "partial completes consumed")
    r = c.take(p)
    check(r["payload"] == b"z" * 300, "partial completes payload")
    c.lib.anws_parser_free(p)

    # every single split point for a mixed stream
    ok = True
    for k in range(1, len(stream)):
        frames, errs = c.parse_frames_from_chunks([stream[:k], stream[k:]])
        if errs or len(frames) != 4 or frames[0]["payload"] != b"hel":
            ok = False
            break
    check(ok, "single-cut split invariance")
    rnd = random.Random(7)
    ok = True
    for _ in range(30):
        cuts = sorted(rnd.sample(range(1, len(stream)), rnd.randint(1, 6)))
        chunks, prev = [], 0
        for cut in cuts + [len(stream)]:
            chunks.append(stream[prev:cut])
            prev = cut
        frames, errs = c.parse_frames_from_chunks(chunks)
        if errs or len(frames) != 4:
            ok = False
            break
    check(ok, "random multi-chunk split invariance")

    # error names and buffer contract
    for code, name in [(0, b"ok"), (2, b"invalid UTF-8"), (3, b"frame too big"),
                       (7, b"invalid opcode"), (11, b"invalid control frame"),
                       (999, b"unknown error")]:
        nreq = ctypes.c_size_t(0)
        rc = c.lib.anws_error_name(code, None, 0, ctypes.byref(nreq))
        if len(name) == 0:
            check(rc == 0 and nreq.value == 0, "error name empty")
        else:
            check(rc == -3 and nreq.value == len(name), "error name size")
            b = ctypes.create_string_buffer(nreq.value + 1)
            rc2 = c.lib.anws_error_name(code, ctypes.cast(b, u8p),
                                         nreq.value, ctypes.byref(nreq))
            check(rc2 == 0 and b.raw[:len(name)] == name and
                  b.raw[len(name)] == 0, "error name %d" % code)
    check(c.lib.anws_error_name(1, None, 4, ctypes.byref(ctypes.c_size_t())) == -1,
          "error name null out cap")
    pbad = c.lib.anws_parser_new(0)
    check(c.lib.anws_parser_execute(pbad, None, 1, None) == -1,
          "execute null data len>0")
    c.lib.anws_parser_free(pbad)


def test_utf8(c):
    for exp, data in UTF8_VECTORS:
        rc = c.lib.anws_utf8_validate(
            ctypes.c_char_p(data) if data else None, len(data))
        check(rc == (1 if exp else 0), "utf8 vector %r expected %s" % (data, exp))
    valid = [b"\xc2\x80", b"\xdf\xbf", b"\xe0\xa0\x80", b"\xed\x9f\xbf",
             b"\xee\x80\x80", b"\xef\xbf\xbf", b"\xf0\x90\x80\x80",
             b"\xf4\x8f\xbf\xbf", b""]
    invalid = [b"\xc0\x80", b"\xc1\xbf", b"\xe0\x9f\xbf", b"\xed\xa0\x80",
               b"\xed\xbf\xbf", b"\xf0\x8f\xbf\xbf", b"\xf4\x90\x80\x80",
               b"\xf5\x80\x80\x80"]
    for data in valid:
        check(c.lib.anws_utf8_validate(ctypes.c_char_p(data) if data else None,
                                       len(data)) == 1, "utf8 valid %r" % data)
    for data in invalid:
        check(c.lib.anws_utf8_validate(ctypes.c_char_p(data), len(data)) == 0,
              "utf8 invalid %r" % data)
    check(c.lib.anws_utf8_validate(None, 0) == 1, "utf8 empty NULL")
    check(c.lib.anws_utf8_validate(None, 1) == -1, "utf8 null data")
    bad = ctypes.c_size_t(0xDEAD)
    data = b"abc\xffdef"
    rc = c.lib.anws_utf8_validate_ex(ctypes.c_char_p(data), len(data),
                                     ctypes.byref(bad))
    check(rc == 0 and bad.value == 3, "utf8 bad offset")
    rc = c.lib.anws_utf8_validate_ex(ctypes.c_char_p(b"\xc2"), 1,
                                     ctypes.byref(bad))
    check(rc == 0 and bad.value == 0, "utf8 truncated offset")
    rc = c.lib.anws_utf8_validate_ex(ctypes.c_char_p(b"ok"), 2,
                                     ctypes.byref(bad))
    check(rc == 1 and bad.value == 0, "utf8 valid offset")
    big = b"a" * 65536 + "héllo".encode() + b"b" * 4096
    check(c.lib.anws_utf8_validate(ctypes.c_char_p(big), len(big)) == 1,
          "utf8 large mixed")


def test_close(c):
    valid_codes = [1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011,
                   3000, 3999, 4000, 4999]
    invalid_codes = [0, 999, 1004, 1005, 1006, 1015, 1016, 1100, 2000, 2999,
                     5000, 65535]
    for code in valid_codes:
        reason = ("bye-%d" % code).encode()
        pl = struct.pack("!H", code) + reason
        ob = ctypes.c_size_t(0xDEAD)
        check(c.lib.anws_close_build(code, ctypes.c_char_p(reason), len(reason),
                                     None, 0, ctypes.byref(ob)) == -3 and
              ob.value == len(pl), "close build size query %d" % code)
        out = ctypes.create_string_buffer(64)
        rc = c.lib.anws_close_build(code, ctypes.c_char_p(reason), len(reason),
                                    ctypes.cast(out, u8p), len(pl),
                                    ctypes.byref(ob))
        check(rc == 0 and ob.value == len(pl) and out.raw[:len(pl)] == pl,
              "close build bytes %d" % code)
        code_out = ctypes.c_uint16(0)
        rlen = ctypes.c_size_t(0xDEAD)
        rbuf = ctypes.create_string_buffer(64)
        rc = c.lib.anws_close_parse(ctypes.c_char_p(pl), len(pl),
                                    ctypes.byref(code_out),
                                    ctypes.cast(rbuf, u8p), 64,
                                    ctypes.byref(rlen))
        check(rc == 0 and code_out.value == code and rlen.value == len(reason)
              and rbuf.raw[:rlen.value] == reason, "close parse %d" % code)
    for code in invalid_codes:
        pl = struct.pack("!H", code)
        code_out = ctypes.c_uint16(0)
        rlen = ctypes.c_size_t(0)
        rc = c.lib.anws_close_parse(ctypes.c_char_p(pl), len(pl),
                                    ctypes.byref(code_out), None, 0,
                                    ctypes.byref(rlen))
        check(rc == 5, "close invalid code %d rc=%d" % (code, rc))
    code_out = ctypes.c_uint16(0)
    rlen = ctypes.c_size_t(0)
    rc = c.lib.anws_close_parse(None, 0, ctypes.byref(code_out), None, 0,
                                ctypes.byref(rlen))
    check(rc == 0 and code_out.value == 1005 and rlen.value == 0,
          "close empty payload -> 1005")
    rc = c.lib.anws_close_parse(ctypes.c_char_p(b"x"), 1, ctypes.byref(code_out),
                                None, 0, ctypes.byref(rlen))
    check(rc == 5, "close one-byte payload")
    bad_reason = struct.pack("!H", 1000) + b"\xed\xa0\x80"
    rc = c.lib.anws_close_parse(ctypes.c_char_p(bad_reason), len(bad_reason),
                                ctypes.byref(code_out), None, 0,
                                ctypes.byref(rlen))
    check(rc == 2, "close invalid UTF-8 reason")
    # close_build code 0 -> empty payload
    out0 = ctypes.create_string_buffer(8)
    rc = c.lib.anws_close_build(0, ctypes.c_char_p(b"ignored"), 7,
                                ctypes.cast(out0, u8p), 8, ctypes.byref(rlen))
    check(rc == 0 and rlen.value == 0, "close build code 0 empty")
    # two-phase reason copy
    pl = struct.pack("!H", 1000) + b"reason"
    rlen = ctypes.c_size_t(0)
    rc = c.lib.anws_close_parse(ctypes.c_char_p(pl), len(pl),
                                ctypes.byref(code_out), None, 0,
                                ctypes.byref(rlen))
    check(rc == -3 and rlen.value == 6, "close parse reason size query")
    small = ctypes.create_string_buffer(b"\xAA" * 8)
    rlen = ctypes.c_size_t(0)
    rc = c.lib.anws_close_parse(ctypes.c_char_p(pl), len(pl),
                                ctypes.byref(code_out),
                                ctypes.cast(small, u8p), 3,
                                ctypes.byref(rlen))
    check(rc == -3 and rlen.value == 6 and small.raw[0] == 0xAA,
          "close parse reason too small")
    rlen = ctypes.c_size_t(0)
    rc = c.lib.anws_close_parse(ctypes.c_char_p(pl), len(pl),
                                ctypes.byref(code_out),
                                ctypes.cast(small, u8p), 7,
                                ctypes.byref(rlen))
    check(rc == 0 and rlen.value == 6 and small.raw[:7] == b"reason\x00",
          "close parse reason NUL")
    check(c.lib.anws_close_parse(ctypes.c_char_p(pl), len(pl),
                                 ctypes.byref(code_out), None, 0, None) == -1,
          "close parse null reason_len")
    check(c.lib.anws_close_build(1000, None, 1, ctypes.cast(small, u8p), 8,
                                 ctypes.byref(rlen)) == -1,
          "close build null reason")


def test_build_and_mask(c):
    keys = [b"\x00\x00\x00\x00", KEY, b"\xff\xee\xdd\xcc", b"\x01\x02\x03\x04"]
    lengths = list(range(0, 40)) + [63, 64, 65, 127, 128, 129, 255, 256, 257,
                                    1000]
    ok = True
    for key in keys:
        for n in lengths:
            payload = bytes((i * 37 + 11) & 0xFF for i in range(n))
            got = c.mask(payload, key, 0, 0, b"")
            if got != mask_bytes(payload, key, 0):
                ok = False
                break
            # offset and unaligned start variants
            for off in (1, 2, 3, 5, 7):
                exp = mask_bytes(payload, key, off)
                got2 = c.mask(payload, key, off, off % 8, b"\x00" * off)
                if got2 != exp:
                    ok = False
                    break
            if not ok:
                break
        if not ok:
            break
    check(ok, "mask_inplace vectors (keys x lengths x offsets)")
    # identity zero key, empty, args
    check(c.mask(b"abc", b"\x00\x00\x00\x00") == b"abc", "zero key identity")
    check(c.lib.anws_mask_inplace(None, 0, None, 0) == 0, "mask empty null")
    k = (ctypes.c_uint8 * 4)(1, 2, 3, 4)
    check(c.lib.anws_mask_inplace(None, 1, ctypes.cast(k, u8p), 0) == -1,
          "mask null data")
    d = ctypes.create_string_buffer(b"ab")
    check(c.lib.anws_mask_inplace(ctypes.cast(d, u8p), 2, None, 0) == -1,
          "mask null key")

    # frame builder vs RFC/wslib frame
    for n in [0, 1, 5, 125, 126, 127, 300, 65535, 65536]:
        payload = bytes((i * 7 + 3) & 0xFF for i in range(n))
        for masked in (False, True):
            for rsv in (0, 1, 2, 4, 7):
                mk = KEY if masked else None
                fr = frame(2, payload, fin=True, rsv1=bool(rsv & 1),
                           rsv2=bool(rsv & 2), rsv3=bool(rsv & 4), mask=mk)
                built = c.build(2, True, rsv, payload, mk)
                if built != fr:
                    check(False, "build mismatch n=%d masked=%s rsv=%d" % (
                        n, masked, rsv))
                    return
                check(True, "build frame n=%d masked=%s rsv=%d" % (
                    n, masked, rsv))
    # mixed opcode/fin and fragmented data
    for op, fin in [(0, True), (1, False), (2, True), (8, True), (9, True),
                    (10, True)]:
        payload = b"\x03\xe8hi" if op == 8 else b"payload"
        fr = frame(op, payload, fin=fin, mask=KEY)
        check(c.build(op, fin, 0, payload, KEY) == fr,
              "build opcode %d fin=%s" % (op, fin))
        fr2 = frame(op, payload, fin=fin, mask=None)
        check(c.build(op, fin, 0, payload, None) == fr2,
              "build unmasked opcode %d" % op)
    # wire size and errors
    for n in [0, 125, 126, 65535, 65536]:
        for m in (False, True):
            fr = frame(1, b"x" * n, mask=(KEY if m else None))
            check(c.lib.anws_frame_wire_size(n, m) == len(fr),
                  "wire_size %d %s" % (n, m))
    check(c.lib.anws_frame_wire_size((1 << 64) - 1, True) == 0,
          "wire_size overflow")
    out = ctypes.create_string_buffer(b"\xAA" * 8)
    check(c.lib.anws_build_frame(None, 0, 1, True, 0, None, 0, None) == -1,
          "build null out")
    check(c.lib.anws_build_frame(ctypes.cast(out, u8p), 1, 1, True, 0,
                                 ctypes.c_char_p(b"hi"), 2, None) == -3,
          "build buffer too small")
    check(c.lib.anws_build_frame(ctypes.cast(out, u8p), 8, 1, True, 0,
                                 None, 2, None) == -1, "build null payload")
    check(c.lib.anws_build_frame(ctypes.cast(out, u8p), 8, 16, True, 0,
                                 None, 0, None) == -1, "build bad opcode")
    check(c.lib.anws_build_frame(ctypes.cast(out, u8p), 8, 1, True, 8,
                                 None, 0, None) == -1, "build bad rsv")

    # Unaligned output/payload/key pointers and boundary lengths.
    key_buf = ctypes.create_string_buffer(b"\x00" + KEY, 5)
    key_ptr = ctypes.cast(ctypes.addressof(key_buf) + 1, u8p)
    total_len = 70000
    big_payload = bytes((i * 31 + 9) & 0xFF for i in range(total_len))
    align_cases = [(0, 0), (1, 0), (0, 1), (1, 1), (2, 3), (3, 2),
                   (5, 6), (6, 5), (7, 7), (4, 1), (1, 4), (7, 0)]
    ok_align = True
    fail_msg = ""
    for n in [0, 1, 2, 5, 7, 8, 9, 15, 16, 17, 125, 126, 127, 255, 256, 257,
              300, 1000]:
        payload = big_payload[:n]
        for oo, po in align_cases:
            for masked in (False, True):
                for rsv in (0, 7):
                    mk = KEY if masked else None
                    expected = frame(2, payload, fin=True,
                                     rsv1=bool(rsv & 1), rsv2=bool(rsv & 2),
                                     rsv3=bool(rsv & 4), mask=mk)
                    cap = len(expected)
                    outbuf = (ctypes.c_uint8 * (cap + 16))(*([0xAA] * (cap + 16)))
                    pbuf = (ctypes.c_uint8 * (n + 8))(*([0xBB] * (n + 8)))
                    if n:
                        ctypes.memmove(ctypes.addressof(pbuf) + po, payload, n)
                    out_addr = ctypes.addressof(outbuf) + oo
                    p_addr = ctypes.addressof(pbuf) + po if n else 0
                    rc = c.lib.anws_build_frame(
                        ctypes.cast(out_addr, u8p) if out_addr else None,
                        cap, 2, True, rsv,
                        ctypes.cast(p_addr, u8p) if p_addr else None,
                        n, key_ptr if masked else None)
                    raw = bytes(outbuf)
                    if (rc != cap or raw[oo:oo + cap] != expected or
                            raw[:oo] != b"\xAA" * oo or
                            raw[oo + cap:] != b"\xAA" * (len(raw) - oo - cap)):
                        ok_align = False
                        fail_msg = "n=%d oo=%d po=%d masked=%s rsv=%d rc=%d" % (
                            n, oo, po, masked, rsv, rc)
                        break
                if not ok_align:
                    break
            if not ok_align:
                break
        if not ok_align:
            break
    check(ok_align, "build unaligned pointers " + fail_msg)
    # Large 64-bit length frame with unaligned pointers.
    big = big_payload
    for oo, po in [(0, 0), (3, 5), (7, 1)]:
        expected = frame(2, big, fin=True, mask=KEY)
        cap = len(expected)
        outbuf = (ctypes.c_uint8 * (cap + 16))(*([0xAA] * (cap + 16)))
        pbuf = (ctypes.c_uint8 * (len(big) + 8))(*([0xBB] * (len(big) + 8)))
        ctypes.memmove(ctypes.addressof(pbuf) + po, big, len(big))
        rc = c.lib.anws_build_frame(
            ctypes.cast(ctypes.addressof(outbuf) + oo, u8p), cap, 2, True, 0,
            ctypes.cast(ctypes.addressof(pbuf) + po, u8p), len(big), key_ptr)
        check(rc == cap and bytes(outbuf)[oo:oo + cap] == expected,
              "build large unaligned oo=%d po=%d" % (oo, po))

    if not os.path.exists(CLI):
        NOTES.append("CLI comparison skipped (build/anwebsocket missing)")
        return
    # Exact byte equality with the existing conn_encode_frame CLI paths.
    payload = b"build-check-" + bytes(range(32))
    server_frames = {
        "text": ("send-text 0 " + hx(payload), 1, payload),
        "binary": ("send-binary 0 " + hx(payload), 2, payload),
        "ping": ("send-ping 0 " + hx(b"ping"), 9, b"ping"),
        "pong": ("send-pong 0 " + hx(b"pong"), 10, b"pong"),
        "close": ("send-close 0 code=1000 reason=" + hx(b"bye"), 8,
                  struct.pack("!H", 1000) + b"bye"),
    }
    for name, (cmd, op, pl) in server_frames.items():
        lines = run_cli(["open 0 0", cmd])
        wire = unhex(next(l.split()[1] for l in lines if l.startswith("FRAME ")))
        check(c.build(op, True, 0, pl, None) == wire,
              "build matches server CLI %s" % name)
    lines = run_cli(["open 1 1", "send-text 1 " + hx(payload)])
    wire = unhex(next(l.split()[1] for l in lines if l.startswith("FRAME ")))
    r = c.parse_frames_from_chunks([wire])[0][0]
    check(r["masked"] == 1 and r["payload"] == payload, "CLI masked frame parse")
    check(c.build(1, True, 0, payload, r["mask_key"]) == wire,
          "build matches client CLI masked key")
    # close payload build matches encode_close_payload used by CLI
    lines = run_cli(["open 0 0", "send-close 0 code=1001 reason=" + hx(b"going")])
    wire = unhex(next(l.split()[1] for l in lines if l.startswith("FRAME ")))
    r = c.parse_frames_from_chunks([wire], role=1)[0][0]
    check(r["payload"] == struct.pack("!H", 1001) + b"going",
          "CLI close payload encoding")


def zlib_take_tail(comp):
    d = zlib.decompressobj(-15)
    return d.decompress(comp + b"\x00\x00\xff\xff") + d.flush()


def test_compression(c):
    # Low-level raw deflate/inflate with persistent contexts.
    payloads = [b"", b"hello", b"hello hello hello" * 10,
                bytes((i * 7) & 0xff for i in range(4096))]
    dc = c.lib.anws_deflate_ctx_new(15, -1)
    ic = c.lib.anws_inflate_ctx_new(15)
    check(dc > 0 and ic > 0, "zlib ctx new")
    pyd = zlib.decompressobj(-15)
    ok = True
    ext_parts = []
    stream = b""
    for p in payloads:
        rc = c.lib.anws_deflate_ctx_compress(
            dc, ctypes.c_char_p(p) if p else None, len(p))
        if rc != 0:
            ok = False
            break
        comp = c.pmd_output(dc, "deflate_ctx")
        stream += comp
        try:
            ext_parts.append(pyd.decompress(comp + b"\x00\x00\xff\xff"))
        except zlib.error:
            ok = False
            break
        rc2 = c.lib.anws_inflate_ctx_decompress(ic, ctypes.c_char_p(comp), len(comp), 0)
        dec = c.pmd_output(ic, "inflate_ctx")
        if rc2 != 0 or dec != p:
            ok = False
            break
    check(ok, "deflate/inflate ctx takeover roundtrip")
    # Decode the same stream with one persistent external zlib object.
    try:
        ext = b"".join(ext_parts)
        check(ext == b"".join(payloads), "external zlib decodes ctx stream")
    except zlib.error:
        check(False, "external zlib error")
    # empty message form / context reuse
    rc = c.lib.anws_deflate_ctx_compress(dc, None, 0)
    check(rc == 0, "empty compress ok")
    c.lib.anws_deflate_ctx_free(dc)
    c.lib.anws_inflate_ctx_free(ic)
    # invalid args and corrupt data
    check(c.lib.anws_deflate_ctx_new(15, -1) > 0, "ctx new valid")
    check(c.lib.anws_deflate_ctx_compress(0, None, 0) == -1, "ctx invalid")
    check(c.lib.anws_inflate_ctx_decompress(0, None, 0, 0) == -1,
          "inflate invalid")
    ic = c.lib.anws_inflate_ctx_new(15)
    bad = b"\xff\xff\xff\xff"
    rc = c.lib.anws_inflate_ctx_decompress(
        ic, ctypes.c_char_p(bad), len(bad), 0)
    check(rc == -4 and c.lib.anws_inflate_ctx_output_len(ic) == 0 and
          not c.lib.anws_inflate_ctx_output_ptr(ic), "corrupt deflate error")
    c.lib.anws_inflate_ctx_free(ic)
    # max_out bomb protection
    dc = c.lib.anws_deflate_ctx_new(15, -1)
    zero = b"\x00" * (200 * 1024)
    check(c.lib.anws_deflate_ctx_compress(dc, ctypes.c_char_p(zero),
                                          len(zero)) == 0,
          "bomb compress")
    bomb = c.pmd_output(dc, "deflate_ctx")
    c.lib.anws_deflate_ctx_free(dc)
    ic = c.lib.anws_inflate_ctx_new(15)
    rc = c.lib.anws_inflate_ctx_decompress(ic, ctypes.c_char_p(bomb),
                                           len(bomb), 50000)
    check(rc == -4 and c.lib.anws_inflate_ctx_output_len(ic) == 0,
          "inflate max_out enforced")
    c.lib.anws_inflate_ctx_free(ic)

    # PMD contexts: direction parameters and extension header.
    hdr_checks = [
        ((True, False, False, 15, 15), b"permessage-deflate"),
        ((True, True, True, 15, 15),
         b"permessage-deflate; client_no_context_takeover; "
         b"server_no_context_takeover"),
        ((False, False, True, 9, 12),
         b"permessage-deflate; server_no_context_takeover; "
         b"client_max_window_bits=9; server_max_window_bits=12"),
        ((True, True, False, 10, 11),
         b"permessage-deflate; client_no_context_takeover; "
         b"client_max_window_bits=10; server_max_window_bits=11"),
    ]
    for args, exp in hdr_checks:
        pmd = c.lib.anws_pmd_new(args[0], args[1], args[2], args[3], args[4], -1)
        check(pmd > 0, "pmd new %r" % (args,))
        n = ctypes.c_size_t(0xDEAD)
        rc = c.lib.anws_pmd_extension_header(pmd, None, 0, ctypes.byref(n))
        check(rc == -3 and n.value == len(exp), "pmd header size %r" % (args,))
        b = ctypes.create_string_buffer(n.value + 1)
        rc = c.lib.anws_pmd_extension_header(
            pmd, ctypes.cast(b, u8p), n.value + 1, ctypes.byref(n))
        check(rc == 0 and b.raw[:len(exp)] == exp and b.raw[len(exp)] == 0,
              "pmd header %r got %r" % (args, b.raw[:len(exp)]))
        c.lib.anws_pmd_free(pmd)
    check(c.lib.anws_pmd_new(True, False, False, 7, 15, -1) == 0,
          "pmd bad cwb")
    check(c.lib.anws_pmd_new(True, False, False, 8, 15, -1) == 0,
          "pmd rejects window bits 8")
    check(c.lib.anws_pmd_new(True, False, False, 15, 16, -1) == 0,
          "pmd bad swb")
    c.lib.anws_pmd_free(0)

    # PMD roundtrip with context takeover in both directions and external zlib.
    server = c.lib.anws_pmd_new(True, False, False, 15, 15, -1)
    client = c.lib.anws_pmd_new(False, False, False, 15, 15, -1)
    check(server > 0 and client > 0, "pmd pair new")
    msgs = [b"hello", b"hello hello hello", b"", b"a" * 16, b"A" * 1024]
    msgs += [b'{"key":"value","n":%d}' % i * (10 + i % 17) for i in range(20)]
    ok = True
    for m in msgs:
        rc = c.lib.anws_pmd_compress(server, ctypes.c_char_p(m) if m else None,
                                     len(m))
        if rc != 0:
            ok = False
            break
        comp = c.pmd_output(server, "pmd")
        rc = c.lib.anws_pmd_decompress(client, ctypes.c_char_p(comp), len(comp), 0)
        dec = c.pmd_output(client, "pmd")
        if rc != 0 or dec != m:
            ok = False
            break
        # reverse direction client -> server
        rc = c.lib.anws_pmd_compress(client, ctypes.c_char_p(m) if m else None,
                                     len(m))
        if rc != 0:
            ok = False
            break
        comp2 = c.pmd_output(client, "pmd")
        rc = c.lib.anws_pmd_decompress(server, ctypes.c_char_p(comp2),
                                       len(comp2), 0)
        dec2 = c.pmd_output(server, "pmd")
        if rc != 0 or dec2 != m:
            ok = False
            break
    check(ok, "pmd context-takeover both directions")
    c.lib.anws_pmd_free(server)
    c.lib.anws_pmd_free(client)

    # No-context takeover: each compressed message is an independent stream.
    server = c.lib.anws_pmd_new(True, True, True, 15, 15, -1)
    client = c.lib.anws_pmd_new(False, True, True, 15, 15, -1)
    msg = b"no-context payload " * 20
    ok = True
    for _ in range(5):
        rc = c.lib.anws_pmd_compress(server, ctypes.c_char_p(msg), len(msg))
        comp = c.pmd_output(server, "pmd")
        if rc != 0 or zlib_take_tail(comp) != msg:
            ok = False
            break
        rc = c.lib.anws_pmd_decompress(client, ctypes.c_char_p(comp),
                                       len(comp), 0)
        if rc != 0 or c.pmd_output(client, "pmd") != msg:
            ok = False
            break
    check(ok, "pmd no-context takeover both directions")
    # repeated compression of same message gives identical bytes with no context
    rc1 = c.lib.anws_pmd_compress(server, ctypes.c_char_p(msg), len(msg))
    comp1 = c.pmd_output(server, "pmd")
    rc2 = c.lib.anws_pmd_compress(server, ctypes.c_char_p(msg), len(msg))
    comp2 = c.pmd_output(server, "pmd")
    check(rc1 == 0 and rc2 == 0 and comp1 == comp2,
          "pmd no-context repeatable")
    c.lib.anws_pmd_free(server)
    c.lib.anws_pmd_free(client)

    # Window bits combinations and binary payloads.
    for cwb, swb in [(9, 9), (9, 15), (15, 9)]:
        srv = c.lib.anws_pmd_new(True, False, False, cwb, swb, -1)
        cli = c.lib.anws_pmd_new(False, False, False, cwb, swb, -1)
        ok = True
        for n in (1, 17, 257, 4096, 65536):
            data = bytes((i * 7) & 0xff for i in range(n))
            if c.lib.anws_pmd_compress(srv, ctypes.c_char_p(data), n) != 0:
                ok = False
                break
            comp = c.pmd_output(srv, "pmd")
            if c.lib.anws_pmd_decompress(cli, ctypes.c_char_p(comp),
                                         len(comp), 0) != 0:
                ok = False
                break
            if c.pmd_output(cli, "pmd") != data:
                ok = False
                break
        check(ok, "pmd window bits %d/%d" % (cwb, swb))
        c.lib.anws_pmd_free(srv)
        c.lib.anws_pmd_free(cli)

    # Corrupt compressed input and error state.
    pmd = c.lib.anws_pmd_new(True, False, False, 15, 15, -1)
    bad = b"\xff\xff\xff\xff"
    rc = c.lib.anws_pmd_decompress(pmd, ctypes.c_char_p(bad), len(bad), 0)
    check(rc == -4 and c.lib.anws_pmd_output_len(pmd) == 0 and
          not c.lib.anws_pmd_output_ptr(pmd), "pmd corrupt input")
    check(c.lib.anws_pmd_compress(pmd, None, 1) == -1, "pmd null data")
    c.lib.anws_pmd_free(pmd)
    check(c.lib.anws_pmd_extension_header(0, None, 0,
                                          ctypes.byref(ctypes.c_size_t())) == -1,
          "pmd header invalid")

    if not os.path.exists(CLI):
        NOTES.append("compression CLI comparison skipped")
        return
    # Byte equality with the existing AnLang connection compression path.
    for role_cli, is_server in ((0, True), (1, False)):
        payload = b"compression interop " * 50
        cmds = ["open %d %d deflate=1 cnc=0 snc=0" % (role_cli, role_cli),
                ("send-text %d " % role_cli) + hx(payload)]
        lines = run_cli(cmds)
        wire = unhex(next(l.split()[1] for l in lines if l.startswith("FRAME ")))
        parse_role = 1 if role_cli == 0 else 0
        r = c.parse_frames_from_chunks([wire], role=parse_role, flags=1)[0][0]
        check(r["rsv1"] == 1, "CLI compressed frame rsv1 role=%d" % role_cli)
        pmd = c.lib.anws_pmd_new(is_server, False, False, 15, 15, -1)
        rc = c.lib.anws_pmd_compress(pmd, ctypes.c_char_p(payload), len(payload))
        comp = c.pmd_output(pmd, "pmd")
        check(rc == 0 and comp == r["payload"],
              "pmd compress matches CLI role=%d" % role_cli)
        c.lib.anws_pmd_free(pmd)


def test_reusable_context(c):
    # Invalid handles and argument sentinels.
    check(c.lib.anws_ctx_new_ex(0, 2, 0) == 0 and
          c.lib.anws_ctx_new_ex(0, 0, 4) == 0, "ctx new_ex bad config")
    check(c.lib.anws_ctx_reset(0) == -1 and
          c.lib.anws_ctx_error(0) == -1 and
          c.lib.anws_ctx_max_frame_size(0) == 0, "ctx invalid getters")
    check(c.lib.anws_ctx_feed(0, None, 0, None) == -1 and
          c.lib.anws_ctx_step(0, None, None) == -1 and
          c.lib.anws_ctx_info(0, None) == -1, "ctx invalid feed/step")
    check(not c.lib.anws_ctx_payload_ptr(0) and
          c.lib.anws_ctx_payload_copy(0, None, 0, None) == -1 and
          c.lib.anws_ctx_mask_key(0, None) == -1, "ctx invalid helpers")
    c.lib.anws_ctx_free(0)
    c.lib.anws_ctx_free(-9)

    ctx = c.lib.anws_ctx_new(1024)
    check(ctx > 0 and c.lib.anws_ctx_max_frame_size(ctx) == 1024,
          "ctx new max frame")
    raw = bytes.fromhex("818537fa213d7f9f4d5158")
    rc, used = c.ctx_feed(ctx, raw)
    check(rc == 0 and used == len(raw), "ctx feed Hello")
    st, used, r = c.ctx_step(ctx)
    check(st == 1 and used == len(raw) and r is not None,
          "ctx step Hello")
    check(r["fin"] == 1 and r["rsv1"] == 0 and r["rsv2"] == 0 and
          r["rsv3"] == 0 and r["opcode"] == 1 and r["masked"] == 1 and
          r["header_len"] == 6 and r["payload_len"] == 5 and
          r["frame_len"] == 11 and r["payload"] == b"Hello" and
          r["mask_key"] == int.from_bytes(KEY, "big"), "ctx Hello fields")
    check(c.lib.anws_ctx_error(ctx) == 0, "ctx healthy error")
    mk = ctypes.create_string_buffer(8)
    check(c.lib.anws_ctx_mask_key(ctx, ctypes.cast(mk, u8p)) == 0 and
          mk.raw[:4] == KEY, "ctx mask key copy")
    nout = ctypes.c_size_t(0xDEAD)
    check(c.lib.anws_ctx_payload_copy(ctx, None, 0, ctypes.byref(nout)) == -3
          and nout.value == 5, "ctx payload copy size query")
    pb = ctypes.create_string_buffer(8)
    check(c.lib.anws_ctx_payload_copy(ctx, ctypes.cast(pb, u8p), 8,
                                      ctypes.byref(nout)) == 0 and
          nout.value == 5 and pb.raw[:6] == b"Hello\x00",
          "ctx payload copy bytes")
    check(c.lib.anws_ctx_payload_ptr(ctx) and
          ctypes.string_at(c.lib.anws_ctx_payload_ptr(ctx), 5) == b"Hello",
          "ctx payload ptr")
    st, used, _ = c.ctx_step(ctx)
    check(st == 0 and used == 0, "ctx need more after drain")
    check(c.lib.anws_ctx_mask_key(ctx, None) == -1 and
          c.lib.anws_ctx_info(ctx, None) == -1, "ctx info null checks")
    check(c.lib.anws_ctx_feed(ctx, None, 1, None) == -1,
          "ctx feed null data len>0")
    check(c.lib.anws_ctx_feed(ctx, None, 0, None) == 0,
          "ctx feed empty null")
    check(c.lib.anws_ctx_feed(ctx, None, (1 << 48) + 1, None) == -1,
          "ctx feed oversized")

    # Byte-wise partial feed: step reports NEED_MORE until complete, then one
    # frame consuming the whole buffered frame from the context buffer.
    c.lib.anws_ctx_reset(ctx)
    for i, b in enumerate(raw):
        rc, used = c.ctx_feed(ctx, bytes([b]))
        check(rc == 0 and used == 1, "ctx byte feed %d" % i)
        st, used, r = c.ctx_step(ctx)
        if i + 1 < len(raw):
            check(st == 0 and used == 0, "ctx byte need more %d" % i)
        else:
            check(st == 1 and used == len(raw) and r is not None and
                  r["payload"] == b"Hello", "ctx byte complete")

    # Empty payload (NULL ptr), unmasked client role, and instruction flags.
    c.lib.anws_ctx_reset(ctx)
    empty_ping = frame_ping(b"", mask=KEY)
    rc, _ = c.ctx_feed(ctx, empty_ping)
    st, used, r = c.ctx_step(ctx)
    check(rc == 0 and st == 1 and r["opcode"] == 9 and
          r["payload_len"] == 0 and r["payload"] == b"" and
          not c.lib.anws_ctx_payload_ptr(ctx), "ctx empty payload null ptr")
    nout = ctypes.c_size_t(0xDEAD)
    check(c.lib.anws_ctx_payload_copy(ctx, None, 0, ctypes.byref(nout)) == 0
          and nout.value == 0, "ctx empty payload copy query")
    c.lib.anws_ctx_free(ctx)

    cl = c.lib.anws_ctx_new_ex(1024, 1, 0)
    rc, _ = c.ctx_feed(cl, b"\x81\x05hello")
    st, used, r = c.ctx_step(cl)
    check(st == 1 and used == 7 and r["masked"] == 0 and
          r["payload"] == b"hello" and r["mask_key"] == 0 and
          r["header_len"] == 2, "ctx client role unmasked")
    rc, _ = c.ctx_feed(cl, frame_text("hi"))
    st, used, _ = c.ctx_step(cl)
    check(st == 2 and used == len(frame_text("hi")) and
          c.lib.anws_ctx_error(cl) == 8, "ctx client rejects masked")
    st, used, _ = c.ctx_step(cl)
    check(st == 2 and used == 0, "ctx error sticky")
    rc, used = c.ctx_feed(cl, b"x")
    check(rc == 0 and used == 0, "ctx feed ignored in error state")
    check(c.lib.anws_ctx_reset(cl) == 0 and
          c.lib.anws_ctx_error(cl) == 0, "ctx reset error")
    c.lib.anws_ctx_free(cl)

    fl = c.lib.anws_ctx_new_ex(0, 0, 1)
    rc, _ = c.ctx_feed(fl, frame(2, b"x", mask=KEY, rsv1=True))
    st, _, r = c.ctx_step(fl)
    check(st == 1 and r["rsv1"] == 1 and r["payload"] == b"x",
          "ctx allow rsv1 flag")
    c.lib.anws_ctx_free(fl)

    # Multi-frame feed, consumed accounting and leftovers across feeds.
    stream = (frame_text("hel") + frame_ping(b"p", mask=KEY) +
              frame_binary(b"\x00\xff") + frame_close(1001, b"bye"))
    c.lib.anws_ctx_free(ctx)
    ctx = c.lib.anws_ctx_new(0)
    rc, used = c.ctx_feed(ctx, stream)
    check(rc == 0 and used == len(stream), "ctx multi feed")
    got, total = [], 0
    while True:
        st, used, r = c.ctx_step(ctx)
        if st == 0:
            check(used == 0, "ctx drain need_more consumed 0")
            break
        check(st == 1 and used == r["frame_len"], "ctx multi step consumed")
        total += used
        got.append(r)
    check(len(got) == 4 and total == len(stream) and
          [f["opcode"] for f in got] == [1, 9, 2, 8] and
          got[0]["payload"] == b"hel" and got[1]["payload"] == b"p" and
          got[2]["payload"] == b"\x00\xff" and
          got[3]["payload"] == struct.pack("!H", 1001) + b"bye",
          "ctx multi frames")
    # Split invariance using feed/step across every split of a mixed stream.
    ok = True
    for k in range(1, len(stream)):
        c.lib.anws_ctx_reset(ctx)
        rc, _ = c.ctx_feed(ctx, stream[:k])
        frames = []
        while True:
            st, _, r = c.ctx_step(ctx)
            if st == 0:
                break
            if st != 1:
                ok = False
                break
            frames.append(r)
        if not ok:
            break
        rc, _ = c.ctx_feed(ctx, stream[k:])
        while True:
            st, _, r = c.ctx_step(ctx)
            if st == 0:
                break
            if st != 1:
                ok = False
                break
            frames.append(r)
        if (not ok or len(frames) != 4 or
                b"".join(f["payload"] for f in frames) !=
                b"hel" + b"p" + b"\x00\xff" +
                struct.pack("!H", 1001) + b"bye"):
            ok = False
            break
    check(ok, "ctx split invariance all cuts")

    # Lengths including 16-bit and 64-bit headers, consumed/frame lengths.
    for n in [1, 125, 126, 300, 65535, 65536, 70000]:
        payload = bytes((i * 13 + 7) & 0xff for i in range(n))
        fr = frame_binary(payload, mask=KEY)
        c.lib.anws_ctx_reset(ctx)
        rc, used = c.ctx_feed(ctx, fr)
        st, consumed, r = c.ctx_step(ctx)
        check(rc == 0 and used == len(fr) and st == 1 and
              consumed == len(fr) and r is not None and
              r["payload_len"] == n and r["frame_len"] == len(fr) and
              r["payload"] == payload, "ctx length %d" % n)

    # max_frame_size checked when the complete header is available.
    mctx = c.lib.anws_ctx_new(999)
    hdr = bytes([0x82, 0x80 | 126]) + struct.pack("!H", 1000) + KEY
    rc, used = c.ctx_feed(mctx, hdr)
    st, consumed, _ = c.ctx_step(mctx)
    check(rc == 0 and used == len(hdr) and st == 2 and
          consumed == len(hdr) and c.lib.anws_ctx_error(mctx) == 3,
          "ctx max_frame at header")
    st, consumed, _ = c.ctx_step(mctx)
    check(st == 2 and consumed == 0, "ctx max_frame sticky")
    check(c.lib.anws_ctx_reset(mctx) == 0, "ctx max reset")
    rc, _ = c.ctx_feed(mctx, frame_binary(b"x" * 1000, mask=KEY))
    st, consumed, r = c.ctx_step(mctx)
    check(st == 2 and c.lib.anws_ctx_error(mctx) == 3,
          "ctx max_frame boundary rejected")
    c.lib.anws_ctx_free(mctx)
    mctx2 = c.lib.anws_ctx_new(1000)
    rc, _ = c.ctx_feed(mctx2, frame_binary(b"x" * 1000, mask=KEY))
    st, consumed, r = c.ctx_step(mctx2)
    check(st == 1 and r["payload_len"] == 1000, "ctx max boundary accepted")
    c.lib.anws_ctx_free(mctx2)
    c.lib.anws_ctx_free(ctx)


def test_utf8_context(c):
    check(c.lib.anws_utf8_ctx_validate(0, None, 0) == -1 and
          c.lib.anws_utf8_ctx_validate_ex(0, None, 0, None) == -1,
          "utf8 ctx invalid handle")
    c.lib.anws_utf8_ctx_free(0)
    uc = c.lib.anws_utf8_ctx_new()
    check(uc > 0, "utf8 ctx new")
    for exp, data in UTF8_VECTORS:
        ptr = ctypes.c_char_p(data) if data else None
        rc = c.lib.anws_utf8_ctx_validate(uc, ptr, len(data))
        check(rc == (1 if exp else 0),
              "utf8 ctx vector %r expected %s" % (data, exp))
    valid = [b"\xc2\x80", b"\xdf\xbf", b"\xe0\xa0\x80", b"\xed\x9f\xbf",
             b"\xee\x80\x80", b"\xef\xbf\xbf", b"\xf0\x90\x80\x80",
             b"\xf4\x8f\xbf\xbf", b""]
    invalid = [b"\xc0\x80", b"\xc1\xbf", b"\xe0\x9f\xbf", b"\xed\xa0\x80",
               b"\xed\xbf\xbf", b"\xf0\x8f\xbf\xbf", b"\xf4\x90\x80\x80",
               b"\xf5\x80\x80\x80"]
    for data in valid:
        ptr = ctypes.c_char_p(data) if data else None
        check(c.lib.anws_utf8_ctx_validate(uc, ptr, len(data)) == 1,
              "utf8 ctx valid %r" % data)
    for data in invalid:
        check(c.lib.anws_utf8_ctx_validate(uc, ctypes.c_char_p(data),
                                           len(data)) == 0,
              "utf8 ctx invalid %r" % data)
    check(c.lib.anws_utf8_ctx_validate(uc, None, 0) == 1 and
          c.lib.anws_utf8_ctx_validate(uc, None, 1) == -1, "utf8 ctx null")
    # scratch growth/reuse across small -> large -> small calls
    big = b"a" * 65536 + "h\xc3\xa9llo".encode() + b"b" * 4096
    check(c.lib.anws_utf8_ctx_validate(uc, ctypes.c_char_p(big), len(big)) == 1,
          "utf8 ctx large mixed")
    check(c.lib.anws_utf8_ctx_validate(uc, b"hi", 2) == 1,
          "utf8 ctx reuse after grow")
    for data, exp_rc, off in [(b"abc\xffdef", 0, 3), (b"\xc2", 0, 0),
                              (b"ok", 1, 0)]:
        bad = ctypes.c_size_t(0xDEAD)
        rc = c.lib.anws_utf8_ctx_validate_ex(uc, ctypes.c_char_p(data),
                                             len(data), ctypes.byref(bad))
        check(rc == exp_rc and bad.value == off,
              "utf8 ctx bad offset %r" % data)
    # non-ASCII near SIMD block boundaries
    for pos in [0, 31, 32, 33, 63, 64, 127, 128, 129]:
        data = b"a" * pos + b"\xc3\xa9" + b"z" * 5
        check(c.lib.anws_utf8_ctx_validate(uc, ctypes.c_char_p(data),
                                           len(data)) == 1,
              "utf8 ctx boundary %d" % pos)
        bad_data = b"a" * pos + b"\xff" + b"z" * 5
        bad = ctypes.c_size_t(0xDEAD)
        rc = c.lib.anws_utf8_ctx_validate_ex(
            uc, ctypes.c_char_p(bad_data), len(bad_data), ctypes.byref(bad))
        check(rc == 0 and bad.value == pos, "utf8 ctx bad boundary %d" % pos)
    check(c.lib.anws_utf8_ctx_validate(uc, b"x", (1 << 48) + 1) == -1,
          "utf8 ctx oversized")
    c.lib.anws_utf8_ctx_free(uc)


def test_autobahn_vectors(c):
    # Ported Autobahn 1.x/2.x/3.x/4.x/5.x/9.x/10.x wire shapes via C ABI.
    count = 0
    for size in (0, 125, 126, 127, 128, 65535, 65536):
        payload = bytes((i * 17 + 3) & 0xff for i in range(size))
        for op in (1, 2):
            if op == 1:
                payload = b"a" * size
            wire = frame(op, payload, mask=KEY)
            frames, errs = c.parse_frames_from_chunks([wire])
            check(len(frames) == 1 and not errs and frames[0]["payload"] == payload
                  and frames[0]["opcode"] == op, "autobahn size/opcode %d/%d" % (
                      size, op))
            count += 1
    for size in (0, 1, 125):
        payload = b"p" * size
        for op in (9, 10):
            wire = frame(op, payload, mask=KEY)
            frames, errs = c.parse_frames_from_chunks([wire])
            check(len(frames) == 1 and not errs and frames[0]["payload"] == payload,
                  "autobahn ping/pong %d/%d" % (size, op))
            count += 1
    # 3.x reserved bits matrix
    for rsv1 in (False, True):
        for rsv2 in (False, True):
            for rsv3 in (False, True):
                if not (rsv1 or rsv2 or rsv3):
                    continue
                wire = frame(1, b"x", mask=KEY, rsv1=rsv1, rsv2=rsv2, rsv3=rsv3)
                frames, errs = c.parse_frames_from_chunks([wire])
                exp_err = 6 if (rsv2 or rsv3 or rsv1) else 0
                check(not frames and errs and errs[0][0] == exp_err,
                      "autobahn rsv %s%s%s" % (rsv1, rsv2, rsv3))
                count += 1
    for op in list(range(3, 8)) + list(range(11, 16)):
        frames, errs = c.parse_frames_from_chunks(
            [frame(op, b"abc", mask=KEY)])
        check(not frames and errs and errs[0][0] == 7,
              "autobahn reserved opcode %d" % op)
        count += 1
    # 5.x fragmentation frames (parse-side per-frame invariants)
    frags = [frame_text(b"frag1", fin=False), frame(0, b"frag2", mask=KEY),
             frame_ping(b"mid"), frame(0, b"frag3", fin=True, mask=KEY)]
    frames, errs = c.parse_frames_from_chunks(frags)
    check(len(frames) == 4 and not errs and
          [f["opcode"] for f in frames] == [1, 0, 9, 0] and
          frames[0]["fin"] == 0 and frames[3]["fin"] == 1 and
          frames[0]["payload"] + frames[1]["payload"] + frames[3]["payload"]
          == b"frag1frag2frag3", "autobahn fragmentation stream")
    count += 4
    # 6.x UTF-8 sequences (same source corpus as vectors_test)
    for exp, data in UTF8_VECTORS:
        rc = c.lib.anws_utf8_validate(
            ctypes.c_char_p(data) if data else None, len(data))
        check(rc == (1 if exp else 0), "autobahn utf8 %r" % (data,))
        count += 1
    # 7.x close code matrix
    for code in [1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011,
                 3000, 3999, 4000, 4999]:
        pl = struct.pack("!H", code)
        co = ctypes.c_uint16(0)
        rl = ctypes.c_size_t(0)
        rc = c.lib.anws_close_parse(ctypes.c_char_p(pl), 2,
                                    ctypes.byref(co), None, 0, ctypes.byref(rl))
        check(rc == 0 and co.value == code, "autobahn close valid %d" % code)
        count += 1
    for code in [0, 999, 1004, 1005, 1006, 1015, 1016, 1100, 2000, 2999,
                 5000, 65535]:
        pl = struct.pack("!H", code)
        co = ctypes.c_uint16(0)
        rl = ctypes.c_size_t(0)
        rc = c.lib.anws_close_parse(ctypes.c_char_p(pl), 2, ctypes.byref(co),
                                    None, 0, ctypes.byref(rl))
        check(rc == 5, "autobahn close invalid %d" % code)
        count += 1
    # 9.x large scale and chopped frames
    for n in (64 * 1024, 256 * 1024, 1024 * 1024):
        payload = b"z" * n
        wire = frame_text(payload)
        frames, errs = c.parse_frames_from_chunks(
            [wire[i:i + 2048] for i in range(0, len(wire), 2048)])
        check(len(frames) == 1 and not errs and frames[0]["payload"] == payload,
              "autobahn large %d chopped" % n)
        count += 1
    # 10.x auto-fragment stream (51 frames of 1300/remainder)
    payload = bytes((i * 17) & 0x7f for i in range(65536))
    pieces = []
    pos = 0
    while pos < len(payload):
        part = payload[pos:pos + 1300]
        fin = pos + 1300 >= len(payload)
        pieces.append(frame(1 if pos == 0 else 0, part, fin=fin, mask=KEY))
        pos += 1300
    frames, errs = c.parse_frames_from_chunks(pieces)
    check(len(frames) == len(pieces) and not errs and
          b"".join(f["payload"] for f in frames) == payload,
          "autobahn 10.1.1 auto-fragment frames")
    count += len(frames)
    NOTES.append("%d Autobahn/vector wire/UTF-8/close cases" % count)


def _conn_opts(role, flags=1 | 2 | 8, seed=1, frag=0, max_msg=0):
    o = ConnOptions()
    o.max_frame = 0
    o.max_message = max_msg
    o.auto_fragment_size = frag
    o.close_timeout_ms = 1000
    o.role = role
    o.flags = flags
    o.mask_seed = seed
    o.client_max_window_bits = 15
    o.server_max_window_bits = 15
    return o


def _hs_pair(c, srv_opt=None, cli_opt=None, key=None,
             configure_conn=False):
    if cli_opt is None:
        cli_opt = ClientOptions()
        cli_opt.host = b"example.com"
        cli_opt.host_len = 11
        cli_opt.target = b"/chat"
        cli_opt.target_len = 5
        cli_opt.subprotocols = b"chat"
        cli_opt.subprotocols_len = 4
        cli_opt.offer_deflate = 1
        cli_opt.client_no_context_takeover = 0
        cli_opt.server_no_context_takeover = 0
        cli_opt.client_max_window_bits = 15
        cli_opt.server_max_window_bits = 15
    if key is None:
        href = c.lib.anws_handshake_client_request(None, 0,
                                                    ctypes.byref(cli_opt))
    else:
        kp = ctypes.c_char_p(key)
        href = c.lib.anws_handshake_client_request(
            ctypes.cast(kp, u8p), len(key), ctypes.byref(cli_opt))
    req = c.hs_str(href, 0)
    ckey = c.hs_str(href, 3)
    if srv_opt is None:
        srv_opt = ServerOptions()
        srv_opt.max_header_bytes = 65536
        srv_opt.subprotocols = b"chat"
        srv_opt.subprotocols_len = 4
        srv_opt.enable_deflate = 1
        srv_opt.no_context_takeover = 0
        srv_opt.server_max_window_bits = 15
        srv_opt.client_max_window_bits = 15
    rp = ctypes.c_char_p(req)
    hresp = c.lib.anws_handshake_server(ctypes.cast(rp, u8p), len(req),
                                        ctypes.byref(srv_opt))
    resp = c.hs_str(hresp, 0)
    assert c.lib.anws_hs_ok(hresp) == 1
    rpp = ctypes.c_char_p(resp)
    ckp = ctypes.c_char_p(ckey)
    hcli = c.lib.anws_handshake_client_parse(
        ctypes.cast(rpp, u8p), len(resp), ctypes.cast(ckp, u8p), len(ckey),
        ctypes.byref(cli_opt))
    if configure_conn:
        so = _conn_opts(0)
        co = _conn_opts(1)
        sc = c.lib.anws_conn_new(ctypes.byref(so))
        cc = c.lib.anws_conn_new(ctypes.byref(co))
        assert c.lib.anws_conn_apply_handshake(sc, hresp) == 0
        assert c.lib.anws_conn_apply_handshake(cc, hcli) == 0
        return href, hresp, hcli, sc, cc
    return href, hresp, hcli


def test_connection_layer(c):
    # CSPRNG bytes and generated client key.
    b1 = ctypes.create_string_buffer(16)
    b2 = ctypes.create_string_buffer(16)
    check(c.lib.anws_random_bytes(ctypes.cast(b1, u8p), 16) == 0 and
          any(b1.raw[:16]) and
          c.lib.anws_random_bytes(ctypes.cast(b2, u8p), 16) == 0 and
          b1.raw[:16] != b2.raw[:16], "CSPRNG random_bytes")
    n = ctypes.c_size_t(0)
    check(c.lib.anws_client_key_generate(None, 0, ctypes.byref(n)) == -3 and
          n.value == 24, "client key size query")
    kb = ctypes.create_string_buffer(25)
    check(c.lib.anws_client_key_generate(ctypes.cast(kb, u8p), 25,
                                         ctypes.byref(n)) == 0 and
          n.value == 24 and kb.raw[22:24] == b"==",
          "client key generate")
    k2 = ctypes.create_string_buffer(25)
    c.lib.anws_client_key_generate(ctypes.cast(k2, u8p), 25, ctypes.byref(n))
    check(kb.raw[:24] != k2.raw[:24], "client keys differ")

    # Server handshake: preference list, multiple offers, RFC accept, params.
    req = (b"GET /chat HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
           b"Connection: Upgrade\r\n"
           b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
           b"Sec-WebSocket-Version: 13\r\n"
           b"Sec-WebSocket-Protocol: chat, superchat\r\n"
           b"Sec-WebSocket-Extensions: permessage-deflate; "
           b"server_max_window_bits=8, permessage-deflate; "
           b"server_max_window_bits=10; client_max_window_bits; "
           b"client_no_context_takeover\r\n\r\n")
    so = ServerOptions()
    so.max_header_bytes = 65536
    so.subprotocols = b"missing, superchat, chat"
    so.subprotocols_len = 23
    so.enable_deflate = 1
    so.no_context_takeover = 1
    so.server_max_window_bits = 15
    so.client_max_window_bits = 12
    rp = ctypes.c_char_p(req)
    hs = c.lib.anws_handshake_server(ctypes.cast(rp, u8p), len(req),
                                     ctypes.byref(so))
    check(hs > 0 and c.lib.anws_hs_ok(hs) == 1 and
          c.lib.anws_hs_http_status(hs) == 101 and
          c.lib.anws_hs_error(hs) == 0, "C handshake server ok")
    check(c.hs_str(hs, 5) == b"superchat", "C subprotocol preference")
    check(c.hs_str(hs, 4) == b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=",
          "C handshake accept RFC example")
    check(c.lib.anws_hs_deflate(hs) == 1 and
          c.lib.anws_hs_server_no_context_takeover(hs) == 1 and
          c.lib.anws_hs_client_no_context_takeover(hs) == 1 and
          c.lib.anws_hs_server_max_window_bits(hs) == 10 and
          c.lib.anws_hs_client_max_window_bits(hs) == 12,
          "C handshake pmd params")
    resp = c.hs_str(hs, 0)
    check(b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n" in resp and
          b"Sec-WebSocket-Protocol: superchat\r\n" in resp and
          b"server_max_window_bits=10" in resp and
          b"client_max_window_bits=12" in resp and
          b"server_no_context_takeover" in resp and
          b"client_no_context_takeover" in resp, "C server response headers")
    check(c.lib.anws_hs_header_len(hs) == len(req), "C hs header len")
    c.lib.anws_hs_free(hs)

    # Error response (405) and no-context-offer rule; window bits 8 rejected.
    post = req.replace(b"GET ", b"POST ", 1)
    pbuf = ctypes.c_char_p(post)
    bad = c.lib.anws_handshake_server(ctypes.cast(pbuf, u8p), len(post),
                                      ctypes.byref(so))
    check(c.lib.anws_hs_ok(bad) == 0 and
          c.lib.anws_hs_http_status(bad) == 405 and
          b"HTTP/1.1 405" in c.hs_str(bad, 0), "C handshake 405")
    c.lib.anws_hs_free(bad)
    req_noctx = (b"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
                 b"Connection: Upgrade\r\n"
                 b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                 b"Sec-WebSocket-Version: 13\r\n"
                 b"Sec-WebSocket-Extensions: permessage-deflate\r\n\r\n")
    r1 = ctypes.c_char_p(req_noctx)
    h2 = c.lib.anws_handshake_server(ctypes.cast(r1, u8p), len(req_noctx),
                                     ctypes.byref(so))
    ext2 = c.hs_str(h2, 6)
    check(c.lib.anws_hs_deflate(h2) == 1 and
          b"server_no_context_takeover" in ext2 and
          b"client_no_context_takeover" not in ext2,
          "C server does not echo unoffered client_no_context_takeover")
    c.lib.anws_hs_free(h2)

    # Client request with random key, explicit key, multi-offer extension
    # override, server response roundtrip and parse validation.
    hreq, hresp, hcli = _hs_pair(c)
    ckey = c.hs_str(hreq, 3)
    check(c.lib.anws_hs_ok(hreq) == 1 and len(ckey) == 24 and
          b"Sec-WebSocket-Key: " + ckey + b"\r\n" in c.hs_str(hreq, 0),
          "C client request random key")
    check(c.lib.anws_hs_ok(hresp) == 1 and c.lib.anws_hs_ok(hcli) == 1 and
          c.lib.anws_hs_deflate(hcli) == 1 and
          c.hs_str(hcli, 5) == b"chat", "C client parse 101 + pmd")
    hreq2 = c.lib.anws_handshake_client_request(
        None, 0, ctypes.byref(ClientOptions()))
    check(c.lib.anws_hs_ok(hreq2) == 1 and
          len(c.hs_str(hreq2, 3)) == 24, "C default client options")
    c.lib.anws_hs_free(hreq2)
    for h in (hreq, hresp, hcli):
        c.lib.anws_hs_free(h)

    # Explicit multi-offer client extension list.
    co = ClientOptions()
    co.host = b"example.com"
    co.host_len = 11
    co.target = b"/"
    co.target_len = 1
    offers = (b"permessage-deflate; server_max_window_bits=8, "
              b"permessage-deflate; server_max_window_bits=10")
    co.extensions = offers
    co.extensions_len = len(offers)
    hq = c.lib.anws_handshake_client_request(
        ctypes.cast(ctypes.c_char_p(b"dGhlIHNhbXBsZSBub25jZQ=="), u8p), 24,
        ctypes.byref(co))
    qreq = c.hs_str(hq, 0)
    check(c.lib.anws_hs_ok(hq) == 1 and offers in qreq,
          "C multi-offer request header")
    sop = ServerOptions()
    sop.max_header_bytes = 65536
    sop.enable_deflate = 1
    sop.server_max_window_bits = 15
    sop.client_max_window_bits = 15
    qp = ctypes.c_char_p(qreq)
    hsp = c.lib.anws_handshake_server(ctypes.cast(qp, u8p), len(qreq),
                                      ctypes.byref(sop))
    pr = c.hs_str(hsp, 0)
    pp = ctypes.c_char_p(pr)
    kp = ctypes.c_char_p(b"dGhlIHNhbXBsZSBub25jZQ==")
    hcp = c.lib.anws_handshake_client_parse(
        ctypes.cast(pp, u8p), len(pr), ctypes.cast(kp, u8p), 24,
        ctypes.byref(co))
    check(c.lib.anws_hs_ok(hcp) == 1 and c.lib.anws_hs_deflate(hcp) == 1 and
          c.lib.anws_hs_server_max_window_bits(hcp) == 10,
          "C multi-offer response accepted")
    # Same response rejected when the offer only allows a smaller window.
    co2 = ClientOptions()
    co2.host = b"example.com"
    co2.host_len = 11
    co2.target = b"/"
    co2.target_len = 1
    offers2 = b"permessage-deflate; server_max_window_bits=9"
    co2.extensions = offers2
    co2.extensions_len = len(offers2)
    hcp2 = c.lib.anws_handshake_client_parse(
        ctypes.cast(pp, u8p), len(pr), ctypes.cast(kp, u8p), 24,
        ctypes.byref(co2))
    check(c.lib.anws_hs_ok(hcp2) == 0 and
          c.lib.anws_hs_error(hcp2) == 14,
          "C response window exceeds offer rejected")
    # Explicit offer with no_context_takeover parses even when the generic
    # ClientOptions fields are left zeroed (Autobahn 13.2/13.5-13.7 shape).
    co3 = ClientOptions()
    co3.host = b"example.com"
    co3.host_len = 11
    co3.target = b"/"
    co3.target_len = 1
    offers3 = (b"permessage-deflate; server_no_context_takeover; "
               b"client_no_context_takeover")
    co3.extensions = offers3
    co3.extensions_len = len(offers3)
    hq3 = c.lib.anws_handshake_client_request(
        ctypes.cast(ctypes.c_char_p(b"dGhlIHNhbXBsZSBub25jZQ=="), u8p), 24,
        ctypes.byref(co3))
    q3req = c.hs_str(hq3, 0)
    sop3 = ServerOptions()
    sop3.max_header_bytes = 65536
    sop3.enable_deflate = 1
    sop3.server_max_window_bits = 15
    sop3.client_max_window_bits = 15
    q3p = ctypes.c_char_p(q3req)
    hsp3 = c.lib.anws_handshake_server(ctypes.cast(q3p, u8p), len(q3req),
                                       ctypes.byref(sop3))
    r3 = c.hs_str(hsp3, 0)
    r3p = ctypes.c_char_p(r3)
    hcp3 = c.lib.anws_handshake_client_parse(
        ctypes.cast(r3p, u8p), len(r3),
        ctypes.cast(ctypes.c_char_p(b"dGhlIHNhbXBsZSBub25jZQ=="), u8p), 24,
        ctypes.byref(co3))
    check(c.lib.anws_hs_ok(hcp3) == 1 and
          c.lib.anws_hs_deflate(hcp3) == 1 and
          c.lib.anws_hs_server_no_context_takeover(hcp3) == 1 and
          c.lib.anws_hs_client_no_context_takeover(hcp3) == 1,
          "C explicit no-context offer parsed with zeroed opts")
    c.lib.anws_hs_free(hq)
    c.lib.anws_hs_free(hsp)
    c.lib.anws_hs_free(hcp)
    c.lib.anws_hs_free(hcp2)
    c.lib.anws_hs_free(hq3)
    c.lib.anws_hs_free(hsp3)
    c.lib.anws_hs_free(hcp3)

    # Bad accept value rejected by client parse.
    greq = (b"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\n"
            b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            b"Sec-WebSocket-Version: 13\r\n\r\n")
    grp = ctypes.c_char_p(greq)
    ghs = c.lib.anws_handshake_server(ctypes.cast(grp, u8p), len(greq),
                                      ctypes.byref(sop))
    good = c.hs_str(ghs, 0)
    c.lib.anws_hs_free(ghs)
    badresp = good.replace(b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=",
                           b"AAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    bp = ctypes.c_char_p(badresp)
    hbad = c.lib.anws_handshake_client_parse(
        ctypes.cast(bp, u8p), len(badresp),
        ctypes.cast(ctypes.c_char_p(b"dGhlIHNhbXBsZSBub25jZQ=="), u8p), 24,
        None)
    check(c.lib.anws_hs_ok(hbad) == 0 and c.lib.anws_hs_error(hbad) == 12,
          "C client rejects bad accept")
    c.lib.anws_hs_free(hbad)

    # Connection event loop, outbox two-phase read, ping/pong/close.
    so = _conn_opts(0, seed=0)
    co = _conn_opts(1, seed=1)
    sc = c.lib.anws_conn_new(ctypes.byref(so))
    cc = c.lib.anws_conn_new(ctypes.byref(co))
    check(sc > 0 and cc > 0 and
          c.lib.anws_conn_state(sc) == 0 and
          c.lib.anws_conn_state(cc) == 0, "C conn new/state")
    check(c.lib.anws_conn_send_text(
        cc, ctypes.cast(ctypes.c_char_p(b"hello conn"), u8p), 10) == 0,
        "C conn send text")
    wlen = c.lib.anws_conn_out_len(cc)
    check(wlen == 16, "C conn out_len")
    n = ctypes.c_size_t(0xDEAD)
    check(c.lib.anws_conn_out_read(cc, None, 0, ctypes.byref(n)) == -3 and
          n.value == wlen and c.lib.anws_conn_out_len(cc) == wlen,
          "C conn out_read size query")
    small = ctypes.create_string_buffer(4)
    check(c.lib.anws_conn_out_read(cc, ctypes.cast(small, u8p), 4,
                                   ctypes.byref(n)) == -3 and
          n.value == wlen and c.lib.anws_conn_out_len(cc) == wlen,
          "C conn out_read too small preserves outbox")
    wire = c.conn_out(cc)
    check(len(wire) == wlen and c.lib.anws_conn_out_len(cc) == 0,
          "C conn out_read consumes")
    check(c.conn_feed(sc, wire) == len(wire), "C conn feed")
    evs = c.conn_events(sc)
    check([e[0] for e in evs] == [1, 2, 3] and evs[-1][4] == b"hello conn" and
          evs[-1][1] == 1, "C conn receive events")
    # binary + ping/pong auto reply
    check(c.lib.anws_conn_send_binary(
        cc, ctypes.cast(ctypes.c_char_p(b"\x00\xff"), u8p), 2) == 0,
        "C conn send binary")
    c.conn_feed(sc, c.conn_out(cc))
    evs = c.conn_events(sc)
    check(evs[-1][0] == 3 and evs[-1][1] == 2 and
          evs[-1][4] == b"\x00\xff", "C conn binary complete")
    check(c.lib.anws_conn_send_ping(
        cc, ctypes.cast(ctypes.c_char_p(b"pp"), u8p), 2) == 0,
        "C conn send ping")
    c.conn_feed(sc, c.conn_out(cc))
    evs = c.conn_events(sc)
    check(evs[-1][0] == 4 and evs[-1][4] == b"pp", "C conn ping event")
    pong = c.conn_out(sc)
    check(len(pong) == 4 and pong[0] == 0x8A, "C conn auto pong frame")
    c.conn_feed(cc, pong)
    evs = c.conn_events(cc)
    check(evs[-1][0] == 5 and evs[-1][4] == b"pp", "C conn pong event")
    # Unmasked client frame rejected by server role.
    badwire = c.lib.anws_conn_feed(
        sc, ctypes.cast(ctypes.c_char_p(b"\x81\x02hi"), u8p), 4,
        ctypes.byref(n))
    check(badwire == 0 and n.value == 4, "C conn feed unmasked server bytes")
    evs = c.conn_events(sc)
    check(evs and evs[-1][0] == 7 and evs[-1][2] == 8 and
          c.lib.anws_conn_state(sc) == 3, "C conn protocol error event")
    c.lib.anws_conn_free(sc)
    c.lib.anws_conn_free(cc)

    # Streaming send with auto fragmentation + pause/resume + close timeout.
    so = _conn_opts(0)
    co = _conn_opts(1, frag=60)
    sc = c.lib.anws_conn_new(ctypes.byref(so))
    cc = c.lib.anws_conn_new(ctypes.byref(co))
    check(c.lib.anws_conn_send_begin(cc, 1) == 0,
          "C conn stream begin")
    used = ctypes.c_size_t(0)
    chunks = [b"a" * 100, b"b" * 100, b"c" * 37]
    for ch in chunks:
        p = ctypes.c_char_p(ch)
        check(c.lib.anws_conn_send_write(
            cc, ctypes.cast(p, u8p), len(ch), ctypes.byref(used)) == 0 and
              used.value == len(ch), "C conn stream write")
    check(c.lib.anws_conn_send_end(cc) == 0, "C conn stream end")
    wire = c.conn_out(cc)
    frames, errs = c.parse_frames_from_chunks([wire], role=0)
    check(len(frames) >= 3 and not errs and
          frames[0]["opcode"] == 1 and frames[0]["fin"] == 0 and
          all(f["opcode"] == 0 for f in frames[1:]) and
          frames[-1]["fin"] == 1 and
          b"".join(f["payload"] for f in frames) == b"".join(chunks),
          "C conn stream frames fragmented")
    check(c.lib.anws_conn_pause(sc) == 0 and
          c.lib.anws_conn_is_paused(sc) == 1 and
          c.conn_feed(sc, wire) == 0 and
          c.lib.anws_conn_has_event(sc) == 0, "C conn paused feed 0")
    check(c.lib.anws_conn_resume(sc) == 0 and
          c.lib.anws_conn_is_paused(sc) == 0 and
          c.conn_feed(sc, wire) == len(wire), "C conn resume feed")
    evs = c.conn_events(sc)
    check(evs[-1][0] == 3 and evs[-1][4] == b"".join(chunks),
          "C conn streamed message reassembled")
    # close timeout
    check(c.lib.anws_conn_send_close_ex(
        cc, 1000, ctypes.cast(ctypes.c_char_p(b"bye"), u8p), 3, 100, 1000) == 0,
        "C conn close_ex")
    check(c.lib.anws_conn_state(cc) == 1 and
          c.lib.anws_conn_tick(cc, 1099) == 0 and
          c.lib.anws_conn_state(cc) == 1, "C conn close timeout pending")
    check(c.lib.anws_conn_tick(cc, 1100) == 1 and
          c.lib.anws_conn_state(cc) == 2 and
          c.lib.anws_conn_tick(cc, 1200) == 0, "C conn close timeout fires")
    c.conn_feed(sc, c.conn_out(cc))
    evs = c.conn_events(sc)
    check(evs[-1][0] == 6 and evs[-1][2] == 1000 and evs[-1][5] == b"bye",
          "C conn close event reason")
    c.lib.anws_conn_free(sc)
    c.lib.anws_conn_free(cc)

    # Mask key injection and deterministic seed.
    so = _conn_opts(1, seed=0)
    m1 = c.lib.anws_conn_new(ctypes.byref(so))
    m2 = c.lib.anws_conn_new(ctypes.byref(so))
    k4 = ctypes.create_string_buffer(b"\x11\x22\x33\x44", 4)
    check(c.lib.anws_conn_set_mask_key(
        m1, ctypes.cast(k4, u8p)) == 0, "C conn set mask key")
    check(c.lib.anws_conn_send_text(
        m1, ctypes.cast(ctypes.c_char_p(b"hi"), u8p), 2) == 0,
        "C conn masked send")
    mw = c.conn_out(m1)
    check(mw[0] == 0x81 and mw[1] == 0x82 and mw[2:6] == b"\x11\x22\x33\x44",
          "C conn injected mask key")
    c.lib.anws_conn_free(m1)
    c.lib.anws_conn_free(m2)
    co = _conn_opts(1, seed=7)
    d1 = c.lib.anws_conn_new(ctypes.byref(co))
    d2 = c.lib.anws_conn_new(ctypes.byref(co))
    for d in (d1, d2):
        c.lib.anws_conn_send_text(
            d, ctypes.cast(ctypes.c_char_p(b"same"), u8p), 4)
    check(c.conn_out(d1) == c.conn_out(d2),
          "C conn deterministic test seed")
    c.lib.anws_conn_free(d1)
    c.lib.anws_conn_free(d2)

    # Backpressure: outbox >= 1 MiB returns ANWS_RC_AGAIN (-5).
    co = _conn_opts(1, seed=1)
    bp = c.lib.anws_conn_new(ctypes.byref(co))
    big = b"z" * (1048576 + 16)
    check(c.lib.anws_conn_send_binary(
        bp, ctypes.cast(ctypes.c_char_p(big), u8p), len(big)) == 0,
        "C conn fill outbox")
    check(c.lib.anws_conn_send_begin(bp, 1) == 0, "C conn bp begin")
    used = ctypes.c_size_t(99)
    check(c.lib.anws_conn_send_write(
        bp, ctypes.cast(ctypes.c_char_p(b"x"), u8p), 1,
        ctypes.byref(used)) == -5 and used.value == 0,
        "C conn backpressure AGAIN")
    c.conn_out(bp)
    check(c.lib.anws_conn_send_write(
        bp, ctypes.cast(ctypes.c_char_p(b"x"), u8p), 1,
        ctypes.byref(used)) == 0 and used.value == 1 and
          c.lib.anws_conn_send_end(bp) == 0, "C conn backpressure resumes")
    c.conn_out(bp)
    c.lib.anws_conn_free(bp)

    # Compressed connection streaming: fragmented send + streaming inflate,
    # context takeover and no-context takeover.
    for noctx in (0, 1):
        co = ClientOptions()
        co.host = b"example.com"
        co.host_len = 11
        co.target = b"/"
        co.target_len = 1
        co.offer_deflate = 1
        co.client_no_context_takeover = noctx
        co.server_no_context_takeover = noctx
        co.client_max_window_bits = 15
        co.server_max_window_bits = 15
        sop = ServerOptions()
        sop.max_header_bytes = 65536
        sop.enable_deflate = 1
        sop.no_context_takeover = noctx
        sop.server_max_window_bits = 15
        sop.client_max_window_bits = 15
        hq = c.lib.anws_handshake_client_request(
            None, 0, ctypes.byref(co))
        qreq = c.hs_str(hq, 0)
        qkey = c.hs_str(hq, 3)
        qp = ctypes.c_char_p(qreq)
        hsr = c.lib.anws_handshake_server(
            ctypes.cast(qp, u8p), len(qreq), ctypes.byref(sop))
        sresp = c.hs_str(hsr, 0)
        rp2 = ctypes.c_char_p(sresp)
        kp2 = ctypes.c_char_p(qkey)
        hcl = c.lib.anws_handshake_client_parse(
            ctypes.cast(rp2, u8p), len(sresp), ctypes.cast(kp2, u8p),
            len(qkey), ctypes.byref(co))
        check(c.lib.anws_hs_ok(hcl) == 1 and
              c.lib.anws_hs_deflate(hcl) == 1, "C pmd handshake noctx=%d" % noctx)
        so = _conn_opts(0, flags=1 | 2 | 8, seed=0, frag=0)
        co2 = _conn_opts(1, flags=1 | 2 | 8, seed=1, frag=64)
        sc = c.lib.anws_conn_new(ctypes.byref(so))
        cc = c.lib.anws_conn_new(ctypes.byref(co2))
        c.lib.anws_conn_apply_handshake(sc, hsr)
        c.lib.anws_conn_apply_handshake(cc, hcl)
        payload = (b'{"compressed":"stream","n":%d}' % 17) * 900
        check(c.lib.anws_conn_send_begin(cc, 1) == 0, "C pmd stream begin")
        for i in range(0, len(payload), 1000):
            ch = payload[i:i + 1000]
            p = ctypes.c_char_p(ch)
            rc = c.lib.anws_conn_send_write(
                cc, ctypes.cast(p, u8p), len(ch), ctypes.byref(used))
            check(rc == 0 and used.value == len(ch),
                  "C pmd stream write noctx=%d" % noctx)
            c.conn_feed(sc, c.conn_out(cc))
        check(c.lib.anws_conn_send_end(cc) == 0, "C pmd stream end")
        c.conn_feed(sc, c.conn_out(cc))
        evs = c.conn_events(sc)
        completes = [e[4] for e in evs if e[0] == 3]
        frags = [e for e in evs if e[0] == 2]
        check(len(completes) == 1 and completes[0] == payload and len(frags) >= 2,
              "C pmd streamed inflate noctx=%d frags=%d" % (noctx, len(frags)))
        # Echo back through server streaming send and verify client.
        check(c.lib.anws_conn_send_begin(sc, 1) == 0, "C pmd echo begin")
        for i in range(0, len(payload), 777):
            ch = payload[i:i + 777]
            p = ctypes.c_char_p(ch)
            rc = c.lib.anws_conn_send_write(
                sc, ctypes.cast(p, u8p), len(ch), ctypes.byref(used))
            check(rc == 0, "C pmd echo write")
            c.conn_feed(cc, c.conn_out(sc))
        check(c.lib.anws_conn_send_end(sc) == 0, "C pmd echo end")
        c.conn_feed(cc, c.conn_out(sc))
        evs = c.conn_events(cc)
        comps = [e[4] for e in evs if e[0] == 3]
        check(len(comps) == 1 and comps[0] == payload,
              "C pmd echo complete noctx=%d" % noctx)
        # Empty compressed message and second context-takeover message.
        check(c.lib.anws_conn_send_text(
            cc, ctypes.cast(ctypes.c_char_p(b"second"), u8p), 6) == 0,
            "C pmd second send")
        c.conn_feed(sc, c.conn_out(cc))
        evs = c.conn_events(sc)
        comps = [e[4] for e in evs if e[0] == 3]
        check(comps == [b"second"], "C pmd context second noctx=%d" % noctx)
        check(c.lib.anws_conn_send_text(cc, None, 0) == 0,
              "C pmd empty send")
        c.conn_feed(sc, c.conn_out(cc))
        evs = c.conn_events(sc)
        comps = [e[4] for e in evs if e[0] == 3]
        check(comps == [b""], "C pmd empty message noctx=%d" % noctx)
        c.lib.anws_conn_free(sc)
        c.lib.anws_conn_free(cc)
        c.lib.anws_hs_free(hq)
        c.lib.anws_hs_free(hsr)
        c.lib.anws_hs_free(hcl)

    # Compressed message size cap (bomb protection) through the connection.
    co = ClientOptions()
    co.host = b"example.com"
    co.host_len = 11
    co.target = b"/"
    co.target_len = 1
    co.offer_deflate = 1
    co.client_no_context_takeover = 1
    co.server_no_context_takeover = 1
    co.client_max_window_bits = 15
    co.server_max_window_bits = 15
    hq = c.lib.anws_handshake_client_request(None, 0, ctypes.byref(co))
    qreq = c.hs_str(hq, 0)
    qkey = c.hs_str(hq, 3)
    sop = ServerOptions()
    sop.max_header_bytes = 65536
    sop.enable_deflate = 1
    sop.no_context_takeover = 1
    sop.server_max_window_bits = 15
    sop.client_max_window_bits = 15
    qp = ctypes.c_char_p(qreq)
    hsr = c.lib.anws_handshake_server(ctypes.cast(qp, u8p), len(qreq),
                                      ctypes.byref(sop))
    sresp = c.hs_str(hsr, 0)
    rp2 = ctypes.c_char_p(sresp)
    kp2 = ctypes.c_char_p(qkey)
    hcl = c.lib.anws_handshake_client_parse(
        ctypes.cast(rp2, u8p), len(sresp), ctypes.cast(kp2, u8p), len(qkey),
        ctypes.byref(co))
    so = _conn_opts(0, max_msg=50000)
    co2 = _conn_opts(1)
    sc = c.lib.anws_conn_new(ctypes.byref(so))
    cc = c.lib.anws_conn_new(ctypes.byref(co2))
    c.lib.anws_conn_apply_handshake(sc, hsr)
    c.lib.anws_conn_apply_handshake(cc, hcl)
    check(c.lib.anws_conn_send_binary(
        cc, ctypes.cast(ctypes.c_char_p(b"\x00" * 120000), u8p), 120000) == 0,
        "C pmd bomb send")
    c.conn_feed(sc, c.conn_out(cc))
    evs = c.conn_events(sc)
    check(any(e[0] == 7 for e in evs) and c.lib.anws_conn_state(sc) == 3,
          "C pmd max_message cap enforced")
    c.lib.anws_conn_free(sc)
    c.lib.anws_conn_free(cc)
    c.lib.anws_hs_free(hq)
    c.lib.anws_hs_free(hsr)
    c.lib.anws_hs_free(hcl)

    # Streaming raw zlib chunk APIs.
    dc = c.lib.anws_deflate_ctx_new(15, -1)
    ic = c.lib.anws_inflate_ctx_new(15)
    check(dc > 0 and ic > 0, "C chunk zlib new")
    comp = b""
    for chunk, fin in [(b"hello " * 200, False), (b"stream world " * 200, True)]:
        rc = c.lib.anws_deflate_ctx_compress_chunk(
            dc, ctypes.cast(ctypes.c_char_p(chunk), u8p), len(chunk), fin)
        check(rc == 0, "C compress_chunk rc")
        comp += c.pmd_output(dc, "deflate_ctx")
    out = b""
    splits = [comp[:3], comp[3:17], comp[17:]]
    for idx, part in enumerate(splits):
        if not part and idx < len(splits) - 1:
            continue
        rc = c.lib.anws_inflate_ctx_decompress_chunk(
            ic, ctypes.cast(ctypes.c_char_p(part), u8p), len(part),
            0, idx == len(splits) - 1)
        check(rc == 0, "C decompress_chunk rc")
        out += c.pmd_output(ic, "inflate_ctx")
    check(out == b"hello " * 200 + b"stream world " * 200,
          "C streaming chunks roundtrip")
    c.lib.anws_deflate_ctx_free(dc)
    c.lib.anws_inflate_ctx_free(ic)

    # Incremental inflate of a fragmented compressed message: the first
    # non-final frame must produce a fragment event before the final frame
    # arrives, and the final frame completes the message.
    so = _conn_opts(0, flags=1 | 2 | 8 | 16, seed=0)
    sc = c.lib.anws_conn_new(ctypes.byref(so))
    check(sc > 0, "C streaming inflate conn")
    stream_payload = bytes(((i * 37) + (i >> 5)) & 0xFF for i in range(40000))
    dc = c.lib.anws_deflate_ctx_new(15, -1)
    rc = c.lib.anws_deflate_ctx_compress_chunk(
        dc, ctypes.cast(ctypes.c_char_p(stream_payload), u8p),
        len(stream_payload), True)
    check(rc == 0, "C streaming inflate compress")
    comp = c.pmd_output(dc, "deflate_ctx")
    c.lib.anws_deflate_ctx_free(dc)
    mid = max(1, len(comp) // 2)
    c.conn_feed(sc, c.build(2, False, 1, comp[:mid], KEY))
    evs1 = c.conn_events(sc)
    frags1 = [e for e in evs1 if e[0] == 2]
    check(len(frags1) >= 1 and len(frags1[0][4]) > 0 and
          not any(e[0] == 3 for e in evs1),
          "C streaming inflate emits partial fragment before final frame")
    c.conn_feed(sc, c.build(0, True, 0, comp[mid:], KEY))
    evs2 = c.conn_events(sc)
    comps2 = [e[4] for e in evs2 if e[0] == 3]
    check(comps2 == [stream_payload] and not any(e[0] == 7 for e in evs2),
          "C streaming inflate completes after final frame")
    c.lib.anws_conn_free(sc)
    NOTES.append("connection layer handshake/events/streaming/pmd cases")


def main():
    if not os.path.exists(LIB):
        raise SystemExit("missing %s (run `make lib`)" % LIB)
    c = Capi(LIB)
    test_parser_basic(c)
    test_parser_lengths_errors(c)
    test_reusable_context(c)
    test_utf8(c)
    test_utf8_context(c)
    test_close(c)
    test_build_and_mask(c)
    test_compression(c)
    test_autobahn_vectors(c)
    test_connection_layer(c)
    for note in NOTES:
        print("note:", note)
    print("capi_smoke: %d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
