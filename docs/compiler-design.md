# Design: a new noreturn compiler

A plan for rewriting the compiler from scratch, written down from a
discussion on 2026-12-19. The goal is a solid compiler that is easy to
understand: a small core language, everything else in libraries, and phases
with clear boundaries. None of it is final. The Python compiler stays until
the new one replaces it.

## The host language

TypeScript, in a strict subset:

- Plain data and functions. No classes, no inheritance, no closures stored in
  data.
- Discriminated unions for every tree, and `switch` with a `never` check so a
  missing case is a type error.
- No `any`. Arrays and `Map`, nothing fancier.
- Erasable syntax only (`erasableSyntaxOnly` in tsconfig): no `enum`,
  `namespace` or constructor parameter properties. Node 26 then runs the
  `.ts` files directly; the project's `.tool-versions` says `nodejs 26.15.0`,
  since the global one is 18.
- Each phase builds a new tree and never changes the one it was given.
- No dependencies, except vitest for tests and vscode-languageserver for the
  language server.

The subset is what ports by hand to Zig or C (discriminated unions become
tagged unions, each phase's tree an arena freed after the next phase), and
what native TypeScript compilers such as scriptc might take later. Type
checking is `tsc --noEmit`, separate from running.

## Changes to the language

### Every parameter declares a class

A parameter without a class, compiled once per class it is given like a C++
template, goes. Generic code uses `param`, as `Array param Item` does. Then
the class of every receiver follows from declarations: a `let` takes its
first word's class, a parameter declares one, a field has one. That is what
lets the compiler split chains before type checking (see Phases).

A message's arity stays per class: `complex set 1.0 2.0` and
`color set 255 165 0` keep their names. The arity is found by the receiver's
class and the message's name.

### Keywords

Only messages was the hope, but a few forms are syntax, as in Smalltalk:

- `let`, `:=`
- blocks, `[ receiver params | statements ]`
- `if` and `loop`, usable anywhere, not just in std. Their bodies are nested
  statements, not blocks, so they see the variables around them directly,
  with no frame destructuring.
- `match`
- `do`, which runs a block. Blocks declare their arity in their class,
  `Block of Int Int`, so `do action index count` splits like any message.
  `do` keeps the namespaces apart: a word after a receiver is always a
  message of its class, never a local holding a block.
- `yield` (see Generators)
- `trace`, for debug output: allowed in development builds, a compile error
  in release builds. Highlighted in its own colour.

`frame` stays, for library loops such as `fold`, `map` and `some`, whose
blocks still get the frame as their receiver.

### Generators

A generator is a record defined in the prelude, `Generator of In Out`, with
two fields:

- `in`: written by whoever steps it, before each step, and read by the block.
- `out`: written by the block before each `yield`, read by the stepper, which
  then sets it back to `nil`.

The record is the block's receiver. Nothing else is visible: the block's frame
is its state.

```
let Counter Generator of Int Int
let counter Counter run [ { in out } |
	let total 0
	loop
		total + in
		out := total
		yield
]
counter.in := 5
counter step              # counter.out is 5
```

`yield` changes the receiver: it is an exchange with the outside. The
receiver, and the fields destructured from it, are the only things that can
change across a yield; locals and parameters never do.

There are no yielded values, answer types or pass-through yields. `yield` may
only appear in the generator's own block, and in the `if` and `loop` bodies
inside it. Methods never suspend, so every method compiles to a plain C
function, and only generator blocks become state machines.

The frame and the resume point are associated with the record but invisible
to noreturn code. Tools may read them: a debugger, tests, or one day saving
and restoring an actor.

### Actors: functional core, imperative shell

An actor is a generator stepped by a driver in the runtime. There is no
`send` or `receive`:

```
driver loop:
  put the next message in actor.in
  actor step
  deliver actor.out, then set it to nil
```

- Receiving is `yield`, then reading `in`.
- Sending is setting `out` before the `yield`. `out` is an envelope (address
  and message), an array of envelopes for several, or `nil`:
  `Object of Envelope Envelopes Nil`. One yield is one exchange: what this
  actor sends, and what comes next.
- Methods only change their receiver, which makes them deterministic and
  testable, and makes removing dead changes safe. Logic goes in methods; the
  actor's block is the glue between messages.
- Request and reply, today's `call`, is a library pattern over this. How a
  reply is matched to its request is open.
- Debug printing from inside a method is `trace`.

### Compile-time code

Later, not in the first version. The code that builds classes runs at compile
time, as in Zig:

- `Record field x Int` is ordinary code that runs at compile time and makes a
  class.
- Classes are nominal, as now: each definition makes a new class. Class
  building calls are memoized on their arguments, so `Array of Int` is the
  same class everywhere.
- During compile time, `field` and `of` change their own copy of a class,
  which keeps value semantics. Classes freeze when compile time ends, so at
  run time copy-on-write never involves them.
- A compile-time loop over a record's fields lets `==`, formatting, hashing
  and serialization be written in libraries.
- Outside class definitions, compile-time evaluation is asked for explicitly,
  never inferred: inferring it leads to slow or endless compiles.
- Array and record literals can then become library code, a compile-time
  parse, and the literal syntax just sugar for it.

Until then, class definitions are a small fixed language the compiler knows.

## The core and the libraries

The core is:

- the syntax, with the keywords above
- `Int`, `Float`, `Byte`, `Bool`, and C text for primitive methods
- `Record`
- `Buffer of Item`: a counted, copy-on-write buffer with get, set, grow and
  length
- `Object` unions and `match`
- blocks and `do`
- `if` and `loop`
- generators and `yield`
- later: compile-time evaluation and loops over fields

Libraries, written in noreturn:

- operators and conversions (C text the compiler emits as `static inline`)
- `Array` and `String`, over `Buffer`
- `fold`, `map`, `filter`, `some` and the other loops
- formatting
- actors and their driver; the runtime keeps only threads, mailboxes and
  waiting on sockets

## Phases

Each phase has its own data type, so for example an unsplit chain can't reach
the emitter.

1. **Lines.** Splits the source into lines with their indent levels; an
   indented line continues the statement above.
2. **Lexer.** Tokens with their position and `spaceBefore`, which tells
   `-1` from `- 1` and `items[0]` from `items [ ... ]`. Hand-written, and
   tested exhaustively.
3. **Parser.** Ordered alternatives over the tokens, as in `../dumbasm`, one
   top-level statement at a time so an error stops only its statement.
   Statements are a receiver and a flat list of words; a word is a name, an
   operator, a number, a string, a path, a literal, a block or C text. Errors
   report the alternative that got furthest.
4. **Modules and names.** Imports, `as`, import order, which name means which
   class.
5. **Class table.** Classes, their fields and parameters, and every method's
   parameter classes, from the `define` statements.
6. **Chain splitting.** Finds each receiver's class from declarations, then
   splits its words into messages by their arity. The result is the full
   syntax tree.
7. **Checker.** Checks classes in both directions: an argument's class
   against the parameter's, and a literal's or a block's from where it goes.
   Narrows in `match` cases. Produces the typed IR: explicit sends, classes
   on everything.
8. **Lowering.** Frames become structs, blocks C functions, generator blocks
   state machines; C text is put in place. Produces the lowered IR.
9. **Interpreter**, on the lowered IR.
10. **Copy analysis**, on the lowered IR: where a value is shared, copied or
    changed in place.
11. **C emission.** Prints the lowered IR as C, with `#line` directives
    pointing to the `.noreturn` source and readable C names.

## The interpreter

The interpreter is built first and the C emitter second. It runs the same
lowered IR the emitter reads, so the two share every phase but the last.

- Values are plain JS objects, and every assignment is a deep copy: slow, and
  plainly correct. It is the executable spec of value semantics.
- Generators are a statement evaluator written as a `function*`: a noreturn
  `yield` is a JS `yield`.
- Primitive methods get a TypeScript twin in a table, by class and name. C
  text for I/O and threads has none, so tests that need files, the network or
  real actors run compiled only. Compile-time code has the same limit.

What it is for:

- Trying the semantics that are still changing, generators, actors and
  compile-time code, where it is cheapest.
- Differential tests: every test runs interpreted and compiled, and the
  outputs must match. A difference is a bug in emission or copy analysis, the
  riskiest parts.
- Compile-time evaluation.
- A debugger: in step mode every statement yields to the debugger, which reads
  the frame. A breakpoint is a yield the program didn't write.

## Debugging

- `trace` while developing.
- `#line` from the start, so lldb steps through `.noreturn` lines and stops at
  breakpoints in them. In VS Code, CodeLLDB speaks the Debug Adapter Protocol,
  which gives source breakpoints with no work of our own. Strings and arrays
  need small lldb formatters.
- Later, the interpreter as a Debug Adapter Protocol server: values shown as
  noreturn values, and actors stepped deterministically on one thread.

## Tests

- Unit tests for each phase, the lexer's above all.
- Golden files: a program and its expected output, or its expected compile
  error, as `tests/` has now.
- Every program runs interpreted and compiled, and the outputs are compared.
- Compiled tests use `cc -O0` and run in parallel; today `-O2` takes about
  0.65 s for one test against 0.1 s for `-O0`.

## Order of work

Thin slices, each working end to end before the next:

1. Lines, lexer, parser, checker and interpreter for `let`, Ints and their
   arithmetic, and `trace`.
2. Records, fields and paths.
3. `define`, blocks, `do`, `if` and `loop`.
4. The C emitter for all of the above, and differential tests.
5. `Object` unions and `match`.
6. `Buffer`, then `Array` and `String` as libraries.
7. Generators.
8. Actors: the driver, the runtime, `stdout` and `stdin`.
9. Modules.
10. Copy analysis.
11. The language server.
12. Compile-time evaluation, then fields loops and literals as libraries.

## Open questions

- How `if` takes an else branch.
- What messages a value of an open class parameter takes: only `Object`'s, or
  bounds declared on the parameter, as Rust's traits do.
- How a reply is matched to its request, for `call`.
- Whether the main program is an actor like any other, and how it prints
  before actors exist (slice 1 uses `trace`).
- How literals take their class before compile-time evaluation exists.
- Which primitives get interpreter twins, and how to keep them in step with
  their C text.
