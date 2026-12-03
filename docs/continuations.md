# Notes: real continuations

Not planned yet. What first-class continuations would take in noreturn, and
what they would open up, written down to come back to.

## What is meant

Continuations as in Scheme's `call/cc`: the rest of a computation, captured
as a value, which can be invoked any number of times, also after the code
that captured it has finished, each time going on from the capture with a
new value.

Nothing in the language is that today. A method is a C function that returns
to its caller. An actor is a coroutine on a C stack of its own, which can be
suspended and resumed, but not copied or re-entered. `call`'s reply address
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
