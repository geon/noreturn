/* noreturn_runtime.c: the runtime, copied ahead of every generated program
 * (noreturn_emit.py).
 *
 * Every value has the C type of its class, so there are no tagged values here:
 * only what generated code calls. Arrays are generated per element class from
 * NR_ARRAY; an Object is an NrBox. */
/* arpa/inet.h, netinet/in.h, poll.h and sys/socket.h are for std/network's C text. */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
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
 * Every actor is a task: a coroutine with its own stack, and so is the main
 * program. Worker threads, one per processor, take ready tasks from the run
 * queue and run them until they yield, so actors run side by side. A task
 * that receives on an empty mailbox yields, and is queued again when a
 * message arrives. The process's own thread only waits for the end.
 *
 * One lock, nr_lock, keeps the mailboxes, the run queue, the calls and the
 * watches. A task never holds it while it runs the program's own code.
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

/* What a task that yields waits for: a mailbox address, or a turn. */
#define NR_AGAIN (-2)

typedef struct NrTask {
    mco_coro *co;
    int64_t addr;
    void *env;
    NrBody body;
    NrDrop drop;
    void *shared;  /* the actor's copy of the top-level values methods read */
    int64_t wait;  /* set as it yields: a mailbox to wait on, or NR_AGAIN */
    struct NrTask *next;  /* run queue */
} NrTask;

typedef struct NrMsg { NrBox *body; int64_t sender; struct NrMsg *next; } NrMsg;
typedef struct {
    NrMsg *head, *tail;
    NrKind kind;
    int64_t gen;     /* bumped when the mailbox is freed */
    NrTask *waiter;  /* the task suspended until this mailbox gets a message */
} NrMailbox;

#define NR_SLOT(addr) ((addr) & 0xffffffffLL)
#define NR_GEN(addr) ((addr) >> 32)
#define NR_GEN_MASK 0x7fffffffLL /* generations wrap, keeping addresses positive */

static pthread_mutex_t nr_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t nr_work = PTHREAD_COND_INITIALIZER;   /* a task was queued */
static pthread_cond_t nr_quiet = PTHREAD_COND_INITIALIZER;  /* main's mail came, or work ran out */
static NrMailbox *nr_mailboxes;
static int64_t nr_nmailboxes, nr_capmailboxes;
static int64_t *nr_free_slots, nr_nfree, nr_capfree;
static NrTask *nr_runq_head, *nr_runq_tail;
static int nr_nqueued;   /* tasks in the run queue: read without the lock by the spinner */
static int nr_spinning;  /* a worker out of work looks for more a while before it sleeps */
static int nr_running;                 /* tasks on a worker right now */
static int nr_target;   /* workers to keep free to run tasks: one per processor */
static int nr_workers;  /* worker threads, spares included */
static int nr_blocked;  /* workers whose task is in a blocking call */
static int nr_idle;     /* workers waiting for a task */
static int nr_parked;   /* spares no longer needed, waiting a while before they end; not workers */
static int nr_unparks;  /* parked spares called back, and not yet woken */
static pthread_cond_t nr_park_cond = PTHREAD_COND_INITIALIZER;
#define NR_SPARE_WORKERS 256
static _Thread_local NrTask *nr_current; /* the worker's task; NULL elsewhere */

/* The running task, or NULL outside tasks. A task that yields
 * may be resumed on another worker, so code in a task reads nr_current only
 * through this call: inlined, the thread's address of it could be kept from
 * before the yield. */
__attribute__((noinline)) static NrTask *nr_self(void) { return nr_current; }

/* The rest of this section runs with nr_lock held, except where it says. */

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

static void nr_add_spare(void);

static void nr_runq_push(NrTask *t) {
    t->next = NULL;
    if (nr_runq_tail) nr_runq_tail->next = t; else nr_runq_head = t;
    nr_runq_tail = t;
    __atomic_store_n(&nr_nqueued, nr_nqueued + 1, __ATOMIC_RELAXED);
    if (!nr_spinning) pthread_cond_signal(&nr_work);  /* a spinning worker will see it */
    nr_add_spare();
}

static NrTask *nr_runq_pop(void) {
    NrTask *t = nr_runq_head;
    if (t) {
        nr_runq_head = t->next;
        if (!nr_runq_head) nr_runq_tail = NULL;
        __atomic_store_n(&nr_nqueued, nr_nqueued - 1, __ATOMIC_RELAXED);
    }
    return t;
}

static int nr_nwatches;

/* Nothing runs and nothing can wake anything: the program is over. */
static int nr_is_quiet(void) {
    return !nr_runq_head && !nr_running && !nr_nwatches;
}

/* Called by a task: yield to its worker, which queues it again when wait, a
 * mailbox, has a message, or at once for NR_AGAIN. The lock is let go while
 * the task is away. */
static void nr_suspend(NrTask *t, int64_t wait) {
    t->wait = wait;
    pthread_mutex_unlock(&nr_lock);
    if (mco_yield(t->co) != MCO_SUCCESS) nr_fail("internal: cannot yield");
    pthread_mutex_lock(&nr_lock);
}

static void nr_enqueue(int64_t to, NrBox *body, int64_t sender) {
    NrMailbox *b = nr_mailbox(to);
    if (!b) return;
    NrMsg *m = nr_alloc(sizeof *m);
    nr_Object_retain(body);
    m->body = body; m->sender = sender; m->next = NULL;
    if (b->tail) b->tail->next = m; else b->head = m;
    b->tail = m;
    if (b->waiter) { nr_runq_push(b->waiter); b->waiter = NULL; }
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

/* From here on, functions take the lock themselves. */

/* The address of the running actor, or of the main program: what its sends
 * carry as sender and where its receives read. Methods and blocks run as
 * part of the actor that calls them, and have no address of their own. */
NR_FN int64_t nr_actor_address(void) {
    NrTask *t = nr_self();
    return t ? t->addr : -1;
}

/* The running actor's copy of the top-level values its methods read, set by
 * the generated code as the actor starts; NULL for the main program's task,
 * which reads the values themselves. */
NR_FN void *nr_actor_shared(void) {
    NrTask *t = nr_self();
    return t ? t->shared : NULL;
}

NR_FN void nr_set_actor_shared(void *shared) {
    nr_self()->shared = shared;
}

/* Any value, as append writes it, on a line of its own: one write, so lines
 * from actors on different threads don't mix. */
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
    int64_t sender = nr_actor_address();
    pthread_mutex_lock(&nr_lock);
    NrMailbox *b = nr_mailbox(to);
    int console = b && b->kind == NR_CONSOLE;
    if (b && !console) nr_enqueue(to, body, sender);
    pthread_mutex_unlock(&nr_lock);
    if (console) nr_console_print_Object(body);
}

/* Each actor's stack, the size of the main thread's: only reserved, its pages
 * get memory once the actor's frames reach them. Below minicoro's bookkeeping
 * at its low end, a no-access guard page makes an overflow fault at once. */
#define NR_ACTOR_STACK (8 * 1024 * 1024)

static size_t nr_page;  /* set by nr_start */

/* Stacks of ended actors, guard pages and all, kept for the next actors, so
 * that starting one makes no system calls. The pages an actor touched stay
 * with its stack: up to NR_STACK_POOL stacks, all of one size. */
#define NR_STACK_POOL 64
static pthread_mutex_t nr_stacks_lock = PTHREAD_MUTEX_INITIALIZER;
static void *nr_stacks[NR_STACK_POOL];
static int nr_nstacks;
static size_t nr_stacks_size;

static void *nr_stack_alloc(size_t size, void *data) {
    (void)data;
    void *kept = NULL;
    pthread_mutex_lock(&nr_stacks_lock);
    if (nr_nstacks && size == nr_stacks_size) kept = nr_stacks[--nr_nstacks];
    pthread_mutex_unlock(&nr_stacks_lock);
    if (kept) return kept;
    char *p = mmap(NULL, size + nr_page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (p == MAP_FAILED) return NULL;
    if (mprotect(p, nr_page, PROT_NONE) != 0) { munmap(p, size + nr_page); return NULL; }
    return p + nr_page;
}

static void nr_stack_free(void *ptr, size_t size, void *data) {
    (void)data;
    pthread_mutex_lock(&nr_stacks_lock);
    int kept = nr_nstacks < NR_STACK_POOL && (!nr_nstacks || size == nr_stacks_size);
    if (kept) { nr_stacks[nr_nstacks++] = ptr; nr_stacks_size = size; }
    pthread_mutex_unlock(&nr_stacks_lock);
    if (!kept) munmap((char *)ptr - nr_page, size + nr_page);
}

/* An actor's task: its block, once. When it returns, its worker frees the actor. */
static void nr_actor_main(mco_coro *co) {
    NrTask *t = mco_get_user_data(co);
    t->body(t->env);
}

static _Thread_local void *nr_altstack;  /* the thread's fault stack, if it is ours */

/* A thread of the runtime's own: a stack for the fault handler, unless the
 * thread has one (sanitizers make their own), and only the faults it
 * handles; other signals go to the main program's thread. */
static void nr_thread_signals(void) {
    stack_t cur;
    if (sigaltstack(NULL, &cur) == 0 && (cur.ss_flags & SS_DISABLE)) {
        nr_altstack = nr_alloc(64 * 1024);
        stack_t ss = {.ss_sp = nr_altstack, .ss_size = 64 * 1024};
        sigaltstack(&ss, NULL);
    }
    sigset_t most;
    sigfillset(&most);
    sigdelset(&most, SIGSEGV);
    sigdelset(&most, SIGBUS);
    pthread_sigmask(SIG_SETMASK, &most, NULL);
}

static void nr_thread(void *(*fn)(void *)) {
    pthread_t t;
    if (pthread_create(&t, NULL, fn, NULL) != 0) nr_fail("cannot start a thread");
    pthread_detach(t);
}

/* Wait up to 50 µs for a task to be queued, without the lock: a message
 * that comes meanwhile is taken without waking a thread. */
static void nr_spin(void) {
    struct timespec start, now;
    clock_gettime(CLOCK_MONOTONIC, &start);
    for (int k = 1;; k++) {
        if (__atomic_load_n(&nr_nqueued, __ATOMIC_RELAXED)) return;
#if defined(__aarch64__)
        __asm__ volatile("yield");
#elif defined(__x86_64__)
        __asm__ volatile("pause");
#endif
        if (k % 64 == 0) {
            clock_gettime(CLOCK_MONOTONIC, &now);
            if ((now.tv_sec - start.tv_sec) * 1000000000L + (now.tv_nsec - start.tv_nsec) > 50000) return;
        }
    }
}

/* A spare no longer needed waits up to 100 ms to be called back by
 * nr_add_spare, which counts it as a worker again: 1 if it was. With
 * nr_lock held. */
static int nr_park(void) {
    nr_parked++;
    struct timespec until;
    clock_gettime(CLOCK_REALTIME, &until);
    until.tv_nsec += 100000000L;
    if (until.tv_nsec >= 1000000000L) { until.tv_sec++; until.tv_nsec -= 1000000000L; }
    int timed_out = 0;
    while (!nr_unparks && !timed_out)
        timed_out = pthread_cond_timedwait(&nr_park_cond, &nr_lock, &until) == ETIMEDOUT;
    if (nr_unparks) { nr_unparks--; return 1; }  /* called back: nr_add_spare counted it */
    nr_parked--;
    return 0;
}

/* Takes ready tasks and runs each until it yields. A task that waits on a
 * mailbox is its waiter only from here, once it has stopped running, so no
 * other worker can resume it before. A worker out of work spins a while
 * if no other does, else sleeps. A worker that finds more workers free to
 * run tasks than nr_target, once blocked calls have returned, parks, and
 * ends if no one needs it within 100 ms. */
static void *nr_worker(void *unused) {
    (void)unused;
    nr_thread_signals();
    pthread_mutex_lock(&nr_lock);
    for (;;) {
        if (nr_workers - nr_blocked > nr_target) {
            nr_workers--;
            if (nr_runq_head) pthread_cond_signal(&nr_work);  /* in case the signal was this one's */
            if (!nr_park()) break;
            continue;
        }
        NrTask *t = nr_runq_pop();
        if (!t) {
            if (!nr_spinning) {
                nr_spinning = 1;
                pthread_mutex_unlock(&nr_lock);
                nr_spin();
                pthread_mutex_lock(&nr_lock);
                nr_spinning = 0;
            } else {
                nr_idle++;
                pthread_cond_wait(&nr_work, &nr_lock);
                nr_idle--;
            }
            continue;
        }
        /* Queued while a worker spun, so no one was woken: wake one for the rest. */
        if (nr_runq_head && nr_idle && !nr_spinning) pthread_cond_signal(&nr_work);
        nr_running++;
        pthread_mutex_unlock(&nr_lock);
        nr_current = t;
        if (mco_resume(t->co) != MCO_SUCCESS) nr_fail("internal: cannot resume a task");
        nr_current = NULL;
        int ended = mco_status(t->co) == MCO_DEAD;
        if (ended) { t->drop(t->env); mco_destroy(t->co); }
        pthread_mutex_lock(&nr_lock);
        nr_running--;
        if (ended) { nr_kill(t->addr); free(t); }
        else if (t->wait == NR_AGAIN || NR_MAILBOX(t->wait)->head) nr_runq_push(t);
        else NR_MAILBOX(t->wait)->waiter = t;
        if (nr_is_quiet()) pthread_cond_broadcast(&nr_quiet);
    }
    pthread_mutex_unlock(&nr_lock);
    if (nr_altstack) {
        stack_t off = {.ss_flags = SS_DISABLE};
        sigaltstack(&off, NULL);
        free(nr_altstack);
    }
    return NULL;
}

/* Workers: NR_THREADS of them, or one per processor. One starts now; the
 * others as tasks are queued that no worker is free for (nr_add_spare), so
 * a program with few actors starts few threads. */
static void nr_start_workers(void) {
    const char *env = getenv("NR_THREADS");
    long n = env ? atol(env) : sysconf(_SC_NPROCESSORS_ONLN);
    if (n < 1) n = 1;
    pthread_mutex_lock(&nr_lock);
    nr_target = (int)n;
    nr_workers = 1;
    pthread_mutex_unlock(&nr_lock);
    nr_thread(nr_worker);
}

/* Work is queued, no worker is idle to take it, and fewer than nr_target
 * workers are free to, as not all have started or some are blocked: call
 * back a parked spare, or start one, up to NR_SPARE_WORKERS more than
 * nr_target. With nr_lock held. */
static void nr_add_spare(void) {
    if (nr_runq_head && !nr_idle && nr_workers - nr_blocked < nr_target
        && nr_workers < nr_target + NR_SPARE_WORKERS) {
        nr_workers++;
        if (nr_parked) {
            nr_parked--;
            nr_unparks++;
            pthread_cond_signal(&nr_park_cond);
        } else {
            nr_thread(nr_worker);
        }
    }
}

/* Around a call that may block for long, such as reading a file: the
 * running task's worker steps aside meanwhile, and a spare runs the other
 * tasks. On the main program's thread, nothing. */
NR_FN void nr_blocking_begin(void) {
    if (!nr_self()) return;
    pthread_mutex_lock(&nr_lock);
    nr_blocked++;
    nr_add_spare();
    pthread_mutex_unlock(&nr_lock);
}

NR_FN void nr_blocking_end(void) {
    if (!nr_self()) return;
    pthread_mutex_lock(&nr_lock);
    nr_blocked--;
    if (nr_workers - nr_blocked > nr_target) pthread_cond_broadcast(&nr_work);  /* a spare too many: idle ones end */
    pthread_mutex_unlock(&nr_lock);
}
static pthread_once_t nr_workers_once = PTHREAD_ONCE_INIT;

/* address run value [ v | ... ]: the receiver becomes the address of a new
 * actor, which runs body once, on a worker. env holds the copy of value and
 * the values the block uses, and is the actor's. The block's receive reads
 * this address's mailbox. */
NR_FN void nr_run(int64_t *self, void *env, NrBody body, NrDrop drop) {
    pthread_once(&nr_workers_once, nr_start_workers);
    NrTask *t = nr_alloc(sizeof *t);
    memset(t, 0, sizeof *t);
    t->env = env;
    t->body = body;
    t->drop = drop;
    mco_desc desc = mco_desc_init(nr_actor_main, NR_ACTOR_STACK);
    desc.alloc_cb = nr_stack_alloc;
    desc.dealloc_cb = nr_stack_free;
    desc.user_data = t;
    if (mco_create(&t->co, &desc) != MCO_SUCCESS) nr_fail("run: cannot create its task");
    pthread_mutex_lock(&nr_lock);
    t->addr = *self = nr_new_address();
    NR_MAILBOX(t->addr)->kind = NR_ACTOR;
    nr_runq_push(t);
    pthread_mutex_unlock(&nr_lock);
}

/* ---- waiting on file descriptors ----
 * nr_watch_events(fd, addr, events): when fd can be read (POLLIN), written
 * (POLLOUT), or is closed, the actor at addr gets one message, nil, from
 * nowhere (-1), and fd is no longer watched; the actor watches it again for
 * the next. Each fd has one watch: this replaces what was watched on it, and
 * events 0 forgets it. nr_watch(fd, addr) watches for reading;
 * nr_unwatch(fd) forgets fd, before it is closed and its number reused.
 * std/network is built on these. A thread of its own polls the watched
 * descriptors, and a pipe wakes it when they change. */

typedef struct { int fd; short events; int64_t addr; } NrWatch;
static NrWatch *nr_watches;
static int nr_capwatches;
static int nr_wake[2];  /* the poller's pipe */

static void *nr_poller(void *unused) {
    (void)unused;
    nr_thread_signals();
    struct pollfd *fds = NULL;
    NrWatch *seen = NULL;
    int cap = 0;
    for (;;) {
        /* What is watched now, with the pipe first. */
        pthread_mutex_lock(&nr_lock);
        int n = nr_nwatches;
        if (n + 1 > cap) {
            cap = (n + 1) * 2;
            fds = realloc(fds, sizeof(struct pollfd) * (size_t)cap);
            seen = realloc(seen, sizeof(NrWatch) * (size_t)cap);
            if (!fds || !seen) nr_fail("out of memory");
        }
        memcpy(seen, nr_watches, sizeof(NrWatch) * (size_t)n);
        pthread_mutex_unlock(&nr_lock);
        fds[0].fd = nr_wake[0];
        fds[0].events = POLLIN;
        for (int k = 0; k < n; k++) { fds[k + 1].fd = seen[k].fd; fds[k + 1].events = seen[k].events; }
        while (poll(fds, (nfds_t)n + 1, -1) < 0)
            if (errno != EINTR) nr_fail("poll failed");
        char drain[64];
        if (fds[0].revents) while (read(nr_wake[0], drain, sizeof drain) > 0) {}
        /* A watch that fired ends, and its actor is told; unless it changed
         * meanwhile, as the fd was unwatched and maybe watched again. */
        pthread_mutex_lock(&nr_lock);
        for (int i = 0; i < n; i++) {
            if (!(fds[i + 1].revents & (POLLIN | POLLOUT | POLLHUP | POLLERR))) continue;
            for (int k = 0; k < nr_nwatches; k++) {
                if (nr_watches[k].fd != seen[i].fd || nr_watches[k].addr != seen[i].addr) continue;
                nr_watches[k] = nr_watches[--nr_nwatches];
                nr_enqueue(seen[i].addr, NULL, -1);
                break;
            }
        }
        if (nr_is_quiet()) pthread_cond_broadcast(&nr_quiet);
        pthread_mutex_unlock(&nr_lock);
    }
    return NULL;
}

static void nr_start_poller(void) {
    if (pipe(nr_wake) < 0) nr_fail("cannot make a pipe");
    fcntl(nr_wake[0], F_SETFL, O_NONBLOCK);
    fcntl(nr_wake[1], F_SETFL, O_NONBLOCK);
    nr_thread(nr_poller);
}
static pthread_once_t nr_poller_once = PTHREAD_ONCE_INIT;

/* The watches changed: the poller polls them again. A full pipe will wake it
 * already. */
static void nr_wake_poller(void) {
    ssize_t w = write(nr_wake[1], "", 1);
    (void)w;
}

NR_FN void nr_watch_events(int fd, int64_t addr, short events) {
    if (events) pthread_once(&nr_poller_once, nr_start_poller);
    pthread_mutex_lock(&nr_lock);
    int k = 0;
    while (k < nr_nwatches && nr_watches[k].fd != fd) k++;
    int changed = k < nr_nwatches || events;
    if (!events) {
        if (k < nr_nwatches) nr_watches[k] = nr_watches[--nr_nwatches];
    } else {
        if (k == nr_nwatches) {
            if (nr_nwatches == nr_capwatches) {
                nr_capwatches = nr_capwatches ? nr_capwatches * 2 : 16;
                nr_watches = realloc(nr_watches, sizeof(NrWatch) * (size_t)nr_capwatches);
                if (!nr_watches) nr_fail("out of memory");
            }
            nr_nwatches++;
        }
        nr_watches[k] = (NrWatch){fd, events, addr};
    }
    pthread_mutex_unlock(&nr_lock);
    if (changed) nr_wake_poller();
}

NR_FN void nr_watch(int fd, int64_t addr) { nr_watch_events(fd, addr, POLLIN); }
NR_FN void nr_unwatch(int fd) { nr_watch_events(fd, -1, 0); }

/* Wait until mailbox me, the running actor's or a call's, has a message.
 * Returns it, owned, and its sender. An actor that takes a message lets the
 * others have a turn first, so one that is never short of messages can't
 * starve them. */
static NrBox *nr_receive_at(int64_t me, int64_t *sender) {
    NrMsg *m;
    NrTask *t = nr_self();
    pthread_mutex_lock(&nr_lock);
    while (!(m = nr_dequeue(me))) nr_suspend(t, me);
    if (nr_runq_head) nr_suspend(t, NR_AGAIN);
    pthread_mutex_unlock(&nr_lock);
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
    pthread_mutex_lock(&nr_lock);
    NrMailbox *b = nr_mailbox(to);
    if (!b) { pthread_mutex_unlock(&nr_lock); return NULL; }
    if (b->kind == NR_CONSOLE) nr_fail("call: the console prints, and never answers");
    int64_t me = nr_new_address(), from;
    if (nr_ncalls == nr_capcalls) {
        nr_capcalls = nr_capcalls ? nr_capcalls * 2 : 16;
        nr_calls = realloc(nr_calls, sizeof(NrCall) * (size_t)nr_capcalls);
        if (!nr_calls) nr_fail("out of memory");
    }
    nr_calls[nr_ncalls++] = (NrCall){me, to};
    nr_enqueue(to, body, me);
    pthread_mutex_unlock(&nr_lock);
    NrBox *answer = nr_receive_at(me, &from);
    pthread_mutex_lock(&nr_lock);
    for (int k = 0; k < nr_ncalls; k++)
        if (nr_calls[k].me == me) { nr_calls[k] = nr_calls[--nr_ncalls]; break; }
    nr_kill(me);
    pthread_mutex_unlock(&nr_lock);
    return answer;
}

/* A fault in the running actor's guard page is a stack overflow: say so.
 * Runs on its own stack, since the faulting one is full. */
static void nr_on_fault(int sig, siginfo_t *info, void *uc) {
    (void)uc;
    char *addr = info->si_addr, *co = nr_current ? (char *)nr_current->co : NULL;
    if (co && addr < co && addr >= co - nr_page) {
        static const char msg[] = "noreturn runtime error: stack overflow in an actor\n";
        fflush(stdout);
        ssize_t w = write(2, msg, sizeof msg - 1);
        (void)w;
        _exit(1);
    }
    signal(sig, SIG_DFL);
}

static void nr_start(void) {
    nr_page = (size_t)sysconf(_SC_PAGESIZE);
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

static int nr_main_ended;

static void nr_main_drop(void *env) { (void)env; nr_main_ended = 1; }

/* Run the program, a task, and wait until nothing can happen anymore. If
 * that comes while the program still waits for a message, none can come. */
static void nr_run_main(NrBody program) {
    int64_t addr;
    nr_run(&addr, NULL, program, nr_main_drop);
    pthread_mutex_lock(&nr_lock);
    while (!nr_is_quiet()) pthread_cond_wait(&nr_quiet, &nr_lock);
    if (!nr_main_ended) nr_fail("receive: deadlock, no message can ever arrive");
    pthread_mutex_unlock(&nr_lock);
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
    pthread_mutex_lock(&nr_lock);
    int64_t console = nr_new_address();  /* before NR_MAILBOX reads the table it may move */
    NR_MAILBOX(console)->kind = NR_CONSOLE;
    pthread_mutex_unlock(&nr_lock);
    return console;
}
