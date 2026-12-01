/* The NBody benchmark from Are We Fast Yet, written directly in C, as a baseline
 * for examples/nbody.noreturn. Simulates the Sun and the four gas giants for
 * 250000 steps and prints the energy, which the original verifies as
 * -0.1690859889909308. Compile with -ffp-contract=off: the original computes
 * each operation separately, and so does the noreturn version. */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#define PI 3.141592653589793
#define SOLAR_MASS (4 * PI * PI)
#define DAYS_PER_YEAR 365.24

typedef struct { double x, y, z, vx, vy, vz, mass; } Body;

static Body body(double x, double y, double z, double vx, double vy, double vz, double mass) {
    Body b = {x, y, z, vx * DAYS_PER_YEAR, vy * DAYS_PER_YEAR, vz * DAYS_PER_YEAR, mass * SOLAR_MASS};
    return b;
}

static void advance(Body *bodies, int n, double dt) {
    for (int i = 0; i < n; i++) {
        Body *ib = &bodies[i];
        for (int j = i + 1; j < n; j++) {
            Body *jb = &bodies[j];
            double dx = ib->x - jb->x, dy = ib->y - jb->y, dz = ib->z - jb->z;
            double dSquared = dx * dx + dy * dy + dz * dz;
            double distance = sqrt(dSquared);
            double mag = dt / (dSquared * distance);
            ib->vx = ib->vx - (dx * jb->mass * mag);
            ib->vy = ib->vy - (dy * jb->mass * mag);
            ib->vz = ib->vz - (dz * jb->mass * mag);
            jb->vx = jb->vx + (dx * ib->mass * mag);
            jb->vy = jb->vy + (dy * ib->mass * mag);
            jb->vz = jb->vz + (dz * ib->mass * mag);
        }
    }
    for (int i = 0; i < n; i++) {
        bodies[i].x = bodies[i].x + (dt * bodies[i].vx);
        bodies[i].y = bodies[i].y + (dt * bodies[i].vy);
        bodies[i].z = bodies[i].z + (dt * bodies[i].vz);
    }
}

static double energy(Body *bodies, int n) {
    double e = 0.0;
    for (int i = 0; i < n; i++) {
        Body *ib = &bodies[i];
        e += 0.5 * ib->mass * (ib->vx * ib->vx + ib->vy * ib->vy + ib->vz * ib->vz);
        for (int j = i + 1; j < n; j++) {
            Body *jb = &bodies[j];
            double dx = ib->x - jb->x, dy = ib->y - jb->y, dz = ib->z - jb->z;
            double distance = sqrt(dx * dx + dy * dy + dz * dz);
            e -= (ib->mass * jb->mass) / distance;
        }
    }
    return e;
}

/* The shortest digits that read back as d, as noreturn writes a Float. */
static void print_float(double d) {
    char buf[40];
    for (int digits = 1; digits <= 17; digits++) {
        snprintf(buf, sizeof buf, "%.*g", digits, d);
        if (strtod(buf, NULL) == d) break;
    }
    fputs(buf, stdout);
}

int main(void) {
    Body bodies[5] = {
        body(0, 0, 0, 0, 0, 0, 1),
        body(4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01,
             1.66007664274403694e-03, 7.69901118419740425e-03, -6.90460016972063023e-05, 9.54791938424326609e-04),
        body(8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01,
             -2.76742510726862411e-03, 4.99852801234917238e-03, 2.30417297573763929e-05, 2.85885980666130812e-04),
        body(1.28943695621391310e+01, -1.51111514016986312e+01, -2.23307578892655734e-01,
             2.96460137564761618e-03, 2.37847173959480950e-03, -2.96589568540237556e-05, 4.36624404335156298e-05),
        body(1.53796971148509165e+01, -2.59193146099879641e+01, 1.79258772950371181e-01,
             2.68067772490389322e-03, 1.62824170038242295e-03, -9.51592254519715870e-05, 5.15138902046611451e-05),
    };
    double px = 0.0, py = 0.0, pz = 0.0;
    for (int i = 0; i < 5; i++) {
        px += bodies[i].vx * bodies[i].mass;
        py += bodies[i].vy * bodies[i].mass;
        pz += bodies[i].vz * bodies[i].mass;
    }
    bodies[0].vx = 0.0 - (px / SOLAR_MASS);
    bodies[0].vy = 0.0 - (py / SOLAR_MASS);
    bodies[0].vz = 0.0 - (pz / SOLAR_MASS);
    int steps = 250000;
    for (int i = 0; i < steps; i++) advance(bodies, 5, 0.01);
    printf("NBody: %d steps, energy ", steps);
    print_float(energy(bodies, 5));
    printf("\n");
    return 0;
}
