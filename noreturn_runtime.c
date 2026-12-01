/* noreturn runtime. Inlined verbatim into every compiled program.
 *
 * Every value is a tagged Value. Heap values (Array, Record, String, Function,
 * Frame) are reference counted. Arrays, records and texts are copy-on-write:
 * copying a Value only bumps the count, and the first mutation of a shared
 * value clones it. So everything behaves as if passed by value.
 *
 * Builtin methods take the receiver by pointer (it is the only thing
 * they may mutate) and arguments by value (they are immutable).
 */
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>

/* Programs use only some builtins. */
#pragma GCC diagnostic ignored "-Wunused-function"
#pragma GCC diagnostic ignored "-Wunused-const-variable"

typedef enum {
    T_NIL, T_INT, T_BOOL, T_ARRAY, T_STRING, T_BLOCK, T_FUNCTION, T_FRAME, T_ADDRESS,
    T_RECORD, T_FLOAT, NR_NTAGS
} Tag;
static const char *nr_tag_names[] = {
    "Nil", "Int", "Bool", "Array", "String", "Block", "Function", "Frame", "Address", "Record", "Float"};

/* Names used by methods and paths, filled in by the generated code.
 * The compiler always interns "length" first. */
static const char *const *nr_names;
#define NR_ID_LENGTH 0
#define NR_ID_FROM 1   /* Range's fields: the compiler interns these next */
#define NR_ID_UNTIL 2
#define NR_ID_STEP 3
#define NR_ID_PORT 4      /* Listen's fields */
#define NR_ID_LISTENER 5
#define NR_ID_PATH 6      /* FileWrite's fields */
#define NR_ID_TEXT 7

typedef struct Value Value;
typedef struct Env Env;
typedef struct Snap Snap;
typedef struct NrClass NrClass;
/* An array knows its class; the class says which elements it holds. */
typedef struct { long rc; long len, cap; NrClass *cls; Value *data; } Arr;
typedef struct { long rc; long len, cap; char *data; } Str;
typedef struct Rec Rec;
/* A block with parameters. recv is the first parameter, args the rest. */
typedef void (*NrFn)(Value *recv, Value *args, Env *env);

struct Value {
    Tag tag;
    union {
        int64_t i;
        double d;
        Arr *a;
        Rec *r;
        Str *t;
        struct { void *label; void *frame; } b;      /* block without parameters: runs on its frame */
        struct { NrFn fn; Env *env; int nparams; } f; /* block with parameters */
        Snap *snap;                                    /* a copy of a frame's locals */
    } as;
};

/* An object with fields: its class says which. Inherited fields come first. */
struct Rec { long rc; NrClass *cls; Value f[]; };

/* ---- classes ----
 * Classes are objects: a name, a parent, a method table, a prototype, and for
 * arrays the class of their elements. A class used as a value is a copy of its
 * prototype. A class without one (Object, Array, Record) is abstract: it has no
 * instance to copy. Capitalized names are classes; the program creates its own
 * at the top level by copying Array: `let IntArray Array of Int`. `of` gives
 * the copy an element class and an empty array as its prototype. Copying
 * Record makes a class of records: `let Point Record field x Int field y Int`.
 * Its prototype holds each field's prototype. */

typedef struct NrMethod NrMethod;
struct NrClass {
    const char *name;
    NrClass *parent;
    Tag tag;          /* how instances are stored */
    NrClass *elem;    /* arrays: the class of the elements; NULL for any */
    NrMethod *methods;
    int scalar_elems; /* the elements are Ints, Bools or Addresses: no reference counting */
    Value *prototype; /* what a class used as a value copies; NULL for an abstract class */
    int nfields;      /* records: inherited fields first */
    int *field_names; /* interned name ids */
    NrClass **field_classes;
    Value format;     /* [ text value | ... ]: how append writes the class's values; nil to use the parent's */
};

/* The built-in prototypes. The empty String keeps one reference forever, so
 * the first change to a copy makes the copy its own. */
static Str nr_empty_string = {1, 0, 0, NULL};
static Value nr_proto_nil = {T_NIL, {.i = 0}}, nr_proto_int = {T_INT, {.i = 0}},
    nr_proto_bool = {T_BOOL, {.i = 0}},
    nr_proto_string = {T_STRING, {.t = &nr_empty_string}},
    nr_proto_address = {T_ADDRESS, {.i = -1}}, /* nowhere: `actor` binds a copy to an actor */
    nr_proto_float = {T_FLOAT, {.d = 0.0}};

static NrClass nr_cls_object = {"Object", NULL, T_NIL, NULL, NULL, 0, NULL};
#define NR_BUILTIN_CLASS(var, name, tag, proto) static NrClass var = {name, &nr_cls_object, tag, NULL, NULL, 0, proto}
NR_BUILTIN_CLASS(nr_cls_nil, "Nil", T_NIL, &nr_proto_nil);
NR_BUILTIN_CLASS(nr_cls_int, "Int", T_INT, &nr_proto_int);
NR_BUILTIN_CLASS(nr_cls_bool, "Bool", T_BOOL, &nr_proto_bool);
NR_BUILTIN_CLASS(nr_cls_array, "Array", T_ARRAY, NULL);
NR_BUILTIN_CLASS(nr_cls_record, "Record", T_RECORD, NULL);  /* abstract: copies add fields */
NR_BUILTIN_CLASS(nr_cls_string, "String", T_STRING, &nr_proto_string);
NR_BUILTIN_CLASS(nr_cls_block, "Block", T_BLOCK, NULL);
NR_BUILTIN_CLASS(nr_cls_function, "Function", T_FUNCTION, NULL);
NR_BUILTIN_CLASS(nr_cls_frame, "Frame", T_FRAME, NULL);
NR_BUILTIN_CLASS(nr_cls_address, "Address", T_ADDRESS, &nr_proto_address);
NR_BUILTIN_CLASS(nr_cls_float, "Float", T_FLOAT, &nr_proto_float);
static NrClass *const nrc_Object = &nr_cls_object, *const nrc_Nil = &nr_cls_nil,
    *const nrc_Int = &nr_cls_int, *const nrc_Bool = &nr_cls_bool, *const nrc_Record = &nr_cls_record,
    *const nrc_Array = &nr_cls_array, *const nrc_String = &nr_cls_string, *const nrc_Block = &nr_cls_block,
    *const nrc_Function = &nr_cls_function, *const nrc_Frame = &nr_cls_frame,
    *const nrc_Address = &nr_cls_address, *const nrc_Float = &nr_cls_float;
/* The class of a value of each tag (arrays carry their own). */
static NrClass *const nr_tag_class[] = {
    &nr_cls_nil, &nr_cls_int, &nr_cls_bool, &nr_cls_array, &nr_cls_string,
    &nr_cls_block, &nr_cls_function, &nr_cls_frame, &nr_cls_address, &nr_cls_record, &nr_cls_float};

static NrClass *nr_class_of(Value v) {
    return v.tag == T_ARRAY ? v.as.a->cls : v.tag == T_RECORD ? v.as.r->cls : nr_tag_class[v.tag];
}
static const char *nr_type_name(Value v) { return nr_class_of(v)->name; }

static int nr_inherits(const NrClass *c, const NrClass *base) {
    for (; c; c = c->parent)
        if (c == base) return 1;
    return 0;
}

/* Values captured by a block when it was created (by value). */
struct Env { long rc; int n; Value v[]; };

/* A frame's locals by name, as seen from inside the frame. */
typedef struct { int name; Value *v; } NrSlot;

/* A Frame value: a copy of a frame's locals, passed to condition blocks. */
typedef struct { int name; Value v; } NrField;
struct Snap { long rc; int n; NrField f[]; };

/* One step of a path like items.index or f.items.0 */
typedef struct { int is_int; int64_t v; } NrSeg; /* v: an integer, or a name id */

/* An Address is a mailbox slot and its generation (see mailboxes, below). */
#define NR_SLOT(addr) ((addr) & 0xffffffffLL)
#define NR_GEN(addr) ((addr) >> 32)
#define NR_GEN_MASK 0x7fffffffLL /* generations wrap, keeping addresses positive */

/* Depth of the per-frame return-address stack used to run blocks. */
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
static Value nr_float(double d) { Value v; v.tag = T_FLOAT; v.as.d = d; return v; }
static Value nr_bool(int b) { Value v; v.tag = T_BOOL; v.as.i = b != 0; return v; }
/* A condition's answer: a Bool that is not set yet. */
#define NR_UNSET (-1)
static Value nr_ubool(void) { Value v; v.tag = T_BOOL; v.as.i = NR_UNSET; return v; }
/* A literal: a String the program holds one reference to forever, so it is never
 * freed, and every holder's first change makes the holder a copy of its own. */
static inline Value nr_lit(Str *t) { t->rc++; Value v; v.tag = T_STRING; v.as.t = t; return v; }
static Value nr_block(void *label, void *frame) {
    Value v; v.tag = T_BLOCK; v.as.b.label = label; v.as.b.frame = frame; return v;
}
static Value nr_new_array(NrClass *cls) {
    Arr *a = nr_alloc(sizeof *a);
    a->rc = 1; a->len = 0; a->cap = 0; a->cls = cls; a->data = NULL;
    Value v; v.tag = T_ARRAY; v.as.a = a; return v;
}
static Value nr_new_string(void) {
    Str *t = nr_alloc(sizeof *t);
    t->rc = 1; t->len = 0; t->cap = 0; t->data = NULL;
    Value v; v.tag = T_STRING; v.as.t = t; return v;
}

/* ---- reference counting ---- */

static Value nr_retain(Value v) {
    if (v.tag == T_ARRAY) v.as.a->rc++;
    else if (v.tag == T_RECORD) v.as.r->rc++;
    else if (v.tag == T_STRING) v.as.t->rc++;
    else if (v.tag == T_FUNCTION && v.as.f.env) v.as.f.env->rc++;
    else if (v.tag == T_FRAME) v.as.snap->rc++;
    return v;
}

/* Values that own heap memory. Everything else needs no reference counting. */
#define NR_HEAP_TAGS ((1u << T_ARRAY) | (1u << T_RECORD) | (1u << T_STRING) | (1u << T_FUNCTION) | (1u << T_FRAME))

static void nr_release_heap(Value v);

/* Inlined: for Ints, Bools and the like this is a single test. */
static inline void nr_release(Value v) {
    if ((1u << v.tag) & NR_HEAP_TAGS) nr_release_heap(v);
}

static void nr_release_heap(Value v) {
    if (v.tag == T_ARRAY) {
        if (--v.as.a->rc == 0) {
            if (!v.as.a->cls->scalar_elems)
                for (long k = 0; k < v.as.a->len; k++) nr_release(v.as.a->data[k]);
            free(v.as.a->data);
            free(v.as.a);
        }
    } else if (v.tag == T_RECORD) {
        Rec *r = v.as.r;
        if (--r->rc == 0) {
            for (int k = 0; k < r->cls->nfields; k++) nr_release(r->f[k]);
            free(r);
        }
    } else if (v.tag == T_STRING) {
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
static void nr_arr_clone(Value *self);

/* Inlined: the common case, an array with one owner, is a single test. */
static inline void nr_arr_unique(Value *self) {
    if (self->as.a->rc != 1) nr_arr_clone(self);
}

static void nr_arr_clone(Value *self) {
    Arr *a = self->as.a;
    Arr *c = nr_alloc(sizeof *c);
    c->rc = 1; c->len = a->len; c->cap = a->len; c->cls = a->cls;
    c->data = nr_alloc(sizeof(Value) * (size_t)a->len);
    if (a->cls->scalar_elems) {
        if (a->len) memcpy(c->data, a->data, sizeof(Value) * (size_t)a->len);
    } else {
        for (long k = 0; k < a->len; k++) c->data[k] = nr_retain(a->data[k]);
    }
    a->rc--;
    self->as.a = c;
}

static void nr_str_unique(Value *self) {
    Str *t = self->as.t;
    if (t->rc == 1) return;
    Str *c = nr_alloc(sizeof *c);
    c->rc = 1; c->len = t->len; c->cap = t->len;
    c->data = nr_alloc((size_t)t->len);
    if (t->len) memcpy(c->data, t->data, (size_t)t->len);
    t->rc--;
    self->as.t = c;
}

static void nr_rec_clone(Value *self) {
    Rec *r = self->as.r;
    int n = r->cls->nfields;
    Rec *c = nr_alloc(sizeof *c + sizeof(Value) * (size_t)n);
    c->rc = 1; c->cls = r->cls;
    for (int k = 0; k < n; k++) c->f[k] = nr_retain(r->f[k]);
    r->rc--;
    self->as.r = c;
}

static inline void nr_rec_unique(Value *self) {
    if (self->as.r->rc != 1) nr_rec_clone(self);
}

/* ---- classes and methods ---- */

struct NrMethod { int name; Value fn; struct NrMethod *next; };

static void nr_record_prototype(NrClass *cls);

/* `let IntArray Array`: a new class whose parent is Array.
 * `let Point Record`: a new class of records, with no fields yet. A copy of a
 * record class has its parent's fields, and may add more. */
static NrClass *nr_subclass(const char *name, NrClass *parent) {
    int record = parent->tag == T_RECORD;
    if (!record && !nr_inherits(parent, nrc_Array))
        nr_fail("let %s: only Record, Array and their copies can be copied into a new class", name);
    NrClass *c = nr_alloc(sizeof *c);
    memset(c, 0, sizeof *c);
    c->name = name; c->parent = parent; c->tag = record ? T_RECORD : parent->tag; c->elem = parent->elem;
    c->scalar_elems = parent->scalar_elems;
    if (record) {
        c->nfields = parent->nfields;
        c->field_names = nr_alloc(sizeof(int) * (size_t)c->nfields);
        c->field_classes = nr_alloc(sizeof(NrClass *) * (size_t)c->nfields);
        for (int k = 0; k < c->nfields; k++) {
            c->field_names[k] = parent->field_names[k];
            c->field_classes[k] = parent->field_classes[k];
        }
        nr_record_prototype(c);
    } else if (parent->prototype) {  /* a copy of a concrete array class: its own empty array */
        c->prototype = nr_alloc(sizeof *c->prototype);
        *c->prototype = nr_new_array(c);
    }
    return c;
}

/* A record class's prototype: each field holds its class's prototype. If one
 * of them has none, neither has the record: the class is abstract. */
static void nr_record_prototype(NrClass *cls) {
    /* For a record class, scalar_elems says every field is a plain number. */
    cls->scalar_elems = 1;
    for (int k = 0; k < cls->nfields; k++) {
        NrClass *f = cls->field_classes[k];
        if (f != nrc_Int && f != nrc_Float && f != nrc_Bool && f != nrc_Address) cls->scalar_elems = 0;
    }
    for (int k = 0; k < cls->nfields; k++)
        if (!cls->field_classes[k]->prototype) return;
    Rec *r = nr_alloc(sizeof *r + sizeof(Value) * (size_t)cls->nfields);
    r->rc = 1; r->cls = cls;
    for (int k = 0; k < cls->nfields; k++) r->f[k] = nr_retain(*cls->field_classes[k]->prototype);
    cls->prototype = nr_alloc(sizeof *cls->prototype);
    cls->prototype->tag = T_RECORD;
    cls->prototype->as.r = r;
}

/* `Point field x Int`: records of the class get one more field. */
static void nr_add_field(NrClass *cls, int name, NrClass *fcls) {
    if (cls->tag != T_RECORD) nr_fail("field: only a copy of Record can get fields");
    for (int k = 0; k < cls->nfields; k++)
        if (cls->field_names[k] == name) nr_fail("field: %s already has '%s'", cls->name, nr_names[name]);
    /* Fields are added only where the class is created, so the prototype is its
     * only instance. Drop it while its field count still matches the class. */
    if (cls->prototype) {
        nr_release(*cls->prototype);
        free(cls->prototype);
        cls->prototype = NULL;
    }
    int n = cls->nfields + 1;
    cls->field_names = realloc(cls->field_names, sizeof(int) * (size_t)n);
    cls->field_classes = realloc(cls->field_classes, sizeof(NrClass *) * (size_t)n);
    if (!cls->field_names || !cls->field_classes) nr_fail("out of memory");
    cls->field_names[n - 1] = name;
    cls->field_classes[n - 1] = fcls;
    cls->nfields = n;
    nr_record_prototype(cls);
}

/* `Point format [ text p | ... ]`: how append writes Points, and copies of Point. */
static void nr_set_format(NrClass *cls, Value fn) {
    if (fn.tag != T_FUNCTION || fn.as.f.nparams != 2)
        nr_fail("format: %s needs a block [ text value | ... ]", cls->name);
    nr_assign(&cls->format, fn);
}

/* The slot of a field, by name. */
static int nr_field_slot(const NrClass *cls, int name) {
    for (int k = 0; k < cls->nfields; k++)
        if (cls->field_names[k] == name) return k;
    nr_fail("path: %s has no field '%s'", cls->name, nr_names[name]);
    return -1;
}

/* `IntArray of Int`: the class's arrays hold only Ints. */
static void nr_class_of_elements(NrClass *cls, NrClass *elem) {
    if (cls->tag != T_ARRAY || cls == nrc_Array) nr_fail("of: only a copy of Array can get an element type");
    if (cls->elem) nr_fail("of: %s already holds %s", cls->name, cls->elem->name);
    cls->elem = elem;
    cls->scalar_elems = elem == nrc_Int || elem == nrc_Bool || elem == nrc_Address || elem == nrc_Float;
    cls->prototype = nr_alloc(sizeof *cls->prototype);
    *cls->prototype = nr_new_array(cls);
}

/* A class used as a value: a copy of its prototype. */
static Value nr_new_instance(NrClass *cls) {
    if (!cls->prototype) nr_fail("%s is abstract: it has no instance to copy", cls->name);
    return nr_retain(*cls->prototype);
}

/* `Class define name block`: mutates the class. */
static void nr_define(NrClass *cls, int name, Value fn) {
    if (fn.tag != T_FUNCTION || fn.as.f.nparams < 1)
        nr_fail("define %s: needs a block whose first parameter is the receiver", nr_names[name]);
    for (NrMethod *m = cls->methods; m; m = m->next)
        if (m->name == name) { nr_assign(&m->fn, fn); return; }
    NrMethod *m = nr_alloc(sizeof *m);
    m->name = name; m->fn = nr_retain(fn); m->next = cls->methods;
    cls->methods = m;
}

static void nr_send(Value *recv, int name, int nargs, Value *args) {
    NrMethod *m = NULL;
    for (NrClass *c = nr_class_of(*recv); c && !m; c = c->parent)
        for (m = c->methods; m && m->name != name; m = m->next) {}
    if (!m) nr_fail("%s does not understand '%s'", nr_type_name(*recv), nr_names[name]);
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
static void nr_bounds(int64_t i, long len);

/* ---- paths ----
 * root.a.b... Each step reads a field of a Frame or a record, or an element of an Array.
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
        } else if (cur.tag == T_RECORD) {
            if (s->is_int) nr_fail("path: a record has no field %lld", (long long)s->v);
            cur = cur.as.r->f[nr_field_slot(cur.as.r->cls, (int)s->v)];
        } else if (cur.tag == T_STRING && !s->is_int && s->v == NR_ID_LENGTH) {
            cur = nr_int(cur.as.t->len);
        } else {
            nr_fail("path: cannot step into %s", nr_tag_names[cur.tag]);
        }
    }
    return nr_retain(cur);
}

/* A one-step path with its index already resolved by the compiler. Arrays take
 * the fast path; frames, errors and indexes that live elsewhere take the slow one. */
static Value nr_path1(NrSlot *slots, int nslots, Value root, const NrSeg *seg, Value idx) {
    if (root.tag == T_ARRAY) {
        if (!seg->is_int && seg->v == NR_ID_LENGTH) return nr_int(root.as.a->len);
        if (idx.tag == T_INT && idx.as.i >= 0 && idx.as.i < root.as.a->len)
            return nr_retain(root.as.a->data[idx.as.i]);
    }
    return nr_path_get(slots, nslots, root, seg, 1);
}

/* A path as a receiver: ps.0.x add 1 changes the x inside ps, in place.
 * Every container on the way down is made unique first (a single test when
 * nothing is shared), so the change reaches no other copy. The pointer stays
 * valid while the message runs: it can change only its receiver. */

/* One step into an array, for a receiver. The index is checked first. */
static inline Value *nr_elem_ref(Value *arr, int64_t i) {
    if ((uint64_t)i >= (uint64_t)arr->as.a->len) nr_bounds(i, arr->as.a->len);
    nr_arr_unique(arr);
    return &arr->as.a->data[i];
}

/* One step into a record, for a receiver. */
static inline Value *nr_field_ref(Value *rec, int slot) {
    nr_rec_unique(rec);
    return &rec->as.r->f[slot];
}

static Value *nr_path_ref(NrSlot *slots, int nslots, Value *root, const NrSeg *segs, int n) {
    Value *cur = root;
    for (int k = 0; k < n; k++) {
        const NrSeg *s = &segs[k];
        if (cur->tag == T_ARRAY) {
            if (!s->is_int && s->v == NR_ID_LENGTH) nr_fail("path: a length cannot be changed");
            cur = nr_elem_ref(cur, nr_index_of(slots, nslots, NULL, s, cur->as.a));
        } else if (cur->tag == T_RECORD) {
            if (s->is_int) nr_fail("path: a record has no field %lld", (long long)s->v);
            cur = nr_field_ref(cur, nr_field_slot(cur->as.r->cls, (int)s->v));
        } else {
            nr_fail("path: cannot step into %s", nr_type_name(*cur));
        }
    }
    return cur;
}

/* ---- typed code ----
 * The compiler uses these where the checker proved the classes involved:
 * an array whose elements are Ints, Bools or Addresses, and an Int index. */

static void nr_bounds(int64_t i, long len) {
    nr_fail("path: index %lld out of bounds (length %ld)", (long long)i, len);
}

static inline Value nr_get_fast(Value arr, int64_t i) {
    if ((uint64_t)i >= (uint64_t)arr.as.a->len) nr_bounds(i, arr.as.a->len);
    return arr.as.a->data[i];
}

/* push, where the compiler proved the element's class: no class check. */
static inline void nr_push_fast(Value *self, Value v) {
    nr_arr_unique(self);
    Arr *a = self->as.a;
    if (a->len == a->cap) {
        a->cap = a->cap ? a->cap * 2 : 8;
        a->data = realloc(a->data, sizeof(Value) * (size_t)a->cap);
        if (!a->data) nr_fail("out of memory");
    }
    a->data[a->len++] = v;
}

static inline void nr_swap_fast(Value *arr, int64_t i, int64_t j) {
    long len = arr->as.a->len;
    if ((uint64_t)i >= (uint64_t)len) nr_bounds(i, len);
    if ((uint64_t)j >= (uint64_t)len) nr_bounds(j, len);
    nr_arr_unique(arr);
    Value *d = arr->as.a->data, t = d[i];
    d[i] = d[j];
    d[j] = t;
}

/* On entry to typed code: the value must be of the class it was compiled for. */
static void nr_guard(Value v, NrClass *cls, const char *name) {
    if (!nr_inherits(nr_class_of(v), cls))
        nr_fail("%s was compiled as %s, got %s", name, cls->name, nr_type_name(v));
}

/* ---- conditions ----
 * A condition is a block [ answer f | ... ]. The frame runs it with an unset
 * Bool as receiver and a copy of itself as f. Consumes c. */

static int nr_test(Value c, NrSlot *slots, int nslots) {
    int result = 0;
    if (c.tag == T_BOOL && c.as.i != NR_UNSET) {
        result = (int)c.as.i;
    } else if (c.tag == T_FUNCTION && c.as.f.nparams == 2) {
        Value frame = nr_snapshot(slots, nslots), answer = nr_ubool();
        c.as.f.fn(&answer, &frame, c.as.f.env);
        if (answer.tag != T_BOOL || answer.as.i == NR_UNSET) nr_fail("condition: the block did not set its answer");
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

/* ---- answers: comparisons set an unset Bool, once ---- */

static void nr_expect_unset(const Value *self, const char *op) {
    nr_expect(self, T_BOOL, op, "receiver");
    if (self->as.i != NR_UNSET) nr_fail("'%s': this answer is already set", op);
}

/* == on values: records, arrays and texts compare what they hold. */
static int nr_string_bytes(Value v, const char **data, long *len);

static int nr_equal(Value a, Value b, const char *op) {
    if (nr_class_of(a) != nr_class_of(b))
        nr_fail("'%s': cannot compare %s with %s", op, nr_type_name(a), nr_type_name(b));
    switch (a.tag) {
    case T_NIL: return 1;
    case T_INT: case T_BOOL: case T_ADDRESS: return a.as.i == b.as.i;
    case T_FLOAT: return a.as.d == b.as.d; /* NaN equals nothing, itself included */
    case T_STRING:
        return a.as.t == b.as.t || (a.as.t->len == b.as.t->len
                                    && (a.as.t->len == 0 || memcmp(a.as.t->data, b.as.t->data, (size_t)a.as.t->len) == 0));
    case T_ARRAY:
        if (a.as.a == b.as.a) return 1;
        if (a.as.a->len != b.as.a->len) return 0;
        for (long k = 0; k < a.as.a->len; k++) {
            Value x = a.as.a->data[k], y = b.as.a->data[k];
            if (nr_class_of(x) != nr_class_of(y) || !nr_equal(x, y, op)) return 0;
        }
        return 1;
    case T_RECORD:
        if (a.as.r == b.as.r) return 1;
        for (int k = 0; k < a.as.r->cls->nfields; k++) {
            Value x = a.as.r->f[k], y = b.as.r->f[k];
            if (nr_class_of(x) != nr_class_of(y) || !nr_equal(x, y, op)) return 0;
        }
        return 1;
    default:
        nr_fail("'%s': cannot compare %s values", op, nr_type_name(a));
        return 0;
    }
}

static void nr_compare(Value *self, Value a, Value b, const char *op, int kind) {
    nr_expect_unset(self, op);
    int ordered = kind < 4;
    if (!ordered) {
        int eq = nr_equal(a, b, op);
        *self = nr_bool(kind == 4 ? eq : !eq);
        return;
    }
    if (a.tag != b.tag || (a.tag != T_INT && a.tag != T_FLOAT))
        nr_fail("'%s': cannot compare %s with %s", op, nr_type_name(a), nr_type_name(b));
    if (a.tag == T_FLOAT) {
        double x = a.as.d, y = b.as.d;
        *self = nr_bool(kind == 0 ? x < y : kind == 1 ? x > y : kind == 2 ? x <= y : x >= y);
        return;
    }
    int64_t x = a.as.i, y = b.as.i;
    int r;
    switch (kind) {
    case 0: r = x < y; break;
    case 1: r = x > y; break;
    case 2: r = x <= y; break;
    default: r = x >= y; break;
    }
    *self = nr_bool(r);
}

/* Inlined condition blocks: the compiler proved the frame copy unnecessary. */
static const char *nr_op_names[] = {"<", ">", "<=", ">=", "==", "!="};
static int nr_test_cmp(int kind, Value a, Value b) {
    Value answer = nr_ubool();
    nr_compare(&answer, a, b, nr_op_names[kind], kind);
    nr_release(a);
    nr_release(b);
    return (int)answer.as.i;
}

static void nr_b_lt(Value *self, Value a, Value b) { nr_compare(self, a, b, "<", 0); }
static void nr_b_gt(Value *self, Value a, Value b) { nr_compare(self, a, b, ">", 1); }
static void nr_b_le(Value *self, Value a, Value b) { nr_compare(self, a, b, "<=", 2); }
static void nr_b_ge(Value *self, Value a, Value b) { nr_compare(self, a, b, ">=", 3); }
static void nr_b_eq(Value *self, Value a, Value b) { nr_compare(self, a, b, "==", 4); }
static void nr_b_ne(Value *self, Value a, Value b) { nr_compare(self, a, b, "!=", 5); }

/* answer is value Type */
/* `answer is v Point`: v is a Point, exactly; a copy of Point is a class of its
 * own. Everything is an Object. */
static int nr_is(Value v, NrClass *cls) { return cls == nrc_Object || nr_class_of(v) == cls; }

static void nr_b_is(Value *self, Value v, NrClass *cls) {
    nr_expect_unset(self, "is");
    *self = nr_bool(nr_is(v, cls));
}

static int nr_test_is(Value v, NrClass *cls) {
    int r = nr_is(v, cls);
    nr_release(v);
    return r;
}

/* ---- Int ---- */

static void nr_int_op(Value *self, Value a, const char *name) {
    nr_expect(self, T_INT, name, "receiver");
    nr_expect(&a, T_INT, name, "argument");
}

/* add, sub, mul and div work on Ints and on Floats, never mixed. 1 for Floats. */
static int nr_num_op(Value *self, Value a, const char *name) {
    if (self->tag == T_FLOAT) {
        nr_expect(&a, T_FLOAT, name, "argument");
        return 1;
    }
    nr_int_op(self, a, name);
    return 0;
}

static void nr_b_add(Value *self, Value a) {
    if (nr_num_op(self, a, "+")) self->as.d += a.as.d; else self->as.i += a.as.i;
}
static void nr_b_sub(Value *self, Value a) {
    if (nr_num_op(self, a, "-")) self->as.d -= a.as.d; else self->as.i -= a.as.i;
}
static void nr_b_mul(Value *self, Value a) {
    if (nr_num_op(self, a, "*")) self->as.d *= a.as.d; else self->as.i *= a.as.i;
}
/* Float division follows IEEE 754: by zero gives an infinity or NaN. */
static void nr_b_div(Value *self, Value a) {
    if (nr_num_op(self, a, "/")) { self->as.d /= a.as.d; return; }
    if (a.as.i == 0) nr_fail("/: division by zero");
    self->as.i /= a.as.i;
}
static void nr_b_mod(Value *self, Value a) {
    nr_int_op(self, a, "%");
    if (a.as.i == 0) nr_fail("%%: division by zero");
    self->as.i %= a.as.i;
}

/* ---- Float ---- */

static void nr_b_sqrt(Value *self) { nr_expect(self, T_FLOAT, "sqrt", "receiver"); self->as.d = sqrt(self->as.d); }
static void nr_b_floor(Value *self) { nr_expect(self, T_FLOAT, "floor", "receiver"); self->as.d = floor(self->as.d); }
static void nr_b_ceil(Value *self) { nr_expect(self, T_FLOAT, "ceil", "receiver"); self->as.d = ceil(self->as.d); }
static void nr_b_round(Value *self) { nr_expect(self, T_FLOAT, "round", "receiver"); self->as.d = round(self->as.d); }
static void nr_b_truncate(Value *self) {
    nr_expect(self, T_FLOAT, "truncate", "receiver");
    self->as.d = trunc(self->as.d);
}

/* `f fromInt n`: the Float closest to n. */
static void nr_b_fromInt(Value *self, Value n) {
    nr_expect(self, T_FLOAT, "fromInt", "receiver");
    nr_expect(&n, T_INT, "fromInt", "argument");
    self->as.d = (double)n.as.i;
}

/* `n fromFloat f`: f without its fraction. It must fit in an Int. */
static void nr_b_fromFloat(Value *self, Value f) {
    nr_expect(self, T_INT, "fromFloat", "receiver");
    nr_expect(&f, T_FLOAT, "fromFloat", "argument");
    double t = trunc(f.as.d);
    if (!(t >= -9223372036854775808.0 && t < 9223372036854775808.0))
        nr_fail("fromFloat: %g does not fit in an Int", f.as.d);
    self->as.i = (int64_t)t;
}

/* ---- Any value ---- */

/* `x := value`: replace the value, keeping its class. */
static void nr_b_assign(Value *self, Value a) {
    if (nr_class_of(*self) != nr_class_of(a))
        nr_fail(":=: this is %s, cannot hold %s", nr_type_name(*self), nr_type_name(a));
    nr_assign(self, a);
}

/* `let name value`: the first let fixes the local's class. */
static void nr_let(Value *dst, Value a, const char *name) {
    if (dst->tag != T_NIL && nr_class_of(*dst) != nr_class_of(a))
        nr_fail("let %s: it holds %s, cannot hold %s", name, nr_type_name(*dst), nr_type_name(a));
    nr_assign(dst, a);
}

/* `let p Point`, where the compiler proved p holds Points: if p already has a
 * record of its own (nobody shares it), reset its fields from the prototype
 * in place instead of copying the prototype and cloning it on the first
 * change. In a loop, this makes a record per pass without allocating. */
static void nr_let_new(Value *dst, NrClass *cls, const char *name) {
    if (dst->tag == T_RECORD && dst->as.r->cls == cls && dst->as.r->rc == 1 && cls->prototype) {
        Rec *r = dst->as.r, *p = cls->prototype->as.r;
        if (cls->scalar_elems) {  /* only Ints, Floats, Bools, Addresses: nothing to count */
            memcpy(r->f, p->f, sizeof(Value) * (size_t)cls->nfields);
            return;
        }
        for (int k = 0; k < cls->nfields; k++) nr_assign(&r->f[k], p->f[k]);
        return;
    }
    Value v = nr_new_instance(cls);
    nr_let(dst, v, name);
    nr_release(v);
}

/* ---- Bool ---- */

static void nr_b_not(Value *self) { nr_expect(self, T_BOOL, "!", "receiver"); self->as.i = !self->as.i; }
static void nr_b_and(Value *self, Value a) {
    nr_expect(self, T_BOOL, "&&", "receiver"); nr_expect(&a, T_BOOL, "&&", "argument");
    self->as.i = self->as.i && a.as.i;
}
static void nr_b_or(Value *self, Value a) {
    nr_expect(self, T_BOOL, "||", "receiver"); nr_expect(&a, T_BOOL, "||", "argument");
    self->as.i = self->as.i || a.as.i;
}

/* ---- Array ---- */

static void nr_check_index(const Arr *a, Value i, const char *name) {
    nr_expect(&i, T_INT, name, "index");
    if (i.as.i < 0 || i.as.i >= a->len)
        nr_fail("%s: index %lld out of bounds (length %ld)", name, (long long)i.as.i, a->len);
}

/* The array's class decides what it may hold. */
static void nr_check_elem(Arr *a, Value v, const char *name) {
    if (a->cls->elem && !nr_inherits(nr_class_of(v), a->cls->elem))
        nr_fail("%s: %s holds %s, got %s", name, a->cls->name, a->cls->elem->name, nr_type_name(v));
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
/* `items pop`: drop the last element. Read it first, as items.last. */
static void nr_b_pop(Value *self) {
    nr_expect(self, T_ARRAY, "pop", "receiver");
    if (self->as.a->len == 0) nr_fail("pop: %s is empty", nr_type_name(*self));
    nr_arr_unique(self);
    Arr *a = self->as.a;
    nr_release(a->data[--a->len]);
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
/* ---- sources: what each, collect and fold step through ----
 * An array's elements, or a Range's Ints: from, from + step, ... up to, but not
 * including, until. A negative step counts down. Range is a record class made at
 * start-up, with step 1; the prelude gives it its messages. */

static NrClass *nrc_Range;
/* Requests to the network and to files: records, made at start-up like Range. */
static NrClass *nrc_Listen, *nrc_FileWrite;

/* How many Ints a Range has, from its three fields. */
static inline long nr_range_len(int64_t from, int64_t until, int64_t step) {
    if (step == 1) return until > from ? (long)(until - from) : 0;
    if (step > 0) return until > from ? (long)((until - from + step - 1) / step) : 0;
    if (step < 0) return from > until ? (long)((from - until - step - 1) / -step) : 0;
    nr_fail("for: a Range's step cannot be 0");
    return 0;
}

/* An Int argument the compiler couldn't prove: check it, and take its number. */
static int64_t nr_as_int(Value v, const char *name) {
    nr_expect(&v, T_INT, name, "argument");
    return v.as.i;
}

static long nr_source_len_slow(Value src, const char *name) {
    if (src.tag == T_STRING) return src.as.t->len;
    if (src.tag == T_RECORD && nr_inherits(src.as.r->cls, nrc_Range)) {
        int64_t from = src.as.r->f[0].as.i, until = src.as.r->f[1].as.i, step = src.as.r->f[2].as.i;
        if (step > 0) return until > from ? (long)((until - from + step - 1) / step) : 0;
        if (step < 0) return from > until ? (long)((from - until - step - 1) / -step) : 0;
        nr_fail("%s: a Range's step cannot be 0", name);
    }
    nr_fail("%s: expected an array, a Range or a String to step through, got %s", name, nr_type_name(src));
    return 0;
}

/* How many elements a source has. Inlined: arrays and Ranges that count by 1
 * take a single test. */
static inline long nr_source_len(Value src, const char *name) {
    if (src.tag == T_ARRAY) return src.as.a->len;
    if (src.tag == T_RECORD && src.as.r->cls == nrc_Range && src.as.r->f[2].as.i == 1) {
        int64_t n = src.as.r->f[1].as.i - src.as.r->f[0].as.i;
        return n > 0 ? (long)n : 0;
    }
    return nr_source_len_slow(src, name);
}

/* Element k of a source. Borrowed: the source keeps it. */
static inline Value nr_source_at(Value src, long k) {
    switch (src.tag) {
    case T_ARRAY: return src.as.a->data[k];
    case T_STRING: return nr_int((unsigned char)src.as.t->data[k]);  /* a String's bytes */
    default: return nr_int(src.as.r->f[0].as.i + k * src.as.r->f[2].as.i);
    }
}

static void nr_expect_block(Value f, int nparams, const char *name, const char *shape) {
    if (f.tag != T_FUNCTION || f.as.f.nparams != nparams) nr_fail("%s: the block must be %s", name, shape);
}

/* `source each [ element | ... ]`: run the block on a copy of each element. */
static void nr_b_each(Value *self, Value f) {
    nr_expect_block(f, 1, "each", "[ element | ... ]");
    Value src = nr_retain(*self);
    long n = nr_source_len(src, "each");
    for (long k = 0; k < n; k++) {
        Value element = nr_retain(nr_source_at(src, k));
        f.as.f.fn(&element, NULL, f.as.f.env);
        nr_release(element);
    }
    nr_release(src);
}

/* `items map [ element | ... ]`: change every element in place. Each one is
 * the block's receiver, so it keeps its class. */
static void nr_b_map(Value *self, Value f) {
    nr_expect(self, T_ARRAY, "map", "receiver");
    nr_expect_block(f, 1, "map", "[ element | ... ]");
    nr_arr_unique(self);
    /* The block can change only its element: the array stays where it is. */
    for (long k = 0; k < self->as.a->len; k++) f.as.f.fn(&self->as.a->data[k], NULL, f.as.f.env);
}

/* `items collect source [ item element | ... ]`: one new item per element of the
 * source. Each starts as a copy of the item class's prototype; the block fills it in. */
static void nr_b_collect(Value *self, Value src, Value f) {
    nr_expect(self, T_ARRAY, "collect", "receiver");
    nr_expect_block(f, 2, "collect", "[ item element | ... ]");
    NrClass *elem = self->as.a->cls->elem;
    if (!elem || !elem->prototype)
        nr_fail("collect: %s holds %s, which has no instance to start from",
                self->as.a->cls->name, elem ? elem->name : "Object");
    long n = nr_source_len(src, "collect");
    for (long k = 0; k < n; k++) {
        Value item = nr_new_instance(elem), element = nr_source_at(src, k);
        f.as.f.fn(&item, &element, f.as.f.env);
        nr_b_push(self, item);
        nr_release(item);
    }
}

/* `range from 2`, `range until 10`, `range by 2`: set a Range's fields. */
static void nr_range_set(Value *self, Value n, int slot, const char *name) {
    if (self->tag != T_RECORD || !nr_inherits(self->as.r->cls, nrc_Range))
        nr_fail("%s: the receiver must be a Range, got %s", name, nr_type_name(*self));
    nr_expect(&n, T_INT, name, "argument");
    nr_rec_unique(self);
    self->as.r->f[slot] = n;
}
static void nr_b_from(Value *self, Value n) { nr_range_set(self, n, 0, "from"); }
static void nr_b_until(Value *self, Value n) { nr_range_set(self, n, 1, "until"); }
static void nr_b_by(Value *self, Value n) { nr_range_set(self, n, 2, "by"); }

/* `found find source [ answer element | ... ]`: the receiver becomes the first
 * element the condition block answers true for, and the search stops there.
 * If there is none, the receiver stays as it was. */
static void nr_b_find(Value *self, Value src, Value f) {
    nr_expect_block(f, 2, "find", "[ answer element | ... ]");
    long n = nr_source_len(src, "find");
    for (long k = 0; k < n; k++) {
        Value answer = nr_ubool(), element = nr_source_at(src, k);
        f.as.f.fn(&answer, &element, f.as.f.env);
        if (answer.tag != T_BOOL || answer.as.i == NR_UNSET) nr_fail("find: the block did not set its answer");
        if (answer.as.i) { nr_b_assign(self, element); return; }
    }
}

/* `total fold source [ total element | ... ]`: the receiver takes in every element. */
static void nr_b_fold(Value *self, Value src, Value f) {
    nr_expect_block(f, 2, "fold", "[ receiver element | ... ]");
    long n = nr_source_len(src, "fold");
    for (long k = 0; k < n; k++) {
        Value element = nr_source_at(src, k);
        f.as.f.fn(self, &element, f.as.f.env);
    }
}

/* Keep the elements for which the condition block [ answer element | ... ] answers true. */
static void nr_b_filter(Value *self, Value f) {
    nr_expect(self, T_ARRAY, "filter", "receiver");
    nr_expect(&f, T_FUNCTION, "filter", "argument");
    if (f.as.f.nparams != 2) nr_fail("filter: the block must be [ answer element | ... ]");
    Value src = nr_retain(*self), out = nr_new_array(src.as.a->cls);
    for (long k = 0; k < src.as.a->len; k++) {
        Value answer = nr_ubool(), element = nr_retain(src.as.a->data[k]);
        f.as.f.fn(&answer, &element, f.as.f.env);
        if (answer.as.i == NR_UNSET) nr_fail("filter: the block did not set its answer");
        if (answer.as.i) nr_b_push(&out, element);
        nr_release(element);
    }
    nr_assign(self, out);
    nr_release(out);
    nr_release(src);
}

/* ---- String: a copy-on-write string builder ---- */

static void nr_str_append(Value *self, const char *s, size_t n) {
    nr_str_unique(self);
    Str *t = self->as.t;
    if (t->len + (long)n > t->cap) {
        while (t->len + (long)n > t->cap) t->cap = t->cap ? t->cap * 2 : 64;
        t->data = realloc(t->data, (size_t)t->cap);
        if (!t->data) nr_fail("out of memory");
    }
    memcpy(t->data + t->len, s, n);
    t->len += (long)n;
}

/* `text append value`: the value's class says how, with its format block,
 * the nearest one on the class or its parents. The prelude gives every
 * built-in class one, written with the primitives below. */
static void nr_b_append(Value *self, Value v) {
    nr_expect(self, T_STRING, "append", "receiver");
    NrClass *c = nr_class_of(v);
    while (c && c->format.tag != T_FUNCTION) c = c->parent;
    if (!c) nr_fail("append: %s has no format", nr_type_name(v));
    Value fn = nr_retain(c->format), arg = nr_retain(v);
    fn.as.f.fn(self, &arg, fn.as.f.env);
    nr_release(arg);
    nr_release(fn);
    if (self->tag != T_STRING) nr_fail("format: %s's block left its receiver %s", c->name, nr_type_name(*self));
}

/* ---- formatting primitives: they write, and never dispatch ---- */

/* `text appendDecimal n` */
static void nr_b_appendDecimal(Value *self, Value v) {
    nr_expect(self, T_STRING, "appendDecimal", "receiver");
    nr_expect(&v, T_INT, "appendDecimal", "argument");
    char buf[24];
    int n = snprintf(buf, sizeof buf, "%lld", (long long)v.as.i);
    nr_str_append(self, buf, (size_t)n);
}

/* `text appendFloat x`: the shortest digits that read back as x, always
 * with a point or an exponent, so 2.0 doesn't look like an Int. */
static void nr_b_appendFloat(Value *self, Value v) {
    nr_expect(self, T_STRING, "appendFloat", "receiver");
    nr_expect(&v, T_FLOAT, "appendFloat", "argument");
    char buf[40];
    double d = v.as.d;
    if (isnan(d)) { nr_str_append(self, "nan", 3); return; }
    if (isinf(d)) { nr_str_append(self, d < 0 ? "-inf" : "inf", d < 0 ? 4 : 3); return; }
    int n = 0;
    for (int digits = 1; digits <= 17; digits++) {
        n = snprintf(buf, sizeof buf, "%.*g", digits, d);
        if (strtod(buf, NULL) == d) break;
    }
    if (!strpbrk(buf, ".e")) { buf[n++] = '.'; buf[n++] = '0'; buf[n] = 0; }
    nr_str_append(self, buf, (size_t)n);
}

/* `text appendString s`: the bytes of another String. */
static void nr_b_appendString(Value *self, Value v) {
    nr_expect(self, T_STRING, "appendString", "receiver");
    nr_expect(&v, T_STRING, "appendString", "argument");
    nr_str_append(self, v.as.t->data, (size_t)v.as.t->len);
}

/* `text appendAddress a`: "nowhere", or "address 3". */
static void nr_b_appendAddress(Value *self, Value v) {
    nr_expect(self, T_STRING, "appendAddress", "receiver");
    nr_expect(&v, T_ADDRESS, "appendAddress", "argument");
    char buf[32];
    int64_t a = v.as.i;
    int n = a < 0 ? snprintf(buf, sizeof buf, "nowhere")
          : NR_GEN(a) == 0 ? snprintf(buf, sizeof buf, "address %lld", (long long)a)
          : snprintf(buf, sizeof buf, "address %lld.%lld", (long long)NR_SLOT(a), (long long)NR_GEN(a));
    nr_str_append(self, buf, (size_t)n);
}

/* `text appendFields r`: {x: 3, y: 4}, each field by its own format. */
static void nr_b_appendFields(Value *self, Value v) {
    nr_expect(self, T_STRING, "appendFields", "receiver");
    if (v.tag != T_RECORD) nr_fail("appendFields: expected a record, got %s", nr_type_name(v));
    nr_str_append(self, "{", 1);
    for (int k = 0; k < v.as.r->cls->nfields; k++) {
        const char *name = nr_names[v.as.r->cls->field_names[k]];
        if (k) nr_str_append(self, ", ", 2);
        nr_str_append(self, name, strlen(name));
        nr_str_append(self, ": ", 2);
        nr_b_append(self, v.as.r->f[k]);
    }
    nr_str_append(self, "}", 1);
}

/* ---- reading Strings ----
 * Positions count bytes. */

/* The bytes of a String. 0 for any other value. */
static int nr_string_bytes(Value v, const char **data, long *len) {
    if (v.tag == T_STRING) { *data = v.as.t->data; *len = v.as.t->len; return 1; }
    return 0;
}

static void nr_expect_string(Value v, const char *name, const char **data, long *len) {
    if (!nr_string_bytes(v, data, len)) nr_fail("%s: expected a String, got %s", name, nr_type_name(v));
}

/* Where needle first occurs in text at or after from, or -1. */
static long nr_string_find(const char *text, long n, const char *needle, long m, long from) {
    for (long k = from; k + m <= n; k++)
        if (m == 0 || memcmp(text + k, needle, (size_t)m) == 0) return k;
    return -1;
}

/* `parts split text separator`: push the pieces of text between separators. */
static void nr_b_split(Value *self, Value text, Value sep) {
    nr_expect(self, T_ARRAY, "split", "receiver");
    const char *t, *p;
    long n, m;
    nr_expect_string(text, "split", &t, &n);
    nr_expect_string(sep, "split", &p, &m);
    if (m == 0) nr_fail("split: the separator is empty");
    long start = 0;
    for (;;) {
        long at = nr_string_find(t, n, p, m, start), end = at < 0 ? n : at;
        Value part = nr_new_string();
        if (end > start) nr_str_append(&part, t + start, (size_t)(end - start));
        nr_b_push(self, part);
        nr_release(part);
        if (at < 0) break;
        start = at + m;
    }
}

/* `position indexOf text needle`: where needle first occurs. Unchanged if it doesn't. */
static void nr_b_indexOf(Value *self, Value text, Value needle) {
    nr_expect(self, T_INT, "indexOf", "receiver");
    const char *t, *p;
    long n, m;
    nr_expect_string(text, "indexOf", &t, &n);
    nr_expect_string(needle, "indexOf", &p, &m);
    long at = nr_string_find(t, n, p, m, 0);
    if (at >= 0) self->as.i = at;
}

/* `part slice text from until`: part becomes the bytes from up to, not including, until. */
static void nr_b_slice(Value *self, Value text, Value from, Value until) {
    nr_expect(self, T_STRING, "slice", "receiver");
    nr_expect(&from, T_INT, "slice", "start");
    nr_expect(&until, T_INT, "slice", "end");
    const char *t;
    long n;
    nr_expect_string(text, "slice", &t, &n);
    if (from.as.i < 0 || from.as.i > until.as.i || until.as.i > n)
        nr_fail("slice: %lld until %lld is outside 0 until %ld", (long long)from.as.i, (long long)until.as.i, n);
    Value part = nr_new_string();
    if (until.as.i > from.as.i) nr_str_append(&part, t + from.as.i, (size_t)(until.as.i - from.as.i));
    nr_assign(self, part);
    nr_release(part);
}

/* `text toLowerCase`: ASCII letters only; other bytes stay. */
static void nr_b_toLowerCase(Value *self) {
    nr_expect(self, T_STRING, "toLowerCase", "receiver");
    nr_str_unique(self);
    Str *t = self->as.t;
    for (long k = 0; k < t->len; k++)
        if (t->data[k] >= 'A' && t->data[k] <= 'Z') t->data[k] += 'a' - 'A';
}

static int nr_space(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

/* `text trim`: drop spaces, tabs, carriage returns and newlines from both ends. */
static void nr_b_trim(Value *self) {
    nr_expect(self, T_STRING, "trim", "receiver");
    Str *t = self->as.t;
    long start = 0, end = t->len;
    while (start < end && nr_space(t->data[start])) start++;
    while (end > start && nr_space(t->data[end - 1])) end--;
    if (start == 0 && end == t->len) return;
    nr_str_unique(self);
    t = self->as.t;
    memmove(t->data, t->data + start, (size_t)(end - start));
    t->len = end - start;
}

/* `n parse text`: n becomes the number text spells, the whole of it. Unchanged if
 * text isn't one: an Int receiver reads an Int, a Float receiver a Float. */
static void nr_b_parse(Value *self, Value text) {
    const char *t;
    long n;
    nr_expect_string(text, "parse", &t, &n);
    char buf[64];
    if (n == 0 || n >= (long)sizeof buf) return;
    memcpy(buf, t, (size_t)n);
    buf[n] = 0;
    char *end;
    errno = 0;
    if (self->tag == T_INT) {
        long long v = strtoll(buf, &end, 10);
        if (*end == 0 && errno == 0 && !nr_space(buf[0]) && buf[0] != '+') self->as.i = v;
    } else if (self->tag == T_FLOAT) {
        double v = strtod(buf, &end);
        if (*end == 0 && !nr_space(buf[0]) && buf[0] != '+') self->as.d = v;
    } else {
        nr_fail("parse: the receiver must be an Int or a Float, got %s", nr_type_name(*self));
    }
}

/* ---- mailboxes ----
 * Every address names a mailbox. An actor's mailbox has a handler block
 * [ state message sender | ... ] that runs once per message, on the
 * actor's state. A frame gets a mailbox when it first sends or receives.
 *
 * Every actor is a task: a coroutine with its own stack. A task that
 * receives on an empty mailbox yields to the scheduler and is woken when a
 * message arrives, so any number of tasks can wait at once, and they resume
 * in whatever order their messages come. The main program runs on the
 * process stack, and the scheduler runs there too: while main waits, or
 * after it ends.
 *
 * Built-in mailboxes: address 0 is the console, address 1 the network,
 * and every client connection gets an address of its own. Messages to them
 * are handled at once, when they are sent. */

typedef enum { NR_PLAIN, NR_ACTOR, NR_CONSOLE, NR_NETWORK, NR_SOCKET, NR_FILES } NrKind;
/* What a connection does with what it reads: keep it until asked, send every
 * line to its owner as it arrives, or answer one request at a time. */
enum { NR_HOLD, NR_PUSH, NR_PULL };

typedef struct NrTask {
    mco_coro *co;
    int64_t addr;        /* the actor's address */
    int queued;          /* in the run queue */
    struct NrTask *next; /* run queue */
} NrTask;

typedef struct NrMsg { Value body; int64_t sender; struct NrMsg *next; } NrMsg;
typedef struct {
    NrMsg *head, *tail;
    NrKind kind;
    int64_t gen;         /* bumped when the mailbox is freed: older addresses no longer reach it */
    NrTask *waiter;      /* the task blocked until this mailbox gets a message */
    Value state, handler;
    int fd;              /* socket */
    int64_t owner;       /* socket: who receives its data */
    int mode;            /* socket: NR_HOLD, NR_PUSH or NR_PULL */
    int pending;         /* socket: the owner asked and has no answer yet */
    long want;           /* socket: what it asked for: 0 a line, n > 0 that many bytes */
    char *buf; long blen, bcap; /* socket: a partial line */
} NrMailbox;

/* An address is a mailbox slot and the slot's generation: gen << 32 | slot.
 * When a frame ends or a socket closes, its mailbox is freed: the slot's
 * generation goes up and the slot is reused. Addresses with the old
 * generation reach nothing, so messages to them are dropped, as they would
 * be to a finished frame, and never reach whoever has the slot now.
 * -1 is nowhere. The console and the network keep 0 and 1. */
static NrMailbox *nr_boxes;
static int64_t nr_nboxes, nr_capboxes;
static int64_t *nr_free_slots, nr_nfree, nr_capfree;
#define NR_CONSOLE_ADDR 0
#define NR_NETWORK_ADDR 1
#define NR_FILES_ADDR 2

static Value nr_address(int64_t id) { Value v; v.tag = T_ADDRESS; v.as.i = id; return v; }

/* The mailbox an address names, or NULL if it is nowhere or was freed. */
static NrMailbox *nr_box(int64_t addr) {
    if (addr < 0 || NR_SLOT(addr) >= nr_nboxes) return NULL;
    NrMailbox *b = &nr_boxes[NR_SLOT(addr)];
    return b->gen == NR_GEN(addr) ? b : NULL;
}

/* The mailbox of a live address: a frame's own, an actor's, a socket's. */
#define NR_BOX(addr) (&nr_boxes[NR_SLOT(addr)])

static Value nr_new_address(void) {
    int64_t slot;
    if (nr_nfree) {
        slot = nr_free_slots[--nr_nfree];
    } else {
        if (nr_nboxes == nr_capboxes) {
            nr_capboxes = nr_capboxes ? nr_capboxes * 2 : 16;
            nr_boxes = realloc(nr_boxes, sizeof(NrMailbox) * (size_t)nr_capboxes);
            if (!nr_boxes) nr_fail("out of memory");
        }
        slot = nr_nboxes++;
        nr_boxes[slot].gen = 0;
    }
    NrMailbox *b = &nr_boxes[slot];
    int64_t gen = b->gen;
    memset(b, 0, sizeof *b);
    b->gen = gen;
    b->state = nr_nil(); b->handler = nr_nil(); b->fd = -1;
    return nr_address(gen << 32 | slot);
}

/* ---- the run queue: tasks ready to continue, in the order they became ready ---- */

static NrTask *nr_runq_head, *nr_runq_tail;
static NrTask *nr_current; /* the running task; NULL on the main program's stack */

static void nr_runq_push(NrTask *t) {
    if (t->queued) return;
    t->queued = 1;
    t->next = NULL;
    if (nr_runq_tail) nr_runq_tail->next = t; else nr_runq_head = t;
    nr_runq_tail = t;
}

static NrTask *nr_runq_pop(void) {
    NrTask *t = nr_runq_head;
    if (t) {
        nr_runq_head = t->next;
        if (!nr_runq_head) nr_runq_tail = NULL;
        t->queued = 0;
    }
    return t;
}

/* Suspend the running task until mailbox id gets a message. */
static void nr_block_on(int64_t id) {
    NR_BOX(id)->waiter = nr_current;
    if (mco_yield(nr_current->co) != MCO_SUCCESS) nr_fail("internal: cannot yield");
}

static void nr_enqueue(int64_t to, Value body, int64_t sender) {
    NrMailbox *b = nr_box(to);
    if (!b) return;
    NrMsg *m = nr_alloc(sizeof *m);
    m->body = nr_retain(body); m->sender = sender; m->next = NULL;
    if (b->tail) b->tail->next = m; else b->head = m;
    b->tail = m;
    if (b->waiter) { NrTask *t = b->waiter; b->waiter = NULL; nr_runq_push(t); }
}

static NrMsg *nr_dequeue(int64_t id) {
    NrMailbox *b = NR_BOX(id);
    NrMsg *m = b->head;
    if (m) { b->head = m->next; if (!b->head) b->tail = NULL; }
    return m;
}

static void nr_drop(NrMsg *m) { nr_release(m->body); free(m); }

/* Free a mailbox: drop its messages and let its slot be reused. */
static void nr_kill(int64_t id) {
    NrMsg *m;
    while ((m = nr_dequeue(id))) nr_drop(m);
    NrMailbox *b = NR_BOX(id);
    b->gen = (b->gen + 1) & NR_GEN_MASK;
    if (nr_nfree == nr_capfree) {
        nr_capfree = nr_capfree ? nr_capfree * 2 : 16;
        nr_free_slots = realloc(nr_free_slots, sizeof(int64_t) * (size_t)nr_capfree);
        if (!nr_free_slots) nr_fail("out of memory");
    }
    nr_free_slots[nr_nfree++] = NR_SLOT(id);
}

/* A frame's own address, created on first use. */
static int64_t nr_frame_address(int64_t *addr) {
    if (*addr < 0) *addr = nr_new_address().as.i;
    return *addr;
}

static void nr_frame_exit(int64_t addr) {
    if (addr >= 0) nr_kill(addr);
}

static void nr_console_print(Value v);
static void nr_net_listen(Value req);
static void nr_socket_write(int64_t id, Value body);
static void nr_socket_deliver(int64_t id);
static Value nr_files_request(Value body);

/* frame send address message */
static void nr_send_msg(int64_t *self_addr, Value to, Value body) {
    nr_expect(&to, T_ADDRESS, "send", "address");
    int64_t id = to.as.i;
    if (id < 0) nr_fail("send: this address is nowhere; bind it with actor first");
    NrMailbox *b = nr_box(id);
    if (!b) return; /* a finished frame or a closed connection */
    switch (b->kind) {
    case NR_CONSOLE: nr_console_print(body); return;
    case NR_NETWORK: nr_net_listen(body); return;
    case NR_FILES: {
        /* Answered at once, to the sending frame. Make its address before the
         * reply: making it may move the mailboxes. */
        int64_t me = nr_frame_address(self_addr);
        Value reply = nr_files_request(body);
        nr_enqueue(me, reply, NR_FILES_ADDR);
        nr_release(reply);
        return;
    }
    case NR_SOCKET:
        if ((body.tag == T_ADDRESS && body.as.i == id) || body.tag == T_INT) {
            /* Attach (its own address): every line comes to this frame. Ask (an Int):
             * 0 for the next line, n > 0 for the next n bytes. Get the frame's address
             * before looking at the mailbox again: making it may move the mailboxes. */
            int64_t me = nr_frame_address(self_addr);
            if (body.tag == T_INT && body.as.i < 0) nr_fail("send: a connection can't be asked for %lld bytes", (long long)body.as.i);
            b = NR_BOX(id);
            b->owner = me;
            b->mode = body.tag == T_INT ? NR_PULL : NR_PUSH;
            b->pending = body.tag == T_INT;
            b->want = body.tag == T_INT ? (long)body.as.i : 0;
            nr_socket_deliver(id);
        } else {
            nr_socket_write(id, body);
        }
        return;
    default: nr_enqueue(id, body, nr_frame_address(self_addr));
    }
}

/* Size of each actor's stack, the same as the main thread's. It is only
 * reserved: pages get memory once the actor's frames reach them. */
#define NR_ACTOR_STACK (8 * 1024 * 1024)

/* minicoro puts its own bookkeeping (saved registers included) at the low end
 * of the allocation, right below the stack. A no-access guard page under it
 * makes an overflow fault at once instead of silently corrupting a task. */
static size_t nr_page_size(void) {
    static size_t page;
    if (!page) page = (size_t)sysconf(_SC_PAGESIZE);
    return page;
}

static void *nr_stack_alloc(size_t size, void *data) {
    (void)data;
    size_t page = nr_page_size();
    char *p = mmap(NULL, size + page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (p == MAP_FAILED) return NULL;
    if (mprotect(p, page, PROT_NONE) != 0) { munmap(p, size + page); return NULL; }
    return p + page;
}

static void nr_stack_free(void *ptr, size_t size, void *data) {
    (void)data;
    size_t page = nr_page_size();
    munmap((char *)ptr - page, size + page);
}

/* An actor's task: run the handler once per message, forever. */
static void nr_actor_main(mco_coro *co) {
    NrTask *t = mco_get_user_data(co);
    for (;;) {
        NrMsg *m = nr_dequeue(t->addr);
        if (!m) { nr_block_on(t->addr); continue; }
        Value handler = nr_retain(NR_BOX(t->addr)->handler);
        Value args[2] = {m->body, nr_address(m->sender)};
        Value state = NR_BOX(t->addr)->state; /* moved out while the handler runs */
        NR_BOX(t->addr)->state = nr_nil();
        handler.as.f.fn(&state, args, handler.as.f.env);
        NR_BOX(t->addr)->state = state; /* look it up again: nr_boxes may have moved */
        nr_release(handler);
        nr_drop(m);
        /* One message per turn, so a busy actor can't starve the others. */
        if (NR_BOX(t->addr)->head) {
            nr_runq_push(t);
            if (mco_yield(co) != MCO_SUCCESS) nr_fail("internal: cannot yield");
        }
    }
}

/* address actor state [ state message sender | ... ]
 * The receiver becomes a new address, bound to a new actor. */
static void nr_b_actor(Value *self, Value state, Value handler) {
    nr_expect(self, T_ADDRESS, "actor", "receiver");
    if (handler.tag != T_FUNCTION || handler.as.f.nparams != 3)
        nr_fail("actor: the handler must be a block [ state message sender | ... ]");
    *self = nr_new_address();
    NrMailbox *b = NR_BOX(self->as.i);
    b->kind = NR_ACTOR;
    b->state = nr_retain(state);
    b->handler = nr_retain(handler);

    NrTask *t = nr_alloc(sizeof *t);
    memset(t, 0, sizeof *t);
    t->addr = self->as.i;
    mco_desc desc = mco_desc_init(nr_actor_main, NR_ACTOR_STACK);
    desc.alloc_cb = nr_stack_alloc;
    desc.dealloc_cb = nr_stack_free;
    desc.user_data = t;
    if (mco_create(&t->co, &desc) != MCO_SUCCESS) nr_fail("actor: cannot create its task");
    /* Not queued: it starts on its first message. */
    b->waiter = t;
}

/* Any value as text: a String as it is, everything else as `append` shows it. */
static Value nr_as_string(Value v) {
    Value t = nr_new_string();
    nr_b_append(&t, v);
    return t;
}

static void nr_console_print(Value v) {
    Value t = nr_as_string(v);
    nr_str_append(&t, "\n", 1);
    fwrite(t.as.t->data, 1, (size_t)t.as.t->len, stdout);
    fflush(stdout);
    nr_release(t);
}

/* ---- files ----
 * Send files a path (a String) to read that file: the answer is a
 * String with its bytes, or nil if it can't be read. Send it a FileWrite to
 * write its text to its path, replacing the file: the answer is true if it was written.
 * Relative paths start from the working directory. */

static char *nr_path_of(Value v) {
    const char *data;
    long n;
    if (!nr_string_bytes(v, &data, &n)) return NULL;
    char *path = nr_alloc((size_t)n + 1);
    memcpy(path, data, (size_t)n);
    path[n] = 0;
    return path;
}

static Value nr_file_read(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) return nr_nil();
    Value t = nr_new_string();
    char buf[65536];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, f)) > 0) nr_str_append(&t, buf, n);
    int failed = ferror(f);
    fclose(f);
    if (failed) { nr_release(t); return nr_nil(); }
    return t;
}

static Value nr_file_write(const char *path, Value text) {
    const char *data;
    long n;
    if (!nr_string_bytes(text, &data, &n)) nr_fail("files: needs a String to write, got %s", nr_type_name(text));
    FILE *f = fopen(path, "wb");
    if (!f) return nr_bool(0);
    int ok = fwrite(data, 1, (size_t)n, f) == (size_t)n;
    ok = (fclose(f) == 0) && ok;
    return nr_bool(ok);
}

static Value nr_files_request(Value body) {
    if (body.tag == T_RECORD && nr_inherits(body.as.r->cls, nrc_FileWrite)) {
        char *path = nr_path_of(body.as.r->f[0]);
        Value reply = nr_file_write(path, body.as.r->f[1]);
        free(path);
        return reply;
    }
    char *path = nr_path_of(body);
    if (!path) nr_fail("files: expected a path to read, or a FileWrite, got %s", nr_type_name(body));
    Value reply = nr_file_read(path);
    free(path);
    return reply;
}

/* ---- the network ----
 * Send the network a Listen, with a port and a listener, to listen on 127.0.0.1:port. The
 * listener then gets: a connection's address when a client connects, each
 * line the client sends as String (from the connection's address), and nil
 * when the client disconnects. Send a connection String to write it, nil to
 * close it, and its own address to attach it: from then on its lines and
 * its nil go to the sending frame instead of the listener. */

typedef struct { int fd; int64_t listener; } NrListen;
static NrListen *nr_listens;
static int nr_nlistens;

static void nr_net_listen(Value req) {
    if (req.tag != T_RECORD || !nr_inherits(req.as.r->cls, nrc_Listen))
        nr_fail("network: expected a Listen, got %s", nr_type_name(req));
    int64_t requested = req.as.r->f[0].as.i, listener = req.as.r->f[1].as.i;
    if (requested < 1 || requested > 65535) nr_fail("network: port %lld is not a port", (long long)requested);
    if (listener < 0) nr_fail("network: the Listen's listener is nowhere");
    int port = (int)requested;
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (fd < 0 || bind(fd, (struct sockaddr *)&sa, sizeof sa) < 0 || listen(fd, 16) < 0)
        nr_fail("network: cannot listen on port %d", port);
    nr_listens = realloc(nr_listens, sizeof(NrListen) * (size_t)(nr_nlistens + 1));
    if (!nr_listens) nr_fail("out of memory");
    nr_listens[nr_nlistens].fd = fd;
    nr_listens[nr_nlistens].listener = listener;
    nr_nlistens++;
}

static void nr_socket_close(int64_t id) {
    NrMailbox *b = NR_BOX(id);
    if (b->fd >= 0) close(b->fd);
    b->fd = -1;
    free(b->buf);
    b->buf = NULL;
    nr_kill(id);
}

static void nr_socket_write(int64_t id, Value body) {
    if (body.tag == T_NIL) { nr_socket_close(id); return; }
    Value t = nr_as_string(body);
    long off = 0;
    while (off < t.as.t->len) {
        ssize_t n = write(NR_BOX(id)->fd, t.as.t->data + off, (size_t)(t.as.t->len - off));
        if (n <= 0) break; /* the client is gone; its read side will report it */
        off += n;
    }
    nr_release(t);
}

/* Data arrived on a connection: pass every complete line to its owner. */
static void nr_socket_read(int64_t id) {
    char tmp[4096];
    ssize_t n = read(NR_BOX(id)->fd, tmp, sizeof tmp);
    if (n <= 0) {
        nr_enqueue(NR_BOX(id)->owner, nr_nil(), id);
        nr_socket_close(id);
        return;
    }
    NrMailbox *b = NR_BOX(id);
    if (b->blen + n > b->bcap) {
        b->bcap = (b->blen + n) * 2;
        b->buf = realloc(b->buf, (size_t)b->bcap);
        if (!b->buf) nr_fail("out of memory");
    }
    memcpy(b->buf + b->blen, tmp, (size_t)n);
    b->blen += n;
    nr_socket_deliver(id);
}

/* Take n bytes off the front of a connection's buffer, as a String. */
static Value nr_socket_take(NrMailbox *b, long n, long skip) {
    Value t = nr_new_string();
    if (n) nr_str_append(&t, b->buf, (size_t)n);
    memmove(b->buf, b->buf + n + skip, (size_t)(b->blen - n - skip));
    b->blen -= n + skip;
    return t;
}

/* The next line in a connection's buffer, without its \r\n: 1 if there is one. */
static int nr_socket_line(NrMailbox *b, Value *line) {
    char *nl = b->blen ? memchr(b->buf, '\n', (size_t)b->blen) : NULL;
    if (!nl) return 0;
    long end = nl - b->buf, cr = end > 0 && b->buf[end - 1] == '\r';
    *line = nr_socket_take(b, end - cr, 1 + cr);
    return 1;
}

/* Pass on what a connection has read, as its mode says. */
static void nr_socket_deliver(int64_t id) {
    NrMailbox *b = NR_BOX(id);
    Value t;
    if (b->mode == NR_PUSH) {
        while (nr_socket_line(b, &t)) { nr_enqueue(b->owner, t, id); nr_release(t); b = NR_BOX(id); }
    } else if (b->mode == NR_PULL && b->pending) {
        if (b->want > 0 ? b->blen >= b->want : nr_socket_line(b, &t)) {
            if (b->want > 0) t = nr_socket_take(b, b->want, 0);
            b->pending = 0;
            nr_enqueue(b->owner, t, id);
            nr_release(t);
        }
    }
}

/* Wait until something happens on the network. Returns 0 if nothing is open. */
static int nr_net_poll(void) {
    int n = nr_nlistens;
    for (int64_t id = 0; id < nr_nboxes; id++) n += nr_boxes[id].fd >= 0;
    if (n == 0) return 0;
    struct pollfd *fds = nr_alloc(sizeof(struct pollfd) * (size_t)n);
    int64_t *ids = nr_alloc(sizeof(int64_t) * (size_t)n);
    int k = 0;
    for (int l = 0; l < nr_nlistens; l++, k++) {
        fds[k].fd = nr_listens[l].fd; fds[k].events = POLLIN; ids[k] = -1 - l;
    }
    for (int64_t slot = 0; slot < nr_nboxes; slot++)
        if (nr_boxes[slot].fd >= 0) {
            fds[k].fd = nr_boxes[slot].fd; fds[k].events = POLLIN;
            ids[k++] = nr_boxes[slot].gen << 32 | slot;
        }
    while (poll(fds, (nfds_t)n, -1) < 0)
        if (errno != EINTR) nr_fail("network: poll failed");
    for (k = 0; k < n; k++) {
        if (!(fds[k].revents & (POLLIN | POLLHUP | POLLERR))) continue;
        if (ids[k] < 0) {
            NrListen l = nr_listens[-1 - ids[k]];
            int cfd = accept(l.fd, NULL, NULL);
            if (cfd < 0) continue;
            int64_t id = nr_new_address().as.i;
            NrMailbox *b = NR_BOX(id);
            b->kind = NR_SOCKET;
            b->fd = cfd;
            b->owner = l.listener;  /* gets nil if the client leaves before anyone attaches or asks */
            b->mode = NR_HOLD;
            nr_enqueue(l.listener, nr_address(id), NR_NETWORK_ADDR);
        } else if (nr_box(ids[k]) && nr_box(ids[k])->fd >= 0) {
            nr_socket_read(ids[k]);
        }
    }
    free(fds);
    free(ids);
    return 1;
}

/* ---- the scheduler ----
 * Runs only on the main program's stack: it resumes tasks, and tasks yield
 * back to it. */

/* Run one ready task until it blocks or yields, or wait for the network.
 * Returns 0 if nothing can ever happen again. */
static int nr_step(void) {
    NrTask *t = nr_runq_pop();
    if (t) {
        nr_current = t;
        if (mco_resume(t->co) != MCO_SUCCESS) nr_fail("internal: cannot resume a task");
        nr_current = NULL;
        return 1;
    }
    return nr_net_poll();
}

/* frame receive name: wait until a message for this frame arrives. */
static void nr_receive(int64_t *self_addr, Value *into) {
    int64_t me = nr_frame_address(self_addr);
    NrMsg *m;
    if (nr_current) {
        /* In an actor: hand the thread back to the scheduler until woken. */
        while (!(m = nr_dequeue(me))) nr_block_on(me);
    } else {
        /* In the main program: run the scheduler right here until our message comes. */
        while (!(m = nr_dequeue(me)))
            if (!nr_step()) nr_fail("receive: deadlock, no message can ever arrive");
    }
    nr_assign(into, m->body);
    nr_drop(m);
}

/* A fault in the running actor's guard page is a stack overflow: say so.
 * Runs on its own stack, since the faulting one is full. */
static void nr_on_fault(int sig, siginfo_t *info, void *uc) {
    (void)uc;
    char *addr = info->si_addr, *co = nr_current ? (char *)nr_current->co : NULL;
    if (co && addr < co && addr >= co - nr_page_size()) {
        static const char msg[] = "noreturn runtime error: stack overflow in an actor\n";
        fflush(stdout); /* not async-signal-safe, but we are exiting anyway */
        write(2, msg, sizeof msg - 1);
        _exit(1);
    }
    signal(sig, SIG_DFL); /* anything else: crash as usual */
}

static void nr_start(void) {
    signal(SIGPIPE, SIG_IGN); /* a client that disconnects must not kill the server */
    static char altstack[64 * 1024];
    stack_t ss = {.ss_sp = altstack, .ss_size = sizeof altstack};
    sigaltstack(&ss, NULL);
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_sigaction = nr_on_fault;
    sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
    sigaction(SIGSEGV, &sa, NULL);
    sigaction(SIGBUS, &sa, NULL);
    nr_new_address();
    NR_BOX(NR_CONSOLE_ADDR)->kind = NR_CONSOLE;
    nrc_Range = nr_subclass("Range", nrc_Record);
    nr_add_field(nrc_Range, NR_ID_FROM, nrc_Int);
    nr_add_field(nrc_Range, NR_ID_UNTIL, nrc_Int);
    nr_add_field(nrc_Range, NR_ID_STEP, nrc_Int);
    nrc_Range->prototype->as.r->f[2] = nr_int(1); /* a new Range counts up by 1 */
    nrc_Listen = nr_subclass("Listen", nrc_Record);
    nr_add_field(nrc_Listen, NR_ID_PORT, nrc_Int);
    nr_add_field(nrc_Listen, NR_ID_LISTENER, nrc_Address);
    nrc_FileWrite = nr_subclass("FileWrite", nrc_Record);
    nr_add_field(nrc_FileWrite, NR_ID_PATH, nrc_String);
    nr_add_field(nrc_FileWrite, NR_ID_TEXT, nrc_String);
    nr_new_address();
    NR_BOX(NR_NETWORK_ADDR)->kind = NR_NETWORK;
    nr_new_address();
    NR_BOX(NR_FILES_ADDR)->kind = NR_FILES;
}

/* When the main frame ends, keep running until nothing can happen anymore. */
static void nr_finish(void) {
    while (nr_step()) {}
}
