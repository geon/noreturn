/* noreturn runtime. Inlined verbatim into every compiled program.
 *
 * Every value is a tagged Value. Heap values (Array, Console) are
 * reference counted and copy-on-write: copying a Value only bumps the
 * count, and the first mutation of a shared value clones it.
 *
 * Builtin methods take the receiver by pointer (it is the only thing
 * they may mutate) and arguments by value (they are immutable).
 */
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Programs use only some builtins. */
#pragma GCC diagnostic ignored "-Wunused-function"

typedef enum { T_NIL, T_INT, T_BOOL, T_STRING, T_ARRAY, T_CONSOLE, T_BLOCK } Tag;
static const char *nr_tag_names[] = {"Nil", "Int", "Bool", "String", "Array", "Console", "Block"};

typedef struct { long rc; long len, cap; int64_t *data; } Arr;
typedef struct { long rc; long len, cap; char *data; } Txt;

typedef struct {
    Tag tag;
    union {
        int64_t i;
        const char *s;
        Arr *a;
        Txt *t;
        struct { void *label; void *frame; } b; /* a block: code address + owning frame */
    } as;
} Value;

/* Depth of the per-frame continuation stack used by `run`. */
#define NR_KMAX 256

static void nr_fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fflush(stdout);
    fprintf(stderr, "noreturn runtime error: ");
    vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n");
    va_end(ap);
    exit(1);
}

static void *nr_alloc(size_t n) {
    void *p = malloc(n ? n : 1);
    if (!p) nr_fail("out of memory");
    return p;
}

/* ---- constructors ---- */

static Value nr_nil(void) { Value v; v.tag = T_NIL; v.as.i = 0; return v; }
static Value nr_int(int64_t i) { Value v; v.tag = T_INT; v.as.i = i; return v; }
static Value nr_bool(int b) { Value v; v.tag = T_BOOL; v.as.i = b != 0; return v; }
static Value nr_str(const char *s) { Value v; v.tag = T_STRING; v.as.s = s; return v; }
static Value nr_block(void *label, void *frame) {
    Value v; v.tag = T_BLOCK; v.as.b.label = label; v.as.b.frame = frame; return v;
}
static Value nr_new_array(void) {
    Arr *a = nr_alloc(sizeof *a);
    a->rc = 1; a->len = 0; a->cap = 0; a->data = NULL;
    Value v; v.tag = T_ARRAY; v.as.a = a; return v;
}
static Value nr_new_console(void) {
    Txt *t = nr_alloc(sizeof *t);
    t->rc = 1; t->len = 0; t->cap = 0; t->data = NULL;
    Value v; v.tag = T_CONSOLE; v.as.t = t; return v;
}

/* ---- reference counting ---- */

static Value nr_retain(Value v) {
    if (v.tag == T_ARRAY) v.as.a->rc++;
    else if (v.tag == T_CONSOLE) v.as.t->rc++;
    return v;
}

static void nr_release(Value v) {
    if (v.tag == T_ARRAY) {
        if (--v.as.a->rc == 0) { free(v.as.a->data); free(v.as.a); }
    } else if (v.tag == T_CONSOLE) {
        if (--v.as.t->rc == 0) { free(v.as.t->data); free(v.as.t); }
    }
}

/* Replace *dst with src. This is `become`: the receiver may change type. */
static void nr_assign(Value *dst, Value src) {
    nr_retain(src);
    nr_release(*dst);
    *dst = src;
}

static void nr_expect(const Value *v, Tag t, const char *method, const char *role) {
    if (v->tag != t)
        nr_fail("%s: %s must be %s, got %s", method, role, nr_tag_names[t], nr_tag_names[v->tag]);
}

/* Copy-on-write: make the receiver's heap object exclusively ours before mutating it. */
static void nr_arr_unique(Value *self) {
    Arr *a = self->as.a;
    if (a->rc == 1) return;
    Arr *c = nr_alloc(sizeof *c);
    c->rc = 1; c->len = a->len; c->cap = a->len;
    c->data = nr_alloc(sizeof(int64_t) * (size_t)a->len);
    if (a->len) memcpy(c->data, a->data, sizeof(int64_t) * (size_t)a->len);
    a->rc--;
    self->as.a = c;
}

static void nr_txt_unique(Value *self) {
    Txt *t = self->as.t;
    if (t->rc == 1) return;
    Txt *c = nr_alloc(sizeof *c);
    c->rc = 1; c->len = t->len; c->cap = t->len;
    c->data = nr_alloc((size_t)t->len);
    if (t->len) memcpy(c->data, t->data, (size_t)t->len);
    t->rc--;
    self->as.t = c;
}

/* ---- the frame primitive `run` ---- */

static void *nr_block_label(Value v, void *frame) {
    if (v.tag != T_BLOCK) nr_fail("run: argument must be Block, got %s", nr_tag_names[v.tag]);
    if (v.as.b.frame != frame) nr_fail("run: a block can only run in the frame that created it");
    return v.as.b.label;
}

/* ---- Int ---- */

static void nr_int_op(Value *self, Value a, const char *name) {
    nr_expect(self, T_INT, name, "receiver");
    nr_expect(&a, T_INT, name, "argument");
}

static void nr_b_add(Value *self, Value a) { nr_int_op(self, a, "add"); self->as.i += a.as.i; }
static void nr_b_sub(Value *self, Value a) { nr_int_op(self, a, "sub"); self->as.i -= a.as.i; }
static void nr_b_mul(Value *self, Value a) { nr_int_op(self, a, "mul"); self->as.i *= a.as.i; }
static void nr_b_div(Value *self, Value a) {
    nr_int_op(self, a, "div");
    if (a.as.i == 0) nr_fail("div: division by zero");
    self->as.i /= a.as.i;
}
static void nr_b_mod(Value *self, Value a) {
    nr_int_op(self, a, "mod");
    if (a.as.i == 0) nr_fail("mod: division by zero");
    self->as.i %= a.as.i;
}

/* Comparisons turn the Int receiver into a Bool. */
static void nr_b_lessThan(Value *self, Value a) { nr_int_op(self, a, "lessThan"); *self = nr_bool(self->as.i < a.as.i); }
static void nr_b_greaterThan(Value *self, Value a) { nr_int_op(self, a, "greaterThan"); *self = nr_bool(self->as.i > a.as.i); }
static void nr_b_lessOrEqual(Value *self, Value a) { nr_int_op(self, a, "lessOrEqual"); *self = nr_bool(self->as.i <= a.as.i); }
static void nr_b_greaterOrEqual(Value *self, Value a) { nr_int_op(self, a, "greaterOrEqual"); *self = nr_bool(self->as.i >= a.as.i); }
static void nr_b_equals(Value *self, Value a) {
    if ((self->tag != T_INT && self->tag != T_BOOL) || a.tag != self->tag)
        nr_fail("equals: cannot compare %s with %s", nr_tag_names[self->tag], nr_tag_names[a.tag]);
    *self = nr_bool(self->as.i == a.as.i);
}

/* ---- Any value ---- */

static void nr_b_become(Value *self, Value a) { nr_assign(self, a); }

/* ---- Bool ---- */

static void nr_b_not(Value *self) { nr_expect(self, T_BOOL, "not", "receiver"); self->as.i = !self->as.i; }
static void nr_b_and(Value *self, Value a) {
    nr_expect(self, T_BOOL, "and", "receiver"); nr_expect(&a, T_BOOL, "and", "argument");
    self->as.i = self->as.i && a.as.i;
}
static void nr_b_or(Value *self, Value a) {
    nr_expect(self, T_BOOL, "or", "receiver"); nr_expect(&a, T_BOOL, "or", "argument");
    self->as.i = self->as.i || a.as.i;
}
/* The Bool becomes one of its two arguments. This is the only branching primitive. */
static void nr_b_select(Value *self, Value a, Value b) {
    nr_expect(self, T_BOOL, "select", "receiver");
    nr_assign(self, self->as.i ? a : b);
}

/* ---- Array ---- */

static void nr_check_index(const Arr *a, Value i, const char *name) {
    nr_expect(&i, T_INT, name, "index");
    if (i.as.i < 0 || i.as.i >= a->len)
        nr_fail("%s: index %lld out of bounds (length %ld)", name, (long long)i.as.i, a->len);
}

static void nr_b_push(Value *self, Value v) {
    nr_expect(self, T_ARRAY, "push", "receiver"); nr_expect(&v, T_INT, "push", "argument");
    nr_arr_unique(self);
    Arr *a = self->as.a;
    if (a->len == a->cap) {
        a->cap = a->cap ? a->cap * 2 : 8;
        a->data = realloc(a->data, sizeof(int64_t) * (size_t)a->cap);
        if (!a->data) nr_fail("out of memory");
    }
    a->data[a->len++] = v.as.i;
}
static void nr_b_put(Value *self, Value i, Value v) {
    nr_expect(self, T_ARRAY, "put", "receiver"); nr_expect(&v, T_INT, "put", "value");
    nr_check_index(self->as.a, i, "put");
    nr_arr_unique(self);
    self->as.a->data[i.as.i] = v.as.i;
}
static void nr_b_swap(Value *self, Value i, Value j) {
    nr_expect(self, T_ARRAY, "swap", "receiver");
    nr_check_index(self->as.a, i, "swap");
    nr_check_index(self->as.a, j, "swap");
    nr_arr_unique(self);
    int64_t *d = self->as.a->data, t = d[i.as.i];
    d[i.as.i] = d[j.as.i];
    d[j.as.i] = t;
}
/* The receiver becomes the Int at arr[i]: a load from an address. */
static void nr_b_at(Value *self, Value arr, Value i) {
    nr_expect(&arr, T_ARRAY, "at", "array");
    nr_check_index(arr.as.a, i, "at");
    nr_assign(self, nr_int(arr.as.a->data[i.as.i]));
}
static void nr_b_lengthOf(Value *self, Value arr) {
    nr_expect(&arr, T_ARRAY, "lengthOf", "argument");
    nr_assign(self, nr_int(arr.as.a->len));
}

/* ---- Console ----
 * A Console is a value: an append-only text log. Printing to a copy is
 * harmless. The runtime writes out only the log of the program's root
 * console (see nr_flush). */

static void nr_txt_append(Value *self, const char *s, size_t n) {
    nr_txt_unique(self);
    Txt *t = self->as.t;
    if (t->len + (long)n > t->cap) {
        while (t->len + (long)n > t->cap) t->cap = t->cap ? t->cap * 2 : 64;
        t->data = realloc(t->data, (size_t)t->cap);
        if (!t->data) nr_fail("out of memory");
    }
    memcpy(t->data + t->len, s, n);
    t->len += (long)n;
}

static void nr_b_print(Value *self, Value v) {
    nr_expect(self, T_CONSOLE, "print", "receiver");
    char buf[32];
    switch (v.tag) {
    case T_INT:
        snprintf(buf, sizeof buf, "%lld", (long long)v.as.i);
        nr_txt_append(self, buf, strlen(buf));
        break;
    case T_BOOL: nr_txt_append(self, v.as.i ? "true" : "false", v.as.i ? 4 : 5); break;
    case T_STRING: nr_txt_append(self, v.as.s, strlen(v.as.s)); break;
    case T_ARRAY:
        nr_txt_append(self, "[", 1);
        for (long k = 0; k < v.as.a->len; k++) {
            if (k) nr_txt_append(self, ", ", 2);
            snprintf(buf, sizeof buf, "%lld", (long long)v.as.a->data[k]);
            nr_txt_append(self, buf, strlen(buf));
        }
        nr_txt_append(self, "]", 1);
        break;
    default: nr_fail("print: cannot print %s", nr_tag_names[v.tag]);
    }
}
static void nr_b_newline(Value *self) {
    nr_expect(self, T_CONSOLE, "newline", "receiver");
    nr_txt_append(self, "\n", 1);
}

/* Commit new output of the root console to the real terminal. */
static void nr_flush(const Value *console) {
    static long flushed = 0;
    if (console->tag != T_CONSOLE) return;
    long len = console->as.t->len;
    if (len < flushed) flushed = 0; /* root console was replaced by a shorter one */
    if (len > flushed) {
        fwrite(console->as.t->data + flushed, 1, (size_t)(len - flushed), stdout);
        fflush(stdout);
        flushed = len;
    }
}
