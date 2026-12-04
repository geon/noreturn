/* noreturn_runtime.c: the runtime, copied ahead of every generated program
 * (noreturn_emit.py).
 *
 * Every value has the C type of its class, so there are no tagged values here:
 * only what generated code calls. Arrays are generated per element class from
 * NR_ARRAY; an Object is an NrBox. */
/* arpa/inet.h, netinet/in.h, poll.h and sys/socket.h are for std/network's C text. */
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

/* ---- Range (the prelude's record) ---- */

/* How many Ints a Range has: from up to, not including, until, step at a time. */
NR_FN inline long nr_range_len(int64_t from, int64_t until, int64_t step) {
    if (step == 1) return until > from ? (long)(until - from) : 0;
    if (step > 0) return until > from ? (long)((until - from + step - 1) / step) : 0;
    if (step < 0) return from > until ? (long)((from - until - step - 1) / -step) : 0;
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


#define NR_NOP(v) ((void)0)
#define NR_ARRAY(A, T) NR_ARRAY_OF(A, T, NR_NOP, NR_NOP)

/* Reference counts, shared by actors on different threads, so retain and
 * release are atomic. Release orders the holder's last use of the buffer
 * before its decrement, and the one that frees it after everyone's. A count of
 * 1 needs no more than a plain read: only a holder can raise it, so no other
 * thread can be using the buffer. */
#define NR_INC(rc) __atomic_fetch_add(&(rc), 1, __ATOMIC_RELAXED)
#define NR_DEC(rc) __atomic_sub_fetch(&(rc), 1, __ATOMIC_ACQ_REL)
#define NR_RC(rc) __atomic_load_n(&(rc), __ATOMIC_RELAXED)

#define NR_ARRAY_OF(A, T, RETAIN, RELEASE)                                          \
    typedef struct A { long rc, len, cap; T data[]; } A;                            \
    NR_FN inline long A##_len(const A *a) { return a ? a->len : 0; }               \
    NR_FN inline void A##_retain(A *a) { if (a) NR_INC(a->rc); }                   \
    NR_FN inline void A##_release(A *a) {                                          \
        if (!a || NR_DEC(a->rc)) return;                                            \
        for (long k = 0; k < a->len; k++) RELEASE(a->data[k]);                      \
        free(a);                                                                    \
    }                                                                               \
    NR_FN inline void A##_assign(A **p, A *v) { A##_retain(v); A##_release(*p); *p = v; } \
    /* Room for cap elements, in a buffer only *p holds. A buffer only *p held   \
     * moves its elements; a shared one is copied, and its elements retained. */  \
    NR_FN void A##_reserve(A **p, long cap) {                                      \
        A *a = *p;                                                                  \
        long len = A##_len(a);                                                      \
        if (a && NR_RC(a->rc) == 1 && a->cap >= cap) return;                           \
        if (a && a->cap > cap) cap = a->cap;                                        \
        A *c = nr_alloc(sizeof(A) + (size_t)cap * sizeof(T));                       \
        c->rc = 1; c->len = len; c->cap = cap;                                      \
        if (len) memcpy(c->data, a->data, (size_t)len * sizeof(T));                 \
        if (a && NR_RC(a->rc) == 1) {                                               \
            free(a);                                                                \
        } else if (a) {                                                             \
            for (long k = 0; k < len; k++) RETAIN(c->data[k]);                      \
            A##_release(a);  /* its other holders may have let go meanwhile */      \
        }                                                                           \
        *p = c;                                                                     \
    }                                                                               \
    NR_FN inline void A##_unique(A **p) { if (*p && NR_RC((*p)->rc) > 1) A##_reserve(p, (*p)->cap); } \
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
        if (!a || NR_RC(a->rc) > 1 || a->len == a->cap) {                              \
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
 * and Bools. */

NR_ARRAY(NrString, uint8_t)

NR_FN void nr_str_append(NrString **s, const char *bytes, long n) {
    long len = NrString_len(*s);
    if (!n) return;
    if (!*s || NR_RC((*s)->rc) > 1 || len + n > (*s)->cap) NrString_reserve(s, len + n > 2 * len ? len + n : 2 * len);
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

/* A literal: made where it is first used and held there forever, so every copy
 * shares it and a change copies it. "" is the empty array. */

/* ---- Object ----
 * A box: a counted header with the value's class, followed by the value. NULL
 * is nil, of class 0, Nil. Copies share a box, and a box never changes: match
 * takes a copy of its value out. What depends on the classes a program boxes
 * is generated with it: nr_class_name, nr_Object_release, nr_append_Object,
 * and per class nr_box_<class> and nr_unbox_<class>. */

typedef struct NrBox { long rc; int cls; } NrBox;
#define NR_PAYLOAD(b) ((void *)((b) + 1))

static const char *nr_class_name(int cls);
static void nr_Object_release(NrBox *b);

NR_FN inline int nr_class_of(const NrBox *b) { return b ? b->cls : 0; }
NR_FN inline void nr_Object_retain(NrBox *b) { if (b) NR_INC(b->rc); }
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
 * Every address names a mailbox: an actor's, the main program's, or a call's
 * reply address. An actor's block runs once and takes messages with receive;
 * the actor and its mailbox end when the block returns. Methods and blocks
 * use the mailbox of the actor running them. Messages are Objects.
 *
 * Every actor is a task: a coroutine with its own stack. A task that receives
 * on an empty mailbox yields to the scheduler and is woken when a message
 * arrives. The main program runs on the process stack, and the scheduler runs
 * there too: while main waits, or after it ends.
 *
 * An address is a mailbox slot and the slot's generation: gen << 32 | slot.
 * A freed mailbox's slot is reused with the next generation, so older
 * addresses of it reach nothing. -1 is nowhere. */

static void nr_append_Object(NrString **s, NrBox *b);  /* generated */

typedef enum { NR_PLAIN, NR_ACTOR, NR_CONSOLE } NrKind;
/* An actor's block, compiled, called with the environment that holds the
 * copy of its value and the values the block uses. */
typedef void (*NrBody)(void *env);
/* Releases what an actor's environment holds, and frees it. */
typedef void (*NrDrop)(void *env);

typedef struct NrTask {
    mco_coro *co;
    int64_t addr;
    void *env;
    NrBody body;
    NrDrop drop;
    void *shared;  /* the actor's copy of the top-level values methods read */
    int queued;
    struct NrTask *next;  /* run queue */
} NrTask;

typedef struct NrMsg { NrBox *body; int64_t sender; struct NrMsg *next; } NrMsg;
typedef struct {
    NrMsg *head, *tail;
    NrKind kind;
    int64_t gen;     /* bumped when the mailbox is freed */
    NrTask *waiter;  /* the task blocked until this mailbox gets a message */
} NrMailbox;

#define NR_SLOT(addr) ((addr) & 0xffffffffLL)
#define NR_GEN(addr) ((addr) >> 32)
#define NR_GEN_MASK 0x7fffffffLL /* generations wrap, keeping addresses positive */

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

/* The calls waiting for an answer: each call's own address, and the address
 * it called. An actor in a call waits on one, so there are few. */
typedef struct { int64_t me, to; } NrCall;
static NrCall *nr_calls;
static int nr_ncalls, nr_capcalls;

/* Free a mailbox: drop its messages and let its slot be reused. A call
 * waiting on it gets nil, from nowhere: no answer can come anymore. */
static void nr_kill(int64_t addr) {
    for (int k = 0; k < nr_ncalls; k++)
        if (nr_calls[k].to == addr) nr_enqueue(nr_calls[k].me, NULL, -1);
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

static int64_t nr_main_address = -1;  /* the main program's, made on first use */

/* The address of the running actor, or of the main program: what its sends
 * carry as sender and where its receives read. Methods and blocks run as
 * part of the actor that calls them, and have no address of their own. */
NR_FN int64_t nr_actor_address(void) {
    if (nr_current) return nr_current->addr;
    if (nr_main_address < 0) nr_main_address = nr_new_address();
    return nr_main_address;
}

/* The running actor's copy of the top-level values its methods read, set by
 * the generated code as the actor starts; NULL for the main program, which
 * reads the values themselves. */
NR_FN void *nr_actor_shared(void) {
    return nr_current ? nr_current->shared : NULL;
}

NR_FN void nr_set_actor_shared(void *shared) {
    nr_current->shared = shared;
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

/* send to message: the message is boxed, and borrowed here. */
NR_FN void nr_send(int64_t to, NrBox *body) {
    if (to < 0) nr_fail("send: this address is nowhere; bind it with run first");
    NrMailbox *b = nr_mailbox(to);
    if (!b) return; /* an actor that has ended */
    if (b->kind == NR_CONSOLE) {
        nr_console_print_Object(body);
    } else {
        nr_enqueue(to, body, nr_actor_address());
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

/* An actor's task: its block, once. When it returns, nr_step frees the actor. */
static void nr_actor_main(mco_coro *co) {
    NrTask *t = mco_get_user_data(co);
    t->body(t->env);
}

/* An actor whose block returned: its environment, its mailbox with any
 * messages still queued, and its coroutine. Its address reaches nothing from
 * now on. */
static void nr_actor_free(NrTask *t) {
    t->drop(t->env);
    nr_kill(t->addr);
    mco_destroy(t->co);
    free(t);
}

/* address run value [ v | ... ]: the receiver becomes the address of a new
 * actor, which runs body once, starting at the next turn. env holds the copy
 * of value and the values the block uses, and is the actor's. The block's
 * receive reads this address's mailbox. */
NR_FN void nr_run(int64_t *self, void *env, NrBody body, NrDrop drop) {
    *self = nr_new_address();
    NR_MAILBOX(*self)->kind = NR_ACTOR;
    NrTask *t = nr_alloc(sizeof *t);
    memset(t, 0, sizeof *t);
    t->addr = *self;
    t->env = env;
    t->body = body;
    t->drop = drop;
    mco_desc desc = mco_desc_init(nr_actor_main, NR_ACTOR_STACK);
    desc.alloc_cb = nr_stack_alloc;
    desc.dealloc_cb = nr_stack_free;
    desc.user_data = t;
    if (mco_create(&t->co, &desc) != MCO_SUCCESS) nr_fail("run: cannot create its task");
    nr_runq_push(t);
}

/* ---- waiting on file descriptors ----
 * nr_watch(fd, addr): when fd can be read (or is closed), the actor at addr
 * gets one message, nil, from nowhere (-1); it calls nr_watch again for the
 * next. nr_unwatch(fd) forgets fd, before it is closed and its number reused.
 * std/network is built on these. */

typedef struct { int fd; int64_t addr; } NrWatch;
static NrWatch *nr_watches;
static int nr_nwatches, nr_capwatches;

NR_FN void nr_watch(int fd, int64_t addr) {
    if (nr_nwatches == nr_capwatches) {
        nr_capwatches = nr_capwatches ? nr_capwatches * 2 : 16;
        nr_watches = realloc(nr_watches, sizeof(NrWatch) * (size_t)nr_capwatches);
        if (!nr_watches) nr_fail("out of memory");
    }
    nr_watches[nr_nwatches].fd = fd;
    nr_watches[nr_nwatches].addr = addr;
    nr_nwatches++;
}

NR_FN void nr_unwatch(int fd) {
    int k = 0;
    for (int i = 0; i < nr_nwatches; i++)
        if (nr_watches[i].fd != fd) nr_watches[k++] = nr_watches[i];
    nr_nwatches = k;
}

/* Wait until a watched descriptor can be read, and tell its actor. Returns 0
 * if nothing is watched. */
static int nr_poll(void) {
    int n = nr_nwatches;
    if (n == 0) return 0;
    struct pollfd *fds = nr_alloc(sizeof(struct pollfd) * (size_t)n);
    for (int k = 0; k < n; k++) { fds[k].fd = nr_watches[k].fd; fds[k].events = POLLIN; }
    while (poll(fds, (nfds_t)n, -1) < 0)
        if (errno != EINTR) nr_fail("poll failed");
    /* The ones that fired stop being watched; tell their actors after, since a
     * message may be the last thing that keeps the table as it is. */
    int64_t *ready = nr_alloc(sizeof(int64_t) * (size_t)n);
    int nready = 0, k = 0;
    for (int i = 0; i < n; i++) {
        if (fds[i].revents & (POLLIN | POLLHUP | POLLERR)) ready[nready++] = nr_watches[i].addr;
        else nr_watches[k++] = nr_watches[i];
    }
    nr_nwatches = k;
    for (int i = 0; i < nready; i++) nr_enqueue(ready[i], NULL, -1);
    free(fds);
    free(ready);
    return 1;
}

/* Run one ready task until it blocks or yields, or wait on a descriptor.
 * 0 if nothing can ever happen again. */
static int nr_step(void) {
    NrTask *t = nr_runq_pop();
    if (!t) return nr_poll();
    nr_current = t;
    if (mco_resume(t->co) != MCO_SUCCESS) nr_fail("internal: cannot resume a task");
    nr_current = NULL;
    if (mco_status(t->co) == MCO_DEAD) nr_actor_free(t);
    return 1;
}

/* Wait until mailbox me, the running actor's or a call's, has a message.
 * Returns it, owned, and its sender. An actor that takes a message lets the
 * others have a turn first, so one that is never short of messages can't
 * starve them. */
static NrBox *nr_receive_at(int64_t me, int64_t *sender) {
    NrMsg *m;
    if (nr_current) {
        while (!(m = nr_dequeue(me))) nr_block_on(me);
        if (nr_runq_head) {
            nr_runq_push(nr_current);
            if (mco_yield(nr_current->co) != MCO_SUCCESS) nr_fail("internal: cannot yield");
        }
    } else {  /* the main program: run the scheduler here until the message comes */
        while (!(m = nr_dequeue(me)))
            if (!nr_step()) nr_fail("receive: deadlock, no message can ever arrive");
    }
    NrBox *body = m->body;
    *sender = m->sender;
    free(m);
    return body;
}

/* receive message sender: the running actor's next message. */
NR_FN NrBox *nr_receive(int64_t *sender) {
    return nr_receive_at(nr_actor_address(), sender);
}

/* call to message answer: send from a reply address made for the call, wait
 * for the first message to it, and free it, so later ones reach nothing. The
 * actor waits meanwhile; its own mailbox queues.
 * Returns the answer, owned: nil if the address reaches nothing, or stops
 * reaching anything before it answers. */
NR_FN NrBox *nr_call(int64_t to, NrBox *body) {
    if (to < 0) nr_fail("call: this address is nowhere; bind it with run first");
    NrMailbox *b = nr_mailbox(to);
    if (!b) return NULL;
    if (b->kind == NR_CONSOLE) nr_fail("call: the console prints, and never answers");
    int64_t me = nr_new_address(), from;
    if (nr_ncalls == nr_capcalls) {
        nr_capcalls = nr_capcalls ? nr_capcalls * 2 : 16;
        nr_calls = realloc(nr_calls, sizeof(NrCall) * (size_t)nr_capcalls);
        if (!nr_calls) nr_fail("out of memory");
    }
    nr_calls[nr_ncalls++] = (NrCall){me, to};
    nr_enqueue(to, body, me);
    NrBox *answer = nr_receive_at(me, &from);
    for (int k = 0; k < nr_ncalls; k++)
        if (nr_calls[k].me == me) { nr_calls[k] = nr_calls[--nr_ncalls]; break; }
    nr_kill(me);
    return answer;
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
    signal(SIGPIPE, SIG_IGN); /* writing to a closed socket must not end the program */
    static char altstack[64 * 1024];
    stack_t ss = {.ss_sp = altstack, .ss_size = sizeof altstack};
    sigaltstack(&ss, NULL);
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_sigaction = nr_on_fault;
    sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
    sigaction(SIGSEGV, &sa, NULL);
    sigaction(SIGBUS, &sa, NULL);
}

/* When the main program ends, keep running until nothing can happen anymore. */
NR_FN void nr_finish(void) {
    while (nr_step()) {}
}

/* A String as a C string, for C text in libraries: malloc'd, the caller frees it. */
NR_FN char *nr_c_path(const NrString *path) {
    long n = NrString_len(path);
    char *p = nr_alloc((size_t)n + 1);
    if (n) memcpy(p, path->data, (size_t)n);
    p[n] = 0;
    return p;
}

/* An Address as append writes it. */
NR_FN void nr_str_append_address(NrString **s, int64_t a) {
    char buf[48];
    int n = a < 0 ? snprintf(buf, sizeof buf, "nowhere")
          : NR_GEN(a) == 0 ? snprintf(buf, sizeof buf, "address %lld", (long long)a)
          : snprintf(buf, sizeof buf, "address %lld.%lld", (long long)NR_SLOT(a), (long long)NR_GEN(a));
    nr_str_append(s, buf, n);
}

/* std/console's address: a mailbox that prints what is sent to it, at once. */
NR_FN int64_t nr_console(void) {
    int64_t console = nr_new_address();  /* before NR_MAILBOX reads the table it may move */
    NR_MAILBOX(console)->kind = NR_CONSOLE;
    return console;
}
