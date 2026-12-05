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
 * Every actor is a task, and so is the main program. A task has no stack of
 * its own: it is a chain of frames on the heap, each a generated struct
 * holding a waiting method's or block's variables, and a step function that
 * runs it from where it last stopped (NrFrame). Code that can't wait is plain
 * C, run on the worker's stack by the step that calls it. Worker threads, one
 * per processor, take ready tasks from the run queue and step their
 * innermost frame until the task waits or ends, so actors run side by side.
 * A task that receives on an empty mailbox returns to its worker, and is
 * queued again when a message arrives. The process's own thread only waits
 * for the end.
 *
 * One lock, nr_lock, keeps the mailboxes, the run queue, the calls and the
 * watches. A task never holds it while it runs the program's own code.
 *
 * An address is a mailbox slot and the slot's generation: gen << 32 | slot.
 * A freed mailbox's slot is reused with the next generation, so older
 * addresses of it reach nothing. -1 is nowhere. */

static void nr_append_Object(NrString **s, NrBox *b);  /* generated */

typedef enum { NR_PLAIN, NR_ACTOR, NR_CONSOLE } NrKind;

/* A frame of a task: generated structs begin with one. step runs the frame
 * from where it stopped, at, which is 0 at first, and says what next:
 * NR_DONE, it has ended and released what it holds; NR_CALL, it has called a
 * frame that waits (nr_enter), which runs now and goes back to it when done;
 * NR_WAIT, the task waits for what nr_take set. */
typedef struct NrFrame NrFrame;
typedef int (*NrStep)(NrFrame *f);
struct NrFrame { NrStep step; NrFrame *caller; int at; };
enum { NR_DONE, NR_CALL, NR_WAIT };

/* What a task that yields waits for: a mailbox address, or a turn. */
#define NR_AGAIN (-2)

typedef struct NrTask {
    NrFrame *top;  /* the innermost frame: it runs next */
    int64_t addr;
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

/* A pause in a spin: lets the core's other thread run, and saves power. */
static inline void nr_pause(void) {
#if defined(__aarch64__)
    __asm__ volatile("yield");
#elif defined(__x86_64__)
    __asm__ volatile("pause");
#endif
}

/* nr_lock is held for short stretches, so a thread that finds it taken
 * tries again a while before it sleeps in the kernel: waking it again
 * costs more than the wait. */
#define NR_LOCK_SPINS 200
static inline void nr_lock_take(void) {
    for (int k = 0; k < NR_LOCK_SPINS; k++) {
        if (pthread_mutex_trylock(&nr_lock) == 0) return;
        nr_pause();
    }
    pthread_mutex_lock(&nr_lock);
}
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

/* The running task, or NULL outside tasks. */
static inline NrTask *nr_self(void) { return nr_current; }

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

/* The running actor's copy of the top-level values its methods read, given
 * to nr_run; NULL for the main program's task,
 * which reads the values themselves. */
NR_FN void *nr_actor_shared(void) {
    NrTask *t = nr_self();
    return t ? t->shared : NULL;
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
    nr_lock_take();
    NrMailbox *b = nr_mailbox(to);
    int console = b && b->kind == NR_CONSOLE;
    if (b && !console) nr_enqueue(to, body, sender);
    pthread_mutex_unlock(&nr_lock);
    if (console) nr_console_print_Object(body);
}

/* A frame of size bytes, for its constructor to fill. */
NR_FN void *nr_frame(size_t size, NrStep step) {
    NrFrame *f = nr_alloc(size);
    f->step = step;
    f->caller = NULL;
    f->at = 0;
    return f;
}

/* From a step function: callee, a new frame, runs now, and caller goes on
 * when it is done. Returns what the step returns. */
NR_FN int nr_enter(NrFrame *caller, NrFrame *callee) {
    callee->caller = caller;
    nr_self()->top = callee;
    return NR_CALL;
}

/* Each worker's stack, the size of the main thread's: deep recursion in code
 * that doesn't wait runs there. Below it, pthreads' guard page. */
#define NR_WORKER_STACK (8 * 1024 * 1024)

static size_t nr_page;  /* set by nr_start */
static _Thread_local char *nr_stack_low;  /* a worker's stack's lowest address */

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
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, NR_WORKER_STACK);
    if (pthread_create(&t, &attr, fn, NULL) != 0) nr_fail("cannot start a thread");
    pthread_attr_destroy(&attr);
    pthread_detach(t);
}

/* Where the running thread's stack ends, for nr_on_fault. */
static void nr_find_stack(void) {
#if defined(__APPLE__)
    pthread_t self = pthread_self();
    nr_stack_low = (char *)pthread_get_stackaddr_np(self) - pthread_get_stacksize_np(self);
#elif defined(__linux__)
    pthread_attr_t attr;
    void *low;
    size_t size;
    if (pthread_getattr_np(pthread_self(), &attr) == 0) {
        if (pthread_attr_getstack(&attr, &low, &size) == 0) nr_stack_low = low;
        pthread_attr_destroy(&attr);
    }
#endif
}

/* Wait up to 50 µs for a task to be queued, without the lock: a message
 * that comes meanwhile is taken without waking a thread. */
static void nr_spin(void) {
    struct timespec start, now;
    clock_gettime(CLOCK_MONOTONIC, &start);
    for (int k = 1;; k++) {
        if (__atomic_load_n(&nr_nqueued, __ATOMIC_RELAXED)) return;
        nr_pause();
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
    nr_find_stack();
    nr_lock_take();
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
                nr_lock_take();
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
        int ended = 0;
        for (;;) {
            NrFrame *f = t->top;
            int next = f->step(f);
            if (next == NR_CALL) continue;
            if (next == NR_WAIT) break;
            t->top = f->caller;
            free(f);
            if (!t->top) { ended = 1; break; }
        }
        nr_current = NULL;
        nr_lock_take();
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
    nr_lock_take();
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
    nr_lock_take();
    nr_blocked++;
    nr_add_spare();
    pthread_mutex_unlock(&nr_lock);
}

NR_FN void nr_blocking_end(void) {
    if (!nr_self()) return;
    nr_lock_take();
    nr_blocked--;
    if (nr_workers - nr_blocked > nr_target) pthread_cond_broadcast(&nr_work);  /* a spare too many: idle ones end */
    pthread_mutex_unlock(&nr_lock);
}
static pthread_once_t nr_workers_once = PTHREAD_ONCE_INIT;

/* address run value [ v | ... ]: the receiver becomes the address of a new
 * actor, which runs root, on a worker. root holds the copy of value and the
 * values the block uses, runs the block once and releases them; shared is
 * the actor's copy of the top-level values its methods read. The block's
 * receive reads this address's mailbox. */
NR_FN void nr_run(int64_t *self, NrFrame *root, void *shared) {
    pthread_once(&nr_workers_once, nr_start_workers);
    NrTask *t = nr_alloc(sizeof *t);
    memset(t, 0, sizeof *t);
    t->top = root;
    t->shared = shared;
    nr_lock_take();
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
        nr_lock_take();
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
        nr_lock_take();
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
    nr_lock_take();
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

/* From a step function: take mailbox me's next message, the running
 * actor's or a call's. 1: got is the message, owned, and sender its sender.
 * 2: the same, but others are ready, and the task lets them have a turn first
 * (returning NR_WAIT), so one that is never short of messages can't starve
 * them. 0: the mailbox is empty, and the task waits on it (NR_WAIT), then
 * tries again. */
NR_FN int nr_take(int64_t me, NrBox **got, int64_t *sender) {
    NrTask *t = nr_self();
    int r = 0;
    nr_lock_take();
    NrMsg *m = nr_dequeue(me);
    if (!m) {
        t->wait = me;
    } else {
        *got = m->body;
        *sender = m->sender;
        r = 1;
        if (nr_runq_head) { t->wait = NR_AGAIN; r = 2; }
    }
    pthread_mutex_unlock(&nr_lock);
    free(m);
    return r;
}

/* call to message answer: send from a reply address made for the call, whose
 * first message, taken with nr_take, is the answer; then nr_call_end frees
 * it, so later ones reach nothing. The actor waits meanwhile; its own
 * mailbox queues. The answer is nil if the address reaches nothing, or stops
 * reaching anything before it answers. */
NR_FN int64_t nr_call_begin(int64_t to, NrBox *body) {
    if (to < 0) nr_fail("call: this address is nowhere; bind it with run first");
    nr_lock_take();
    NrMailbox *b = nr_mailbox(to);
    if (b && b->kind == NR_CONSOLE) nr_fail("call: the console prints, and never answers");
    int64_t me = nr_new_address();
    if (!b) {
        nr_enqueue(me, NULL, -1);
    } else {
        if (nr_ncalls == nr_capcalls) {
            nr_capcalls = nr_capcalls ? nr_capcalls * 2 : 16;
            nr_calls = realloc(nr_calls, sizeof(NrCall) * (size_t)nr_capcalls);
            if (!nr_calls) nr_fail("out of memory");
        }
        nr_calls[nr_ncalls++] = (NrCall){me, to};
        nr_enqueue(to, body, me);
    }
    pthread_mutex_unlock(&nr_lock);
    return me;
}

NR_FN void nr_call_end(int64_t me) {
    nr_lock_take();
    for (int k = 0; k < nr_ncalls; k++)
        if (nr_calls[k].me == me) { nr_calls[k] = nr_calls[--nr_ncalls]; break; }
    nr_kill(me);
    pthread_mutex_unlock(&nr_lock);
}

/* A fault just below a worker's stack, in its guard page, is a stack
 * overflow: say so. Runs on its own stack, since the faulting one is full. */
static void nr_on_fault(int sig, siginfo_t *info, void *uc) {
    (void)uc;
    char *addr = info->si_addr, *low = nr_stack_low;
    if (low && addr < low + nr_page && addr >= low - 16 * nr_page) {
        static const char msg[] = "noreturn runtime error: stack overflow\n";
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

static int nr_main_ended;  /* set by the generated program as it ends */

/* Run the program, a task, and wait until nothing can happen anymore. If
 * that comes while the program still waits for a message, none can come. */
static void nr_run_main(NrStep program) {
    int64_t addr;
    nr_run(&addr, nr_frame(sizeof(NrFrame), program), NULL);
    nr_lock_take();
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
    nr_lock_take();
    int64_t console = nr_new_address();  /* before NR_MAILBOX reads the table it may move */
    NR_MAILBOX(console)->kind = NR_CONSOLE;
    pthread_mutex_unlock(&nr_lock);
    return console;
}
