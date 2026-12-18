#!/bin/sh
# Compiles every examples/*.noreturn that has an .expected file, runs it, and
# compares; then the tests in tests/, run-time errors included, and the
# programs in tests/errors/, which must not compile; then Chat, HTTP, the web
# Reversi and the language server.
# Reversi, which is interactive, is not run; tests/reversi_game plays its library.
# Everything is built into build/, at the source's path.
set -e
cd "$(dirname "$0")"
CFLAGS="-O2 -std=gnu11 -Wall -Werror -fwrapv -pthread"
fail=0
for expected in examples/*.expected; do
    base="${expected%.expected}"
    python3 noreturnc.py "$base.noreturn"
    cc $CFLAGS -o "build/$base" "build/$base.c" -lm
    args=""
    case "$base" in examples/mandelbrot*) args="build/$base.bmp" ;; esac  # the image they write
    if "./build/$base" $args | diff -u "$expected" -; then
        echo "ok   $base.noreturn"
    else
        echo "FAIL $base.noreturn"; fail=1
    fi
done
# Edge cases no example reaches. A test may end with a run-time error, written
# to stderr, which is compared too.
for src in tests/*.noreturn; do
    base="${src%.noreturn}"
    python3 noreturnc.py "$src"
    cc $CFLAGS -o "build/$base" "build/$base.c" -lm
    if "./build/$base" 2>&1 | diff -u "$base.expected" -; then
        echo "ok   $src"
    else
        echo "FAIL $src"; fail=1
    fi
done
# Programs that must not compile: the compiler's message is compared.
for src in tests/errors/*.noreturn; do
    base="${src%.noreturn}"
    if python3 noreturnc.py "$src" 2>&1 | diff -u "$base.expected" -; then
        echo "ok   $src"
    else
        echo "FAIL $src"; fail=1
    fi
done
for server in chat http http_test http_reversi; do
    python3 noreturnc.py examples/$server.noreturn
    cc $CFLAGS -o build/examples/$server build/examples/$server.c -lm
done
python3 examples/chat_test.py || fail=1
python3 examples/http_test.py > /dev/null && echo "ok   examples/http.noreturn (std/http; the web chat)" || fail=1
python3 examples/http_reversi_test.py > /dev/null && echo "ok   examples/http_reversi.noreturn (the web reversi)" || fail=1
python3 tests/lsp_test.py || fail=1
exit $fail
