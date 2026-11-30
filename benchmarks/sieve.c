/* The Sieve benchmark from Are We Fast Yet, written directly in C, as a baseline
 * for examples/sieve.noreturn. Same structure: a fresh, filled array per run. */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

static int sieve(bool *flags, int size) {
    int primeCount = 0;
    for (int i = 2; i <= size; i++) {
        if (flags[i - 1]) {
            primeCount++;
            for (int k = i + i; k <= size; k += i) flags[k - 1] = false;
        }
    }
    return primeCount;
}

int main(void) {
    int iterations = 3000;
    bool allCorrect = true;
    for (int run = 0; run < iterations; run++) {
        bool *flags = malloc(5000 * sizeof *flags);
        for (int i = 0; i < 5000; i++) flags[i] = true;
        if (sieve(flags, 5000) != 669) allCorrect = false;
        free(flags);
    }
    printf("Sieve: %d runs, all found 669 primes: %s\n", iterations, allCorrect ? "true" : "false");
    return 0;
}
