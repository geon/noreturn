/* The Queens benchmark from Are We Fast Yet, written directly in C, as a baseline
 * for examples/queens.noreturn. Each run solves eight queens 10 times. */
#include <stdbool.h>
#include <stdio.h>

typedef struct { bool freeRows[8], freeMaxs[16], freeMins[16]; int queenRows[8]; } Queens;

static bool getRowColumn(Queens *q, int r, int c) {
    return q->freeRows[r] && q->freeMaxs[c + r] && q->freeMins[c - r + 7];
}

static void setRowColumn(Queens *q, int r, int c, bool v) {
    q->freeRows[r] = v; q->freeMaxs[c + r] = v; q->freeMins[c - r + 7] = v;
}

static bool placeQueen(Queens *q, int c) {
    for (int r = 0; r < 8; r++) {
        if (getRowColumn(q, r, c)) {
            q->queenRows[r] = c;
            setRowColumn(q, r, c, false);
            if (c == 7) return true;
            if (placeQueen(q, c + 1)) return true;
            setRowColumn(q, r, c, true);
        }
    }
    return false;
}

static bool queens(void) {
    Queens q;
    for (int i = 0; i < 8; i++) { q.freeRows[i] = true; q.queenRows[i] = -1; }
    for (int i = 0; i < 16; i++) { q.freeMaxs[i] = true; q.freeMins[i] = true; }
    return placeQueen(&q, 0);
}

int main(void) {
    int iterations = 2000;
    bool allCorrect = true;
    for (int run = 0; run < iterations; run++)
        for (int i = 0; i < 10; i++)
            if (!queens()) allCorrect = false;
    printf("Queens: %d runs, all solved: %s\n", iterations, allCorrect ? "true" : "false");
    return 0;
}
