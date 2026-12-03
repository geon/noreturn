/* The headers benchmark, written directly in C, as a baseline for
 * examples/headers.noreturn. Same structure: every line and every piece cut
 * from it is a copy of its own, as noreturn's Strings are. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <ctype.h>
typedef struct { char *p; long n; } S;
static int sp(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }
int main(void) {
    long cap = 1 << 23, len = 0; char *text = malloc(cap);
    for (long k = 0; k < 100000; k++) len += sprintf(text + len, "  Content-Length: %ld  \r\n", k);
    int64_t total = 0;
    for (int r = 0; r < 5; r++) {
        long nl = 0, lcap = 1024; S *lines = malloc(lcap * sizeof *lines);
        long start = 0;
        for (;;) {
            char *at = memchr(text + start, '\n', len - start);
            long end = at ? at - text : len;
            if (nl == lcap) lines = realloc(lines, (lcap *= 2) * sizeof *lines);
            lines[nl].n = end - start; lines[nl].p = malloc(end - start + 1);
            memcpy(lines[nl].p, text + start, end - start); nl++;
            if (!at) break;
            start = end + 1;
        }
        for (long i = 0; i < nl; i++) {
            char *l = lines[i].p; long n = lines[i].n;
            char *c = memchr(l, ':', n);
            if (c && c > l) {
                long colon = c - l;
                char *name = malloc(colon + 1); memcpy(name, l, colon);
                for (long k = 0; k < colon; k++) name[k] = tolower((unsigned char)name[k]);
                long a = 0, b = colon; while (a < b && sp(name[a])) a++; while (b > a && sp(name[b-1])) b--;
                long vn = n - colon - 1; char *v = malloc(vn + 1); memcpy(v, l + colon + 1, vn);
                long va = 0, vb = vn; while (va < vb && sp(v[va])) va++; while (vb > va && sp(v[vb-1])) vb--;
                v[vb] = 0;
                total += strtoll(v + va, NULL, 10) + (b - a);
                free(name); free(v);
            }
            free(l);
        }
        free(lines);
    }
    printf("%lld\n", (long long)total);
    return 0;
}
