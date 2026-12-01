/* The Permute benchmark from Are We Fast Yet, written directly in C, as a baseline
 * for examples/permute.noreturn. Each run counts the calls that permute 6 elements. */
#include <stdio.h>

typedef struct { int count; int v[6]; } Permuter;

static void swap(Permuter *p, int i, int j) { int t = p->v[i]; p->v[i] = p->v[j]; p->v[j] = t; }

static void permute(Permuter *p, int n) {
    p->count++;
    if (n != 0) {
        int n1 = n - 1;
        permute(p, n1);
        for (int i = n1; i >= 0; i--) {
            swap(p, n1, i);
            permute(p, n1);
            swap(p, n1, i);
        }
    }
}

int main(void) {
    int iterations = 2000, allCorrect = 1;
    for (int run = 0; run < iterations; run++) {
        Permuter p = {0, {0}};
        permute(&p, 6);
        if (p.count != 8660) allCorrect = 0;
    }
    printf("Permute: %d runs, all counted 8660: %s\n", iterations, allCorrect ? "true" : "false");
    return 0;
}
