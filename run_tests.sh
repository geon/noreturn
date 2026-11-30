#!/bin/sh
# Compiles every examples/*.noreturn, runs it, and compares with its .expected file.
set -e
cd "$(dirname "$0")"
fail=0
for src in examples/*.noreturn; do
    base="${src%.noreturn}"
    python3 noreturnc.py "$src"
    cc -O2 -std=gnu11 -Wall -Werror -o "$base" "$base.c"
    if "./$base" | diff -u "$base.expected" -; then
        echo "ok   $src"
    else
        echo "FAIL $src"; fail=1
    fi
done
exit $fail
