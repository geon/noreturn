/* noreturn runtime. Inlined verbatim into every compiled program.
 *
 * Every value is a tagged Value. Heap values (Array, Text, Function,
 * Frame) are reference counted. Arrays and texts are copy-on-write:
 * copying a Value only bumps the count, and the first mutation of a shared
 * value clones it. So everything behaves as if passed by value.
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

typedef enum {
    T_NIL, T_INT, T_BOOL, T_UBOOL, T_STRING, T_ARRAY, T_TEXT, T_BLOCK, T_FUNCTION, T_FRAME,
    T_ADDRESS, NR_NTAGS
} Tag;
#define NR_OBJECT NR_NTAGS /* class index for methods defined on Object */
static const char *nr_tag_names[] = {
    "Nil", "Int", "Bool", "UninitializedBool", "String", "Array", "Text", "Block", "Function",
    "Frame", "Address", "Object"};

/* Names used by methods and paths, filled in by the generated code.
 * The compiler always interns "length" first. */
static const char *const *nr_names;
#define NR_ID_LENGTH 0

typedef struct Value Value;
typedef struct Env Env;
typedef struct Snap Snap;
/* elem: the element type (a Tag), -1 while unknown, NR_OBJECT for any type. */
typedef struct { long rc; long len, cap; int elem; Value *data; } Arr;
typedef struct { long rc; long len, cap; char *data; } Txt;
/* A block with parameters. recv is the first parameter, args the rest. */
typedef void (*NrFn)(Value *recv, Value *args, Env *env);

struct Value {
    Tag tag;
    union {
        int64_t i;
        const char *s;
        Arr *a;
        Txt *t;
        struct { void *label; void *frame; } b;      /* block without parameters: runs on its frame */
        struct { NrFn fn; Env *env; int nparams; } f; /* block with parameters */
        Snap *snap;                                    /* a copy of a frame's locals */
    } as;
};

/* Values captured by a block when it was created (by value). */
struct Env { long rc; int n; Value v[]; };

/* A frame's locals by name, as seen from inside the frame. */
typedef struct { int name; Value *v; } NrSlot;

/* A Frame value: a copy of a frame's locals, passed to condition blocks. */
typedef struct { int name; Value v; } NrField;
struct Snap { long rc; int n; NrField f[]; };

/* One step of a path like items.index or f.items.0 */
typedef struct { int is_int; int64_t v; } NrSeg; /* v: an integer, or a name id */

/* Depth of the per-frame return-address stack used to run blocks. */
#define NR_KMAX 256

/* Set once mailboxes exist: prints console output still waiting in the queue. */
static void (*nr_before_fail)(void);

static void nr_fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    if (nr_before_fail) { void (*f)(void) = nr_before_fail; nr_before_fail = NULL; f(); }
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
static Value nr_ubool(void) { Value v; v.tag = T_UBOOL; v.as.i = 0; return v; }
static Value nr_str(const char *s) { Value v; v.tag = T_STRING; v.as.s = s; return v; }
static Value nr_block(void *label, void *frame) {
    Value v; v.tag = T_BLOCK; v.as.b.label = label; v.as.b.frame = frame; return v;
}
static Value nr_new_array(void) {
    Arr *a = nr_alloc(sizeof *a);
    a->rc = 1; a->len = 0; a->cap = 0; a->elem = -1; a->data = NULL;
    Value v; v.tag = T_ARRAY; v.as.a = a; return v;
}
static Value nr_new_text(void) {
    Txt *t = nr_alloc(sizeof *t);
    t->rc = 1; t->len = 0; t->cap = 0; t->data = NULL;
    Value v; v.tag = T_TEXT; v.as.t = t; return v;
}

/* ---- reference counting ---- */

static Value nr_retain(Value v) {
    if (v.tag == T_ARRAY) v.as.a->rc++;
    else if (v.tag == T_TEXT) v.as.t->rc++;
    else if (v.tag == T_FUNCTION && v.as.f.env) v.as.f.env->rc++;
    else if (v.tag == T_FRAME) v.as.snap->rc++;
    return v;
}

static void nr_release(Value v) {
    if (v.tag == T_ARRAY) {
        if (--v.as.a->rc == 0) {
            for (long k = 0; k < v.as.a->len; k++) nr_release(v.as.a->data[k]);
            free(v.as.a->data);
            free(v.as.a);
        }
    } else if (v.tag == T_TEXT) {
        if (--v.as.t->rc == 0) { free(v.as.t->data); free(v.as.t); }
    } else if (v.tag == T_FUNCTION && v.as.f.env) {
        Env *e = v.as.f.env;
        if (--e->rc == 0) {
            for (int k = 0; k < e->n; k++) nr_release(e->v[k]);
            free(e);
        }
    } else if (v.tag == T_FRAME) {
        Snap *s = v.as.snap;
        if (--s->rc == 0) {
            for (int k = 0; k < s->n; k++) nr_release(s->f[k].v);
            free(s);
        }
    }
}

/* Create a block with parameters, capturing ncap values by value. */
static Value nr_closure(NrFn fn, int nparams, int ncap, ...) {
    Value v; v.tag = T_FUNCTION; v.as.f.fn = fn; v.as.f.nparams = nparams; v.as.f.env = NULL;
    if (ncap) {
        Env *e = nr_alloc(sizeof *e + sizeof(Value) * (size_t)ncap);
        e->rc = 1; e->n = ncap;
        va_list ap;
        va_start(ap, ncap);
        for (int k = 0; k < ncap; k++) e->v[k] = nr_retain(va_arg(ap, Value));
        va_end(ap);
        v.as.f.env = e;
    }
    return v;
}

/* A copy of the frame's current locals. Cheap: copy-on-write only bumps counts. */
static Value nr_snapshot(NrSlot *slots, int n) {
    Snap *s = nr_alloc(sizeof *s + sizeof(NrField) * (size_t)n);
    s->rc = 1; s->n = n;
    for (int k = 0; k < n; k++) {
        s->f[k].name = slots[k].name;
        s->f[k].v = nr_retain(*slots[k].v);
    }
    Value v; v.tag = T_FRAME; v.as.snap = s; return v;
}

/* Replace *dst with src. The receiver may change type. */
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
    c->rc = 1; c->len = a->len; c->cap = a->len; c->elem = a->elem;
    c->data = nr_alloc(sizeof(Value) * (size_t)a->len);
    for (long k = 0; k < a->len; k++) c->data[k] = nr_retain(a->data[k]);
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

/* ---- classes and methods ---- */

typedef struct NrMethod { int name; Value fn; struct NrMethod *next; } NrMethod;
static NrMethod *nr_classes[NR_NTAGS + 1];

/* `Class define name block`: mutates the class. */
static void nr_define(int cls, int name, Value fn) {
    if (fn.tag != T_FUNCTION || fn.as.f.nparams < 1)
        nr_fail("define %s: needs a block whose first parameter is the receiver", nr_names[name]);
    for (NrMethod *m = nr_classes[cls]; m; m = m->next)
        if (m->name == name) { nr_assign(&m->fn, fn); return; }
    NrMethod *m = nr_alloc(sizeof *m);
    m->name = name; m->fn = nr_retain(fn); m->next = nr_classes[cls];
    nr_classes[cls] = m;
}

static void nr_send(Value *recv, int name, int nargs, Value *args) {
    NrMethod *m = NULL;
    for (int pass = 0; pass < 2 && !m; pass++)
        for (m = nr_classes[pass ? NR_OBJECT : (int)recv->tag]; m && m->name != name; m = m->next) {}
    if (!m) nr_fail("%s does not understand '%s'", nr_tag_names[recv->tag], nr_names[name]);
    if (m->fn.as.f.nparams - 1 != nargs)
        nr_fail("'%s' takes %d arguments, got %d", nr_names[name], m->fn.as.f.nparams - 1, nargs);
    Value fn = nr_retain(m->fn); /* survives a redefinition during the call */
    fn.as.f.fn(recv, args, fn.as.f.env);
    nr_release(fn);
}

/* ---- running blocks on their frame ---- */

static void *nr_block_label(Value v, void *frame) {
    if (v.tag != T_BLOCK) nr_fail("frame: expected a block without parameters, got %s", nr_tag_names[v.tag]);
    if (v.as.b.frame != frame) nr_fail("frame: a block can only run in the frame that created it");
    return v.as.b.label;
}

static void nr_b_put(Value *self, Value i, Value v);

/* ---- paths ----
 * root.a.b... Each step reads a field of a Frame, or an element of an Array.
 * An element index that is a name is looked up in the current scope: the
 * running frame at first, and the Frame value once the path has entered one.
 * So f.items.index means "items.index, read inside f". */

static Value nr_scope_get(NrSlot *slots, int nslots, const Snap *snap, int name) {
    if (snap) {
        for (int k = 0; k < snap->n; k++)
            if (snap->f[k].name == name) return snap->f[k].v;
        nr_fail("path: the frame has no '%s'", nr_names[name]);
    }
    for (int k = 0; k < nslots; k++)
        if (slots[k].name == name) return *slots[k].v;
    nr_fail("path: no variable '%s' here", nr_names[name]);
    return nr_nil();
}

static int64_t nr_index_of(NrSlot *slots, int nslots, const Snap *snap, const NrSeg *seg, const Arr *a) {
    int64_t i;
    if (seg->is_int) {
        i = seg->v;
    } else {
        Value v = nr_scope_get(slots, nslots, snap, (int)seg->v);
        if (v.tag != T_INT) nr_fail("path: index '%s' must be Int, got %s", nr_names[seg->v], nr_tag_names[v.tag]);
        i = v.as.i;
    }
    if (i < 0 || i >= a->len) nr_fail("path: index %lld out of bounds (length %ld)", (long long)i, a->len);
    return i;
}

static Value nr_path_get(NrSlot *slots, int nslots, Value root, const NrSeg *segs, int n) {
    const Snap *snap = NULL;
    Value cur = root;
    for (int k = 0; k < n; k++) {
        const NrSeg *s = &segs[k];
        if (cur.tag == T_FRAME) {
            if (s->is_int) nr_fail("path: a frame has no field %lld", (long long)s->v);
            snap = cur.as.snap;
            cur = nr_scope_get(NULL, 0, snap, (int)s->v);
        } else if (cur.tag == T_ARRAY) {
            if (!s->is_int && s->v == NR_ID_LENGTH) cur = nr_int(cur.as.a->len);
            else cur = cur.as.a->data[nr_index_of(slots, nslots, snap, s, cur.as.a)];
        } else {
            nr_fail("path: cannot step into %s", nr_tag_names[cur.tag]);
        }
    }
    return nr_retain(cur);
}

/* items.index as a receiver: the element was mutated as a copy; write it back. */
static void nr_path_set(NrSlot *slots, int nslots, Value *root, const NrSeg *seg, Value v) {
    nr_expect(root, T_ARRAY, "path", "base");
    int64_t i = nr_index_of(slots, nslots, NULL, seg, root->as.a);
    nr_b_put(root, nr_int(i), v);
}

/* ---- conditions ----
 * A condition is a block [ answer f | ... ]. The frame runs it with a fresh
 * UninitializedBool as receiver and a copy of itself as f. Consumes c. */

static int nr_test(Value c, NrSlot *slots, int nslots) {
    int result = 0;
    if (c.tag == T_BOOL) {
        result = (int)c.as.i;
    } else if (c.tag == T_FUNCTION && c.as.f.nparams == 2) {
        Value frame = nr_snapshot(slots, nslots), answer = nr_ubool();
        c.as.f.fn(&answer, &frame, c.as.f.env);
        if (answer.tag != T_BOOL) nr_fail("condition: the block did not set its answer");
        result = (int)answer.as.i;
        nr_release(answer);
        nr_release(frame);
    } else {
        nr_fail("frame: a condition must be a Bool or a block [ answer f | ... ], got %s",
                c.tag == T_FUNCTION ? "a block with the wrong number of parameters" : nr_tag_names[c.tag]);
    }
    nr_release(c);
    return result;
}

/* ---- UninitializedBool: comparisons set it, once ---- */

static void nr_compare(Value *self, Value a, Value b, const char *op, int kind) {
    if (self->tag == T_BOOL) nr_fail("'%s': this answer is already set", op);
    nr_expect(self, T_UBOOL, op, "receiver");
    int ordered = kind < 4;
    if (a.tag != b.tag || (a.tag != T_INT && (ordered || (a.tag != T_BOOL && a.tag != T_ADDRESS))))
        nr_fail("'%s': cannot compare %s with %s", op, nr_tag_names[a.tag], nr_tag_names[b.tag]);
    int64_t x = a.as.i, y = b.as.i;
    int r;
    switch (kind) {
    case 0: r = x < y; break;
    case 1: r = x > y; break;
    case 2: r = x <= y; break;
    case 3: r = x >= y; break;
    case 4: r = x == y; break;
    default: r = x != y; break;
    }
    *self = nr_bool(r);
}

static void nr_b_lt(Value *self, Value a, Value b) { nr_compare(self, a, b, "<", 0); }
static void nr_b_gt(Value *self, Value a, Value b) { nr_compare(self, a, b, ">", 1); }
static void nr_b_le(Value *self, Value a, Value b) { nr_compare(self, a, b, "<=", 2); }
static void nr_b_ge(Value *self, Value a, Value b) { nr_compare(self, a, b, ">=", 3); }
static void nr_b_eq(Value *self, Value a, Value b) { nr_compare(self, a, b, "==", 4); }
static void nr_b_ne(Value *self, Value a, Value b) { nr_compare(self, a, b, "!=", 5); }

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

/* ---- Array ---- */

static void nr_check_index(const Arr *a, Value i, const char *name) {
    nr_expect(&i, T_INT, name, "index");
    if (i.as.i < 0 || i.as.i >= a->len)
        nr_fail("%s: index %lld out of bounds (length %ld)", name, (long long)i.as.i, a->len);
}

/* The element type is fixed by `of`, or by the first element. */
static void nr_check_elem(Arr *a, Value v, const char *name) {
    if (a->elem < 0) a->elem = (int)v.tag;
    else if (a->elem != NR_OBJECT && a->elem != (int)v.tag)
        nr_fail("%s: this is an Array of %s, got %s", name, nr_tag_names[a->elem], nr_tag_names[v.tag]);
}

/* `of Type`: an Array of unknown type becomes an Array of Type. */
static void nr_b_of(Value *self, int tag) {
    nr_expect(self, T_ARRAY, "of", "receiver");
    int elem = self->as.a->elem;
    if (elem >= 0 && elem != tag)
        nr_fail("of: this is already an Array of %s", nr_tag_names[elem]);
    nr_arr_unique(self);
    self->as.a->elem = tag;
}

static void nr_b_push(Value *self, Value v) {
    nr_expect(self, T_ARRAY, "push", "receiver");
    nr_arr_unique(self);
    Arr *a = self->as.a;
    nr_check_elem(a, v, "push");
    if (a->len == a->cap) {
        a->cap = a->cap ? a->cap * 2 : 8;
        a->data = realloc(a->data, sizeof(Value) * (size_t)a->cap);
        if (!a->data) nr_fail("out of memory");
    }
    a->data[a->len++] = nr_retain(v);
}
static void nr_b_put(Value *self, Value i, Value v) {
    nr_expect(self, T_ARRAY, "put", "receiver");
    nr_check_index(self->as.a, i, "put");
    nr_arr_unique(self);
    nr_check_elem(self->as.a, v, "put");
    nr_assign(&self->as.a->data[i.as.i], v);
}
static void nr_b_swap(Value *self, Value i, Value j) {
    nr_expect(self, T_ARRAY, "swap", "receiver");
    nr_check_index(self->as.a, i, "swap");
    nr_check_index(self->as.a, j, "swap");
    nr_arr_unique(self);
    Value *d = self->as.a->data, t = d[i.as.i];
    d[i.as.i] = d[j.as.i];
    d[j.as.i] = t;
}
/* Keep the elements for which the condition block [ answer element | ... ] answers true. */
static void nr_b_filter(Value *self, Value f) {
    nr_expect(self, T_ARRAY, "filter", "receiver");
    nr_expect(&f, T_FUNCTION, "filter", "argument");
    if (f.as.f.nparams != 2) nr_fail("filter: the block must be [ answer element | ... ]");
    Value src = nr_retain(*self), out = nr_new_array();
    out.as.a->elem = src.as.a->elem;
    for (long k = 0; k < src.as.a->len; k++) {
        Value answer = nr_ubool(), element = nr_retain(src.as.a->data[k]);
        f.as.f.fn(&answer, &element, f.as.f.env);
        if (answer.tag != T_BOOL) nr_fail("filter: the block did not set its answer");
        if (answer.as.i) nr_b_push(&out, element);
        nr_release(element);
    }
    nr_assign(self, out);
    nr_release(out);
    nr_release(src);
}

/* ---- Text: a copy-on-write string builder ---- */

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

static void nr_b_append(Value *self, Value v) {
    nr_expect(self, T_TEXT, "append", "receiver");
    char buf[32];
    switch (v.tag) {
    case T_INT:
        snprintf(buf, sizeof buf, "%lld", (long long)v.as.i);
        nr_txt_append(self, buf, strlen(buf));
        break;
    case T_BOOL: nr_txt_append(self, v.as.i ? "true" : "false", v.as.i ? 4 : 5); break;
    case T_STRING: nr_txt_append(self, v.as.s, strlen(v.as.s)); break;
    case T_TEXT: nr_txt_append(self, v.as.t->data, (size_t)v.as.t->len); break;
    case T_ARRAY:
        nr_txt_append(self, "[", 1);
        for (long k = 0; k < v.as.a->len; k++) {
            if (k) nr_txt_append(self, ", ", 2);
            nr_b_append(self, v.as.a->data[k]);
        }
        nr_txt_append(self, "]", 1);
        break;
    case T_ADDRESS:
        snprintf(buf, sizeof buf, "address %lld", (long long)v.as.i);
        nr_txt_append(self, buf, strlen(buf));
        break;
    default: nr_fail("append: cannot append %s", nr_tag_names[v.tag]);
    }
}

/* ---- mailboxes ----
 * Every address names a mailbox. An actor's mailbox has a handler block
 * [ state message sender | ... ] that runs once per message, on the
 * actor's state. A frame gets a mailbox when it first sends or receives;
 * a frame that receives is suspended while the scheduler runs actors,
 * until a message for it arrives. Address 0 is the console actor. */

typedef struct NrMsg { Value body; int64_t sender; struct NrMsg *next; } NrMsg;
typedef struct {
    NrMsg *head, *tail;
    int dead;            /* a frame that has finished: messages to it are dropped */
    int actor, busy;     /* busy: the handler is running, so don't start it again */
    Value state, handler;
} NrMailbox;

static NrMailbox *nr_boxes;
static int64_t nr_nboxes, nr_capboxes;

static Value nr_address(int64_t id) { Value v; v.tag = T_ADDRESS; v.as.i = id; return v; }

static Value nr_new_address(void) {
    if (nr_nboxes == nr_capboxes) {
        nr_capboxes = nr_capboxes ? nr_capboxes * 2 : 16;
        nr_boxes = realloc(nr_boxes, sizeof(NrMailbox) * (size_t)nr_capboxes);
        if (!nr_boxes) nr_fail("out of memory");
    }
    NrMailbox *b = &nr_boxes[nr_nboxes];
    memset(b, 0, sizeof *b);
    b->state = nr_nil(); b->handler = nr_nil();
    return nr_address(nr_nboxes++);
}

static void nr_enqueue(int64_t to, Value body, int64_t sender) {
    if (nr_boxes[to].dead) return;
    NrMsg *m = nr_alloc(sizeof *m);
    m->body = nr_retain(body); m->sender = sender; m->next = NULL;
    NrMailbox *b = &nr_boxes[to];
    if (b->tail) b->tail->next = m; else b->head = m;
    b->tail = m;
}

static NrMsg *nr_dequeue(int64_t id) {
    NrMailbox *b = &nr_boxes[id];
    NrMsg *m = b->head;
    if (m) { b->head = m->next; if (!b->head) b->tail = NULL; }
    return m;
}

/* A frame's own address, created on first use. */
static int64_t nr_frame_address(int64_t *addr) {
    if (*addr < 0) *addr = nr_new_address().as.i;
    return *addr;
}

static void nr_frame_exit(int64_t addr) {
    if (addr < 0) return;
    nr_boxes[addr].dead = 1;
    NrMsg *m;
    while ((m = nr_dequeue(addr))) { nr_release(m->body); free(m); }
}

/* frame send address message */
static void nr_send_msg(int64_t *self_addr, Value to, Value body) {
    nr_expect(&to, T_ADDRESS, "send", "address");
    nr_enqueue(to.as.i, body, nr_frame_address(self_addr));
}

/* frame actor address state [ state message sender | ... ] */
static void nr_spawn(Value addr, Value state, Value handler) {
    nr_expect(&addr, T_ADDRESS, "actor", "address");
    if (handler.tag != T_FUNCTION || handler.as.f.nparams != 3)
        nr_fail("actor: the handler must be a block [ state message sender | ... ]");
    NrMailbox *b = &nr_boxes[addr.as.i];
    if (b->actor || b->dead) nr_fail("actor: this address is already in use");
    b->actor = 1;
    b->state = nr_retain(state);
    b->handler = nr_retain(handler);
}

static void nr_console_print(Value v) {
    Value t = nr_new_text();
    nr_b_append(&t, v);
    nr_txt_append(&t, "\n", 1);
    fwrite(t.as.t->data, 1, (size_t)t.as.t->len, stdout);
    fflush(stdout);
    nr_release(t);
}

/* Deliver one message to an actor that is not busy. Returns 0 if there was none. */
static int nr_deliver_one(void) {
    for (int64_t id = 0; id < nr_nboxes; id++) {
        if (!nr_boxes[id].head || nr_boxes[id].busy) continue;
        if (id == 0) {
            NrMsg *m = nr_dequeue(0);
            nr_console_print(m->body);
            nr_release(m->body); free(m);
            return 1;
        }
        if (!nr_boxes[id].actor) continue; /* a frame or an unbound address: it collects its own */
        NrMsg *m = nr_dequeue(id);
        Value handler = nr_retain(nr_boxes[id].handler);
        Value args[2] = {m->body, nr_address(m->sender)};
        Value state = nr_boxes[id].state; /* moved out while the handler runs */
        nr_boxes[id].state = nr_nil();
        nr_boxes[id].busy = 1;
        handler.as.f.fn(&state, args, handler.as.f.env);
        nr_boxes[id].busy = 0;
        nr_boxes[id].state = state;
        nr_release(handler);
        nr_release(m->body); free(m);
        return 1;
    }
    return 0;
}

/* frame receive name: suspend this frame until a message arrives. */
static void nr_receive(int64_t *self_addr, Value *into) {
    int64_t me = nr_frame_address(self_addr);
    NrMsg *m;
    while (!(m = nr_dequeue(me)))
        if (!nr_deliver_one()) nr_fail("receive: deadlock, no message can ever arrive");
    nr_assign(into, m->body);
    nr_release(m->body);
    free(m);
}

static void nr_flush_console(void) {
    NrMsg *m;
    while ((m = nr_dequeue(0))) { nr_console_print(m->body); free(m); }
}

static void nr_start(void) {
    nr_new_address(); /* address 0: the console */
    nr_boxes[0].actor = 1;
    nr_before_fail = nr_flush_console;
}

/* When the main frame ends, let every actor finish its work. */
static void nr_finish(void) {
    while (nr_deliver_one()) {}
}
