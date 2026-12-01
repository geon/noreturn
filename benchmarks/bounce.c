/* The Bounce benchmark from Are We Fast Yet, written directly in C, as a baseline
 * for examples/bounce.noreturn. Each run bounces 100 balls 50 times: 1331 bounces. */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct { int x, y, xVel, yVel; } Ball;

static int nextRandom(int *seed) { *seed = ((*seed * 1309) + 13849) & 65535; return *seed; }

static bool bounce(Ball *b) {
    int xLimit = 500, yLimit = 500;
    bool bounced = false;
    b->x += b->xVel;
    b->y += b->yVel;
    if (b->x > xLimit) { b->x = xLimit; b->xVel = 0 - abs(b->xVel); bounced = true; }
    if (b->x < 0) { b->x = 0; b->xVel = abs(b->xVel); bounced = true; }
    if (b->y > yLimit) { b->y = yLimit; b->yVel = 0 - abs(b->yVel); bounced = true; }
    if (b->y < 0) { b->y = 0; b->yVel = abs(b->yVel); bounced = true; }
    return bounced;
}

int main(void) {
    int iterations = 1000;
    bool allCorrect = true;
    for (int run = 0; run < iterations; run++) {
        int seed = 74755, bounces = 0;
        Ball *balls = malloc(100 * sizeof *balls);
        for (int i = 0; i < 100; i++) {
            balls[i].x = nextRandom(&seed) % 500;
            balls[i].y = nextRandom(&seed) % 500;
            balls[i].xVel = (nextRandom(&seed) % 300) - 150;
            balls[i].yVel = (nextRandom(&seed) % 300) - 150;
        }
        for (int i = 0; i < 50; i++)
            for (int k = 0; k < 100; k++)
                if (bounce(&balls[k])) bounces++;
        if (bounces != 1331) allCorrect = false;
        free(balls);
    }
    printf("Bounce: %d runs, all bounced 1331 times: %s\n", iterations, allCorrect ? "true" : "false");
    return 0;
}
