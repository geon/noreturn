#!/usr/bin/env python3
"""Runs each benchmark in noreturn and as its C baseline, and compares them.

Usage:
    benchmarks/run.py [name ...] [--runs N] [--typed]

A benchmark is examples/<name>.noreturn, with a C baseline of the same
structure in benchmarks/<name>.c. Both print one line, which must match.
Each program runs N times (default 5); the table shows the fastest run.
--typed adds a column for the typed back end (noreturnc.py --typed), for the
benchmarks it compiles so far.
"""
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BENCHMARKS = ["sieve", "permute", "queens", "towers", "bounce", "nbody", "headers"]
# -ffp-contract=off: no fused multiply-adds, so Float results match exactly.
CFLAGS = ["-O2", "-std=gnu11", "-ffp-contract=off"]


def build_c(out_dir, name):
    c_exe = os.path.join(out_dir, f"{name}_c")
    subprocess.run(["cc", *CFLAGS, "-o", c_exe, os.path.join(HERE, f"{name}.c"), "-lm"], check=True)
    return c_exe


def build_nr(out_dir, name, typed=False):
    """The noreturn program, by the old back end or the typed one; None if the
    typed one does not compile it yet."""
    suffix = "_typed" if typed else "_nr"
    nr_c = os.path.join(out_dir, f"{name}{suffix}.c")
    nr_exe = os.path.join(out_dir, f"{name}{suffix}")
    result = subprocess.run([sys.executable, os.path.join(ROOT, "noreturnc.py"),
                             os.path.join(ROOT, "examples", f"{name}.noreturn"), "-o", nr_c]
                            + (["--typed"] if typed else []),
                            capture_output=typed, text=True)
    if typed and result.returncode:
        return None
    result.check_returncode()
    subprocess.run(["cc", *CFLAGS, "-o", nr_exe, nr_c, "-lm"], check=True)
    return nr_exe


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
    typed = "--typed" in argv
    if typed:
        argv.remove("--typed")
    names = argv[1:] or BENCHMARKS
    header = f"{'benchmark':<10} {'C ms':>8} {'noreturn ms':>12} {'ratio':>7}"
    if typed:
        header += f" {'typed ms':>9} {'ratio':>7}"
    print(header)
    ok = True
    with tempfile.TemporaryDirectory() as out_dir:
        for name in names:
            c_time, c_out = fastest(build_c(out_dir, name), runs)
            nr_time, nr_out = fastest(build_nr(out_dir, name), runs)
            row = f"{name:<10} {c_time * 1000:>8.1f} {nr_time * 1000:>12.1f} {nr_time / c_time:>6.1f}x"
            notes = []
            if c_out != nr_out:
                ok = False
                notes.append(f"MISMATCH: C says {c_out!r}, noreturn says {nr_out!r}")
            if typed:
                typed_exe = build_nr(out_dir, name, typed=True)
                if typed_exe is None:
                    row += f" {'-':>9} {'':>7}"
                else:
                    t_time, t_out = fastest(typed_exe, runs)
                    row += f" {t_time * 1000:>9.1f} {t_time / c_time:>6.1f}x"
                    if c_out != t_out:
                        ok = False
                        notes.append(f"MISMATCH: C says {c_out!r}, typed says {t_out!r}")
            print(row + "".join("  " + n for n in notes))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
