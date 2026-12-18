# Notes: real continuations

What first-class continuations would take in noreturn, and what they would
open up, written down to come back to. The plan that came out of it is
Generators, below: one-frame continuations as values, with actors built on
them. The notes on full continuations stay as the background.

## What is meant

Continuations as in Scheme's `call/cc`: the rest of a computation, captured
as a value, which can be invoked any number of times, also after the code
that captured it has finished, each time going on from the capture with a
new value.

Nothing in the language is that today. A method is a C function that returns
to its caller, or, if it can wait, a frame on the heap and a step function
(see Stackless actors, below), which can be suspended and resumed, but not
copied or re-entered. `call`'s reply address
is a promise: one value, once, to an actor that waits for it.

## How: continuation-passing style

Compile methods to continuation-passing style, with their frames on the heap:

- A method's variables live in a heap record instead of on the C stack, and
  each method takes its continuation (where to go on, with which frame)
  explicitly. A method body is cut into C functions at each point where it
  calls something that may capture, and they are run by a trampoline, or by
  Chicken Scheme's "Cheney on the MTA": plain C calls until the stack is deep,
  then a jump back to the bottom.
- `call/cc` is then trivial: the continuation is already a value. Invoking it
  twice is running the same frame twice.
- The data stays as it is: records are C structs, arrays counted buffers,
  Objects boxes. Only control changes: methods no longer map 1:1 to C
  functions. That was never a goal.
- The cost is an allocation per call, for frames that would have been on the
  stack. A method that can't capture (it calls nothing that can) can stay a
  plain C function, so only part of a program pays.
- Frames are counted like any other value: a frame is freed when nothing
  holds it, neither a running method nor a continuation.

The other way, copying the C stack on capture and back on invoke (older Guile
and SCM did it), keeps calls as they are, but conflicts with reference
counting: a copied stack holds a second reference to every String, array and
box in it, without the counts going up. The compiler could emit a map of the
counted slots of each frame, but C compilers keep variables where they like.

## What it would open up

- **Actors without stacks of their own.** An actor waiting in `receive` is
  its mailbox plus the continuation parked there; a message resumes it. No
  coroutine library, no 8 MB stack reservation and guard page per actor, so
  millions of actors cost little. Waiting on I/O is the same thing.
- **Generators.** A source written as a plain loop that hands out one
  element at a time, for `each` and `fold` to step through, without building
  an array first.
- **Backtracking.** Search written as choices (`amb`), going back to the last
  choice on failure. examples/queens undoes its board by hand; with value
  semantics, a continuation taken at a choice would carry the board as it was.
- **Early exit.** Leaving several loops or methods at once, and error handling
  without threading flags through every caller. `stop` only leaves the
  innermost loop.
- **Moving an actor.** A continuation on the heap is data: an actor could be
  written out and resumed later, or in another process.
- **The original idea of noreturn.** A method that never returns but goes on
  to its caller's continuation; sending to a waiting computation resumes it.

## Open questions

- **Variables on re-entry.** In Scheme a variable changed after the capture
  keeps its new value on re-entry, since variables are shared bindings. Here
  every value is a copy, so a continuation that carries its frame's values as
  they were at the capture (a snapshot, like fork) is just as consistent, and
  maybe more natural. They behave differently.
- **Capture.** An explicit statement that binds the continuation, like
  `call/cc`, or implicit: a waiting computation's address is its continuation.
- **Mailboxes.** If sending to a continuation resumes it, two messages to the
  same `receive` are two resumptions, each with its own copy of the state:
  nothing queued, nothing shared, and an actor's state would travel in its
  messages. A different model from the actors there are now, which keep a
  queue and state of their own. Or actors stay as they are, built on
  continuations underneath, and continuations are a separate feature.
- **Speed.** How much slower method calls may get, and how far the
  can't-capture analysis has to go to win it back.

# Generators

Planned 2026-12-05. Stages 1-4 are built (see the "as built" sections at
the end of this part). One feature in place of full continuations,
and the ground actors are rebuilt on.

## Why

A method should change its receiver and nothing else: then a call whose
receiver is never read again can be dropped, and a method can be understood
from its receiver alone. `send`, `receive` and `call` break that: they
change the actor's mailbox and the world outside, from any method, at any
depth. The emitter already knows which methods do (the waiting fixpoint), so
the colouring is there; what is missing is a model where it means something.

In the model below a method changes its receiver, or hands a typed request
to whoever drives it and waits for the answer. Mailboxes and sockets belong
to the driver.

## Generators and yield

A generator is a method run part way: its frame, as a value, stopped at a
`yield`. Like Python's and JavaScript's generators, with values both ways.

    yield message answer        hands message to whoever steps this generator,
                                waits, and binds answer: a call to the driver
    yield message               the same, answered with nothing

`run` makes one, the way it makes an actor, from a value and a block; the
class before `run` says which. Arguments after the block go to its
parameters, as with `do`, since a block sees nothing around it:

    let Numbers Generator of Int              yields Ints, answered with nothing
    let Tokens Generator of Token Answer      yields Tokens, answered with Answers

    let fibs Numbers run 0 [ number | number fibonacci ]
    let lexer Tokens run Token [ token text | token tokens text ] source

- `run` runs the block to its first `yield`, so there is always a request to
  answer. `gen.yielded` is it, `gen.done` is true once the block has ended,
  and `gen.receiver` is the receiver as it is now.
- `gen step answer` answers the request and runs to the next `yield`. The
  answer must be of the class's answer class; a generator answered with
  nothing is stepped with `gen step`. Stepping one that is done stops the
  program.
- `fold` steps a generator answered with nothing, once per yielded value:
  `frame fold fibs [ pass number | ... ]`. No array is built.
- A generator is a value: `let saved lexer` is a copy that goes on from the
  same point, independently. Lookahead is stepping a copy; backtracking is
  `lexer := saved`. This is the multi-shot continuation, and it costs a
  copy-on-write, nothing more.
- `step` changes the generator and nothing else: its receiver is held
  inside it, as a copy, not reached through a pointer.

The yields of one block combine their classes, as a closed Object does; the
class written for the generator must cover them.

## Calls that yield delegate

A plain call to a method that can yield (it yields, or calls one that does)
runs it as part of the caller's generator, like JavaScript's `yield*`, but
with nothing written: `request readFrom connection` reads as it does now.
Its yields go to the caller's driver, and the answers come back to it.

- The emitter inserts it where the fixpoint finds a callee that yields.
- At those calls the receiver, and a record argument passed by pointer, are
  moved into the callee's frame and back out when it is done, instead of
  pointed at. So a suspended chain is a frame holding the frame of what it
  called, a value inside a value, with no pointers between frames: copying
  one copies the lot. Strings, arrays and boxes move as a pointer; a large
  record held inline moves as a struct copy, twice. Plain calls keep their
  pointers.
- A call that can yield with a whole `frame` as its receiver is a compile
  error, except the prelude's control flow (`if`, `ifElse`, `unless`,
  `while`, `for`, `loop`, `match`), whose blocks are part of the same frame.
  The callee would hold the frame that holds it. A path through a frame is
  fine: `method.request readFrom connection` moves that variable out while
  the frame is stopped. This is Python's rule that a `yield` in a lambda
  makes the lambda the generator, not the function around it.
- A method's yield classes include those of the methods it delegates to.

## Pass-through

A generator stepped by a program can delegate to a method that does `call`,
or yield something the program's own generator class doesn't name. Such a
request passes through: the code doing `step` yields it in turn, to its own
driver, and steps the generator with the answer that comes back. It goes
out until a driver whose generator class names its class, or the actor.

- The checker knows both sets: the generator class's yield classes, and
  every class the block can yield. What the class doesn't name, the code
  doing `step` can yield, so it may itself have to be a frame that yields.
- This is how effect handlers work: the nearest driver that handles a
  request gets it.

## Actors on generators

An actor is a mailbox and a generator made from its `run` block. `send`,
`receive` and `call` are yields of request classes the prelude defines
(`Send`, `Receive`, `Call`), and they read as they do now. The main program
is an actor like the others.

The driver is written in noreturn first, in the prelude or `std/`, and
moves to C only if measuring says so. It is not a loop of its own, since a
loop would have to wait on the mailbox: the scheduler calls the actor's
`turn` whenever it is ready. `turn` answers the requests the generator
yields until one has to wait (a `Receive` or a `Call` with nothing to
take), then returns; the generator keeps the request until the next turn.

The scheduler stays in C: workers, run queues, stealing, mailbox locks,
given to `turn` as primitives (take from a mailbox, send, park, make ready).

## Stages

1. **Generators in one body.** `Generator of Y A`, `yield`, `run`, `step`,
   `yielded`, `done`, `receiver`, `for` over a generator, copying. A yield
   only in the block's own body and its control flow. The frame structs and
   step functions of stackless actors are the implementation. Tests:
   fibonacci, a tokenizer, lookahead and backtracking by copying.
2. **Delegation.** Methods that yield. Revised after stage 1, which copies
   by moving pointers between frames: the run time already delegates (a
   method that yields is one more waiting frame in the generator's chain),
   so what is left is the checker and one pointer. A method is checked once
   per generator class it yields to, taken from its caller; a call to one
   that yields, where no generator runs it, is a compile error. A call that
   can yield with a path receiver through an array copies the element out
   and back, since a pointer into the array's buffer can't be moved to a
   copy; every other call keeps its pointer. The moves for everything else,
   and the frame-receiver error, aren't needed.
3. **Pass-through.** `step` on a generator whose block can yield classes
   its class doesn't name.
4. **Actors on generators.** The request classes, `turn` in noreturn, the
   scheduler primitives. The stackless actors' own frames and the C code
   that steps them go. Measure against what there is now (examples/mailboxes,
   mandelbrot_pixels, tasks, pipelines, a `call` at ~190 ns on one worker)
   before deciding about C.

## Open questions

- **A generator class of Object.** It names every class, so nothing would
  pass through, `Receive` included. Probably the request classes pass
  through unless named exactly.
- **Ending one early.** A generator that holds a file can only let go of it
  when its count drops. Something like JavaScript's `return()` if that
  isn't enough.
- **Names.** `yield` usually means "let the others run" in schedulers
  (`sched_yield`): in noreturn it hands a value to the driver, and taking a
  turn is the scheduler's business, which no program sees. `step`,
  `yielded` and `done` are proposals; `step` is also a Range field, which
  doesn't clash, since messages are their class's own.
- **Typed answers to calls.** `Address of M` checks what goes in; a call's
  answer comes back as Object. A typed `yield` checks both ways; an address
  class could name its answer class too.
- **Moving actors.** A whole actor is a copyable value from stage 4 on, so
  writing one out, or moving it to another process, is possible. Not
  planned.
- **`gen.receiver`.** Left out of stage 1: a generator class doesn't say its
  block's receiver class, so the field would have no class. A third class in
  `of`, or nothing: a generator that wants it seen can yield it.

## Stage 1 as built (2026-12-05)

- `Generator of Y` and `of Y A`, `yield`, `run` with arguments after the
  block, `step`, `.yielded`, `.done`, `for` over one stepped with nothing,
  copying. Tested in tests/generators.noreturn (also under AddressSanitizer
  and `leaks`: clean).
- **Built on the stackless frames, with pointers between them.** A
  generator (`nr_G_<class>`: an NrGen, what was yielded, the answer) holds a
  chain of frames like a task's: a first frame holding the copies of the
  value and the arguments, then the waiting frames down to the yield. Blocks
  given to methods yield too (`range each [ index | ... yield index ]`):
  the method's version for that block waits, as it does for a `receive`.
  `nr_gen_step` steps the chain on the stepper's thread until a frame
  returns NR_YIELD or the first one is done; `nr_enter` sets the innermost
  frame of whichever chain is running (`nr_top_at`).
- **Copying moves pointers instead of avoiding them.** Every waiting frame
  now has an NrFrameOps: its size, a copy function and a drop function, made
  with its step. `nr_gen_copy` copies every frame, then each copy moves its
  pointers into old frames (its receiver, record parameters, a place it is
  changing) to the copies (`nr_reloc`), and retains its variables and the
  temporaries that hold values of their own and are live where it stopped
  (a `switch` on where it stopped). Drop releases the same. So the moves of
  stage 2 aren't needed for copying; stage 2 is still what lets a method
  yield, and what removes the one pointer this can't move: into an array's
  buffer, held across a yield by a path receiver such as `items.0 foo` where
  foo yields (not possible in stage 1, where methods don't yield).
- `receive` and `call` in a generator's block are compile errors; in a
  method it runs, `nr_take` stops the program.
- Answers and yielded values are typed struct members, not boxes. A step
  still allocates the frames it enters: a `while` or `for` block's frame,
  each time round, when the yield is inside it.

## Stage 2 as built (2026-12-06)

- **Methods yield.** `check_method` takes the caller's generator class.
  The first check of a version says whether it yields (a yield in it or
  in a block written in it, or a call to a method that yields:
  `Checker.method_yields`, marked up the scopes by `mark_yields`). One that
  yields is checked again per generator class it yields to, and the
  emitter keys its versions by that class too (`Emitter.method_key`,
  `yields_to`); one that doesn't stays one version. A call to one that
  yields where no generator runs is `OutsideGenerator`, a compile error,
  except in methods nothing calls, which are dropped instead of checked.
- **Array elements are copied out and back** (`Frame.send_copied`): in a
  generator, a call that waits on a path receiver through an array runs
  on a copy held in the frame, and the copy goes back to the element as
  it is then. Without it, tests/yielding's copies come out 22 and 2 where
  21 and 1 are right: the copy changed the buffer it shared.
- Still a pointer into a buffer across a yield: `items.0 match value` with
  a case that yields. Not handled yet.
- Tested in tests/yielding.noreturn (a method yielding words, Hanoi by
  recursion, a copy taken deep in it, the array case, one method for two
  generator classes); clean under AddressSanitizer and `leaks`. The
  benchmarks and the actor examples measured the same before and after
  stage 1.

## Stage 3 as built (2026-12-06)

- **The yield types the answer.** A yield of a class its generator's class
  doesn't name passes out, and `yield message answer` needs answer to have
  a class already: the code yielding is the code that uses the answer, so
  it says what it must be. `Checker.passes` holds, per generator class,
  each class it passes and its answer class, gathered from its yields and
  from what the generators it steps pass on. One generator class can't pass
  the same class with two answer classes: request class to answer class is
  fixed per generator class, which is what lets the stepper know it.
- **Each step site handles or passes on** (`check_step`, emitted by
  `Frame.pass_on` after `run`, `step` and `for`'s steps). If the class of
  the generator running the stepper names the request, the stepper yields it
  as its own and writes its driver's answer back down; the answer class must
  fit. Else it passes it on, and the stepper's own generator class passes it
  too. A step site that passes anything is a yield of the code it is in, so
  the stage 2 rules follow: outside any generator it is a compile error.
- **Run time:** NrGen has `pass` (the request class's number, 0 for a plain
  yield), `pass_message` and `pass_answer`, pointers into the generator's own
  frames, moved with them when it is copied. The yield keeps the message in
  its frame until it goes on; a stepper passing on keeps a slot for the
  answer in its own frame, and moves it down when it goes on. `nr_gen_step`
  clears `pass`. So a copy taken while a request is out works like any
  other: tests/passing's `sum 30 | sum 310` and `length 3 length 5`.
- **Order:** a step is checked with what its generator class passes so far.
  A generator checked later that passes more is an error at the earlier step
  ("make that generator before stepping one"), not a second pass.
- Not yet: a box (an Object or closed Object) passing, since its class isn't
  known; `receive` and `call` as passing requests, which is stage 4; a step
  through an array's element (`gens.0 step`) holding the element's pointer
  across the pass, the same gap as stage 2's `match`.
- Tested in tests/passing.noreturn: handled at the first level, passed on
  through a generator that doesn't name it, answered two levels down through
  a method that steps, Int and String answers, copies taken mid-pass. Clean
  under AddressSanitizer and `leaks`.

## Stage 4 as built (2026-12-06)

- **One request class, not three.** `receive` and `call` yield the
  prelude's `Wait` record (kind 1 receive, 2 call; `to`; `message`),
  answered with a `Received` (`message`, `sender`): a record yielded and
  answered by value, where a closed Object of Receive and Call would box one
  per wait. Both have `field message Object nil`, new: an Object field that
  starts as nil, so the records have prototypes. `:=` on an Object still
  holding nil now takes any class, as `let` did.
- **`send` is a request too** (Wait kind 3, answered at once), so code in a
  generator changes nothing outside it: its sends go to whoever steps it,
  and a driver naming Wait sees them (tests/actors_on_generators keeps the
  lines a method sends to stdout instead of printing them). In an actor's
  own Program, whose driver is always turn and sends at once, the emitter
  sends directly instead: the same, without the yield. That is needed: as a
  yield everywhere, a method that sends became a waiting frame on the heap,
  so a hot method that rarely sends ran 30 times slower (b_rare, 10 million
  calls: 0.03 -> 0.95 s), a send cost 55% more (b_send, a million: 0.11 ->
  0.17 s) and a call 20%. Sent directly in Programs, all measured as before.
  A method's versions are per generator class, so its Program version stays
  plain C, and only its versions for generators wait.
- **Every actor's block, and the main program, is a `Program`**
  (`Generator of Wait Received`); the checker gives the top level and actor
  blocks that generator class, so methods that wait are versioned by it, as
  any method that yields. Wait is taken only by a class that names it
  (`Checker.takes`): `Generator of Object` lets it pass to the actor. A user
  `yield` in actor code is still an error, as is a step of a generator that
  passes something to the actor other than Wait.
- **`Actor turn` is the driver, in the prelude**, with C text for the
  scheduler primitives: `nr_call_begin` and `nr_call_end`, `nr_take_now`
  (take, or become the mailbox's waiter, or give way to others once it has
  had one message this turn), `nr_turn_ended`. A task is now its Actor
  record; `nr_run_task` calls the generated `nr_actor_turn`, and frees the
  actor once its program has ended. `nr_take` and NR_WAIT are gone; a
  frame's step returns NR_YIELD at a receive like at any yield.
- **Measured** against stage 3 (fastest of several runs): one thread, a
  call round trip ~210 ns, as before; on 8 workers ~15% slower (b_call 0.35
  -> 0.40 s for a million, b_spawn 0.12 -> 0.14 s for 200000 actors).
  examples/mailboxes, tasks, pipelines, mandelbrot_pixels and the
  single-threaded benchmarks measured the same. A first version gave way to
  other tasks before every wait, even with nothing to take; that cost a
  run-queue trip per message (mailboxes 70 -> 130 ms) until the check moved
  into the take. Not moved to C: nothing says it must.
- Tested in tests/actors_on_generators.noreturn: a generator calling an
  actor, from the main program and from an actor's own turn, and one naming
  Wait that runs std/http's `readFrom` on an array's lines. The suite, and
  AddressSanitizer, ThreadSanitizer and `leaks` on the actor tests and
  examples: clean.

# Stackless actors

Done (2026-12-05). A narrower step than real continuations: actors without
stacks of their own, so that very many can be alive at once and starting one
is a few allocations. Written after measuring what an actor cost with stacks;
how it was built, and what it measures now, at the end.

## What an actor cost with stacks (2026-12)

- Each actor is a minicoro coroutine with an 8 MB stack: reserved, not
  committed, but at least one 16 KB page once it runs, plus a guard page.
- Ended actors' stacks are kept for the next ones (up to 64), so an actor
  that comes and goes costs no system calls: examples/mailboxes, 100,000
  actors one after another, went from 790 ms to 61 ms with that.
- Many actors alive at once still map a stack each. A 400 by 400 Mandelbrot
  with one actor per pixel, on one worker: main makes all 160,000 before
  any runs, 160,000 mmaps reserving 1.3 TB, 3.4 s. On 2-4 workers, where
  they end about as fast as they are made, 0.3-0.5 s; on 10, 0.8 s, most of
  it system time, likely the one scheduler lock. With no actors: 27 ms; an
  actor per row: 8 ms.
- A waiting actor holds its touched stack pages: a million waiting actors
  would be 16 GB or more.

## The design

The compiler makes code that can wait resumable, the way Rust's async and
Kotlin's coroutines work, but with nothing to write: the checker already
knows which code can wait.

- **What can wait.** `receive` and `call` wait, and so does a method that
  reaches one through what it calls, and an actor's block that does. The
  checker finds them as it checks calls, like it finds which top-level values
  a method reads. Methods are compiled once per given block already, so a
  block that waits makes only its own version wait. C text can't wait;
  `nr_blocking_begin` and spare workers stay as they are.
- **Code that can't wait stays plain C.** Loops, arithmetic and most methods
  run on the worker's own stack, at full speed. Only waiting paths pay.
- **A waiting method becomes a frame and a step function.** Its variables
  that live across a wait move into a heap frame (a struct per method
  version), with the step to go on from. The body is cut at each `receive`,
  `call`, and call to a method that can wait. `receive` with an empty
  mailbox saves the step and returns to the scheduler; a message makes the
  task ready, and the worker calls the step function with the frame again.
- **Calls between waiting methods** chain frames: the callee's frame points
  back to the caller's, which goes on when the callee finishes, like a
  return. Recursion through waiting methods allocates a frame per level.
- **An actor is its task, its mailbox, and its frames.** `run` allocates the
  task and the block's frame: a few hundred bytes, roughly 0.2-0.5 µs. A
  million waiting actors would be about 100 MB.
- **Reference counts.** A frame owns its values like a stack frame does now:
  the frame's release function releases them, when the actor ends or a
  method's frame is done. Values in C locals that don't live across a wait
  stay in C locals.

## What changes

- minicoro, actor stacks, guard pages and the stack pool go.
- Workers need big stacks of their own, with guard pages: deep recursion
  that doesn't wait now runs there. A stack overflow is reported per worker.
- In a debugger, a stack trace inside a resumed actor reaches back only to
  the scheduler.
- The emitter is the big part: cutting methods into steps, moving variables
  into frames, and keeping counts right in every step. The largest change
  since the typed back end.

## What it would not fix

- Messages: a `call` is ~190 ns on one worker, mostly its own work (see
  "Cheaper calls" in static-types-plan.md).
- The scheduler lock, when many workers start and end actors at once.
- Work that is small next to an actor: a Mandelbrot pixel is ~0.17 µs, about
  what starting a stackless actor and sending its result would cost. One
  actor per row or tile stays the shape for that; one per pixel suits a
  raytracer, where a pixel is tens of µs.

## As built (2026-12-05)

- **Which code waits** is found by the emitter, not the checker: it
  generates the program, notes each frame (a method's version, a block, a
  module's top level) that reached a wait though it wasn't known to, and
  generates again until none does (`Emitter.waiting`, `Frame.key`). Usually
  two or three rounds. A format that would wait is a compile error.
- **A waiting frame** is `struct nr_F_<fn>`: an NrFrame header (step
  function, caller, where it stopped), its C parameters, variables and the
  temporaries that last across a wait (`Frame.place_temps`: a case between
  the declaration and the last use, a use in a loop lasting to the loop's
  end, and one given to a waiting callee until it is done); the rest are C
  locals. And its step `<fn>_step`, a switch on where it stopped with a
  case after each wait, like a protothread. Loops, ifs and matches stay C
  loops and ifs, with the cases inside them; their counters are in the
  struct. `<fn>` itself makes the frame from what the plain function would
  take, so call sites only differ in entering it (`nr_enter`, then return
  NR_CALL) and a case to go on from.
- **Pointers into the caller stay good**: a caller that waits is on the
  heap, and every frame above a waiting one waits, so a receiver, a record
  parameter or a block's values, passed by pointer as before, live in a
  frame that doesn't move until the callee is done. Nothing is copied that
  a plain call wouldn't copy.
- **receive and call** are `nr_take` in a loop of two cases: 0, wait on the
  mailbox and try again; 2, took it but others are ready, so take a turn
  first (as before). `call` is `nr_call_begin`, the take, `nr_call_end`; a
  call to an address that reaches nothing gets nil through its reply mailbox.
- **An actor** is its task, its mailbox, a first frame (`nr_envN`, holding
  the copy of the value and of the values the block uses, and the actor's
  copy of NrShared) that runs or enters the block's function, and the
  block's frame if it waits. The worker steps the task's innermost frame
  until one waits or the first one is done.
- **Workers** have 8 MB stacks; a fault just below one is reported as a
  stack overflow. minicoro, the actor stacks and their pool are gone.
- Variables stay in the struct even where no wait comes between their uses:
  a waiting frame's arithmetic on them reads and writes memory.

Measured, on this machine (10 cores), the 800 by 600 Mandelbrot with an
actor per pixel (480,000 actors, all made before the first runs on one
worker):

| workers | with stacks | stackless | memory with stacks | stackless |
|---|---|---|---|---|
| 1 | 11.7-14.6 s | 2.2 s | 8.6 GB | 313 MB |
| 2 | 4.1 s | 1.2 s | 8.8 GB | 310 MB |
| 4 | 1.9-2.1 s | 0.8 s | 5.3 GB | 259 MB |
| 10 | 2.8 s | 1.8 s, 9.6 s of it system time | | |

On one worker it is now 0.4 µs an actor over the 1.9 s without actors. On
10 the one scheduler lock was what was left; with it split
(static-types-plan.md, "The one scheduler lock") 10 workers take 0.38 s. The
benchmarks, an actor per row, mailboxes, tasks and pipelines are as before.
