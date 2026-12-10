/* noreturn_runtime.c: the runtime, copied ahead of every generated program
 * (noreturn_emit.py).
 *
 * Every value has the C type of its class, so there are no tagged values here:
 * only what generated code calls. Arrays are generated per element class from
 * NR_ARRAY; an Object is an NrBox. */
/* arpa/inet.h, netinet/in.h, poll.h and sys/socket.h are for std/network's C text, sys/stat.h for std/files'. */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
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
    /* Every element of s pushed onto *p, in order, with room made once. s may \
     * be *p itself. */                                                             \
    NR_FN void A##_concat(A **p, A *s) {                                           \
        long n = A##_len(s);                                                        \
        if (!n) return;                                                             \
        A##_retain(s); /* reserve may move *p's buffer, and s may be it */          \
        long len = A##_len(*p);                                                     \
        if (!*p || NR_RC((*p)->rc) > 1 || len + n > (*p)->cap)                         \
            A##_reserve(p, len + n > 2 * len ? len + n : 2 * len);                  \
        for (long k = 0; k < n; k++) RETAIN(s->data[k]);                            \
        memcpy((*p)->data + len, s->data, (size_t)n * sizeof(T));                   \
        (*p)->len = len + n;                                                        \
        A##_release(s);                                                             \
    }                                                                               \
    /* Every element dropped. A shared buffer is let go of, not copied; one only  \
     * *p holds keeps its room for what comes next. */                              \
    NR_FN void A##_clear(A **p) {                                                  \
        A *a = *p;                                                                  \
        if (!a) return;                                                             \
        if (NR_RC(a->rc) > 1) {                                                     \
            A##_release(a);                                                         \
            *p = NULL;                                                              \
            return;                                                                 \
        }                                                                           \
        for (long k = 0; k < a->len; k++) RELEASE(a->data[k]);                      \
        a->len = 0;                                                                 \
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
/* p := v: a value keeps its class, so v must be of the class p holds; a
 * place still nil (a field that starts as nil) takes any. */
NR_FN void nr_Object_set(NrBox **p, NrBox *v) {
    if (*p && nr_class_of(*p) != nr_class_of(v))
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
 * its own: its block runs as a generator (see generators below), a chain of
 * frames on the heap, each a generated struct holding a waiting method's or
 * block's variables, and a step function that runs it from where it last
 * stopped (NrFrame). Code that can't wait is plain C, run on the worker's
 * stack by the step that calls it. receive and call yield what they wait
 * for, and the prelude's Actor turn, run by the worker, answers from the
 * mailboxes until one is empty. Worker threads, one per processor, take
 * ready tasks from their run queues and give each a turn, so actors run
 * side by side. A task whose program waits on an empty mailbox returns to
 * its worker, and is queued again when a message arrives. The process's own
 * thread only waits for the end.
 *
 * Nothing is kept under one lock, so that workers doing unrelated things
 * don't wait for each other:
 * - each mailbox has a lock of its own, for its messages, the task waiting
 *   on it and the calls waiting for its answer; mailboxes are in chunks that
 *   never move;
 * - each worker has a run queue of its own, which only it adds to; non-workers
 *   (the poller, the process's thread) add to a global one. A worker out of
 *   work takes half of another's queue;
 * - the free mailbox slots are a stack changed with compare-and-swap;
 *   nr_watch_lock keeps the watched file descriptors;
 * - nr_sched keeps the worker threads' counts and their sleeping and waking,
 *   taken only when a worker runs out of work, is woken, or blocks.
 * A task never holds a lock while it runs the program's own code, and none is
 * taken while another is held except in the order watch, mailbox, queue,
 * nr_sched.
 *
 * An address is a mailbox slot and the slot's generation: gen << 32 | slot.
 * A freed mailbox's slot is reused with the next generation, so older
 * addresses of it reach nothing. -1 is nowhere. */

static void nr_append_Object(NrString **s, NrBox *b);  /* generated */

typedef enum { NR_PLAIN, NR_ACTOR, NR_STDOUT, NR_STDERR } NrKind;

/* A frame of a task: generated structs begin with one. step runs the frame
 * from where it stopped, at, which is 0 at first, and says what next:
 * NR_DONE, it has ended and released what it holds; NR_CALL, it has called a
 * frame that waits (nr_enter), which runs now and goes back to it when done. */
typedef struct NrFrame NrFrame;
typedef int (*NrStep)(NrFrame *f);
typedef struct NrFrameOps NrFrameOps;
struct NrFrame { NrStep step; NrFrame *caller; const NrFrameOps *ops; int at; };
/* NR_YIELD: a generator's frame has stopped at a yield; its step goes back
 * to whoever stepped the generator. */
enum { NR_DONE, NR_CALL, NR_YIELD };

/* Copying a generator copies its frames: each old frame's place and size,
 * and where its copy is, so that pointers into old frames (a receiver, a
 * record argument, a block's frame) can be moved to the copies. */
typedef struct { uintptr_t old; size_t size; char *copy; } NrCopyAt;
typedef struct { int n; NrCopyAt *at; } NrCopy;

/* What a generated frame needs to be copied or dropped mid-run: its size;
 * copy, given a byte copy of the frame, moves its pointers to the copies and
 * retains what it holds where it stopped; drop releases what it holds where
 * it stopped. NULL in frames that are never part of a generator. */
struct NrFrameOps { size_t size; void (*copy)(NrFrame *f, NrCopy *c); void (*drop)(NrFrame *f); };

/* An actor's task: the prelude's Actor record, its program and what it
 * waits on, which the generated nr_actor_turn runs (Actor turn). */
typedef struct NrTask {
    void *actor;
    int64_t addr;
    void *shared;  /* the actor's copy of the top-level values methods read */
    struct NrTask *next;  /* run queue */
} NrTask;

/* A pause in a spin: lets the core's other thread run, and saves power. */
static inline void nr_pause(void) {
#if defined(__aarch64__)
    __asm__ volatile("yield");
#elif defined(__x86_64__)
    __asm__ volatile("pause");
#endif
}

/* A lock held for a few instructions at a time: a thread that finds it taken
 * spins, and gives its processor away now and then if it stays taken. */
static inline void nr_spin_lock(int *l) {
    for (int k = 0;; k++) {
        if (!__atomic_load_n(l, __ATOMIC_RELAXED) && !__atomic_exchange_n(l, 1, __ATOMIC_ACQUIRE)) return;
        if (k < 1000) nr_pause(); else sched_yield();
    }
}
static inline void nr_spin_unlock(int *l) { __atomic_store_n(l, 0, __ATOMIC_RELEASE); }

typedef struct NrMsg { NrBox *body; int64_t sender; struct NrMsg *next; } NrMsg;
/* A call waiting for a mailbox's actor to answer: its reply address. */
typedef struct NrCaller { int64_t me; struct NrCaller *next; } NrCaller;
typedef struct {
    int lock;
    NrKind kind;
    int64_t gen;        /* bumped when the mailbox is freed */
    NrMsg *head, *tail;
    struct NrTask *waiter;  /* the task waiting until this mailbox gets a message */
    NrCaller *callers;  /* the calls to this mailbox not yet answered */
    int64_t calling;    /* a reply mailbox's: the address its call went to */
    uint32_t next_free; /* while free: the next free slot, as in nr_free_head */
} __attribute__((aligned(64))) NrMailbox;  /* a cache line each, so neighbours don't slow each other */

#define NR_SLOT(addr) ((addr) & 0xffffffffLL)
#define NR_GEN(addr) ((addr) >> 32)
#define NR_GEN_MASK 0x7fffffffLL /* generations wrap, keeping addresses positive */

/* The mailboxes, in chunks of NR_CHUNK, made as slots are first used. */
#define NR_CHUNK_BITS 12
#define NR_CHUNK (1 << NR_CHUNK_BITS)
#define NR_CHUNKS (1 << 19)
static NrMailbox *nr_chunks[NR_CHUNKS];
static int nr_slots_lock;   /* for making new slots */
static int64_t nr_nslots;  /* slots made so far */
/* The free slots, a stack threaded through their next_free: the last freed
 * is reused first. Its top as tag << 32 | slot + 1, 0 if empty; the tag
 * counts changes, so a pop that read a top since popped and pushed again
 * fails. */
static uint64_t nr_free_head;

/* A slot's mailbox, whatever its generation; NULL if it was never made. */
static inline NrMailbox *nr_slot(int64_t addr) {
    if (addr < 0 || NR_SLOT(addr) >= (int64_t)NR_CHUNKS * NR_CHUNK) return NULL;
    NrMailbox *chunk = __atomic_load_n(&nr_chunks[NR_SLOT(addr) >> NR_CHUNK_BITS], __ATOMIC_ACQUIRE);
    return chunk ? &chunk[NR_SLOT(addr) & (NR_CHUNK - 1)] : NULL;
}

/* The mailbox an address names, locked; NULL if it is nowhere or was freed. */
static NrMailbox *nr_lock_mailbox(int64_t addr) {
    NrMailbox *b = nr_slot(addr);
    if (!b) return NULL;
    nr_spin_lock(&b->lock);
    if (b->gen != NR_GEN(addr)) { nr_spin_unlock(&b->lock); return NULL; }
    return b;
}

static int64_t nr_pop_slot(void) {
    uint64_t h = __atomic_load_n(&nr_free_head, __ATOMIC_ACQUIRE);
    while (h & 0xffffffffULL) {
        int64_t slot = (int64_t)(h & 0xffffffffULL) - 1;
        uint32_t next = __atomic_load_n(&nr_slot(slot)->next_free, __ATOMIC_RELAXED);
        uint64_t top = (((h >> 32) + 1) << 32) | next;
        if (__atomic_compare_exchange_n(&nr_free_head, &h, top, 1, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            return slot;
    }
    return -1;
}

static void nr_push_slot(int64_t slot) {
    NrMailbox *b = nr_slot(slot);
    uint64_t h = __atomic_load_n(&nr_free_head, __ATOMIC_RELAXED), top;
    do {
        __atomic_store_n(&b->next_free, (uint32_t)h, __ATOMIC_RELAXED);
        top = (((h >> 32) + 1) << 32) | (uint64_t)(slot + 1);
    } while (!__atomic_compare_exchange_n(&nr_free_head, &h, top, 1, __ATOMIC_RELEASE, __ATOMIC_RELAXED));
}

/* A new mailbox of kind: its address. The slot last freed is reused first. */
static int64_t nr_new_address(NrKind kind) {
    int64_t slot = nr_pop_slot();
    if (slot < 0) {
        nr_spin_lock(&nr_slots_lock);
        slot = nr_nslots;
        if (slot >= (int64_t)NR_CHUNKS * NR_CHUNK) nr_fail("too many addresses");
        if (slot % NR_CHUNK == 0) {
            NrMailbox *chunk = aligned_alloc(64, sizeof(NrMailbox) * NR_CHUNK);
            if (!chunk) nr_fail("out of memory");
            memset(chunk, 0, sizeof(NrMailbox) * NR_CHUNK);
            __atomic_store_n(&nr_chunks[slot >> NR_CHUNK_BITS], chunk, __ATOMIC_RELEASE);
        }
        nr_nslots++;
        nr_spin_unlock(&nr_slots_lock);
    }
    NrMailbox *b = nr_slot(slot);
    nr_spin_lock(&b->lock);
    b->kind = kind;
    b->head = b->tail = NULL;
    b->waiter = NULL;
    b->callers = NULL;
    b->calling = -1;
    int64_t gen = b->gen;
    nr_spin_unlock(&b->lock);
    return gen << 32 | slot;
}

/* ---- run queues ---- */

typedef struct {
    int lock;
    int n;  /* tasks in it: read without the lock by workers looking for work */
    NrTask *head, *tail;
} __attribute__((aligned(64))) NrQueue;

static NrQueue nr_global;     /* tasks queued by threads that are not workers */
static NrQueue *nr_queues;    /* a queue per worker thread there may be */
static int nr_nqueues;        /* how many of them have been used: workers look in these */
static char *nr_queue_used;   /* with nr_sched */
static _Thread_local NrQueue *nr_myq;  /* the worker's own; NULL elsewhere */
static _Thread_local unsigned nr_ticks; /* tasks the worker has taken */

static pthread_mutex_t nr_sched = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t nr_work = PTHREAD_COND_INITIALIZER;   /* a sleeping worker was woken */
static pthread_cond_t nr_quiet_cond = PTHREAD_COND_INITIALIZER;
static pthread_cond_t nr_park_cond = PTHREAD_COND_INITIALIZER;
static int nr_quiet;     /* nothing runs and nothing can wake anything: the program is over */
static int nr_target;    /* workers to keep free to run tasks: one per processor */
static int nr_workers;   /* worker threads, spares included; parked ones not */
static int nr_blocked;   /* workers whose task is in a blocking call */
static int nr_idle;      /* workers asleep, waiting for work */
static int nr_wakeups;   /* sleeping workers called to look for work, not yet awake */
static int nr_spinning;  /* workers looking for work: the one a push needn't wake */
static int nr_parked;    /* spares no longer needed, waiting a while before they end */
static int nr_unparks;   /* parked spares called back, and not yet woken */
static int nr_nwatches;  /* file descriptors watched: something may still wake a task */
#define NR_SPARE_WORKERS 256
#define NR_LOAD(x) __atomic_load_n(&(x), __ATOMIC_SEQ_CST)
#define NR_STORE(x, v) __atomic_store_n(&(x), (v), __ATOMIC_SEQ_CST)

static _Thread_local NrTask *nr_current; /* the worker's task; NULL elsewhere */

/* The running task, or NULL outside tasks. */
static inline NrTask *nr_self(void) { return nr_current; }

static void nr_queue_push(NrQueue *q, NrTask *first, NrTask *last, int n) {
    last->next = NULL;
    nr_spin_lock(&q->lock);
    if (q->tail) q->tail->next = first; else q->head = first;
    q->tail = last;
    NR_STORE(q->n, q->n + n);
    nr_spin_unlock(&q->lock);
}

/* The first task of q, and if half, half of the rest too, onto into. */
static NrTask *nr_queue_take(NrQueue *q, NrQueue *into, int half) {
    if (!NR_LOAD(q->n)) return NULL;
    nr_spin_lock(&q->lock);
    NrTask *t = q->head;
    if (!t) { nr_spin_unlock(&q->lock); return NULL; }
    int more = half ? (q->n - 1) / 2 : 0;
    NrTask *first = t->next, *last = t;
    for (int k = 0; k < more; k++) last = last->next;
    q->head = last->next;
    if (!q->head) q->tail = NULL;
    NR_STORE(q->n, q->n - 1 - more);
    nr_spin_unlock(&q->lock);
    if (more) nr_queue_push(into, first, last, more);
    return t;
}

/* Whether any queue has a task. */
static int nr_any_work(void) {
    if (NR_LOAD(nr_global.n)) return 1;
    int n = NR_LOAD(nr_nqueues);
    for (int k = 0; k < n; k++)
        if (NR_LOAD(nr_queues[k].n)) return 1;
    return 0;
}

static void nr_start_worker(void);

/* Tasks were queued: if no worker is looking for work, wake a sleeping one
 * to, or start one if fewer than nr_target are free to run tasks. The one
 * woken looks (nr_spinning) until it finds work or sleeps again, and wakes
 * the next if it finds some, so a burst of tasks wakes workers one at a time. */
static void nr_wake(void) {
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    if (NR_LOAD(nr_spinning) || (!NR_LOAD(nr_idle) && NR_LOAD(nr_workers) - NR_LOAD(nr_blocked) >= nr_target))
        return;
    pthread_mutex_lock(&nr_sched);
    if (!NR_LOAD(nr_spinning)) {
        if (nr_idle) {
            NR_STORE(nr_idle, nr_idle - 1);
            __atomic_add_fetch(&nr_spinning, 1, __ATOMIC_SEQ_CST);
            nr_wakeups++;
            pthread_cond_signal(&nr_work);
        } else if (nr_workers - nr_blocked < nr_target && nr_workers < nr_target + NR_SPARE_WORKERS) {
            NR_STORE(nr_workers, nr_workers + 1);
            __atomic_add_fetch(&nr_spinning, 1, __ATOMIC_SEQ_CST);
            if (nr_parked) {
                nr_parked--;
                nr_unparks++;
                pthread_cond_signal(&nr_park_cond);
            } else {
                nr_start_worker();
            }
        }
    }
    pthread_mutex_unlock(&nr_sched);
}

/* t is ready: on the worker's own queue, or the global one. */
static void nr_ready(NrTask *t) {
    nr_queue_push(nr_myq ? nr_myq : &nr_global, t, t, 1);
    nr_wake();
}

/* m into the mailbox b, locked, which the caller unlocks. Returns the task
 * waiting on it, for the caller to make ready once b is unlocked. */
static NrTask *nr_put(NrMailbox *b, NrMsg *m) {
    m->next = NULL;
    if (b->tail) b->tail->next = m; else b->head = m;
    b->tail = m;
    NrTask *w = b->waiter;
    b->waiter = NULL;
    return w;
}

static NrMsg *nr_msg(NrBox *body, int64_t sender) {
    NrMsg *m = nr_alloc(sizeof *m);
    nr_Object_retain(body);
    m->body = body;
    m->sender = sender;
    return m;
}

/* body, borrowed, to the mailbox at to, if it is still there. */
static void nr_enqueue(int64_t to, NrBox *body, int64_t sender) {
    NrMailbox *b = nr_lock_mailbox(to);
    if (!b) return;
    NrTask *w = nr_put(b, nr_msg(body, sender));
    nr_spin_unlock(&b->lock);
    if (w) nr_ready(w);
}

static void nr_drop(NrMsg *m) { nr_Object_release(m->body); free(m); }

/* Free a mailbox: drop its messages and let its slot be reused. A call
 * waiting on it gets nil, from nowhere: no answer can come anymore. */
static void nr_kill(int64_t addr) {
    NrMailbox *b = nr_lock_mailbox(addr);
    if (!b) return;
    NrMsg *m = b->head;
    NrCaller *c = b->callers;
    b->head = b->tail = NULL;
    b->callers = NULL;
    b->gen = (b->gen + 1) & NR_GEN_MASK;
    nr_spin_unlock(&b->lock);
    while (m) { NrMsg *next = m->next; nr_drop(m); m = next; }
    nr_push_slot(NR_SLOT(addr));
    while (c) { NrCaller *next = c->next; nr_enqueue(c->me, NULL, -1); free(c); c = next; }
}

/* The address of the running actor, or of the main program: what its sends
 * carry as sender and where its receives read. Methods and blocks run as
 * part of the actor that calls them, and have no address of their own. */
NR_FN int64_t nr_actor_address(void) {
    NrTask *t = nr_self();
    return t ? t->addr : -1;
}

/* The running actor's copy of the top-level values its methods read, given
 * to nr_run; NULL for the main program's task, which reads the values
 * themselves. */
NR_FN void *nr_actor_shared(void) {
    NrTask *t = nr_self();
    return t ? t->shared : NULL;
}

/* Any value, as append writes it, on a line of its own: one write, so lines
 * from actors on different threads don't mix. */
static void nr_print_Object(FILE *to, NrBox *b) {
    NrString *t = NULL;
    nr_append_Object(&t, b);
    nr_str_append(&t, "\n", 1);
    fwrite(t->data, 1, (size_t)t->len, to);
    fflush(to);
    NrString_release(t);
}

/* send to message: the message is boxed, and borrowed here. */
NR_FN void nr_send(int64_t to, NrBox *body) {
    if (to < 0) nr_fail("send: this address is nowhere; bind it with run first");
    NrMailbox *b = nr_lock_mailbox(to);
    if (!b) return;
    if (b->kind == NR_STDOUT || b->kind == NR_STDERR) {
        nr_spin_unlock(&b->lock);
        nr_print_Object(b->kind == NR_STDOUT ? stdout : stderr, body);
        return;
    }
    NrTask *w = nr_put(b, nr_msg(body, nr_actor_address()));
    nr_spin_unlock(&b->lock);
    if (w) nr_ready(w);
}

/* A frame of size bytes, for its constructor to fill. */
NR_FN void *nr_frame(size_t size, NrStep step) {
    NrFrame *f = nr_alloc(size);
    f->step = step;
    f->caller = NULL;
    f->ops = NULL;
    f->at = 0;
    return f;
}

/* The ops of a frame that holds nothing: the main program's first. */
static void nr_frame_holds_nothing(NrFrame *f) { (void)f; }
static void nr_frame_copy_nothing(NrFrame *f, NrCopy *c) { (void)f; (void)c; }

/* Where the innermost frame of the generator being stepped here is kept. */
static _Thread_local NrFrame **nr_top_at;

/* From a step function: callee, a new frame, runs now, and caller goes on
 * when it is done. Returns what the step returns. */
NR_FN int nr_enter(NrFrame *caller, NrFrame *callee) {
    callee->caller = caller;
    *nr_top_at = callee;
    return NR_CALL;
}

/* ---- generators ----
 * A generator is a block run part way: a chain of frames, like a task's,
 * stepped by the code that holds it rather than by a worker. Each step runs
 * it on the stepper's thread until a yield, or until the block ends. It is a
 * counted value, like an array: a copy shares it until one of them is
 * stepped, which copies it first. Generated structs begin with an NrGen and
 * go on with what was yielded and the answer to it.
 *
 * A yield of a class the generator's class doesn't name passes out: pass
 * is its class's number, pass_message points at the message, and
 * pass_answer at where its answer goes (or is NULL), both inside the
 * generator's own frames. Whoever stepped it yields the message in turn,
 * then writes the answer it gets and steps it again. */
typedef struct NrGen {
    long rc;
    NrFrame *top;  /* the innermost frame; NULL once the block has ended */
    size_t size;   /* of the generated struct */
    void (*slots)(struct NrGen *g, int retain);  /* retains or releases what was yielded and answered */
    int pass;      /* 0 unless it stopped at a yield that passes out */
    void *pass_message;
    void *pass_answer;
} NrGen;

static _Thread_local NrGen *nr_gen_current;  /* the generator being stepped here, if any */

/* p, moved to the copy if it points into a frame that was copied. */
NR_FN void *nr_reloc(NrCopy *c, const void *p) {
    uintptr_t q = (uintptr_t)p;
    for (int k = 0; k < c->n; k++)
        if (q >= c->at[k].old && q < c->at[k].old + c->at[k].size) return c->at[k].copy + (q - c->at[k].old);
    return (void *)p;
}

NR_FN int nr_gen_ended(const NrGen *g) { return !g || !g->top; }

NR_FN void nr_gen_retain(NrGen *g) { if (g) NR_INC(g->rc); }

NR_FN void nr_gen_release(NrGen *g) {
    if (!g || NR_DEC(g->rc)) return;
    for (NrFrame *f = g->top; f;) {
        NrFrame *up = f->caller;
        f->ops->drop(f);
        free(f);
        f = up;
    }
    g->slots(g, 0);
    free(g);
}

static NrGen *nr_gen_copy(NrGen *g) {
    NrGen *n = nr_alloc(g->size);
    memcpy(n, g, g->size);
    n->rc = 1;
    g->slots(n, 1);
    int frames = 0;
    for (NrFrame *f = g->top; f; f = f->caller) frames++;
    NrCopy c = {0, nr_alloc((size_t)frames * sizeof(NrCopyAt))};
    for (NrFrame *f = g->top; f; f = f->caller) {
        char *copy = nr_alloc(f->ops->size);
        memcpy(copy, f, f->ops->size);
        c.at[c.n++] = (NrCopyAt){(uintptr_t)f, f->ops->size, copy};
    }
    for (int k = 0; k < c.n; k++) {
        NrFrame *f = (NrFrame *)c.at[k].copy;
        f->caller = nr_reloc(&c, f->caller);
        f->ops->copy(f, &c);
    }
    n->top = nr_reloc(&c, g->top);
    n->pass_message = nr_reloc(&c, g->pass_message);
    n->pass_answer = nr_reloc(&c, g->pass_answer);
    free(c.at);
    return n;
}

/* The generator at *p, held by *p only: copied first if it is shared. */
NR_FN void nr_gen_unique(NrGen **p) {
    if (*p && NR_RC((*p)->rc) > 1) {
        NrGen *c = nr_gen_copy(*p);
        nr_gen_release(*p);
        *p = c;
    }
}

/* Runs g until a yield or the end of its block. g is held only by its stepper. */
NR_FN void nr_gen_step(NrGen *g) {
    if (nr_gen_ended(g)) nr_fail("step: the generator has ended");
    NrGen *outer = nr_gen_current;
    NrFrame **outer_top = nr_top_at;
    nr_gen_current = g;
    nr_top_at = &g->top;
    g->pass = 0;
    for (;;) {
        NrFrame *f = g->top;
        int next = f->step(f);
        if (next == NR_CALL) continue;
        if (next == NR_YIELD) break;
        g->top = f->caller;
        free(f);
        if (!g->top) break;
    }
    nr_gen_current = outer;
    nr_top_at = outer_top;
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

/* A task for the worker: from its own queue, now and then the global one
 * first so its tasks aren't kept waiting by a busy worker, or half of
 * another worker's queue if it holds at least `least` tasks. */
static NrTask *nr_find_from(int least) {
    NrTask *t;
    if (++nr_ticks % 61 == 0 && (t = nr_queue_take(&nr_global, nr_myq, 0))) return t;
    if ((t = nr_queue_take(nr_myq, nr_myq, 0))) return t;
    if ((t = nr_queue_take(&nr_global, nr_myq, 1))) return t;
    int n = NR_LOAD(nr_nqueues), me = (int)(nr_myq - nr_queues);
    for (int k = 1; k < n; k++) {
        NrQueue *q = &nr_queues[(me + k) % n];
        if (NR_LOAD(q->n) >= least && (t = nr_queue_take(q, nr_myq, 1))) return t;
    }
    return NULL;
}
static NrTask *nr_find(void) { return nr_find_from(1); }

/* nr_find for up to 50 µs: a task queued meanwhile is taken without waking a
 * thread. For the first 5 µs it leaves another worker's only task to it: a
 * task an actor just made ready is likely to be the next its worker runs, as
 * when it waits for that one's answer, and taking it would move every such
 * exchange between two processors. */
static NrTask *nr_find_spinning(void) {
    struct timespec start, now;
    clock_gettime(CLOCK_MONOTONIC, &start);
    int least = 2;
    for (int k = 1;; k++) {
        NrTask *t = nr_find_from(least);
        if (t) return t;
        nr_pause();
        if (k % 16 == 0) {
            clock_gettime(CLOCK_MONOTONIC, &now);
            long ns = (now.tv_sec - start.tv_sec) * 1000000000L + (now.tv_nsec - start.tv_nsec);
            if (ns > 5000) least = 1;
            if (ns > 50000) return NULL;
        }
    }
}

/* A spare no longer needed waits up to 100 ms to be called back by nr_wake,
 * which counts it as a worker again, looking for work: 1 if it was. With
 * nr_sched held. */
static int nr_park(void) {
    nr_parked++;
    struct timespec until;
    clock_gettime(CLOCK_REALTIME, &until);
    until.tv_nsec += 100000000L;
    if (until.tv_nsec >= 1000000000L) { until.tv_sec++; until.tv_nsec -= 1000000000L; }
    int timed_out = 0;
    while (!nr_unparks && !timed_out)
        timed_out = pthread_cond_timedwait(&nr_park_cond, &nr_sched, &until) == ETIMEDOUT;
    if (nr_unparks) { nr_unparks--; return 1; }
    nr_parked--;
    return 0;
}

static void nr_actor_turn(void *actor);  /* generated: the prelude's Actor turn */
static void nr_actor_free(void *actor);  /* generated */
static _Thread_local int nr_turn_end;    /* set by nr_turn_ended */

/* From turn: the actor's program has ended. */
NR_FN void nr_turn_ended(void) { nr_turn_end = 1; }

/* Gives t a turn: until its program waits on an empty mailbox, or others
 * are ready, or it ends. One that waits made itself a mailbox's waiter or
 * queued itself again (nr_take_now, nr_turn_over), so another worker may
 * already be running it: it isn't touched after its turn unless it ended. */
static void nr_run_task(NrTask *t) {
    nr_current = t;
    nr_turn_end = 0;
    nr_actor_turn(t->actor);
    if (nr_turn_end) {
        nr_kill(t->addr);
        nr_actor_free(t->actor);
        free(t);
    }
    nr_current = NULL;
}

/* Takes ready tasks and runs each until it waits. A worker out of work looks
 * for more a while if no other does (nr_spinning), else sleeps until nr_wake
 * calls it. The last to sleep, finding nothing queued and nothing watched,
 * says the program is over. A worker that finds more workers free to run
 * tasks than nr_target, once blocked calls have returned, parks, and ends if
 * no one needs it within 100 ms. A worker starts looking for work, as it was
 * started or called back by nr_wake for a task. */
static void *nr_worker(void *arg) {
    NrQueue *q = arg;
    nr_thread_signals();
    nr_find_stack();
    nr_myq = q;
    int spinning = 1;
    for (;;) {
        if (NR_LOAD(nr_workers) - NR_LOAD(nr_blocked) > nr_target) {
            pthread_mutex_lock(&nr_sched);
            if (nr_workers - nr_blocked > nr_target) {
                NR_STORE(nr_workers, nr_workers - 1);
                if (spinning) { __atomic_sub_fetch(&nr_spinning, 1, __ATOMIC_SEQ_CST); spinning = 0; }
                pthread_mutex_unlock(&nr_sched);
                /* Its tasks go to the others first. */
                NrTask *t;
                while ((t = nr_queue_take(q, q, 0))) nr_queue_push(&nr_global, t, t, 1);
                nr_wake();
                pthread_mutex_lock(&nr_sched);
                if (!nr_park()) break;
                spinning = 1;  /* nr_wake counted it */
            }
            pthread_mutex_unlock(&nr_sched);
        }
        NrTask *t = spinning ? nr_find_spinning() : nr_find();
        if (!t && !spinning && !NR_LOAD(nr_spinning)) {
            /* Look a while, unless another worker does. */
            pthread_mutex_lock(&nr_sched);
            if (!NR_LOAD(nr_spinning)) { __atomic_add_fetch(&nr_spinning, 1, __ATOMIC_SEQ_CST); spinning = 1; }
            pthread_mutex_unlock(&nr_sched);
            if (spinning) t = nr_find_spinning();
        }
        if (!t) {
            pthread_mutex_lock(&nr_sched);
            if (spinning) { __atomic_sub_fetch(&nr_spinning, 1, __ATOMIC_SEQ_CST); spinning = 0; }
            NR_STORE(nr_idle, nr_idle + 1);
            __atomic_thread_fence(__ATOMIC_SEQ_CST);
            /* A task queued since it last looked: it would wait for nothing. */
            int watched = NR_LOAD(nr_nwatches);
            if (nr_any_work()) {
                NR_STORE(nr_idle, nr_idle - 1);
                pthread_mutex_unlock(&nr_sched);
                continue;
            }
            if (nr_idle == nr_workers && !watched && !nr_wakeups) {
                nr_quiet = 1;
                pthread_cond_broadcast(&nr_quiet_cond);
            }
            while (!nr_wakeups) pthread_cond_wait(&nr_work, &nr_sched);
            nr_wakeups--;
            spinning = 1;  /* nr_wake counted it */
            pthread_mutex_unlock(&nr_sched);
            continue;
        }
        if (spinning) {
            /* Found one: the next worker looks for more, if there is more. */
            spinning = 0;
            if (__atomic_sub_fetch(&nr_spinning, 1, __ATOMIC_SEQ_CST) == 0 && nr_any_work()) nr_wake();
        }
        nr_run_task(t);
    }
    /* Parked, and not called back: it ends, with nr_sched held. */
    nr_queue_used[q - nr_queues] = 0;
    pthread_mutex_unlock(&nr_sched);
    if (nr_altstack) {
        stack_t off = {.ss_flags = SS_DISABLE};
        sigaltstack(&off, NULL);
        free(nr_altstack);
    }
    return NULL;
}

/* A worker thread, with a queue of its own. With nr_sched held. */
static void nr_start_worker(void) {
    int k = 0;
    while (nr_queue_used[k]) k++;
    nr_queue_used[k] = 1;
    if (k >= nr_nqueues) NR_STORE(nr_nqueues, k + 1);
    pthread_t t;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, NR_WORKER_STACK);
    if (pthread_create(&t, &attr, nr_worker, &nr_queues[k]) != 0) nr_fail("cannot start a thread");
    pthread_attr_destroy(&attr);
    pthread_detach(t);
}

/* Workers: NR_THREADS of them, or one per processor, started as tasks are
 * queued that no worker is free for (nr_wake), so a program with few actors
 * starts few threads. */
static void nr_start_workers(void) {
    const char *env = getenv("NR_THREADS");
    long n = env ? atol(env) : sysconf(_SC_NPROCESSORS_ONLN);
    if (n < 1) n = 1;
    nr_target = (int)n;
    nr_queues = aligned_alloc(64, sizeof(NrQueue) * (size_t)(n + NR_SPARE_WORKERS));
    nr_queue_used = calloc((size_t)(n + NR_SPARE_WORKERS), 1);
    if (!nr_queues || !nr_queue_used) nr_fail("out of memory");
    memset(nr_queues, 0, sizeof(NrQueue) * (size_t)(n + NR_SPARE_WORKERS));
}
static pthread_once_t nr_workers_once = PTHREAD_ONCE_INIT;

/* Around a call that may block for long, such as reading a file: the
 * running task's worker steps aside meanwhile, and a spare runs the other
 * tasks. On the main program's thread, nothing. */
NR_FN void nr_blocking_begin(void) {
    if (!nr_self()) return;
    pthread_mutex_lock(&nr_sched);
    NR_STORE(nr_blocked, nr_blocked + 1);
    pthread_mutex_unlock(&nr_sched);
    if (nr_any_work()) nr_wake();
}

NR_FN void nr_blocking_end(void) {
    if (!nr_self()) return;
    pthread_mutex_lock(&nr_sched);
    NR_STORE(nr_blocked, nr_blocked - 1);
    /* A spare too many: a sleeping one wakes to end. */
    if (nr_workers - nr_blocked > nr_target && nr_idle) {
        NR_STORE(nr_idle, nr_idle - 1);
        __atomic_add_fetch(&nr_spinning, 1, __ATOMIC_SEQ_CST);
        nr_wakeups++;
        pthread_cond_signal(&nr_work);
    }
    pthread_mutex_unlock(&nr_sched);
}

/* address run value [ v | ... ]: the receiver becomes the address of a new
 * actor, run on a worker: actor is its Actor record, whose program runs the
 * block on a copy of value; shared is the actor's copy of the top-level
 * values its methods read. The block's receive reads this address's
 * mailbox. */
NR_FN void nr_run(int64_t *self, void *actor, void *shared) {
    pthread_once(&nr_workers_once, nr_start_workers);
    NrTask *t = nr_alloc(sizeof *t);
    t->actor = actor;
    t->shared = shared;
    t->addr = *self = nr_new_address(NR_ACTOR);
    nr_ready(t);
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
static pthread_mutex_t nr_watch_lock = PTHREAD_MUTEX_INITIALIZER;
static NrWatch *nr_watches;
static int nr_capwatches;
static int nr_wake_pipe[2];  /* the poller's pipe */

static void *nr_poller(void *unused) {
    (void)unused;
    nr_thread_signals();
    struct pollfd *fds = NULL;
    NrWatch *seen = NULL;
    int cap = 0;
    for (;;) {
        /* What is watched now, with the pipe first. */
        pthread_mutex_lock(&nr_watch_lock);
        int n = nr_nwatches;
        if (n + 1 > cap) {
            cap = (n + 1) * 2;
            fds = realloc(fds, sizeof(struct pollfd) * (size_t)cap);
            seen = realloc(seen, sizeof(NrWatch) * (size_t)cap);
            if (!fds || !seen) nr_fail("out of memory");
        }
        memcpy(seen, nr_watches, sizeof(NrWatch) * (size_t)n);
        pthread_mutex_unlock(&nr_watch_lock);
        fds[0].fd = nr_wake_pipe[0];
        fds[0].events = POLLIN;
        for (int k = 0; k < n; k++) { fds[k + 1].fd = seen[k].fd; fds[k + 1].events = seen[k].events; }
        while (poll(fds, (nfds_t)n + 1, -1) < 0)
            if (errno != EINTR) nr_fail("poll failed");
        char drain[64];
        if (fds[0].revents) while (read(nr_wake_pipe[0], drain, sizeof drain) > 0) {}
        /* A watch that fired ends, and its actor is told; unless it changed
         * meanwhile, as the fd was unwatched and maybe watched again. The
         * actor is told first: a worker that finds no watch left must find
         * its task queued. */
        pthread_mutex_lock(&nr_watch_lock);
        for (int i = 0; i < n; i++) {
            if (!(fds[i + 1].revents & (POLLIN | POLLOUT | POLLHUP | POLLERR))) continue;
            for (int k = 0; k < nr_nwatches; k++) {
                if (nr_watches[k].fd != seen[i].fd || nr_watches[k].addr != seen[i].addr) continue;
                nr_enqueue(seen[i].addr, NULL, -1);
                nr_watches[k] = nr_watches[nr_nwatches - 1];
                NR_STORE(nr_nwatches, nr_nwatches - 1);
                break;
            }
        }
        pthread_mutex_unlock(&nr_watch_lock);
    }
    return NULL;
}

static void nr_start_poller(void) {
    if (pipe(nr_wake_pipe) < 0) nr_fail("cannot make a pipe");
    fcntl(nr_wake_pipe[0], F_SETFL, O_NONBLOCK);
    fcntl(nr_wake_pipe[1], F_SETFL, O_NONBLOCK);
    nr_thread(nr_poller);
}
static pthread_once_t nr_poller_once = PTHREAD_ONCE_INIT;

/* The watches changed: the poller polls them again. A full pipe will wake it
 * already. */
static void nr_wake_poller(void) {
    ssize_t w = write(nr_wake_pipe[1], "", 1);
    (void)w;
}

NR_FN void nr_watch_events(int fd, int64_t addr, short events) {
    if (events) pthread_once(&nr_poller_once, nr_start_poller);
    pthread_mutex_lock(&nr_watch_lock);
    int k = 0;
    while (k < nr_nwatches && nr_watches[k].fd != fd) k++;
    int changed = k < nr_nwatches || events;
    if (!events) {
        if (k < nr_nwatches) {
            nr_watches[k] = nr_watches[nr_nwatches - 1];
            NR_STORE(nr_nwatches, nr_nwatches - 1);
        }
    } else {
        if (k == nr_nwatches) {
            if (nr_nwatches == nr_capwatches) {
                nr_capwatches = nr_capwatches ? nr_capwatches * 2 : 16;
                nr_watches = realloc(nr_watches, sizeof(NrWatch) * (size_t)nr_capwatches);
                if (!nr_watches) nr_fail("out of memory");
            }
            NR_STORE(nr_nwatches, nr_nwatches + 1);
        }
        nr_watches[k] = (NrWatch){fd, events, addr};
    }
    pthread_mutex_unlock(&nr_watch_lock);
    if (changed) nr_wake_poller();
}

NR_FN void nr_watch(int fd, int64_t addr) { nr_watch_events(fd, addr, POLLIN); }
NR_FN void nr_unwatch(int fd) { nr_watch_events(fd, -1, 0); }

/* From turn: take mailbox me's next message, the running actor's or a
 * call's. 1: got is the message, owned, and sender its sender. 0: the
 * mailbox is empty, and the task is its waiter. 2: there is one, but others
 * are ready and fair is set, so the task is queued again behind them,
 * leaving it, and one never short of messages can't starve the others. On
 * 0 and 2 turn returns at once, since another worker may run the task. */
NR_FN int nr_take_now(int64_t me, NrBox **got, int64_t *sender, int fair) {
    NrTask *t = nr_self();
    NrMailbox *b = nr_slot(me);
    nr_spin_lock(&b->lock);
    NrMsg *m = b->head;
    if (!m) {
        b->waiter = t;
        nr_spin_unlock(&b->lock);
        return 0;
    }
    if (fair && (NR_LOAD(nr_myq->n) || NR_LOAD(nr_global.n))) {
        nr_spin_unlock(&b->lock);
        nr_ready(t);
        return 2;
    }
    b->head = m->next;
    if (!b->head) b->tail = NULL;
    nr_spin_unlock(&b->lock);
    *got = m->body;
    *sender = m->sender;
    free(m);
    return 1;
}

/* call to message answer: send from a reply address made for the call, whose
 * first message, taken with nr_take, is the answer; then nr_call_end frees
 * it, so later ones reach nothing. The actor waits meanwhile; its own
 * mailbox queues. The answer is nil if the address reaches nothing, or stops
 * reaching anything before it answers: the called mailbox keeps the call
 * until then, and nr_kill answers it. */
NR_FN int64_t nr_call_begin(int64_t to, NrBox *body) {
    if (to < 0) nr_fail("call: this address is nowhere; bind it with run first");
    int64_t me = nr_new_address(NR_PLAIN);
    nr_slot(me)->calling = to;  /* only this task knows me yet */
    NrMailbox *b = nr_lock_mailbox(to);
    if (!b) {
        nr_enqueue(me, NULL, -1);
        return me;
    }
    if (b->kind == NR_STDOUT || b->kind == NR_STDERR) nr_fail("call: stdout and stderr print, and never answer");
    NrCaller *c = nr_alloc(sizeof *c);
    c->me = me;
    c->next = b->callers;
    b->callers = c;
    NrTask *w = nr_put(b, nr_msg(body, me));
    nr_spin_unlock(&b->lock);
    if (w) nr_ready(w);
    return me;
}

NR_FN void nr_call_end(int64_t me) {
    NrMailbox *b = nr_lock_mailbox(nr_slot(me)->calling);
    if (b) {
        for (NrCaller **p = &b->callers; *p; p = &(*p)->next) {
            if ((*p)->me == me) {
                NrCaller *c = *p;
                *p = c->next;
                free(c);
                break;
            }
        }
        nr_spin_unlock(&b->lock);
    }
    nr_kill(me);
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

/* The command line, as main got it, for C text in libraries (std/process). */
static int nr_argc;
static char **nr_argv;

static void nr_start(int argc, char **argv) {
    nr_argc = argc;
    nr_argv = argv;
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
static void nr_run_main(void *actor) {
    int64_t addr;
    nr_run(&addr, actor, NULL);
    pthread_mutex_lock(&nr_sched);
    while (!nr_quiet) pthread_cond_wait(&nr_quiet_cond, &nr_sched);
    if (!nr_main_ended) nr_fail("receive: deadlock, no message can ever arrive");
    pthread_mutex_unlock(&nr_sched);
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

/* std/stdio's addresses: mailboxes that print what is sent to them, at once. */
NR_FN int64_t nr_stdout(void) {
    return nr_new_address(NR_STDOUT);
}
NR_FN int64_t nr_stderr(void) {
    return nr_new_address(NR_STDERR);
}
