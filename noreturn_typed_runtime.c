/* noreturn_typed_runtime.c: the runtime of the typed back end (noreturn_typed.py).
 *
 * Every value has the C type of its class, so there are no tagged values here:
 * only what generated code calls. Arrays are generated per element class from
 * NR_ARRAY; error messages match the old runtime's, so a program fails the same
 * way on both back ends. */
#include <arpa/inet.h>
#include <errno.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>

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

/* ---- mailboxes ----
 * Every address names a mailbox. An actor's mailbox has a handler that runs
 * once per message, on the actor's state; a frame gets a mailbox when it first
 * sends or receives, and loses it when it ends. Messages are Objects.
 *
 * Every actor is a task: a coroutine with its own stack. A task that receives
 * on an empty mailbox yields to the scheduler and is woken when a message
 * arrives. The main program runs on the process stack, and the scheduler runs
 * there too: while main waits, or after it ends.
 *
 * An address is a mailbox slot and the slot's generation: gen << 32 | slot.
 * A freed mailbox's slot is reused with the next generation, so older
 * addresses of it reach nothing. -1 is nowhere; the console is 0, the
 * network 1 and files 2. */

static void nr_append_Object(NrString **s, NrBox *b);  /* generated */
static NrBox *nr_files_answer(NrBox *request);          /* generated: see files below */
/* Generated, since they know the program's classes: boxing a String or an
 * Address, an Int or an Address out of a box (1 if it holds one), a Listen's
 * port and listener (0 if it is no Listen). */
static NrBox *nr_net_text(NrString *t);
static NrBox *nr_net_address(int64_t a);
static int nr_net_int(NrBox *b, int64_t *v);
static int nr_net_is_address(NrBox *b, int64_t *v);
static int nr_net_listen_request(NrBox *b, int64_t *port, int64_t *listener);

typedef enum { NR_PLAIN, NR_ACTOR, NR_CONSOLE, NR_NETWORK, NR_FILES, NR_SOCKET } NrKind;
/* What a connection does with what it reads: keep it until asked, send every
 * line to its owner as it arrives, or answer one request at a time. */
enum { NR_HOLD, NR_PUSH, NR_PULL };
/* An actor's handler: its compiled block, called with the environment that
 * holds the actor's state and the values the block uses. */
typedef void (*NrHandler)(void *env, NrBox *message, int64_t sender);

typedef struct NrTask {
    mco_coro *co;
    int64_t addr;
    int queued;
    struct NrTask *next;  /* run queue */
} NrTask;

typedef struct NrMsg { NrBox *body; int64_t sender; struct NrMsg *next; } NrMsg;
typedef struct {
    NrMsg *head, *tail;
    NrKind kind;
    int64_t gen;     /* bumped when the mailbox is freed */
    NrTask *waiter;  /* the task blocked until this mailbox gets a message */
    void *env;
    NrHandler run;
    int fd;          /* a connection's socket */
    int64_t owner;   /* a connection: who receives what it reads */
    int mode;        /* a connection: NR_HOLD, NR_PUSH or NR_PULL */
    int pending;     /* a connection: the owner asked and has no answer yet */
    long want;       /* a connection: what was asked for: 0 a line, n > 0 that many bytes */
    char *buf;       /* a connection: what it read and hasn't passed on */
    long blen, bcap;
} NrMailbox;

#define NR_SLOT(addr) ((addr) & 0xffffffffLL)
#define NR_GEN(addr) ((addr) >> 32)
#define NR_GEN_MASK 0x7fffffffLL /* generations wrap, keeping addresses positive */
#define NR_CONSOLE_ADDR 0LL
#define NR_NETWORK_ADDR 1LL
#define NR_FILES_ADDR 2LL

static NrMailbox *nr_mailboxes;
static int64_t nr_nmailboxes, nr_capmailboxes;
static int64_t *nr_free_slots, nr_nfree, nr_capfree;
static NrTask *nr_runq_head, *nr_runq_tail;
static NrTask *nr_current; /* the running task; NULL on the main program's stack */

/* The mailbox an address names, or NULL if it is nowhere or was freed. */
static NrMailbox *nr_mailbox(int64_t addr) {
    if (addr < 0 || NR_SLOT(addr) >= nr_nmailboxes) return NULL;
    NrMailbox *b = &nr_mailboxes[NR_SLOT(addr)];
    return b->gen == NR_GEN(addr) ? b : NULL;
}
#define NR_MAILBOX(addr) (&nr_mailboxes[NR_SLOT(addr)])

static int64_t nr_new_address(void) {
    int64_t slot;
    if (nr_nfree) {
        slot = nr_free_slots[--nr_nfree];
    } else {
        if (nr_nmailboxes == nr_capmailboxes) {
            nr_capmailboxes = nr_capmailboxes ? nr_capmailboxes * 2 : 16;
            nr_mailboxes = realloc(nr_mailboxes, sizeof(NrMailbox) * (size_t)nr_capmailboxes);
            if (!nr_mailboxes) nr_fail("out of memory");
        }
        slot = nr_nmailboxes++;
        nr_mailboxes[slot].gen = 0;
    }
    NrMailbox *b = &nr_mailboxes[slot];
    int64_t gen = b->gen;
    memset(b, 0, sizeof *b);
    b->gen = gen;
    b->fd = -1;
    return gen << 32 | slot;
}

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

/* Suspend the running task until mailbox addr gets a message. */
static void nr_block_on(int64_t addr) {
    NR_MAILBOX(addr)->waiter = nr_current;
    if (mco_yield(nr_current->co) != MCO_SUCCESS) nr_fail("internal: cannot yield");
}

static void nr_enqueue(int64_t to, NrBox *body, int64_t sender) {
    NrMailbox *b = nr_mailbox(to);
    if (!b) return;
    NrMsg *m = nr_alloc(sizeof *m);
    nr_Object_retain(body);
    m->body = body; m->sender = sender; m->next = NULL;
    if (b->tail) b->tail->next = m; else b->head = m;
    b->tail = m;
    if (b->waiter) { NrTask *t = b->waiter; b->waiter = NULL; nr_runq_push(t); }
}

static NrMsg *nr_dequeue(int64_t addr) {
    NrMailbox *b = NR_MAILBOX(addr);
    NrMsg *m = b->head;
    if (m) { b->head = m->next; if (!b->head) b->tail = NULL; }
    return m;
}

static void nr_drop(NrMsg *m) { nr_Object_release(m->body); free(m); }

/* Free a mailbox: drop its messages and let its slot be reused. */
static void nr_kill(int64_t addr) {
    NrMsg *m;
    while ((m = nr_dequeue(addr))) nr_drop(m);
    NrMailbox *b = NR_MAILBOX(addr);
    b->gen = (b->gen + 1) & NR_GEN_MASK;
    if (nr_nfree == nr_capfree) {
        nr_capfree = nr_capfree ? nr_capfree * 2 : 16;
        nr_free_slots = realloc(nr_free_slots, sizeof(int64_t) * (size_t)nr_capfree);
        if (!nr_free_slots) nr_fail("out of memory");
    }
    nr_free_slots[nr_nfree++] = NR_SLOT(addr);
}

/* A frame's own address, made on first use; freed when the frame ends. */
NR_FN int64_t nr_frame_address(int64_t *addr) {
    if (*addr < 0) *addr = nr_new_address();
    return *addr;
}
NR_FN void nr_frame_exit(int64_t addr) {
    if (addr >= 0) nr_kill(addr);
}

/* Any value, as append writes it, on a line of its own. */
static void nr_console_print_Object(NrBox *b) {
    NrString *t = NULL;
    nr_append_Object(&t, b);
    nr_str_append(&t, "\n", 1);
    fwrite(t->data, 1, (size_t)t->len, stdout);
    fflush(stdout);
    NrString_release(t);
}

static void nr_net_listen(NrBox *request);
static void nr_socket_write(int64_t id, NrBox *body);
static void nr_socket_deliver(int64_t id);

/* send to message: the message is boxed, and borrowed here. */
NR_FN void nr_send(int64_t *self_addr, int64_t to, NrBox *body) {
    if (to < 0) nr_fail("send: this address is nowhere; bind it with actor first");
    NrMailbox *b = nr_mailbox(to);
    if (!b) return; /* a finished frame */
    if (b->kind == NR_CONSOLE) {
        nr_console_print_Object(body);
    } else if (b->kind == NR_NETWORK) {
        nr_net_listen(body);
    } else if (b->kind == NR_SOCKET) {
        int64_t v;
        int attach = nr_net_is_address(body, &v) && v == to, ask = nr_net_int(body, &v);
        if (attach || ask) {
            /* Attach (its own address): every line comes to this frame. Ask (an
             * Int): 0 for the next line, n > 0 for the next n bytes. The frame's
             * address first: making it may move the mailboxes. */
            int64_t me = nr_frame_address(self_addr);
            if (ask && v < 0) nr_fail("send: a connection can't be asked for %lld bytes", (long long)v);
            b = NR_MAILBOX(to);
            b->owner = me;
            b->mode = ask ? NR_PULL : NR_PUSH;
            b->pending = ask;
            b->want = ask ? (long)v : 0;
            nr_socket_deliver(to);
        } else {
            nr_socket_write(to, body);
        }
    } else if (b->kind == NR_FILES) {  /* answered at once, to the sending frame */
        int64_t me = nr_frame_address(self_addr);
        NrBox *reply = nr_files_answer(body);
        nr_enqueue(me, reply, NR_FILES_ADDR);
        nr_Object_release(reply);
    } else {
        nr_enqueue(to, body, nr_frame_address(self_addr));
    }
}

/* Each actor's stack, the size of the main thread's: only reserved, its pages
 * get memory once the actor's frames reach them. Below minicoro's bookkeeping
 * at its low end, a no-access guard page makes an overflow fault at once. */
#define NR_ACTOR_STACK (8 * 1024 * 1024)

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
        NrMailbox *b = NR_MAILBOX(t->addr);
        b->run(b->env, m->body, m->sender);  /* b may move while it runs: not used after */
        nr_drop(m);
        /* One message per turn, so a busy actor can't starve the others. */
        if (NR_MAILBOX(t->addr)->head) {
            nr_runq_push(t);
            if (mco_yield(co) != MCO_SUCCESS) nr_fail("internal: cannot yield");
        }
    }
}

/* address actor state [ state message sender | ... ]: the receiver becomes a
 * new address, bound to a new actor, which starts on its first message. env
 * holds the state and the values the handler uses, and is the actor's. */
NR_FN void nr_actor(int64_t *self, void *env, NrHandler run) {
    *self = nr_new_address();
    NrMailbox *b = NR_MAILBOX(*self);
    b->kind = NR_ACTOR;
    b->env = env;
    b->run = run;
    NrTask *t = nr_alloc(sizeof *t);
    memset(t, 0, sizeof *t);
    t->addr = *self;
    mco_desc desc = mco_desc_init(nr_actor_main, NR_ACTOR_STACK);
    desc.alloc_cb = nr_stack_alloc;
    desc.dealloc_cb = nr_stack_free;
    desc.user_data = t;
    if (mco_create(&t->co, &desc) != MCO_SUCCESS) nr_fail("actor: cannot create its task");
    b->waiter = t;
}

/* ---- the network ----
 * Send the network a Listen, with a port and a listener, to listen on
 * 127.0.0.1:port. The listener then gets a connection's address when a client
 * connects. Send a connection a String to write it, nil to close it, its own
 * address to have every line it reads sent to the sending frame, or an Int to
 * ask for one thing: 0 the next line, n the next n bytes. Its owner gets nil
 * when the client leaves. */

typedef struct { int fd; int64_t listener; } NrListen;
static NrListen *nr_listens;
static int nr_nlistens;

static void nr_net_listen(NrBox *request) {
    int64_t requested, listener;
    if (!nr_net_listen_request(request, &requested, &listener))
        nr_fail("network: expected a Listen, got %s", nr_class_name(nr_class_of(request)));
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
    NrMailbox *b = NR_MAILBOX(id);
    if (b->fd >= 0) close(b->fd);
    b->fd = -1;
    free(b->buf);
    b->buf = NULL;
    nr_kill(id);
}

/* Write a message to a connection, as append writes it; nil closes it. */
static void nr_socket_write(int64_t id, NrBox *body) {
    if (!body) { nr_socket_close(id); return; }
    NrString *t = NULL;
    nr_append_Object(&t, body);
    long off = 0, n = NrString_len(t);
    while (off < n) {
        ssize_t w = write(NR_MAILBOX(id)->fd, t->data + off, (size_t)(n - off));
        if (w <= 0) break; /* the client is gone; its read side will report it */
        off += w;
    }
    NrString_release(t);
}

/* Send a String, owned here, to a connection's owner. */
static void nr_socket_pass(int64_t id, NrString *t) {
    NrBox *b = nr_net_text(t);
    NrString_release(t);
    nr_enqueue(NR_MAILBOX(id)->owner, b, id);
    nr_Object_release(b);
}

/* Take n bytes off the front of a connection's buffer, as a String. */
static NrString *nr_socket_take(NrMailbox *b, long n, long skip) {
    NrString *t = NULL;
    nr_str_append(&t, b->buf, n);
    memmove(b->buf, b->buf + n + skip, (size_t)(b->blen - n - skip));
    b->blen -= n + skip;
    return t;
}

/* The next line in a connection's buffer, without its \r\n: 1 if there is one. */
static int nr_socket_line(NrMailbox *b, NrString **line) {
    char *nl = b->blen ? memchr(b->buf, '\n', (size_t)b->blen) : NULL;
    if (!nl) return 0;
    long end = nl - b->buf, cr = end > 0 && b->buf[end - 1] == '\r';
    *line = nr_socket_take(b, end - cr, 1 + cr);
    return 1;
}

/* Pass on what a connection has read, as its mode says. */
static void nr_socket_deliver(int64_t id) {
    NrMailbox *b = NR_MAILBOX(id);
    NrString *t;
    if (b->mode == NR_PUSH) {
        while (nr_socket_line(b, &t)) { nr_socket_pass(id, t); b = NR_MAILBOX(id); }
    } else if (b->mode == NR_PULL && b->pending) {
        if (b->want > 0 ? b->blen >= b->want : nr_socket_line(b, &t)) {
            if (b->want > 0) t = nr_socket_take(b, b->want, 0);
            b->pending = 0;
            nr_socket_pass(id, t);
        }
    }
}

/* Data arrived on a connection: keep it, and pass on what its owner wants. */
static void nr_socket_read(int64_t id) {
    char tmp[4096];
    ssize_t n = read(NR_MAILBOX(id)->fd, tmp, sizeof tmp);
    if (n <= 0) {
        nr_enqueue(NR_MAILBOX(id)->owner, NULL, id);
        nr_socket_close(id);
        return;
    }
    NrMailbox *b = NR_MAILBOX(id);
    if (b->blen + n > b->bcap) {
        b->bcap = (b->blen + n) * 2;
        b->buf = realloc(b->buf, (size_t)b->bcap);
        if (!b->buf) nr_fail("out of memory");
    }
    memcpy(b->buf + b->blen, tmp, (size_t)n);
    b->blen += n;
    nr_socket_deliver(id);
}

/* Wait until something happens on the network. Returns 0 if nothing is open. */
static int nr_net_poll(void) {
    int n = nr_nlistens;
    for (int64_t slot = 0; slot < nr_nmailboxes; slot++) n += nr_mailboxes[slot].fd >= 0;
    if (n == 0) return 0;
    struct pollfd *fds = nr_alloc(sizeof(struct pollfd) * (size_t)n);
    int64_t *ids = nr_alloc(sizeof(int64_t) * (size_t)n);
    int k = 0;
    for (int l = 0; l < nr_nlistens; l++, k++) {
        fds[k].fd = nr_listens[l].fd; fds[k].events = POLLIN; ids[k] = -1 - l;
    }
    for (int64_t slot = 0; slot < nr_nmailboxes; slot++)
        if (nr_mailboxes[slot].fd >= 0) {
            fds[k].fd = nr_mailboxes[slot].fd; fds[k].events = POLLIN;
            ids[k++] = nr_mailboxes[slot].gen << 32 | slot;
        }
    while (poll(fds, (nfds_t)n, -1) < 0)
        if (errno != EINTR) nr_fail("network: poll failed");
    for (k = 0; k < n; k++) {
        if (!(fds[k].revents & (POLLIN | POLLHUP | POLLERR))) continue;
        if (ids[k] < 0) {
            NrListen l = nr_listens[-1 - ids[k]];
            int cfd = accept(l.fd, NULL, NULL);
            if (cfd < 0) continue;
            int64_t id = nr_new_address();
            NrMailbox *b = NR_MAILBOX(id);
            b->kind = NR_SOCKET;
            b->fd = cfd;
            b->owner = l.listener;  /* gets nil if the client leaves before anyone attaches or asks */
            b->mode = NR_HOLD;
            NrBox *a = nr_net_address(id);
            nr_enqueue(l.listener, a, NR_NETWORK_ADDR);
            nr_Object_release(a);
        } else if (nr_mailbox(ids[k]) && nr_mailbox(ids[k])->fd >= 0) {
            nr_socket_read(ids[k]);
        }
    }
    free(fds);
    free(ids);
    return 1;
}

/* Run one ready task until it blocks or yields, or wait for the network.
 * 0 if nothing can ever happen again. */
static int nr_step(void) {
    NrTask *t = nr_runq_pop();
    if (!t) return nr_net_poll();
    nr_current = t;
    if (mco_resume(t->co) != MCO_SUCCESS) nr_fail("internal: cannot resume a task");
    nr_current = NULL;
    return 1;
}

/* receive name: wait until a message for this frame arrives. Returns it, owned. */
NR_FN NrBox *nr_receive(int64_t *self_addr) {
    int64_t me = nr_frame_address(self_addr);
    NrMsg *m;
    if (nr_current) {
        while (!(m = nr_dequeue(me))) nr_block_on(me);
    } else {  /* the main program: run the scheduler here until the message comes */
        while (!(m = nr_dequeue(me)))
            if (!nr_step()) nr_fail("receive: deadlock, no message can ever arrive");
    }
    NrBox *body = m->body;
    free(m);
    return body;
}

/* A fault in the running actor's guard page is a stack overflow: say so.
 * Runs on its own stack, since the faulting one is full. */
static void nr_on_fault(int sig, siginfo_t *info, void *uc) {
    (void)uc;
    char *addr = info->si_addr, *co = nr_current ? (char *)nr_current->co : NULL;
    if (co && addr < co && addr >= co - nr_page_size()) {
        static const char msg[] = "noreturn runtime error: stack overflow in an actor\n";
        fflush(stdout);
        ssize_t w = write(2, msg, sizeof msg - 1);
        (void)w;
        _exit(1);
    }
    signal(sig, SIG_DFL);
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
    NrKind kinds[] = {NR_CONSOLE, NR_NETWORK, NR_FILES};
    for (int k = 0; k < 3; k++) {
        int64_t addr = nr_new_address();  /* before NR_MAILBOX reads the table it may move */
        NR_MAILBOX(addr)->kind = kinds[k];
    }
}

/* When the main frame ends, keep running until nothing can happen anymore. */
NR_FN void nr_finish(void) {
    while (nr_step()) {}
}

/* ---- files ----
 * Send files a path to read that file: the answer is a String with its bytes,
 * or nil if it can't be read. Send it a FileWrite to write its text to its
 * path, replacing the file: the answer is true if it was written. Relative
 * paths start from the working directory. nr_files_answer, generated, takes
 * the request apart; these do the work. */

static char *nr_c_path(const NrString *path) {
    long n = NrString_len(path);
    char *p = nr_alloc((size_t)n + 1);
    if (n) memcpy(p, path->data, (size_t)n);
    p[n] = 0;
    return p;
}

/* The file's bytes into *text; 0 if it can't be read. */
NR_FN int nr_file_read(const NrString *path, NrString **text) {
    char *p = nr_c_path(path);
    FILE *f = fopen(p, "rb");
    free(p);
    if (!f) return 0;
    char buf[65536];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, f)) > 0) nr_str_append(text, buf, (long)n);
    int failed = ferror(f);
    fclose(f);
    return !failed;
}

NR_FN uint8_t nr_file_write(const NrString *path, const NrString *text) {
    char *p = nr_c_path(path);
    FILE *f = fopen(p, "wb");
    free(p);
    if (!f) return 0;
    long n = NrString_len(text);
    int ok = n == 0 || fwrite(text->data, 1, (size_t)n, f) == (size_t)n;
    return (fclose(f) == 0) && ok;
}

/* An Address as append writes it. */
NR_FN void nr_str_append_address(NrString **s, int64_t a) {
    char buf[48];
    int n = a < 0 ? snprintf(buf, sizeof buf, "nowhere")
          : NR_GEN(a) == 0 ? snprintf(buf, sizeof buf, "address %lld", (long long)a)
          : snprintf(buf, sizeof buf, "address %lld.%lld", (long long)NR_SLOT(a), (long long)NR_GEN(a));
    nr_str_append(s, buf, n);
}

/* send console text: a String, printed on a line of its own. */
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
