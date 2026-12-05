# Notes: real continuations

Not planned yet. What first-class continuations would take in noreturn, and
what they would open up, written down to come back to.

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
  element at a time, for `each` and `for` to step through, without building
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
