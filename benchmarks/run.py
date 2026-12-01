#!/usr/bin/env python3
"""Runs each benchmark in noreturn and as its C baseline, and compares them.

Usage:
    benchmarks/run.py [name ...] [--runs N]

A benchmark is examples/<name>.noreturn, with a C baseline of the same
structure in benchmarks/<name>.c. Both print one line, which must match.
Each program runs N times (default 5); the table shows the fastest run.
"""
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BENCHMARKS = ["sieve", "permute", "queens", "towers", "bounce", "nbody"]
# -ffp-contract=off: no fused multiply-adds, so Float results match exactly.
CFLAGS = ["-O2", "-std=gnu11", "-ffp-contract=off"]


def build(out_dir, name):
    c_exe = os.path.join(out_dir, f"{name}_c")
    nr_c = os.path.join(out_dir, f"{name}_nr.c")
    nr_exe = os.path.join(out_dir, f"{name}_nr")
    subprocess.run(["cc", *CFLAGS, "-o", c_exe, os.path.join(HERE, f"{name}.c"), "-lm"], check=True)
    subprocess.run([sys.executable, os.path.join(ROOT, "noreturnc.py"),
                    os.path.join(ROOT, "examples", f"{name}.noreturn"), "-o", nr_c], check=True)
    subprocess.run(["cc", *CFLAGS, "-o", nr_exe, nr_c, "-lm"], check=True)
    return c_exe, nr_exe


def fastest(exe, runs):
    best, output = None, None
    for _ in range(runs):
        start = time.perf_counter()
        result = subprocess.run([exe], capture_output=True, text=True, check=True)
        elapsed = time.perf_counter() - start
        best = elapsed if best is None else min(best, elapsed)
        output = result.stdout.strip()
    return best, output


def main(argv):
    runs = 5
    if "--runs" in argv:
        k = argv.index("--runs")
        runs = int(argv[k + 1])
        del argv[k:k + 2]
    names = argv[1:] or BENCHMARKS
    print(f"{'benchmark':<10} {'C ms':>8} {'noreturn ms':>12} {'ratio':>7}")
    ok = True
    with tempfile.TemporaryDirectory() as out_dir:
        for name in names:
            c_exe, nr_exe = build(out_dir, name)
            c_time, c_out = fastest(c_exe, runs)
            nr_time, nr_out = fastest(nr_exe, runs)
            note = ""
            if c_out != nr_out:
                ok = False
                note = f"  MISMATCH: C says {c_out!r}, noreturn says {nr_out!r}"
            print(f"{name:<10} {c_time * 1000:>8.1f} {nr_time * 1000:>12.1f} {nr_time / c_time:>6.1f}x{note}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
