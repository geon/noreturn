#!/bin/sh
# Compiles every examples/*.noreturn that has an .expected file, runs it, and
# compares; then the tests in tests/, errors included; then Chat and HTTP.
set -e
cd "$(dirname "$0")"
fail=0
for expected in examples/*.expected; do
    base="${expected%.expected}"
    src="$base.noreturn"
    python3 noreturnc.py "$src"
    cc -O2 -std=gnu11 -Wall -Werror -fwrapv -pthread -o "$base" "$base.c" -lm
    if "./$base" | diff -u "$base.expected" -; then
        echo "ok   $src"
    else
        echo "FAIL $src"; fail=1
    fi
done
# Edge cases no example reaches. A test may end with a run-time error, written
# to stderr, which is compared too.
out=$(mktemp -d)
for src in tests/*.noreturn; do
    name=$(basename "$src" .noreturn)
    python3 noreturnc.py "$src" -o "$out/$name.c"
    cc -O2 -std=gnu11 -Wall -Werror -fwrapv -pthread -o "$out/$name" "$out/$name.c" -lm
    if "$out/$name" 2>&1 | diff -u "tests/$name.expected" -; then
        echo "ok   $src"
    else
        echo "FAIL $src"; fail=1
    fi
done
rm -rf "$out"
python3 noreturnc.py examples/chat.noreturn
cc -O2 -std=gnu11 -Wall -Werror -fwrapv -pthread -o examples/chat examples/chat.c -lm
python3 examples/chat_test.py || fail=1
for server in http http_test; do
    python3 noreturnc.py examples/$server.noreturn
    cc -O2 -std=gnu11 -Wall -Werror -fwrapv -pthread -o examples/$server examples/$server.c -lm
done
python3 examples/http_test.py > /dev/null && echo "ok   examples/http.noreturn (std/http; the web chat)" || fail=1
exit $fail
