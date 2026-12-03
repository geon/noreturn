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
TYPED="sieve permute queens towers bounce nbody floats math pipelines format generics quicksort headers actors tasks mailboxes records modules files"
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
# The typed back end's own tests: edge cases no example reaches yet. Each runs on
# both back ends, which must agree with its .expected, errors included.
out=$(mktemp -d)
for src in tests/typed/*.noreturn; do
    name=$(basename "$src" .noreturn)
    for flag in "" --typed; do
        python3 noreturnc.py "$src" $flag -o "$out/$name.c"
        cc -O2 -std=gnu11 -Wall -Werror -o "$out/$name" "$out/$name.c" -lm
        if "$out/$name" 2>&1 | diff -u "tests/typed/$name.expected" -; then
            echo "ok   $src${flag:+ (typed)}"
        else
            echo "FAIL $src${flag:+ (typed)}"; fail=1
        fi
    done
done
rm -rf "$out"
python3 noreturnc.py examples/chat.noreturn
cc -O2 -std=gnu11 -Wall -Werror -o examples/chat examples/chat.c -lm
python3 examples/chat_test.py || fail=1
python3 noreturnc.py examples/chat.noreturn --typed -o examples/chat_typed.c
cc -O2 -std=gnu11 -Wall -Werror -o examples/chat_typed examples/chat_typed.c -lm
if out=$(python3 examples/chat_test.py examples/chat_typed); then echo "$out (typed)"; else fail=1; fi
for server in http http_test; do
    python3 noreturnc.py examples/$server.noreturn
    cc -O2 -std=gnu11 -Wall -Werror -o examples/$server examples/$server.c -lm
    python3 noreturnc.py examples/$server.noreturn --typed -o examples/${server}_typed.c
    cc -O2 -std=gnu11 -Wall -Werror -o examples/${server}_typed examples/${server}_typed.c -lm
done
python3 examples/http_test.py > /dev/null && echo "ok   examples/http.noreturn (std/http; the web chat)" || fail=1
python3 examples/http_test.py examples/http_test_typed examples/http_typed > /dev/null \
    && echo "ok   examples/http.noreturn (std/http; the web chat) (typed)" || fail=1
exit $fail
