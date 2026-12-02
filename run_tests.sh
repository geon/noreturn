#!/bin/sh
# Compiles every examples/*.noreturn that has an .expected file, runs it, and compares.
set -e
cd "$(dirname "$0")"
fail=0
for expected in examples/*.expected; do
    base="${expected%.expected}"
    src="$base.noreturn"
    python3 noreturnc.py "$src"
    cc -O2 -std=gnu11 -Wall -Werror -o "$base" "$base.c" -lm
    if "./$base" | diff -u "$base.expected" -; then
        echo "ok   $src"
    else
        echo "FAIL $src"; fail=1
    fi
done
# The programs the typed back end (noreturnc.py --typed) compiles so far: same expected output.
TYPED="sieve permute queens towers bounce nbody"
for name in $TYPED; do
    base="examples/$name"
    python3 noreturnc.py "$base.noreturn" --typed -o "${base}_typed.c"
    cc -O2 -std=gnu11 -Wall -Werror -o "${base}_typed" "${base}_typed.c" -lm
    if "./${base}_typed" | diff -u "$base.expected" -; then
        echo "ok   $base.noreturn (typed)"
    else
        echo "FAIL $base.noreturn (typed)"; fail=1
    fi
done
python3 noreturnc.py examples/chat.noreturn
cc -O2 -std=gnu11 -Wall -Werror -o examples/chat examples/chat.c -lm
python3 examples/chat_test.py || fail=1
for server in http http_test; do
    python3 noreturnc.py examples/$server.noreturn
    cc -O2 -std=gnu11 -Wall -Werror -o examples/$server examples/$server.c -lm
done
python3 examples/http_test.py > /dev/null && echo "ok   examples/http.noreturn (std/http; the web chat)" || fail=1
exit $fail
