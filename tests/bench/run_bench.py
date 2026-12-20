#!/usr/bin/env python3
"""Alternating benchmark driver for uWebSockets, anwebsocket native and baseline.

Each binary prints `entry <idx> iters <n> ns <elapsed>` lines.  The driver runs
the three binaries in alternating order, pinned to core 0 with taskset when
available, for REPEATS x ROUNDS samples per workload, and reports median/min.
"""
import json
import os
import statistics
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# idx, name, bytes per unit, unit kind (bytes -> MB/s, frames -> ns/frame)
WORKLOADS = [
    (0, "mask_unmask_1k", 1024, "bytes"),
    (1, "mask_unmask_64k", 65536, "bytes"),
    (2, "frame_parse_small", 0, "frames"),
    (3, "text_utf8_1k", 1024, "bytes"),
    (4, "text_utf8_64k", 65536, "bytes"),
    (5, "echo_roundtrip_1k", 1024, "bytes"),
    (6, "echo_roundtrip_64k", 65536, "bytes"),
    (7, "fragment_reassembly_64k", 65536, "bytes"),
    (8, "permessage_deflate_4k", 4096, "bytes"),
]

TOOLS = [
    ("uws", "BENCH_UWS", ["build", "bench_uws"]),
    ("anwebsocket_native", "BENCH_ANWS", ["build", "bench_anwebsocket"]),
    ("anwebsocket_baseline", "BENCH_ANWS_BASELINE", ["build", "bench_anwebsocket_baseline"]),
]


def run_one(cmd, pin):
    full = (["taskset", "-c", "0"] if pin else []) + [cmd]
    p = subprocess.run(full, capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit("bench failed %s: %s" % (cmd, p.stderr[:400]))
    res = {}
    for line in p.stdout.splitlines():
        parts = line.split()
        if len(parts) == 6 and parts[0] == "entry":
            idx = int(parts[1])
            iters = int(parts[3])
            ns = int(parts[5])
            res[idx] = (iters, ns)
    return res


def main():
    rounds = int(os.environ.get("ROUNDS", "15"))
    repeats = int(os.environ.get("REPEATS", "3"))
    pin = os.environ.get("NO_TASKSET", "") == "" and \
        subprocess.run(["which", "taskset"], capture_output=True).returncode == 0
    tools = {}
    for name, env, rel in TOOLS:
        path = os.environ.get(env, os.path.join(ROOT, *rel))
        if not os.path.exists(path):
            raise SystemExit("missing benchmark binary %s (run `make build-bench`)" % path)
        tools[name] = path
    names = [t[0] for t in TOOLS]
    samples = {k: {idx: [] for idx, _, _, _ in WORKLOADS} for k in names}
    for rep in range(repeats):
        for r in range(rounds):
            seq = names if (r + rep) % 2 == 0 else list(reversed(names))
            for name in seq:
                out = run_one(tools[name], pin)
                for idx, _, _, _ in WORKLOADS:
                    if idx not in out:
                        raise SystemExit("%s did not report entry %d" % (name, idx))
                    iters, ns = out[idx]
                    samples[name][idx].append(ns / float(iters))
    result = {
        "rounds": rounds,
        "repeats": repeats,
        "samples_per_tool_workload": rounds * repeats,
        "pinned_core": 0 if pin else None,
        "workloads": [],
    }
    for idx, wname, nbytes, kind in WORKLOADS:
        row = {"idx": idx, "name": wname, "bytes": nbytes, "kind": kind}
        for name in names:
            vals = samples[name][idx]
            row[name] = {
                "median_ns": statistics.median(vals),
                "min_ns": min(vals),
                "max_ns": max(vals),
                "samples": len(vals),
            }
        result["workloads"].append(row)
    print(json.dumps(result, indent=2))
    print()
    print("Runs: %d x %d alternating rounds = %d samples per tool/workload "
          "(median / min; taskset -c 0=%s)" % (rounds, repeats, rounds * repeats, pin))
    print("Compile flags: uws = clang++ -O3 -march=native -std=c++17 (vendored "
          "WebSocketProtocol.h + zlib); anwebsocket_native = clang -O3 -march=native; "
          "anwebsocket_baseline = clang -O3 (no -march)")
    print()
    print("| workload | unit | uWS median/min | anwebsocket native median/min | "
          "anwebsocket baseline median/min | native MB/s or ns/frame | native / uWS |")
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: |")
    for idx, wname, nbytes, kind in WORKLOADS:
        row = result["workloads"][idx]
        u = row["uws"]["median_ns"]
        a = row["anwebsocket_native"]["median_ns"]
        b = row["anwebsocket_baseline"]["median_ns"]

        def fmt(name):
            return "%.3f / %.3f" % (row[name]["median_ns"], row[name]["min_ns"])

        if kind == "bytes":
            unit = "ns/KiB-ish op"
            perf = "%.1f MB/s" % (nbytes / a * 1000.0 if a > 0 else 0.0)
            ratio = (u / a) if a > 0 else 0.0
        else:
            unit = "ns/frame"
            perf = "%.2f ns/frame" % a
            ratio = (u / a) if a > 0 else 0.0
        print("| %s | %s | %s | %s | %s | %s | %.2fx |" % (
            wname, unit, fmt("uws"), fmt("anwebsocket_native"),
            fmt("anwebsocket_baseline"), perf, ratio))
    print()
    print("Ratio native / uWS is throughput ratio: uWS median ns / anwebsocket "
          "native median ns (larger means anwebsocket is faster).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
