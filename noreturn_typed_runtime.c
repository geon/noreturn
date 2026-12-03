/* noreturn_typed_runtime.c: the runtime of the typed back end (noreturn_typed.py).
 *
 * Every value has the C type of its class, so there are no tagged values here:
 * only what generated code calls. Arrays are generated per element class from
 * NR_ARRAY; error messages match the old runtime's, so a program fails the same
 * way on both back ends. */
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Every helper: a program that never calls one is no warning. */
#define NR_FN static __attribute__((unused))

NR_FN void nr_fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fflush(stdout);
    fprintf(stderr, "noreturn runtime error: ");
    vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n");
    va_end(ap);
    exit(1);
}

NR_FN void *nr_alloc(size_t n) {
    void *p = malloc(n);
    if (!p) nr_fail("out of memory");
    return p;
}

/* ---- Int ---- */

NR_FN inline int64_t nr_div(int64_t a, int64_t b) {
    if (b == 0) nr_fail("/: division by zero");
    return a / b;
}
NR_FN inline int64_t nr_mod(int64_t a, int64_t b) {
    if (b == 0) nr_fail("%%: division by zero");
    return a % b;
}

/* ---- Range ---- */

typedef struct { int64_t from, until, step; } NrRange;

/* How many Ints a Range has. */
NR_FN inline long nr_range_len(NrRange r) {
    if (r.step == 1) return r.until > r.from ? (long)(r.until - r.from) : 0;
    if (r.step > 0) return r.until > r.from ? (long)((r.until - r.from + r.step - 1) / r.step) : 0;
    if (r.step < 0) return r.from > r.until ? (long)((r.from - r.until - r.step - 1) / -r.step) : 0;
    nr_fail("for: a Range's step cannot be 0");
    return 0;
}

/* ---- arrays ----
 * An array value is a pointer to a counted buffer; NULL is the empty array.
 * Copies share the buffer, and a change copies it first if it is shared.
 * Elements that hold buffers themselves (arrays, records with arrays) are
 * retained when stored or copied and released when dropped: NR_ARRAY_OF names
 * the element class's _retain and _release, NR_ARRAY uses neither. */

NR_FN inline void nr_check_index(int64_t i, long len, const char *name) {
    if (i < 0 || i >= len) nr_fail("%s: index %lld out of bounds (length %ld)", name, (long long)i, len);
}

/* A Byte being stored: an Int from 0 to 255. */
NR_FN inline uint8_t nr_byte(int64_t v, const char *name) {
    if (v < 0 || v > 255) nr_fail("%s: %lld is not a Byte (0 to 255)", name, (long long)v);
    return (uint8_t)v;
}

#define NR_NOP(v) ((void)0)
#define NR_ARRAY(A, T) NR_ARRAY_OF(A, T, NR_NOP, NR_NOP)

#define NR_ARRAY_OF(A, T, RETAIN, RELEASE)                                          \
    typedef struct A { long rc, len, cap; T data[]; } A;                            \
    NR_FN inline long A##_len(const A *a) { return a ? a->len : 0; }               \
    NR_FN inline void A##_retain(A *a) { if (a) a->rc++; }                         \
    NR_FN inline void A##_release(A *a) {                                          \
        if (!a || --a->rc) return;                                                  \
        for (long k = 0; k < a->len; k++) RELEASE(a->data[k]);                      \
        free(a);                                                                    \
    }                                                                               \
    NR_FN inline void A##_assign(A **p, A *v) { A##_retain(v); A##_release(*p); *p = v; } \
    /* Room for cap elements, in a buffer only *p holds. A buffer only *p held   \
     * moves its elements; a shared one is copied, and its elements retained. */  \
    NR_FN void A##_reserve(A **p, long cap) {                                      \
        A *a = *p;                                                                  \
        long len = A##_len(a);                                                      \
        if (a && a->rc == 1 && a->cap >= cap) return;                               \
        if (a && a->cap > cap) cap = a->cap;                                        \
        A *c = nr_alloc(sizeof(A) + (size_t)cap * sizeof(T));                       \
        c->rc = 1; c->len = len; c->cap = cap;                                      \
        if (len) memcpy(c->data, a->data, (size_t)len * sizeof(T));                 \
        if (a && a->rc == 1) {                                                      \
            free(a);                                                                \
        } else if (a) {                                                             \
            for (long k = 0; k < len; k++) RETAIN(c->data[k]);                      \
            a->rc--;                                                                \
        }                                                                           \
        *p = c;                                                                     \
    }                                                                               \
    NR_FN inline void A##_unique(A **p) { if (*p && (*p)->rc > 1) A##_reserve(p, (*p)->cap); } \
    /* An element, borrowed. */                                                     \
    NR_FN inline T A##_at(const A *a, int64_t i) {                                 \
        nr_check_index(i, A##_len(a), "path");                                      \
        return a->data[i];                                                          \
    }                                                                               \
    /* The place of an element, in a buffer only *p holds. */                       \
    NR_FN inline T *A##_ref(A **p, int64_t i) {                                    \
        nr_check_index(i, A##_len(*p), "path");                                     \
        A##_unique(p);                                                              \
        return &(*p)->data[i];                                                      \
    }                                                                               \
    NR_FN inline void A##_push(A **p, T v) {                                       \
        RETAIN(v);                                                                  \
        A *a = *p;                                                                  \
        if (!a || a->rc > 1 || a->len == a->cap) {                                  \
            long len = A##_len(a);                                                  \
            A##_reserve(p, len < 4 ? 8 : len * 2);                                  \
            a = *p;                                                                 \
        }                                                                           \
        a->data[a->len++] = v;                                                      \
    }                                                                               \
    NR_FN inline void A##_pop(A **p, const char *cls) {                            \
        if (A##_len(*p) == 0) nr_fail("pop: %s is empty", cls);                     \
        A##_unique(p);                                                              \
        (*p)->len--;                                                                \
        RELEASE((*p)->data[(*p)->len]);                                             \
    }                                                                               \
    NR_FN inline void A##_put(A **p, int64_t i, T v) {                             \
        nr_check_index(i, A##_len(*p), "put");                                      \
        RETAIN(v);                                                                  \
        A##_unique(p);                                                              \
        RELEASE((*p)->data[i]);                                                     \
        (*p)->data[i] = v;                                                          \
    }                                                                               \
    NR_FN inline void A##_swap(A **p, int64_t i, int64_t j) {                      \
        nr_check_index(i, A##_len(*p), "swap");                                     \
        nr_check_index(j, A##_len(*p), "swap");                                     \
        A##_unique(p);                                                              \
        T t = (*p)->data[i]; (*p)->data[i] = (*p)->data[j]; (*p)->data[j] = t;      \
    }

/* ---- String: an Array of Byte ----
 * With append doing what the prelude's formats do for Strings, Ints, Floats
 * and Bools, and console printing a line. */

NR_ARRAY(NrString, uint8_t)

NR_FN void nr_str_append(NrString **s, const char *bytes, long n) {
    long len = NrString_len(*s);
    if (!n) return;
    if (!*s || (*s)->rc > 1 || len + n > (*s)->cap) NrString_reserve(s, len + n > 2 * len ? len + n : 2 * len);
    memcpy((*s)->data + len, bytes, (size_t)n);
    (*s)->len = len + n;
}
NR_FN void nr_str_append_str(NrString **s, NrString *t) {
    NrString_retain(t); /* t may be *s itself */
    nr_str_append(s, t ? (const char *)t->data : "", NrString_len(t));
    NrString_release(t);
}
NR_FN void nr_str_append_int(NrString **s, int64_t n) {
    char buf[24];
    int k = snprintf(buf, sizeof buf, "%lld", (long long)n);
    nr_str_append(s, buf, k);
}
/* The shortest text that reads back as the same Float, with a .0 on a whole
 * number: what the old runtime's appendFloat writes. */
NR_FN void nr_str_append_float(NrString **s, double d) {
    char buf[40];
    if (isnan(d)) { nr_str_append(s, "nan", 3); return; }
    if (isinf(d)) { if (d < 0) nr_str_append(s, "-inf", 4); else nr_str_append(s, "inf", 3); return; }
    int n = 0;
    for (int digits = 1; digits <= 17; digits++) {
        n = snprintf(buf, sizeof buf, "%.*g", digits, d);
        if (strtod(buf, NULL) == d) break;
    }
    if (!strpbrk(buf, ".e")) { buf[n++] = '.'; buf[n++] = '0'; buf[n] = 0; }
    nr_str_append(s, buf, n);
}
NR_FN void nr_str_append_bool(NrString **s, uint8_t b) {
    if (b) nr_str_append(s, "true", 4); else nr_str_append(s, "false", 5);
}

/* `x readFloat text`: x becomes the Float text spells, the whole of it.
 * Unchanged if text isn't one. */
NR_FN void nr_read_float(double *x, NrString *t) {
    char buf[64];
    long n = NrString_len(t);
    if (n == 0 || n >= (long)sizeof buf) return;
    memcpy(buf, t->data, (size_t)n);
    buf[n] = 0;
    if (buf[0] == ' ' || buf[0] == '\t' || buf[0] == '\r' || buf[0] == '\n' || buf[0] == '+') return;
    char *end;
    double v = strtod(buf, &end);
    if (*end == 0) *x = v;
}

/* A literal: made where it is first used and held there forever, so every copy
 * shares it and a change copies it. "" is the empty array. */
#define NR_LIT(text, n) ({ static NrString *nr_lit; if (!nr_lit) nr_str_append(&nr_lit, text, n); nr_lit; })

/* ---- Object ----
 * A box: a counted header with the value's class, followed by the value. NULL
 * is nil, of class 0, Nil. Copies share a box; changing a value inside one
 * copies the box first. What depends on the classes a program boxes is
 * generated with it: nr_class_name, nr_Object_release, nr_Object_unique, and
 * per class nr_box_<class> and nr_unbox_<class>. */

typedef struct NrBox { long rc; int cls; } NrBox;
#define NR_PAYLOAD(b) ((void *)((b) + 1))

static const char *nr_class_name(int cls);
static void nr_Object_release(NrBox *b);
static void nr_Object_unique(NrBox **p);

NR_FN inline int nr_class_of(const NrBox *b) { return b ? b->cls : 0; }
NR_FN inline void nr_Object_retain(NrBox *b) { if (b) b->rc++; }
NR_FN inline void nr_Object_assign(NrBox **p, NrBox *v) { nr_Object_retain(v); nr_Object_release(*p); *p = v; }
NR_FN NrBox *nr_box_new(int cls, size_t size) {
    NrBox *b = nr_alloc(sizeof(NrBox) + size);
    b->rc = 1;
    b->cls = cls;
    return b;
}
/* p := v: a value keeps its class, so v must be of the class p holds. */
NR_FN void nr_Object_set(NrBox **p, NrBox *v) {
    if (nr_class_of(*p) != nr_class_of(v))
        nr_fail(":=: this is %s, cannot hold %s", nr_class_name(nr_class_of(*p)), nr_class_name(nr_class_of(v)));
    nr_Object_assign(p, v);
}
/* let name v: the same, except that a place still nil takes any class. */
NR_FN void nr_Object_let(NrBox **p, NrBox *v, const char *name) {
    if (*p && nr_class_of(*p) != nr_class_of(v))
        nr_fail("let %s: it holds %s, cannot hold %s", name, nr_class_name(nr_class_of(*p)),
                nr_class_name(nr_class_of(v)));
    nr_Object_assign(p, v);
}

/* send console text, until stage 5. */
NR_FN void nr_console_print(NrString *s) {
    if (s) fwrite(s->data, 1, (size_t)s->len, stdout);
    fputc('\n', stdout);
    fflush(stdout);
}
NR_FN void nr_console_print_text(const char *text, long n) {
    fwrite(text, 1, (size_t)n, stdout);
    fputc('\n', stdout);
    fflush(stdout);
}
