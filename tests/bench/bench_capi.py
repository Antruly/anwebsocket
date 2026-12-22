#!/usr/bin/env python3
"""C ABI microbenchmark driver (not an HttpArena end-to-end result).

Compares the anwebsocket C ABI against:
  - libuvcpp's own uvcpp_ws_parser for frame parse/build/mask,
  - uWebSockets isValidUtf8 for UTF-8 validation,
  - direct zlib raw deflate/inflate (same level/memLevel as the bridge) for
    permessage-deflate message roundtrips.

Lanes:
  anws      one-shot C ABI (copy + result handle allocation/free where used)
  anws_ctx  reusable parser/UTF-8 context (one input copy per feed into the
            context scratch, no per-frame allocation); build uses the
            allocation-free anws_build_frame fast path
  ref       libuvcpp / uWebSockets / direct zlib reference

Also records host load, median/min latency and Callgrind Ir per operation when
valgrind/callgrind is available.
"""
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BENCH = os.environ.get("BENCH_CAPI", os.path.join(ROOT, "build", "bench_capi"))

# idx, name, bytes, unit, old_tool, new_tool, ref_tool, iterations/process
WORKLOADS = [
    (0, "mask_unmask_1k", 1024, "bytes", "anws", None, "uvcpp", 30000),
    (1, "mask_unmask_64k", 65536, "bytes", "anws", None, "uvcpp", 600),
    (2, "frame_parse_small", 0, "frames", "anws", "anws_ctx", "uvcpp", 512000),
    (3, "frame_build_256", 256, "frames", None, "anws", "uvcpp", 200000),
    (4, "text_utf8_1k", 1024, "bytes", "anws", "anws_ctx", "uws", 80000),
    (5, "text_utf8_64k", 65536, "bytes", "anws", "anws_ctx", "uws", 1200),
    (6, "permessage_deflate_4k", 4096, "messages", "anws", None, "zlib", 400),
    (7, "handshake_server", 0, "handshakes", None, "anws", None, 50000),
    (8, "handshake_client", 0, "handshakes", None, "anws", None, 50000),
    (9, "conn_echo_1k", 1024, "messages", None, "conn", "frame", 30000),
    (10, "conn_echo_64k", 65536, "messages", None, "conn", "frame", 800),
    (11, "conn_fragment_64k", 65536, "messages", None, "conn", "frame", 1500),
    (12, "conn_ping_pong", 16, "messages", None, "conn", "frame", 200000),
    (13, "conn_close", 5, "handshakes", None, "conn", "frame", 15000),
    (14, "conn_pmd_takeover_4k", 4096, "messages", None, "takeover", "noctx", 300),
    (15, "conn_pmd_noctx_4k", 4096, "messages", None, "noctx", "takeover", 300),
    (16, "stream_send_64k", 65536, "messages", None, "stream", "oneshot", 1200),
]

TOGGLE = {
    (0, "anws"): "run_anws_mask", (0, "uvcpp"): "run_uvcpp_mask",
    (1, "anws"): "run_anws_mask", (1, "uvcpp"): "run_uvcpp_mask",
    (2, "anws"): "run_anws_parse", (2, "anws_ctx"): "run_anws_ctx_parse",
    (2, "uvcpp"): "run_uvcpp_parse",
    (3, "anws"): "run_anws_build", (3, "uvcpp"): "run_uvcpp_build",
    (4, "anws"): "run_anws_utf8", (4, "anws_ctx"): "run_anws_utf8_ctx",
    (4, "uws"): "run_uws_utf8",
    (5, "anws"): "run_anws_utf8", (5, "anws_ctx"): "run_anws_utf8_ctx",
    (5, "uws"): "run_uws_utf8",
    (6, "anws"): "run_anws_deflate", (6, "zlib"): "run_zlib_deflate",
    (7, "anws"): "run_handshake_server",
    (8, "anws"): "run_handshake_client",
    (9, "conn"): "run_conn_echo", (9, "frame"): "run_frame_echo",
    (10, "conn"): "run_conn_echo", (10, "frame"): "run_frame_echo",
    (11, "conn"): "run_conn_frag", (11, "frame"): "run_frame_frag",
    (12, "conn"): "run_conn_echo", (12, "frame"): "run_frame_pong",
    (13, "conn"): "run_conn_close", (13, "frame"): "run_frame_close",
    (14, "takeover"): "run_conn_pmd", (14, "noctx"): "run_conn_pmd",
    (15, "takeover"): "run_conn_pmd", (15, "noctx"): "run_conn_pmd",
    (16, "stream"): "run_stream_send", (16, "oneshot"): "run_stream_send",
}


def loadavg():
    try:
        with open("/proc/loadavg", "r", encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return "unknown"


def run_ns(idx, tool, iters, pin):
    cmd = [BENCH, "--only", str(idx), "--mode", tool,
           "--iters", str(iters), "--warmup", str(max(1, iters // 10))]
    if pin:
        cmd = ["taskset", "-c", "0"] + cmd
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit("bench_capi failed (%s idx=%d tool=%s): %s" %
                         (" ".join(cmd), idx, tool, p.stderr[:400]))
    for line in p.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[0] == "entry" and parts[2] == "tool" and parts[3] == tool:
            ops = int(parts[5])
            ns = int(parts[7])
            return ns / float(ops)
    raise SystemExit("missing output idx=%d tool=%s: %r" % (idx, tool, p.stdout))


def callgrind_ir(idx, tool):
    valgrind = shutil.which("valgrind")
    if not valgrind:
        return None
    # Parse measures a 64-frame block and divides back to per-frame Ir;
    # deflate uses 10 iterations to amortize one-time lazily created zlib
    # child contexts and divides back to per-message Ir.
    if idx == 2:
        iters, div = 64, 64
    elif idx in (6, 14, 15):
        iters, div = 10, 10
    elif idx in (7, 8):
        # Amortize one-time OpenSSL/AnLang lazy initialization (~5.6M Ir).
        iters, div = 5000, 5000
    else:
        iters, div = 1, 1
    sym = TOGGLE.get((idx, tool))
    if not sym:
        return None
    with tempfile.TemporaryDirectory(prefix="anws-capi-cg-") as td:
        out = os.path.join(td, "callgrind.out")
        cmd = [
            valgrind, "--tool=callgrind", "--collect-atstart=no",
            "--toggle-collect=" + sym,
            "--callgrind-out-file=" + out,
            BENCH, "--only", str(idx), "--mode", tool,
            "--iters", str(iters), "--warmup", "0",
        ]
        env = dict(os.environ)
        env["LD_BIND_NOW"] = "1"
        p = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, env=env)
        if p.returncode != 0 or not os.path.exists(out):
            return None
        with open(out, "r", encoding="latin1") as f:
            for line in f:
                if line.startswith("summary:"):
                    return int(line.split()[1]) / float(div)
    return None


def tools_for(row):
    _, _, _, _, old_t, new_t, ref_t, _ = row
    out = []
    for t in (old_t, new_t, ref_t):
        if t and t not in out:
            out.append(t)
    return out


def main():
    if not os.path.exists(BENCH):
        raise SystemExit("bench_capi binary missing; run `make bench-capi`")
    rounds = int(os.environ.get("ROUNDS", "9"))
    passes = int(os.environ.get("PASSES", "3"))
    pin = os.environ.get("NO_TASKSET", "") == "" and shutil.which("taskset")
    load_start = loadavg()
    samples = {}
    for row in WORKLOADS:
        idx = row[0]
        for tool in tools_for(row):
            samples[(idx, tool)] = []
    for ps in range(passes):
        for r in range(rounds):
            for row in WORKLOADS:
                idx, name, nbytes, unit, old_t, new_t, ref_t, iters = row
                tools = tools_for(row)
                if (r + ps) % 2:
                    tools = list(reversed(tools))
                for tool in tools:
                    samples[(idx, tool)].append(run_ns(idx, tool, iters, bool(pin)))
    irs = {}
    ir_skipped = False
    for row in WORKLOADS:
        idx = row[0]
        for tool in tools_for(row):
            v = callgrind_ir(idx, tool)
            if v is None:
                ir_skipped = True
            irs[(idx, tool)] = v
    load_end = loadavg()

    raw_json = os.environ.get("BENCH_RAW_JSON", "")
    if raw_json:
        payload = {
            "passes": passes,
            "rounds": rounds,
            "pinned_core": 0 if pin else None,
            "host_load_start": load_start,
            "host_load_end": load_end,
            "samples_ns_per_op": {
                "%d:%s" % (idx, tool): vals
                for (idx, tool), vals in samples.items()
            },
            "ir_per_op": {
                "%d:%s" % (idx, tool): v
                for (idx, tool), v in irs.items()
            },
        }
        with open(raw_json, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=True)
            f.write("\n")
    raw_csv = os.environ.get("BENCH_RAW_CSV", "")
    if raw_csv:
        with open(raw_csv, "w", encoding="utf-8") as f:
            f.write("workload_idx,tool,sample,ns_per_op\n")
            for (idx, tool), vals in sorted(samples.items()):
                for i, v in enumerate(vals):
                    f.write("%d,%s,%d,%.6f\n" % (idx, tool, i, v))

    total = passes * rounds
    print("C ABI microbenchmark: %d passes x %d rounds = %d samples/lane, "
          "iterations inside harness, pinned_core=%s" %
          (passes, rounds, total, 0 if pin else None))
    print("host load start: %s; end: %s" % (load_start, load_end))
    print("anws = one-shot C ABI (copies + handle alloc/free); anws_ctx = "
          "reusable parser/UTF-8 context (one input copy per feed, no per-frame "
          "allocation); build row uses the allocation-free anws_build_frame "
          "fast path. ref = libuvcpp parser (mask/parse/build), uWebSockets "
          "isValidUtf8 (UTF-8), direct zlib level 3 memLevel 4 (deflate).")
    print()

    def med_min(idx, tool):
        if not tool:
            return None
        a = samples[(idx, tool)]
        return statistics.median(a), min(a)

    def fmt(val):
        return "-" if val is None else "%.2f / %.2f" % val

    print("### Latency (median / min ns per operation)")
    print()
    print("| workload | unit | old C ABI ns | new C ABI ns | ref ns | old ref/anws | "
          "new ref/new | anws Ir | new Ir | ref Ir | ref |")
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for row in WORKLOADS:
        idx, name, nbytes, unit, old_t, new_t, ref_t, _ = row
        om = med_min(idx, old_t)
        nm = med_min(idx, new_t)
        rm = med_min(idx, ref_t)
        new_tool = new_t if new_t else old_t
        old_ratio = "-" if (not om or not rm) else "%.2fx" % (rm[0] / om[0])
        new_ratio = "-" if (not rm or not med_min(idx, new_tool)) else "%.2fx" % (
            rm[0] / med_min(idx, new_tool)[0])
        ia = irs.get((idx, old_t)) if old_t else None
        inn = irs.get((idx, new_tool))
        ir = irs.get((idx, ref_t)) if ref_t else None
        def irs_cell(v):
            return "-" if v is None else "%.0f" % v
        print("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            name, unit, fmt(om), fmt(nm), fmt(rm), old_ratio, new_ratio,
            irs_cell(ia), irs_cell(inn), irs_cell(ir),
            ref_t if ref_t else "-"))
    if ir_skipped:
        print("\nIr: skipped some/all columns (valgrind/callgrind unavailable or failed)")
    else:
        print("\nIr: Callgrind Ir per operation with LD_BIND_NOW=1 inside the "
              "measured helper (parse: 64-frame block / 64; deflate/conn_pmd: 10 calls / 10 "
              "and handshake: 5000 calls / 5000 to exclude one-time lazy init).")

    print()
    print("### New-lane ratio vs reference (ref / new; old lane kept in parentheses)")
    print()
    print("| workload | unit | old ref/anws | new ref/new | target |")
    print("| --- | --- | ---: | ---: | --- |")
    targets = {
        "mask_unmask_1k": 2.0, "mask_unmask_64k": 2.0,
        "frame_parse_small": 2.0, "frame_build_256": 2.0,
        "text_utf8_1k": 2.0, "text_utf8_64k": 1.0,
        "permessage_deflate_4k": 0.9,
        # Connection-layer rows: report the frame-layer overhead ratio; no
        # >=2x target applies to a feature layer that does strictly more work.
        "conn_echo_1k": 0.0, "conn_echo_64k": 0.0,
        "conn_fragment_64k": 0.0, "conn_ping_pong": 0.0,
        "conn_close": 0.0, "conn_pmd_takeover_4k": 0.0,
        "conn_pmd_noctx_4k": 0.0, "stream_send_64k": 0.0,
    }
    for row in WORKLOADS:
        idx, name, nbytes, unit, old_t, new_t, ref_t, _ = row
        rm = med_min(idx, ref_t)
        old_med = med_min(idx, old_t)[0] if old_t else None
        new_tool = new_t if new_t else old_t
        new_med = med_min(idx, new_tool)[0]
        old_ratio = "-" if (old_med is None or rm is None) else "%.2fx" % (
            rm[0] / old_med)
        if rm is None:
            new_ratio_s = "-"
            verdict = "n/a (no reference lane; measured with Ir)"
        else:
            new_ratio = rm[0] / new_med
            new_ratio_s = "%.2fx" % new_ratio
            tgt = targets.get(name, 0.0)
            if tgt > 0:
                verdict = "PASS" if new_ratio >= tgt else "MISS (%.2fx < %.1fx)" % (
                    new_ratio, tgt)
            else:
                verdict = "info (feature-layer lane, ref=%s)" % ref_t
        print("| %s | %s | %s | %s | %s |" % (
            name, unit, old_ratio, new_ratio_s, verdict))
    return 0


if __name__ == "__main__":
    sys.exit(main())
