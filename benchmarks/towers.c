/* The Towers benchmark from Are We Fast Yet, written directly in C, as a baseline
 * for examples/towers.noreturn. Each run moves a tower of 14 disks: 8191 moves.
 * The original keeps each pile as a linked list of disks; here a pile is an
 * array used as a stack, as in the noreturn version. */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct { int *disks; int len, cap; } Pile;
typedef struct { Pile piles[3]; int moves; bool valid; } Towers;

static void pushDisk(Towers *t, int disk, int pile) {
    Pile *p = &t->piles[pile];
    if (p->len > 0 && disk >= p->disks[p->len - 1]) t->valid = false;
    if (p->len == p->cap) {
        p->cap = p->cap ? p->cap * 2 : 8;
        p->disks = realloc(p->disks, sizeof(int) * (size_t)p->cap);
    }
    p->disks[p->len++] = disk;
}

static int popDisk(Towers *t, int pile) {
    Pile *p = &t->piles[pile];
    if (p->len == 0) { t->valid = false; return 0; }
    return p->disks[--p->len];
}

static void moveTopDisk(Towers *t, int from, int to) {
    pushDisk(t, popDisk(t, from), to);
    t->moves++;
}

static void moveDisks(Towers *t, int disks, int from, int to) {
    if (disks == 1) {
        moveTopDisk(t, from, to);
    } else {
        int other = 3 - from - to;
        moveDisks(t, disks - 1, from, other);
        moveTopDisk(t, from, to);
        moveDisks(t, disks - 1, other, to);
    }
}

int main(void) {
    int iterations = 300;
    bool allCorrect = true;
    for (int run = 0; run < iterations; run++) {
        Towers t = {{{0}}, 0, true};
        for (int i = 13; i >= 0; i--) pushDisk(&t, i, 0);
        moveDisks(&t, 13, 0, 1);
        if (t.moves != 8191 || !t.valid) allCorrect = false;
        for (int p = 0; p < 3; p++) free(t.piles[p].disks);
    }
    printf("Towers: %d runs, all made 8191 valid moves: %s\n", iterations, allCorrect ? "true" : "false");
    return 0;
}
