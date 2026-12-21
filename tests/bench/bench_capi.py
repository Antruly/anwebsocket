#!/usr/bin/env python3
"""C ABI microbenchmark driver (not an HttpArena end-to-end result).

Compares the anwebsocket C ABI against:
  - libuvcpp's own uvcpp_ws_parser for frame parse/build/mask,
  - uWebSockets isValidUtf8 for UTF-8 validation,
  - direct zlib raw deflate/inflate (same level/memLevel as the bridge) for
    permessage-deflate message roundtrips.

The anwebsocket lane includes the C ABI input copies and handle allocation
described in docs/C_API.md.  Also records Callgrind Ir per operation when
valgrind/callgrind is available.
"""
import os
import shutil
import statistics
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BENCH = os.environ.get("BENCH_CAPI", os.path.join(ROOT, "build", "bench_capi"))

# idx, name, bytes, unit, ref tool, iterations per process
WORKLOADS = [
    (0, "mask_unmask_1k", 1024, "bytes", "uvcpp", 30000),
    (1, "mask_unmask_64k", 65536, "bytes", "uvcpp", 600),
    (2, "frame_parse_small", 0, "frames", "uvcpp", 512000),
    (3, "frame_build_256", 256, "frames", "uvcpp", 200000),
    (4, "text_utf8_1k", 1024, "bytes", "uws", 80000),
    (5, "text_utf8_64k", 65536, "bytes", "uws", 1200),
    (6, "permessage_deflate_4k", 4096, "messages", "zlib", 400),
]

TOGGLE = {
    (0, "anws"): "run_anws_mask", (0, "uvcpp"): "run_uvcpp_mask",
    (1, "anws"): "run_anws_mask", (1, "uvcpp"): "run_uvcpp_mask",
    (2, "anws"): "run_anws_parse", (2, "uvcpp"): "run_uvcpp_parse",
    (3, "anws"): "run_anws_build", (3, "uvcpp"): "run_uvcpp_build",
    (4, "anws"): "run_anws_utf8", (4, "uws"): "run_uws_utf8",
    (5, "anws"): "run_anws_utf8", (5, "uws"): "run_uws_utf8",
    (6, "anws"): "run_anws_deflate", (6, "zlib"): "run_zlib_deflate",
}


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
    # Parse workload measures a 64-frame block; divide back to per-frame Ir.
    iters = 64 if idx == 2 else 1
    div = 64 if idx == 2 else 1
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
        p = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        if p.returncode != 0 or not os.path.exists(out):
            return None
        with open(out, "r", encoding="latin1") as f:
            for line in f:
                if line.startswith("summary:"):
                    return int(line.split()[1]) / float(div)
    return None


def main():
    if not os.path.exists(BENCH):
        raise SystemExit("bench_capi binary missing; run `make bench-capi`")
    rounds = int(os.environ.get("ROUNDS", "9"))
    pin = os.environ.get("NO_TASKSET", "") == "" and shutil.which("taskset")
    samples = {}
    for idx, _, _, _, ref, _ in WORKLOADS:
        for tool in ("anws", ref):
            samples[(idx, tool)] = []
    for r in range(rounds):
        for idx, name, nbytes, unit, ref, iters in WORKLOADS:
            order = ("anws", ref) if r % 2 == 0 else (ref, "anws")
            for tool in order:
                samples[(idx, tool)].append(run_ns(idx, tool, iters, bool(pin)))
    irs = {}
    ir_skipped = False
    for idx, _, _, _, ref, _ in WORKLOADS:
        for tool in ("anws", ref):
            v = callgrind_ir(idx, tool)
            if v is None:
                ir_skipped = True
            irs[(idx, tool)] = v
    print("C ABI microbenchmark: %d rounds, alternating order; pinned_core=%s" %
          (rounds, 0 if pin else None))
    print("anwebsocket C ABI includes its documented input copies and handle "
          "allocation; ref = libuvcpp parser (mask/parse/build), "
          "uWebSockets isValidUtf8 (UTF-8), direct zlib level 3 memLevel 4 "
          "(deflate).")
    print()
    print("| workload | unit | anws ns/op | ref ns/op | ref/anws | anws Ir/op | ref Ir/op | ref |")
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for idx, name, nbytes, unit, ref, _ in WORKLOADS:
        med_a = statistics.median(samples[(idx, "anws")])
        med_r = statistics.median(samples[(idx, ref)])
        ia, ir = irs[(idx, "anws")], irs[(idx, ref)]
        ias = "%.0f" % ia if ia is not None else "-"
        irs_s = "%.0f" % ir if ir is not None else "-"
        print("| %s | %s | %.2f | %.2f | %.2fx | %s | %s | %s |" % (
            name, unit, med_a, med_r, med_r / med_a, ias, irs_s, ref))
    if ir_skipped:
        print("\nIr: skipped some/all columns (valgrind/callgrind unavailable or failed)")
    else:
        print("\nIr: Callgrind Ir per operation inside the measured helper "
              "(parse: one 64-frame block divided by 64).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
