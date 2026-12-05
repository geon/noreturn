# Plan: static classes, plain C

The language this leads to is defined in `spec.md`.

## Goal

A language small enough that checking is a single pass with no inference, where
every class has one C representation and `Array of X` compiles to a plain C
array of X. Dynamic behaviour exists exactly where a program writes `Object`.

## The language after the change

### Classes and their C types

| Class                | C representation                                               |
|----------------------|----------------------------------------------------------------|
| Int, Float           | `int64_t`, `double`                                            |
| Bool, Byte           | `uint8_t`                                                      |
| Address              | `int64_t` (slot and generation, as now)                        |
| a record             | a C struct, stored inline: in locals, fields and arrays        |
| `Array of X`         | a refcounted `{ rc, len, cap, X *data }`, X stored inline      |
| String               | `Array of Byte`, defined in the prelude                        |
| Object               | a refcounted box: the value's class and the value              |
| a block with params  | a C function and a struct of the values it captured            |

### Passing and storing

- A receiver is passed by pointer and changed in place.
- Arguments are passed by read-only pointer (scalars by value). The method
  borrows them: no copy, no refcount traffic. Safe because arguments are
  immutable and the caller is suspended for the duration of the call.
- A value is copied when it is stored: `let`, a field, an array, an actor
  message. For a record that is a struct copy; for an array, String or box it
  shares the data and bumps its count.
- Changing shared heap data copies it first (copy-on-write, as now).
- Records that contain heap data get generated copy and drop functions.

### Declared parameter classes

Methods and blocks declare their parameters' classes; the receiver's class is
the class the method is defined on.

    Point define translate [ p dx Int dy Int | ... ]

A block written where a message expects one (`map`, `collect`, `if`, a
condition) gets its parameter classes from that message, so its classes can
be left out. That is checking against a known signature, not inference.

### Copying classes, and generics

`let Point3 Point field z Int` copies Point: its fields, methods and format.
A Point3 is not a Point: there is no substitution. Methods are compiled once
per class they are used with.

A class can name a parameter class, bound by copies with `of`. Array is the
built-in instance of this.

    let Pair Record
        param First
        param Second
        field first First
        field second Second
    let Entry Pair of String Int

A class declares its own parameters, and `of` binds them in order; Array's one
parameter is `Item`. A class with an unbound parameter is abstract. Its methods
are checked and compiled per binding. There are no class expressions: a field's
class is a name.

### Object

- Storing a value where an Object goes boxes it, keeping its class.
- `answer is v Point` tests a box's class (exactly: a Point3 is not a Point).
- `p := v` unboxes into a typed variable, checked at run time.
- Sending a message to an Object dispatches at run time. The compiler knows
  every class that is ever boxed, and compiles their methods and formats for
  dynamic dispatch.
- Actor messages are Objects, so actors can still accept several classes.

### Control flow

Control flow is statements (`if`, `ifElse`, `unless`, `loop`, `stop`, `for`,
`send`, `receive`), and a condition is a Bool variable set by comparisons. The
frame as a receiver, conditions as blocks, and frame snapshots go away. Each
statement maps to its C counterpart.

### What goes away

- Inferring parameter classes from the first call; checking a method once per
  call signature.
- Passing a copy of a class where the original class is expected.
- Tagged `Value`s everywhere, and with them the runtime's generic paths and
  most fast-path special cases (guards, scalar-array checks, Range scalar
  replacement, record reuse, append bypass).
- Most of the 49 built-in messages: String operations move to the library,
  written over `Array of Byte`.

## The compiler after the change

- **Front end**: lexer, parser and modules as now.
- **Checker**: one pass. A class table (fields, parameter classes, copies),
  declared signatures, the class of every expression, and boxing points marked
  where a value meets Object. Generic methods are checked per binding.
- **Back end**: emits typed C. One C struct per record class and per frame; one
  C function per method per class; direct calls for known classes, a dispatch
  table only for Object receivers. Array and String operations are generated
  per element class, or written as macros over the element type.
- **Runtime**: shrinks to Object boxes and dispatch, the scheduler and
  coroutines, mailboxes, the network, files, and the formatting primitives
  that need C (Float formatting and parsing).

## Stages

Each stage ends with every example and test passing and the benchmarks run.

1. **Language changes on the current compiler.** (Done: declared parameter
   classes, no substitution, exact `is`, records copied from `Record`,
   control flow as statements, `param` and `of` for any class, explicit
   unboxing of Objects for typed arguments and array elements.) Declared parameter classes
   (the checker uses them instead of inferring); no substitution of copies;
   `is` tests the exact class; `param` and `of` for any class. Update the
   examples and the standard library. Still the old back end, so behaviour can
   be compared.
2. **Every function typed.** (Done.) The existing checker already checks in
   one pass with declared classes; what was missing was compiling a method once
   per class it is checked for. Each version is registered on its class, and a
   call whose receiver's class is known calls its version directly. Now no
   method or block is compiled without static types; only Object is dynamic.
   Proven Ints, Floats, Bools and Addresses are no longer released on return.
   Marking the points where values are boxed into Object moves to stage 3,
   which is the first consumer of it.
3. **The new back end, without Object or actors.** Int, Float, Bool, Byte,
   records, arrays, methods, blocks, conditions, loops, modules. Sieve, Queens,
   Permute, Towers, Bounce and NBody move to it; compare their speed with C.
4. **Object, formats and Strings.** Boxes and dynamic dispatch; `append` and
   `format` with static dispatch; String as `Array of Byte`; String operations
   moved into the prelude and std. The pipelines, records, format, modules and
   files examples move.
5. **Actors and I/O.** Coroutines, mailboxes, the network and files on the new
   back end. Actors, tasks, mailboxes, Chat and HTTP move.
6. **Remove the old back end** and the parts of the runtime only it used.
   (Done.)

## Open questions

- **Recursive classes.** A Tree holding an `Array of Tree` needs a class to be
  named before it is complete. Generics make this more pressing.
- **Testing and unboxing in one step.** After `is message Address`, the body
  still needs `let joiner Address; joiner := message`. A message that unboxes
  only if the class matches, and answers whether it did (like Swift's
  `if let`), would remove the redundancy without flow analysis. Deferred.
- **Errors in generic code** surface per binding. Keep the messages pointing at
  both the generic code and the binding that broke it.
- **Large records copied often by `let`.** If that shows up, the compiler
  could box large record classes behind copy-on-write, per class.
- **Blocks as values.** Blocks go down only (see Where things stand). A block
  stored in a variable and run later would need a signature its class names
  (`Block of Int`), and a C closure: decide when something needs it.
- **Spare workers only for calls that are slow** (planned, not started).
  Now `nr_blocking_begin` starts a spare at once when work is queued and
  no worker is idle, so a read from the page cache (about 10 µs on this
  machine) can start a thread (about 14 µs) for nothing; an SSD read is
  about 100 µs. The plan, after Go's sysmon:
  - `nr_blocking_begin` and `nr_blocking_end` only record, in the worker's
    slot, since when it is blocked, and clear it: no lock, no spare.
  - A monitor thread checks every ~20 µs while any worker is blocked, and
    backs off to ~10 ms while none is. A worker blocked for over 20 µs,
    with work queued and no worker idle, gets a spare started or woken.
  - Spares park for ~100 ms before ending (done, see Where things stand).
  - It has to be a thread of its own: when every worker is blocked, no
    worker runs scheduler code to notice.
  A cheaper step first, if wanted: a worker about to run a task starts a
  spare if a worker has been blocked for over 20 µs, and `nr_blocking_begin`
  starts one at once only when it would block the last free worker (so
  queued tasks never wait for every worker's read).
  Decided: the scheduler keeps starting threads too, not only
  `nr_blocking_begin`. With spares started only for the last free worker,
  actors that don't block would run on one core while the others' reads
  last, and indefinitely if those reads hang.
- **Cheaper calls** (possible, not started). A `call` to an actor and back
  is ~190 ns on one worker and ~450 ns on all; running the woken task on
  the caller's worker (stealable, see Where things stand) would make it
  ~320 ns. Most of the 190 ns is the call's own work, not threads:
  a reply mailbox made and freed per call, with an entry in `nr_calls`;
  two messages boxed and malloc'd; atomic count changes; `nr_lock` taken
  about six times; two coroutine switches; and the answer unboxed. Ways
  down, toward ~100 ns (Go's channels and Erlang's messages are 100-200 ns):
  - one reply mailbox per actor, reused, with the waiting call marked in
    the mailbox instead of `nr_calls`;
  - the lock taken once per operation: send and suspend as one step, and
    a call's setup with its send;
  - message structs from a free list instead of malloc.
  Not profiled: profile first, to see which of these is worth most.
- **The one scheduler lock** (done, 2026-12-05). Measured with the deep
  Mandelbrot view (examples/mandelbrot.noreturn, 800 by 600, ~1,100
  iterations a pixel): no actors 1.9 s; an actor per row 0.22 s on 10
  workers (8.6x, near zero system time); an actor per pixel, 480,000 actors,
  2.7 s on 10 workers with 11.3 s of system time, 1.8 s on 4 (since
  stackless actors: 1.8 s on 10, 9.6 s of it system time, 0.8 s on 4, 2.2 s
  on 1, so the lock is what is left). Counted on 10
  workers: 4.8 million acquisitions of `nr_lock`, about 10 per actor, of
  which 755,000 found it taken and slept in the kernel, and 182,000 waits of
  idle workers; only 3,600 stacks mapped. On 1 worker nothing waits: the
  7.5 s of system time is 480,000 stacks mapped, since main makes every
  actor before any runs (stackless actors, docs/continuations.md). Steps,
  cheapest first:
  - Try the lock ~200 times (with a pause instruction) before sleeping on
    it: tried in a generated program, 2.67 s to 2.03 s on 10 workers
    (system time 11.3 s to 7.7 s), 1.78 s to 1.65 s on 4. The macOS
    first-fit mutex policy made no difference. Done (2026-12-05,
    `nr_lock_take`, NR_LOCK_SPINS 200), with stackless actors: on 4
    workers 0.77 s to 0.72 s, on 6 1.30 s to 0.75 s (system time 3.3 s to
    0.6 s), on 10 1.76 s to 1.49 s (8.9 s to 5.9 s); 1 and 2 as before.
    50 spins helped less; 1000 was better on 10 (1.0-1.3 s) but worse and
    noisier on 4 and 6; 5000 worse throughout.
  - Take the lock fewer times per actor, and split the lock: done together
    (2026-12-05), and `nr_lock` is gone. What it kept is now:
    - mailboxes in chunks of 4096 that never move (`nr_chunks`), each a
      cache line with a spinlock of its own over its messages, its waiter
      and its open calls (`callers`, replacing `nr_calls`; a reply mailbox
      keeps the address it called in `calling`). A send appends and takes
      the waiter under that one lock;
    - free slots: a stack threaded through the mailboxes, changed with
      compare-and-swap and tagged against ABA, still last-freed-first, so
      the addresses tests print are as before;
    - a run queue per worker (`nr_myq`), which only its worker adds to;
      non-workers add to `nr_global`. A worker takes from its own, every
      61st time from the global one first, then the global one, then half
      of another worker's. For its first 5 µs a worker looking for work
      leaves another's only task alone: otherwise a call to a new actor
      (examples/mailboxes) moved between two processors every time;
    - `nr_sched`, a mutex, only for workers falling asleep, being woken,
      spares and blocking calls. Waking is Go's: a push wakes a sleeping
      worker only if none is looking for work (`nr_spinning`), and the
      woken one looks, and wakes the next if it finds some;
    - the end: the last worker to fall asleep, finding nothing queued and
      nothing watched (read before the queues, as the poller queues before
      it unwatches), says the program is over;
    - a task that waits makes itself the mailbox's waiter, or queues itself
      to yield, inside `nr_take`, under the mailbox's lock, having set where
      to go on; nothing touches it after, so the worker has no bookkeeping.
    Spinlocks spin 1000 times before `sched_yield`: 100 was ~0.1 µs on the
    M1, and the yields were half the time; 1000 took 10 workers on 4x the
    Mandelbrot from 2.05 s to 1.6 s.
    Mandelbrot per pixel (480,000 actors), against the single lock with
    spinning: 1 worker 2.0 s (same), 2 1.14 to 1.08 s, 4 0.72 to 0.62 s, 6
    0.75 to 0.44 s, 8 0.37 s, 10 1.49 to 0.38 s (system time 5.9 s to
    0.13 s). More workers no longer make it slower. What is left is the
    main program: it makes every actor and takes every result, and a
    profile (on 4x the pixels) has it busy all the time. examples/mailboxes,
    the per-row Mandelbrot and the benchmarks are as before. TSan is clean
    on the actor examples and tests at 1, 2, 4 and 10 workers, and each ran
    100 times at 1 to 16 workers with the expected output.

## Where things stand (2026-12-03)

- All six stages are done. The old back end (the tagged `Value` runtime and
  `noreturnc.py`'s code generator) is gone. `noreturnc.py` now holds the
  lexer, parser and module loading; `noreturn_types.py` checks;
  `noreturn_emit.py` generates C; `noreturn_runtime.c` is the runtime.
  `--typed` is gone, and `tests/typed/` is now `tests/`.
- Every test in `run_tests.sh` passes: the 19 examples with expected output,
  the fourteen tests in `tests/` (each may end with a run-time error, compared
  too), Chat and HTTP. The Chat test needs port 8080 free; the HTTP tests
  use 8081 and 8082. When a port is taken by a server the user is running,
  the tests refuse to start rather than talk to it: run them against a copy
  on another port instead.
- Benchmarks (`benchmarks/run.py`), against C (the machine is noisy: a few
  tenths either way): Sieve 2.1x, Permute 1.0x, Queens 1.9x, Towers 1.6x,
  Bounce 1.5x, NBody 1.2x, Headers 3.3x. The old back end ran them at 3x to
  8x, and Headers at 19x.
- Decided when the old back end went, keeping what the typed one did:
  `append` uses a class's last `format` in the program, decided when
  compiling, so an append written before a `format` statement uses it too;
  and a built-in message an Object's class doesn't take stops the program
  with "String does not understand '+'".
- A Float prints as the shortest text that reads back as it, so 100.0 prints
  `1e+02`. Still open.
- A method defined twice for one class is a compile error: a call runs the
  one version for its class. The old back end let the later define win.
- Headers: most of its time is malloc and free, and `slice` growing its
  result a byte at a time. The user chose not to add a bulk copy for now.
- Not supported yet, as compile errors ("not supported yet: ..."): whatever
  no example or test reached; `noreturn_emit.py`'s `not_yet` calls list them.
- C text (C between backticks, a statement of its own, `$name` for a
  variable) is allowed in the prelude and `std/` only. Files moved onto it: `std/files`
  calls fopen directly, and the `files` address, `FileWrite`, the
  `NR_FILES` mailbox kind and the generated `nr_files_answer` are gone. With
  one reserved slot fewer, a new actor's address is one lower (the
  `mailboxes` expected output changed for that). Every name C text
  mentions counts as changed, so a parameter it names is retained.
- The network moved the same way: `std/network.noreturn` holds `Listen`,
  the `network` actor, an acceptor actor per listening socket and an actor
  per connection, with C text for socket, accept, read and write. The
  runtime keeps `nr_watch(fd, addr)` (one-shot: the actor gets nil from
  nowhere when fd can be read), `nr_unwatch` and `nr_actor_address`; the
  scheduler polls the watched descriptors when no task is ready. `network`
  and `Listen` are no longer built in, so chat and http import them, and
  the only reserved address is the console (the `mailboxes` output changed
  again: one fewer reserved slot). The tests, ASan, UBSan and leaks agree.
- Actors are stackless (2026-12-05; docs/continuations.md, "As built"): code
  that can wait compiles to a frame struct and a step function, minicoro is
  gone, workers have 8 MB stacks. `tests/waiting.noreturn` covers waits in
  methods, blocks given to the prelude's, paths and recursion. What follows
  about coroutines and `nr_dropN` is how it was before.
- Actors are made with `address run value [ v | ... ]`: a coroutine that
  runs the block once, on a copy of value, starting at once, and ends when
  the block returns (`nr_actor_free` frees its environment, a generated
  `nr_dropN`, its mailbox with its queue, and its coroutine). The block's
  frame has the actor's address, so `receive` reads the actor's mailbox, and
  `receive message sender` binds the sender. An actor that takes a message
  yields first if others are ready. This replaced `actor` (a handler called
  per message), `spawn` and `endActor`: an actor that serves many messages
  loops, and ends by leaving its loop. Chat's and HTTP's sessions end with
  their clients, connections when they close; an HTTP server's memory stays
  flat over thousands of requests. `tests/ending.noreturn` covers it.
- The cost: requests and replies to an actor's own requests share its
  mailbox. Waiting for a reply belongs in a method, whose frame has an
  address of its own. `tasks` prints its go-ahead a turn later than before,
  since the relay now yields after taking a message.
- Closed Objects: `let Shape Object of Circle Square Nil`. Before checking,
  `Compiler.close_objects` makes each list a set (sorted, nested lists
  flattened, repeats dropped, a list naming Object is Object), names it
  `Object_of__Circle__Nil__Square` and renames every alias to it, so two
  lists with the same members are one class. Its values are Object's boxes.
  Storing a member boxes it, anything else is a compile error; from a wider
  Object, a generated `nr_in_<class>` checks the class at run time. `:=` on
  one uses `nr_Object_assign`, which takes any member (plain Object's
  `nr_Object_set` keeps the class). It is abstract unless Nil is a member.
  `:=` from a closed Object into a member class still unboxes with a run-time
  check. `tests/closed.noreturn` covers it.
- `match value` with cases `Class [ x | ... ]` and `else [ ... ]`: an if
  chain on the box's class (a C switch would catch a case's stop). The box
  is held until the case has copied the value out, then let go before the
  body, which may change the subject. A case's variable is a frame local, as
  `for`'s is, so each case names its own. A closed Object's cases cover it or
  an else does; a plain Object needs the else. Chat's room, lobby and
  sessions and std/network's connection and listener use it now in place
  of `is`-then-`:=` ladders. `tests/match.noreturn` covers it.
- Typed addresses: `let Room Address of RoomMessage` (Classes.messages,
  accepts, takes_all). `send` checks the message fits; `run`'s block scope
  carries the class (Scope.accepts), so a `receive` there binds a new
  variable to it, checked as it arrives. An address fits where another is
  wanted if it takes all that one may be sent, so plain Address (Object)
  goes anywhere and nothing typed goes where a plain one is wanted. The
  emitter sees every copy of Address as Address (`Emitter.plain`): same C
  type, same box class. std/network types the listener (`Listener`, taking
  `Arrival`: Address or Nil) and the network (`Network`, taking Listen, so
  its type check at run time is gone); a connection keeps its listener apart
  from its owner, which is whoever attached or asked. Chat's room and
  sessions and the HTTP room are typed, so their matches need no else.
  `tests/addresses.noreturn` covers it.
- Open, for later: `sender` is a plain Address, so replies are checked only
  where they are received; so is an address that passed through an Object.
  A closed Object without Nil is still abstract, but receive gives a typed
  actor its messages without one. `:=` from a closed Object into a member
  class still unboxes with a run-time check; the user may drop it. Maybe:
  selective receive with match's cases.
- The console is a library too: `std/console.noreturn` makes its address
  with `nr_console()`, a mailbox that still prints at once in `nr_send`, so
  output before a run-time error isn't lost. No address is built in; the
  compiler knows nothing of `console`.
- Threads, in library code: `declare` C text at a `std/` file's top level
  goes at file scope, after the runtime, in module order (Module.declarations,
  emitted by `generate`). `std/pool.noreturn` declares a pthread pool
  (`NrJob`: work function, owner, queue link) and a `pool` actor: a job sent
  as an Int is queued, its sender becomes its owner, and finished jobs come
  back through a pipe the actor watches only while jobs are out, then go to
  the owner as a `Done`. A Done has to go to the actor's own frame, so a job
  is sent from the actor's block, not a method (a method has its own frame
  address). `std/files` adds a `files` actor (ReadFile, WriteFile; answers
  String or nil, Bool); `std/network`'s connections write through the pool,
  one write out at a time, and close only once no write is out. Everything
  compiles with `-pthread`.
- `call address message answer` (a frame message, 3 args): `nr_call` sends
  from a fresh address, receives on it and kills it, so the answer can't be
  confused with the frame's other messages and later replies are dropped.
  An ended address answers nil at once; `nr_calls` lists the calls waiting,
  and `nr_kill` sends each one waiting on the killed address nil from
  nowhere, so a callee that ends mid-call can't leave its caller waiting.
  The console fails at once. std/http's `readFrom` calls its connection. The answer variable is
  bound like receive's (Object if new, else checked on arrival:
  `Frame.gen_take`, shared with receive). `tests/calls.noreturn` covers it.
- Only actors have mailboxes (the main program counts as one, with an
  address made on first use: `nr_actor_address`). Methods and blocks have
  no address: `my_addr`, `uses_mailbox`, `nr_frame_address` and
  `nr_frame_exit` are gone, `nr_send(to, body)` sends as the running actor,
  and `nr_receive(&sender)` reads its mailbox (`nr_receive_at` reads a
  call's). `call` is how a method waits for one particular answer.
  std/network's `flush` sends its job to the pool itself. The docs no
  longer speak of frames. examples/mailboxes shows ended actors' slots
  being reused instead of method frames'.
- A connection's messages are closed: users hold a `Connection`
  (`Address of ConnectionMessage`: String, Int, Attach, Close), which
  `Arrival` carries, so wrong sends (a Float, a Done) are compile errors.
  `Attach` and `Close` are empty records, replacing "its own address" and
  "nil from anyone but nowhere", so Nil now only means the socket can be
  read. The actor is an `Inbox`, taking a Done and Nil besides, and runs
  `ConnectionState serve`: a method whose receive declares its variable as
  `ConnectionInbox` first, so its match has a case per class and no else.
  (Methods dispatch on plain Address, so they can't be defined on an
  address class.) appendFields of a record without fields no longer leaves
  an unused C variable.
- Objects are opaque: a box is stored, sent, received, appended, compared
  and matched, nothing else. A message to a box, a path through one, a box
  where a class is wanted, and `:=` from a box into a class are compile
  errors (`Checker.opaque`); `fits` no longer lets a box go where a class or
  a narrower closed Object is wanted (`holds_all` replaces `may_hold`). The
  only run-time class checks left are receive and call into a declared
  variable, and match. Gone from the emitter: Site, the send and read
  dispatch functions and their cases, send_dynamic, unbox_args, the
  pending releases of path reads through boxes, and nr_Object_unique (a box
  never changes). nr_append_Object is the one generated switch. Generic
  methods no call reaches are no longer checked on a class with an unbound
  parameter (Array's Item would be Object there). The parser's dead `frame`
  receiver form is gone; statements of control flow are ("control",).
- Blocks as arguments: a method parameter declared `Block`, run with
  `x do f a b` (`do` takes the rest of the statement). The checker types a
  block by its use: check_method checks a body once per receiver class and
  per block given (`block_key`: the block's Arg and the scope it was written
  in), binding the parameter to the block's ("Block", arg, scope) class, and
  `do` checks the block with the classes of x and its arguments. Methods with
  a Block parameter are checked only per call. The emitter generates a
  block's C function once (`Emitter.block_frame`), and a version of the
  method per block (`nr_m_<cls>_<name>_<n>`), whose block parameter becomes
  C parameters `bk_<param>_<value>` for the values the block uses
  (`Frame.used` flattens those of blocks it uses in turn); `do` and passing
  the block on pass them along. A block in a variable, a field, an array, a
  box or a message is a compile error. Not yet: a block given to a block,
  and a block run with two sets of classes in one place. `ensure_method` is
  gone: every version is named when classes are gathered.
  `tests/blocks.noreturn` covers it.
- `each`, `map` and `filter` are prelude methods with a Block parameter
  (Array's, and Range's `each`); `collect`, `fold` and `find` stay built in,
  since their source is any array and a parameter can't say that yet.
  `map` runs the block on `items.index` in place. A message to a Byte through
  a path is now allowed: the emitter changes an int64 copy and stores it
  back through `nr_byte`, so `text.0 := 72` works and String needs no `map`
  of its own. A block's wrong parameter count is reported at the block, with
  what runs it. Against the builtins: String map 3x slower when elements
  were copied out and put back, the same or faster in place.
- Overflow is defined: everything compiles with `-fwrapv` (run_tests.sh,
  benchmarks/run.py, noreturnc.py's own cc), so Int arithmetic wraps
  instead of being undefined, and a Byte wraps as it is stored (a cast to
  uint8_t: `nr_byte` and its run-time range check are gone).
  `tests/strings.noreturn` shows both; it no longer ends with an error.
- A line-coverage run (sys.settrace over compiling every example and test)
  found little dead code: checks the checker had made unreachable (a block
  in `let`, a body as an argument, a block given to a block) and an unused
  branch of `fits`. It found two bugs, fixed: an Object where a block is run
  passed the checker and crashed the emitter, and a box could be stepped
  through with `for`. Untested but reachable: == on two Objects, `append nil`,
  `is` on a value of a known class, a block changing a record it uses.
- Parameters typed by use: a method parameter without a class takes the
  class it is given, like a Block parameter. check_method keys a version by
  receiver class and what those parameters are given (`use_key`: a block's
  `block_key`, else the class), and the emitter's `gen_call` finds it from
  the checker's types of the arguments. Methods with such parameters are
  checked only per call. Class parameters work in method bodies
  (`Checker.class_named`, from `Scope.cls`; a Byte binding reads as Int), and
  String binds Array's Item to Byte. Methods may be defined on Object (not a
  closed one), so every class inherits them. `collect` (on Array), `fold` and
  `find` (on Object) moved to the prelude; `gen_block_loop`, `BLOCK_MESSAGES`
  and their checks are gone. No speed change on a micro-benchmark. An error
  in another file's method body is re-raised at the call
  ("find: ... (at prelude.noreturn, line 129)"); this answers the "errors in
  generic code" open question for calls into libraries.
- Formats are checked when needed, like methods: `Checker.need_format` checks
  a class's format at the first append (or appendFields field) of it and
  keeps the scope in `format_scopes`; a format no append reaches is still
  checked on its own class. The emitter starts from those, so they are
  generated before the top levels, which copy what formats use at their
  `format` statements. Only a class appended solely from a box is compiled
  later (`ensure_format`, from nr_append_Object), and may not use top-level
  values. Gone: `appended`, `recording`, `check_formats`' loop,
  `formats_made`, `DIRECT_APPEND` and `custom_formats`: an Int, String and
  the like are written by their prelude formats too, which C inlines
  (no `nr_f_` symbol is left in a built Headers); no measurable change.
- Range is a prelude record (`let Range Record field from Int field until
  Int field step Int 1`, with methods `from`, `until`, `by`). For it:
  classes the prelude makes are known in every file under their own names
  (`Compiler.everywhere`), and a field may have a default, a number or Bool
  literal after its class (`Classes.defaults`, `Classes.default` looks
  through parents; `Emitter.field_prototype`). Gone: Range in
  BUILTIN_CLASSES, its built-in fields, `NrRange`, its C_TYPES and
  PROTOTYPES entries, `RANGE_FIELDS`, the `from`/`until`/`by` builtins and
  their check, and the special member names. `for` still knows a Range by
  name (`inherits(t, "Range")`) and loops in C; `nr_range_len` takes three
  Ints. Benchmarks unchanged.
- Top-level values read by methods and formats, or imported by other
  modules, are C globals (`nr_g<module>_<name>`): the checker's
  `Scope.lookup` marks a module scope's `shared` names when a lookup from a
  method or format scope reaches them, and an import marks the exporter's.
  A method sees them as they are when it runs (it used to see them as they
  were when its `define` ran), copying and retaining each as it starts, so a
  value can't be freed under it while it waits, and what it changes is its
  own. Other top-level values stay C locals: making every one a global made
  Bounce 30% slower. Gone: `Emitter.captures`, the `nr_c_` copies made at
  `define` and `format` statements, and the `nr_x` exports copied as a
  module ends. tests/formats and tests/modules now show the new rule
  (`mm`, `12`). A format first needed for a box, after the top levels are
  generated, may not read a top-level value no one else reads (not_yet).
  Benchmarks unchanged; ASan and UBSan clean on every test and example.
- Snapshot per actor, the first step towards running actors on a thread
  pool: the shared top-level values are members of a generated `NrShared`
  struct. The main program owns `nr_shared_main`; `run` gives each new
  actor a retained copy of its starter's (`nr_shared_copy`, stored in its
  environment, set as the task's `shared` as it starts, freed by its drop
  function), and a method copies from `nr_shared()`, the running actor's. So
  no two actors read one value, and nothing a method sees changes while it
  runs. tests/modules shows an actor started before a change, one after,
  and the main program. Benchmarks unchanged; ASan and UBSan clean.
- Reference counts are atomic, for actors on a thread pool: retain is a
  relaxed increment, release an acquire-release decrement (`NR_INC`,
  `NR_DEC`), and the "only holder?" checks before changing in place are
  relaxed loads (`NR_RC`): only a holder can raise a count, so a count of 1
  means no other thread can be using the buffer. Making those checks acquire
  loads made NBody 80-90% slower; relaxed, it is unchanged. Headers, the most
  retains and releases, is about 5% slower; Sieve about 30% faster (most
  likely inlining; not looked into). A shared buffer being copied is now
  released, not decremented, in case its other holders let go meanwhile.
  String literals are static NrStrings made when compiling, one per text,
  holding a reference of their own, instead of `NR_LIT`'s buffer made on
  first use, which two threads could both make. Copying messages between
  actors, the alternative, was not needed.
- Actors run on a pool of threads: worker threads, one per processor
  (`NR_THREADS` to choose), started by the first `run`, resume tasks from the
  run queue. The main program runs on its own thread beside them, and waits
  on a condition variable when it receives. One lock, `nr_lock`, keeps the
  mailboxes, the run queue, the calls and the watches; no task holds it
  while it runs its own code. A task that waits yields with what it waits
  for (`wait`: a mailbox, or `NR_AGAIN` for a turn), and its worker, once
  the task has stopped, queues it again or makes it the mailbox's waiter, so
  no other worker can resume it while it is still running. `nr_current` is
  thread-local, read in tasks only through `nr_self()`, which is not
  inlined: a task can move between workers at a yield. Watched descriptors
  are polled by a thread of their own, which a pipe wakes when the watches
  change. `nr_finish` and a main `receive` wait until nothing runs, nothing
  is queued and nothing is watched (deadlock, for receive).
  Tests that depended on the old interleaving now wait for what they print:
  tasks, mailboxes, ending, addresses, modules. A `call` to an actor that
  ends without answering gets nil after its slot is free, which makes slot
  reuse exact; tests/ending no longer shows a message dropped when its actor
  ends, since that ordering can't be forced from the main program alone.
  ThreadSanitizer, ASan and UBSan are clean.
- std/pool is gone: with actors on threads, its threads only kept blocking
  calls off the one thread there was. The files actor starts an actor per
  request, which reads or writes with the same C functions as `readFile`
  and `writeFile` and answers the sender. Network connections make their
  sockets non-blocking: `flush` writes what the socket takes and keeps the
  rest, and the connection watches for room with `nr_watch_events(fd, addr,
  POLLIN | POLLOUT)`, which replaces the fd's one watch (0 forgets it;
  `nr_watch` and `nr_unwatch` are built on it). So a client that stops
  reading holds no thread: checked with one worker, a client that never
  reads, and two that each read 4 MB.
- Spare workers: C text wraps a call that may block for long in
  `nr_blocking_begin()` / `nr_blocking_end()` (std/files does, around each
  file's open, reads or writes and close). While a worker's task is in one,
  the worker doesn't count as free: if work is queued, no worker is idle and
  fewer than `nr_target` (the processor count) are free, a spare thread
  starts, up to 256 of them. A worker that finds more than `nr_target` free
  ends, at the top of its loop; `nr_blocking_end` wakes idle ones to check.
  Nothing detects blocking: an unwrapped call holds its worker as before.
  Checked with two workers and twenty actors blocked opening a FIFO: another
  actor still answers, 20 spares run meanwhile, and the threads are back to
  two workers after. A blocked thread costs about 32 KB (16 KB of stack
  touched, measured, and the kernel's stack). A thread keeps the fault stack
  a sanitizer gave it, rather than replacing it with one ASan can't free.
- The main program is a task too (`nr_program`, run by `nr_run_main`): the
  process's thread only waits until nothing runs, nothing is queued and
  nothing is watched, and fails with "deadlock" if the program hasn't
  ended by then. Workers start one at a time, as queued tasks find none
  free, up to one per processor. A worker out of work spins for up to
  50 µs, if no other does, before it sleeps, and a task queued while one
  spins wakes no thread. A `call` to an actor and back: 2.6 µs before,
  about 450 ns now; 190 ns on one worker.
  Tried and dropped: running the task a `call` wakes next on the caller's
  worker. Alone it made a call 1 µs, worse: the pair changed cores on every
  call. With the reply handed off too (unsafe, measured only) it was
  320 ns. Doing that safely needs the woken task to be stealable by a
  spinning worker after a few µs, so a sender that goes on computing
  doesn't hold it back (Go's runnext). Not done.
  Benchmarks without actors are 0-6% slower than before the thread pool;
  Bounce, the most, is as slow with its program called directly on the
  process's thread (no worker at all), and its generated code is the same,
  so likely code layout, as with Sieve's 30% before.
- Parked spares: a worker that finds itself one too many no longer ends at
  once. It stops counting as a worker and waits up to 100 ms on
  `nr_park_cond`; `nr_add_spare` calls a parked one back (`nr_unparks`)
  before it starts a thread, and one not called back in time ends. A server
  actor reading a cached 4 KB file per call, beside an actor that is always
  ready, on one worker: 20,001 threads started before, 2 now; 0.48-0.62 s
  before, 0.27-0.42 s now, half the CPU time.
- Stacks are reused: an ended actor's stack, guard page and all, goes to a
  pool of up to 64, and the next actor takes it instead of mapping one. The
  pages it touched stay with it. examples/mailboxes (100,000 actors one
  after another) went from 790 ms to 61 ms. Many actors alive at once still
  map a stack each; stackless actors, which would fix that, are written up
  in docs/continuations.md.
- Real (Scheme) continuations: not planned; notes in docs/continuations.md.
  `call`'s reply address is a promise, not a continuation.

## Stage 4

Slices, in order:

1. **Formats** (done). Each format a class uses is checked and compiled per
   class, like a method: the checker records the classes code appends, and the
   typed back end checks their formats until no new class turns up. `append`
   calls the format directly; Int, Float, Bool and String, while they keep the
   prelude's formats, are written by the runtime. `appendFields` is unrolled
   per record class. Method versions for abstract classes are skipped: no value
   has their class.
2. **String as `Array of Byte`** (done). The checker makes String a copy of
   Array whose elements are Bytes, so every array message works on a String,
   on both back ends. Byte is as the spec has it: an element reads as an Int,
   and `push`, `put`, `map` and `collect` check what they store is 0 to 255.
   Byte is only an element class: no Byte variables or fields, and a path
   can't change a Byte in place (`put` does). String is built into the
   checker, not made in the prelude, while the old back end keeps its own
   representation of Strings (it gained String branches in the array
   messages); and String can't be copied yet. On the typed back end String is
   `NrString`, an array of `uint8_t`; a literal is a buffer made where it is
   first used and held there forever, so literals work anywhere a String does.
   That is what `quicksort` was waiting for.
3. **String operations in the library** (done). `split`, `indexOf`, `slice`,
   `toLowerCase`, `trim` and Int's `parse` are methods in the prelude, written
   in noreturn over `Array of Byte`, on both back ends, with `indexOfFrom` and
   `isSpace` beside them. Float's `parse` calls `readFloat`, a primitive like
   `appendFloat`, since reading a Float exactly needs `strtod`. What changed
   for programs: a String received as an Object is unboxed before it is
   passed (`std/http` does); an empty separator gives the whole text as one
   piece instead of an error; a slice outside the text fails with the path
   error. The typed back end now marks every method `NR_FN`: the prelude's
   are checked, so compiled, in every program, and C drops the unused ones.
4. **Object** (done). A box (`NrBox`) is a counted header with the value's
   class, followed by the value; NULL is nil. A value is boxed where it meets
   an Object (a `let` or `:=` into one, `push` and `put` into an `Array of
   Object`, an Object parameter) and unboxed, its class checked, where an
   Object meets a class (`:=`, `let`, a condition, a method's parameter). A
   value keeps its class as before: `:=` and `let` check it, with the old
   runtime's messages. `is` compares class ids. A message to an Object, or a
   path through one (`things.0.x + 1`), calls a dispatch function: a switch
   on the box's class, each case the message compiled for that class, built-in
   or method; a case that can't work fails at run time, as the old runtime
   would. A method version a dispatch calls is checked and compiled then.
   Which classes meet Object is known only once everything else is generated,
   so the cases, and each class's `nr_box_`/`nr_unbox_`, are made last,
   repeating until no new class turns up. Not yet: reading a path through an
   Object (`let v things.0.x`), and blocks sent to an Object.
   Also here, since `records` needed it: `==` and `!=` on records, arrays,
   Strings and Objects, by generated `nr_eq_<class>` functions, comparing what
   they hold, as the old runtime does.

## Stage 5

Slices, in order:

1. **Actors** (done). The typed runtime takes the old one's mailboxes
   (slots with generations, so a freed frame's old addresses reach nothing),
   its run queue and its coroutines (minicoro, inlined, with a guard page per
   stack), with messages as boxes. An Address is an `int64_t`; `console` is
   the constant 0, and slots 1 and 2 are kept for the network and files, as
   before. A frame that sends or receives gets `my_addr`, made on first use
   and freed when the frame ends; `nr_main` runs the scheduler until nothing
   can happen. `send` boxes its message (to `console` by name it is written
   at once, by its class's format); `receive` unboxes into its variable.
   `actor` puts a copy of the state and of the values the handler uses in an
   environment on the heap, and the actor's task calls a generated function
   with it once per message. Built-ins unbox an Object argument where they
   take a class, with the old runtime's messages ("+: argument must be Int,
   got String"). Reading a path through an Object (`p.x` of a message) is a
   read function, like a dispatch, returning the value boxed: released after
   the statement, or for a condition before its body runs.
2. **Files** (done): `files` and `FileWrite`, answered at once to the sending
   frame by a generated `nr_files_answer`, which knows the program's classes.
   `files`, and `http`'s use of it.
3. **The network** (done): the old runtime's connection code, ported with
   boxes. A connection is a mailbox with a socket, an owner and a mode (hold,
   push every line, or answer one request at a time); `nr_step` waits in
   `poll` when no task is ready, and ends when nothing is open. What the
   runtime needs of the program's classes (boxing a line or an address,
   reading an Int, an Address or a Listen out of a box) is generated as the
   `nr_net_` functions, as stubs when the program never names `network`.
   `chat`, `http` and `http_test`.

## Stage 3, first slice: Sieve

Sieve compiled by a new back end, beside the old one, printing the same line.

### Where it lives

- `noreturn_typed.py`: the new emitter. It reuses the lexer, parser, modules
  and checker; only code generation is new. `noreturnc.py --typed` selects it.
- `noreturn_typed_runtime.c`: a new runtime, started empty and grown only by
  what the new back end calls. It does not include the old one, so it shows
  what the new runtime needs.
- Anything outside the slice is a compile error, "not in the typed back end
  yet: ...", never a quiet fallback to the old back end.

### C types

| Class         | C type                                                      | Prototype   |
|---------------|-------------------------------------------------------------|-------------|
| Int           | `int64_t`                                                   | `0`         |
| Float         | `double`                                                    | `0.0`       |
| Bool          | `uint8_t`                                                   | `0`         |
| Range         | `struct { int64_t from, until, step; }`                     | `{0, 0, 1}` |
| a record      | a struct of its fields' C types, in field order             | its fields' prototypes |
| `Array of X`  | a pointer to `{ long rc, len, cap; X data[]; }`             | `NULL`      |

- An empty array is `NULL`, so `let flags BoolArray` allocates nothing; the
  first `push` does.
- Every array class gets its own struct and functions (push, unique, retain,
  release), generated from one C macro over the element type.
- Slice 1 needs only scalar elements. Elements that hold heap data (records
  with arrays, arrays of arrays) need per-class copy and drop functions: a
  later slice.
- Records are in the table so Range has a home; Sieve uses no record class of
  its own, so program records can wait for the next slice.

### Frames

- Each module's top level is `static void nr_module<k>(void)`, the main file's
  `nr_main`, run in the same order as now. Locals are C locals of their class,
  set to its prototype. Imported values come later; the prelude's formats are
  skipped (see output below).
- A method version is one C function, named for its class and method:
  `Int define sieve [ primeCount flags BoolArray size Int | ... ]` becomes

      static void nr_m_Int_sieve(int64_t *self, BoolArray flags, int64_t size)

  The receiver is a pointer, changed in place. Scalars come by value, records
  by `const` pointer, arrays as their pointer without a count bump: borrowed.
- A parameter the body changes (it is the root of a statement's target, or of a
  `let` or `for`) is made the method's own on entry: a record is copied into a
  local, an array is retained and copied before its first write (copy on
  write). Sieve's `flags.index := false` is such a change.
- Heap locals and owned parameters are released at the function's end.
- Defining the same method twice on one class is an error in the typed back
  end: a call names one C function.

### Statements in the slice

- `let` from a literal, a variable, a path or a class's prototype. Storing an
  array retains it.
- Int and Float `:= + - * /`, Int `%`, as C operators. Int `/` and `%` by zero
  fail with the old runtime's messages.
- Comparisons and `! && ||`, writing a `uint8_t`.
- `from until by` on a Range: field stores.
- Arrays: `push`, `length`, reading `items.index`, and changing it through a
  path (`flags.index := false`: make unique, check bounds, store). Out of bounds
  fails with the old runtime's message.
- `if ifElse unless loop stop`, and `for` over a Range (a C counting loop) or an
  array (holding a reference to the array for the loop's length, so the body
  may change the variable).
- A method call on a receiver of known class: a direct C call. Arguments are
  evaluated into temporaries first, left to right.

### Output, for now

Sieve ends by building a String and sending it to `console`. Until Strings and
actors move (stages 4 and 5), the new runtime has a stand-in: a String is a
byte buffer, `append` takes a String, an Int or a Bool and writes what the
prelude's format would, and `send console s` prints s and a newline. Both are
removed when their stages land.

### Side by side

- `run_tests.sh` also compiles each program in a `TYPED` list (just `sieve` at
  first) with `--typed` and compares it with the same `.expected` file.
- `benchmarks/run.py --typed` adds a column: C, the old back end, the new one.
- The slice is done when Sieve matches its expected output, compiles cleanly
  with `-Wall -Werror`, and its speed is recorded here.

### Order of work

1. The emitter, `--typed`, the top-level frame, Int and Bool locals,
   arithmetic, comparisons, `if` and `loop`, and the output stand-in: a few
   lines printing a number.
2. Range and `for`.
3. `Array of Bool`: push, paths, length, copy on write.
4. Methods: one C function per version, direct calls, owned parameters.
5. Sieve, the test list and the benchmark column.

### What it showed

Sieve passes `flags` to `sieve`, which changes it, so each call copies the
5000 flags, as the old back end does and C does not. Measured, the copy costs
nothing visible. Of the gap to C (78 ms against 40), bounds checks are about
8 ms; the rest is most likely `push` (C fills the array in a plain loop) and the
unique check on every write through a path. Worth a look once more programs
run, not before.

### The second slice: records (done)

- A record class is a C struct of its fields (`f_<name>`), held inline in
  locals and fields; its prototype is a compound literal of its fields'.
- A class is managed when its values hold counted buffers: arrays, Strings, and
  records with such fields. A managed record gets `_retain`, `_release` and
  `_assign`, which visit those fields; storing a record copies the struct and
  retains them, so its arrays stay shared until one copy changes them.
- Paths step through fields, reading or changing in place:
  `b.freeRows.r := false` makes only the array unique.
- A record parameter comes by `const` pointer; one the body changes is copied
  into a local and retained. A managed argument to a method of a managed
  receiver is held for the call, as with arrays, so a record passed to its own
  method is copied before it changes.

### The third slice: arrays of anything (done)

- An array's elements may be of any class. `NR_ARRAY_OF` takes the element
  class's `_retain` and `_release`: storing an element (`push`, `put`) retains
  it, dropping one (`pop`, `put`, the array's end) releases it, and copying a
  shared array retains every element. Growing a buffer only one variable holds
  moves its elements instead.
- A method can be sent to a path (`balls.k bounce`): the path's place is made
  unique, as for a built-in message.
- An argument holding buffers is held for any message to a receiver holding
  buffers (`g push g.0`, `g grow g.1`), not only for method calls.
- The plan had blocks in this slice; neither Towers nor Bounce uses one.

### The fourth slice: Float (done)

NBody needed only `append` of a Float: Float arithmetic, `sqrt` and the
conversions were already plain C. The new runtime's `nr_str_append_float` is
the old `appendFloat`, so the digits match.

### The fifth slice: modules (done)

- Each module's top level is a C function, run dependencies first. As it ends,
  its top-level values are copied into globals (`nr_x<module>_<name>`), and an
  `import` copies them from there, so an importer sees each value as its
  module left it.
- A method that uses a top-level value copies it when its `define` runs
  (`nr_c_<method>_<name>`), as a block copies what it uses when it is made. A
  method that changes such a value changes a copy of its own, per call. A
  method called before its `define` has run sees the classes' prototypes
  there: the old back end fails instead. No program does this.

### The sixth slice: blocks with parameters (done)

- A block passed to `each`, `map`, `collect`, `fold`, `find` or `filter` is a C
  function: its receiver by pointer, its parameters, then the values it uses
  from where it is written, passed like a method's arguments (a record by
  `const` pointer). The plan had a struct of captures; separate parameters
  needed no new type.
- Those values are copied, and retained, when the block is made: before the
  message's receiver is made unique, so a block never sees the message's own
  changes. A block that changes one changes its copy, per call.
- The message is a C loop over a held copy of its source (an array or a
  Range), calling the function directly. `filter` builds a new array and
  assigns it.
- Not yet: a block stored in a variable and run later (the open question below
  still stands), a source that is a String, and a block checked for two sets of
  classes in one place.
