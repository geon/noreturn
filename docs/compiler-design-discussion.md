# Discussion: designing a new compiler (2026-12-19)

The conversation that led to `docs/compiler-design.md`, kept for reference.
The user's messages are quoted as written; the answers are as given, minus
the tool calls behind them (reading the README, the compiler, `../dumbasm`,
and a few timings, which are noted where they were used).

---

## 1

> Ignoring the current implementation, how should a proper noreturn compiler
> be built? What kind of grammar does noreturn require it to handle?
>
> I know Haskell is uspossed to be good for compilers. I know a little
> Haskell, but nothing advanced. Would a haskell compiler be hard to
> understand?

The language needs two layers of grammar. The first is ordinary and
context-free. The second can't be parsed until types are known. That split
should shape the whole compiler.

### The grammar

**Layer 1: words. This part is context-free and easy.** A file is a list of
statements. Each statement is a receiver followed by a flat list of words. A
word is an atom: a name, an operator, a number, a string, a path like
`ps[i].x`, an array or record literal, a block `[ params | stmts ]`, or C text
in backticks. Arguments are never nested expressions, so the structure stays
shallow. A few spots need care:

- **Layout.** Indented lines continue the chain. The lexer should emit
  explicit "continue" or indent/dedent tokens, as Python and Haskell lexers
  do, so the parser never counts spaces.
- **Whitespace decides some tokens.** `-1` is a number but `- 1` is a
  message. `items[0]` is an index but `items [ … ]` is a block argument. The
  lexer has to record whether a token touches the one before it.
- **Lookahead for `[`.** A block (`[ a b Int | … ]`) and an array literal
  (`[1, 2]`) look the same until a `|` or a comma shows up. `{ … }` means
  destructuring at the head of a block and a record literal anywhere else.
- **Capital letters mark classes.** That's a lexical fact, which helps.

You could write a hand-written recursive-descent parser for this layer in a
few hundred lines.

**Layer 2: messages. This part is type-directed.** `z set 1.0 2.0` takes two
arguments on a `Complex` and three on an `Srgb`. Where one message ends and
the next begins depends on the receiver's class and that class's method
table. So the parser can't build "message sends". It can only build
"receiver + words", and the type checker splits them. The current
`split_chain` in `noreturn_types.py` already works this way. In a method with
untyped parameters, the split even happens once per instantiation, with a
check that every instantiation splits the same way.

Logo and Rebol/Red work like this too: how many arguments a word takes comes
from its definition. A milder version is how Haskell handles operator
precedence: it parses operator chains flat and re-associates them after name
resolution. So it's an unusual grammar but a well-known pattern. The fix is a
separate phase that "resolves" the flat chain, not a cleverer parser.

The receiver's class is fixed for the whole chain, and method arity is
syntactic (the `define` block's parameter count minus one). Together these
keep the splitting simple: one class lookup, then count.

### How the compiler should be structured

The main idea is that **each phase gets its own data type**. Then something
like "an unsplit chain reached the C emitter" can't even be written down.

1. **Lexer.** Layout-aware and whitespace-aware. Produces tokens with
   positions.
2. **Parser.** Produces a lossless syntax tree of words that keeps comments
   and positions. It should recover from errors so the LSP and a future
   formatter can use it. rust-analyzer's design is the reference for this.
3. **Modules and names.** Handles imports, `as`, the import order, and which
   name means which class.
4. **Class table.** Evaluates the class-building chains (`Array of Int`,
   `Record field x Int`, `param`, closed `Object of …`) at compile time,
   since they form a small fixed language. It also collects every `define`
   signature and format.
5. **Elaboration.** Type-checks and monomorphizes in one step. A worklist
   runs over (method, receiver class, argument classes, block identity). It
   splits chains, checks literals and blocks against the class expected where
   they're used (*bidirectional typing*), and narrows `match` cases. It
   outputs a **typed IR**: explicit sends, explicit classes, every block
   resolved.
6. **Lowering.** Turns frames into structs, blocks into direct C functions,
   and generators and actors into state machines (each `yield` becomes a
   resume point), and splices in C text.
7. **Copy and ownership analysis on the IR.** Decides where values are
   shared, copied or changed in place. This is the part that makes value
   semantics fast. The closest published work is Koka's *Perceus* (reference
   counting with in-place reuse); Swift's copy-on-write is the everyday
   version.
8. **C emission.** A deliberately dumb printer from the lowered IR.

The grammar isn't the hard part. Phases 5 and 7 are.

### Haskell

Haskell is good at this. An AST is an algebraic data type, and every pass is
a function that pattern-matches over it. In that style the code is very
readable even with basic Haskell. For example, the chain splitter:

```haskell
data Word = Name Text | IntLit Integer | PathW Path | BlockW [Param] [Stmt] -- ...
data Send = Send { message :: Text, args :: [Word] }

splitChain :: Class -> [Word] -> Check [Send]
splitChain _ [] = pure []
splitChain cls (Name m : rest) = do
  n <- arity cls m
  let (args, rest') = splitAt n rest
  when (length args < n) $ failAt ("missing argument for " <> m)
  (Send m args :) <$> splitChain cls rest'
splitChain _ (w : _) = failAt ("expected a message, got " <> describe w)
```

**What's easy to follow:** data types, pattern matching, pure
transformations between phases. That covers most of a compiler.

**What would be new:**
- One monad for the checker (`Check` above): state, plus errors, plus perhaps
  an environment. You need to understand this one well, but only this one.
- The worklist monomorphization and the copy analysis are naturally mutable,
  table-driven algorithms. They're a bit more awkward in Haskell than in
  Python.
- Laziness can cause surprising memory use.
- Setting up cabal or stack takes some fiddling, and the LSP would need a
  rewrite too.

**The real risk is the culture, not the language.** Many Haskell compilers
use GADTs, "trees that grow", lenses and mtl transformer stacks. Kept to
"boring Haskell" (plain data types, one concrete monad, no lens), it stays
followable.

**Two alternatives worth weighing:**
- **OCaml** has the same data types and pattern matching. It's strict, allows
  mutation when an algorithm wants it, and has fewer concepts. Many compilers
  are written in it (Rust's first compiler, Flow, Hack).
- **Staying in Python** with the architecture above also works. Dataclasses,
  `match` and strict mypy give most of the data-type benefit. Most of what's
  wrong with a compiler comes from missing phase boundaries, not from the
  language it's written in.

If the goal is partly to learn and enjoy it: boring Haskell. If mostly a
solid compiler with the least friction: OCaml, or a disciplined Python
rewrite. Either way, the most important decision is typed phase boundaries: a
words tree, then a typed IR, then a lowered IR.

---

## 2

> > The lexer has to record whether a token touches the one before it.
>
> Do parser combinators need/benefit from the parser/lexer split?
>
> Should the noreturn syntax be changed to enable a simpler compiler?
>
> I am still looking to reconcile the pure oo aspect with the actors. Is
> there a simple way to solve it cleanly? Perhaps limiting send/recieve to
> top level actor code?
>
> What would be needed to have everything but a very small language core
> implemented as libraries? I was thinking the core should only know syntax,
> class definitions, block execution, if/loop, send/recieve. I feel like the
> language is like halfway there.
>
> > If the goal is partly to learn and enjoy it
>
> Sure. But mostly I want a solid compiler *I understand*. I don't
> understand the current python. Both because I never worked with python,
> but also because of the complexity.

Short answers: combinators don't need a lexer split, but noreturn benefits
from one. Syntax: one change matters a lot, making arity a property of the
message name; a few smaller ones are optional. Actors: yes, restricting
`receive` to the actor's own block is clean and simplifies the compiler a
great deal. Small core: more than halfway there; about five missing pieces.

### Parser combinators and the lexer split

Combinators such as Megaparsec can work without a separate lexer: every token
parser eats its trailing whitespace, and there are helpers for indentation.
Two things in noreturn make that awkward:

- **Adjacency matters.** `-1` vs `- 1`, and `items[0]` vs `items [ … ]`. If
  each token parser eats the space after it, the next parser can no longer
  see whether there was any.
- **Layout.** "An indented line continues the chain" is easy to state as a
  token: the lexer emits `Continue`, `Indent` and `Dedent`. Inside
  combinators it gets mixed into every rule.

So: a small hand-written lexer that produces
`Token { kind, text, pos, spaceBefore :: Bool }`, with layout tokens already
inserted, then combinators or recursive descent over the token list. Each
half is easy to understand alone, and the LSP gets tokens for highlighting
for free.

### Syntax changes that would simplify the compiler

**1. Make arity a property of the message name, program-wide.** Today `set`
takes 2 arguments on `Complex` and 3 on `Srgb`, so the parser can't split a
chain until it knows the receiver's type. If `set` takes the same number of
arguments everywhere, the compiler can scan every `define` for name → arity,
then parse every chain completely, before type checking. The cost is
renaming wherever two classes use one name with different arities.

**2. Make the irregular messages keywords.** `do`, `match` and `run` take
"the rest of the statement". As syntax that's a simple rule; as messages it's
a special case inside the type-directed splitting.

**3. Optional:** `[` starts both blocks and array literals, and `{` is both
destructuring and record literals. Both are decidable with a little lookahead
or from position, so leave them alone.

### Actors vs pure OO

The tension comes from one rule: a method changes only its receiver. `send`
and `receive` act on a hidden mailbox, so they break it. The generator
design reframes them as requests yielded to a driver, which is principled,
but it is the expensive part of the compiler: any method may yield, so
methods become state machines, with pass-through yields on top.

The restriction gives a clean model:

- **`receive`, `call` and `yield` only appear in the actor's or generator's
  own block** (including blocks inlined into it, like `loop` and `if`
  bodies). Methods never suspend.
- Only those blocks get the state-machine transform; every method stays a
  plain C function. Python's first generators worked like this.
- `send` is the remaining question: (a) allow it anywhere and have the
  compiler mark methods that send, or (b) push onto an outbox the actor
  flushes.

The cost: a library method can't do request/response in the middle of its
work. `std/http` reading a request with `call` would move into the actor's
block, or become its own actor called from the block. Erlang lives with this
rule and it works well there.

### A small core, everything else as libraries

Already in libraries: control flow, formatting, strings, actors
(`Actor turn`), the conversions in C text. Still built into the compiler:

| Built-in now | What the core needs instead |
|---|---|
| Operators and their arity table, `fromInt`, … | Methods in C text, emitted as `static inline`. |
| `Array` with copy-on-write, `length` as a path step | One primitive `Buffer of Item`; `Array` and `String` become library classes over it. |
| `appendFields`, record `==` | **Compile-time iteration over a record's fields**, unrolled per class. |
| Array and record literals | A rule for turning a literal into calls. |
| `is`, `match`, closed Objects | Stays in the core: it's the type system. |

Generators rather than `send`/`receive` as the core primitive: actors already
are a library over generators, and with the restriction above `receive` is
just a yield.

### A compiler you understand

The language changes matter more for understandability than the host
language: parsing complete before type checking, suspension only in its own
block, a small core. That compiler is plausibly a few thousand lines.

Boring Haskell: plain `data` types, one per phase, a single concrete `Check`
monad, no lens, GADTs or typeclass tricks. Built end to end in thin slices,
each running all the way to C before the next, with golden-file tests at each
phase.

---

## 3

> > Adjacency matters.
>
> When I experimented with parser combinators in ../dumbasm , I would just
> make an alternatives parser that parsed both variants (and also every
> syntactically valid token). The first in the list to parse successfully
> was returned. Is that not a great acrhitecture?
>
> > So I'd write a small hand-written lexer
>
> That should be simple to test extensively too.
>
> > Make arity a property of the message name
>
> I really would rather not. That would force me to name them all like
> complexSet and srgbSet. I guess that's an alternative.
>
> > Make the irregular messages keywords.
>
> Yeah. I was hoping to *only* have normal messages and no keywords. Perhaps
> I should give up on that, and the idea of sending messages to the frame.
>
> > send is the remaining question
>
> How about alternative C: No send at all except in the top level actor? I
> guess you could still implement B with it manually. Does this make the
> language harder to use in practice? Perhaps simpler even?
>
> > the logic either moves into the actor's block, or becomes its own actor
> > that you call from the block.
>
> Doesn't sound bad, really. You break out as much pure logic as possible to
> normal methods, then the rest is the actor glue code.
>
> > Arity comes from the name table
>
> Would that be simple if the compiler does a pre-pass over the tokens to
> check what class each method is defined on, so they can be namespaced
> early?
>
> > Compile-time iteration over a record's fields
>
> Sounds really nifty for a lot of things. I was initially thinking the
> noreturn code to define classes would execute on compile-time. That's
> almost what it does now, but the `field` is just handled as a syntax. I
> imagined being able to execute full code with conditions, polymorphism etc.
> That would mean some of the compiler would be written in noreturn,
> executing interpreted at compile time. Might be stupid.
>
> > A rule for turning a literal into calls
>
> If the compiler can execute code at compile time, parsing a JSON or even
> CSV string would be simple. Then, literals aren't really needed.
>
> > I'd make generators the core primitive rather than send/receive.
>
> Yes, I think that could be done already.
>
> > I'd go with boring Haskell
>
> Possibly. I'm pretty good with Typescript, having written it dayly since
> 2015. That would probably be the pragmatic choice. If kept simple, the ts
> could probably be easily ported to C or Zig.

### Ordered alternatives (dumbasm style)

That's a PEG, and a good architecture for this. It also undoes the adjacency
objection: the problem only appears when every token parser automatically
skips the whitespace after it. If whitespace is an explicit parser, as in
dumbasm, adjacency is just how the rules are written: a path is `name` then
`[`, with nothing between them. A negative number is tried before the `-`
operator.

The usual pitfalls:

- **Order.** A shorter alternative listed first shadows a longer one (dumbasm
  already lists `regA` before `reg`).
- **Error messages.** Reporting the alternative that got furthest into the
  input is usually better than "no alternative matched".
- **Error recovery for the LSP.** Parse each top-level statement separately,
  so one broken statement doesn't hide the rest.

Layout fits the same idea: a line pass first (dumbasm's `fp/indent.ts` looks
like exactly that), then combinators on each statement's text.

### Arity per class, and namespacing it early

The defining side is trivial: in `Complex define set [ z re im | … ]`, the
class name is the token before `define`. The hard part is the use side: to
split `p set 1 2`, you need p's class. Most of the time that can be found
without full type checking (`let p Complex`, `let p 0`, `let p q`, declared
parameters, field classes). It has one hole: **template parameters without a
class**. Ways to close it:

1. Every parameter declares a class, and generics go through `param`. A value
   of an open class parameter only takes messages defined on `Object`, or
   messages whose name has one arity program-wide.
2. Allow overloaded arity, but require one arity for any message sent to an
   untyped receiver.
3. Rust's answer: a class parameter declares a bound listing the messages it
   must understand.

Option 1 is the simplest.

### Only messages, no keywords

Smalltalk is the precedent: "only messages", yet assignment, return, blocks
and a few names are syntax. Keep `frame`, and accept a handful of fixed
forms: `let`, `:=`, `[ … | … ]`, `match`, and `do` (or block types with
arity, `Block of Int Int`). `if` and `loop` should be core forms too.

### Alternative C: no send outside the actor

"Functional core, imperative shell". It makes the language simpler: a
method's only effect is its receiver, so it's deterministic and testable, and
dead-mutation elimination is sound with no effect analysis. "Send to many"
becomes a method filling an outbox field that the actor sends.

The real cost is **debug printing**: `send stdout` deep inside a method
becomes impossible. Pure languages add an escape hatch (Haskell's
`Debug.Trace`): a `trace` primitive the optimizer treats as an effect.

One consequence: `receive` inside `frame loop [ … ]` is the normal case, but
`loop` is a prelude method. "Only in the actor's own code" works only if
**`if` and `loop` are core forms**, compiled inline.

### Running code at compile time

Not stupid: Zig built its language around it (`comptime`), and D, Nim and
Jai have it too. `Record field x Int` becomes ordinary code run at compile
time; field iteration is a compile-time loop (Zig's `inline for`);
`Point fromJson "…"` with a constant argument runs at compile time, so
literals become a library feature.

The cost: the compiler needs an **interpreter**, plus rules for what is known
at compile time, and good errors for compile-time code. Staged: first a
compiler with class declarations as a small fixed language and an IR that can
be interpreted; then the interpreter; then class building, field iteration
and literals onto it.

### TypeScript

The pragmatic choice: discriminated unions plus `switch` with a `never`
check give the ADT benefits; vscode-languageserver is native TypeScript;
vitest is familiar. To stay portable to C or Zig: plain data and functions,
no classes, no closures stored in data, each phase's output a new tree
(arenas in Zig). Zig's tagged unions with `switch` correspond almost
one-to-one to TypeScript's discriminated unions.

---

## 4

> > Every parameter declares a class, and generics go through param.
>
> Sounds good. The generics felt a bit loosey goosey anyway.
>
> > keep frame
>
> For the custom looping constructs like map and fold, I think yes. The
> frame as the reciever is a neat trick to keep the semantics consistent.
> But if and loop as keywords should probably be idiomatic noreturn, not
> limited to the std.
>
> > or block types with arity
>
> I think so. As an alternative to `do`, would a block after a variable make
> sense? Like:
>
>     let inc [ num Int | num + 1 ]
>     let x Int inc inc
>
> x would end up 2. Or is that pointlessly confusing the namespaces? `do`
> would make it clear `inc` is not a method of `Int`.
>
> > This is "functional core, imperative shell"
>
> Yes, I like it.
>
> How does generators play with that? I want generators to be without
> yielded values. The value would be set and read by convention. Only
> yielding as in stopping execution, and resuming it would be needed. That
> is still pure oo, isn't it? The generator object can only mutate itself.
>
> > a trace primitive
>
> Would it be removed in release mode compile?
> I've never used gdb, but I know some people swear by it. I've used the js
> debugger in chrome a lot. Should ease of "proper" debugging be a priority
> over debug printing? Is there some protocol the runtime could implement?
>
> > receive inside frame loop [ … ] is the normal case, but loop is a
> > prelude method
>
> Yes, I think loop should be a keyword instead. Might as well embrace it if
> I can't get rid of it.
>
> > A receive in a block given to a library method
>
> With recieve built on generators, and generators not yielding values,
> would there even be a recieve keyword?
>
> > Running code at compile time
>
> But it makes the copy-on-write-semantics confusing. `Record field x Int`
> would produce separate classes every time? Or should the classes be duck
> typed? Are they?
>
> > The cost: the compiler needs an interpreter
>
> Would it require a lot of extra code?
>
> > with a constant argument runs at compile time
>
> Should every fresh variable with a method with constant parameters run at
> compile time?
>
> > Add the interpreter later. It's useful for tests on its own.
>
> How is it useful
>
> > To keep it portable
>
> Would I feel at home with scriptc or perry? I don't mind forcing a
> stricter subset of typescript. But I have no idea if they really are
> typescript, or just sort of look like typescript.

### `if` and `loop` as keywords

Agreed. Bonus: a keyword's body doesn't have to be a block. A block sees only
its parameters, but `if` and `loop` bodies can be plain nested statements
that see the surrounding variables directly:

```
loop
	if small
		count + 1
```

The frame pattern and destructuring are then only needed for library loops.

### A block after a variable instead of `do`

Keep `do`. Today the word after a receiver is always a message looked up on
the receiver's class. With `x inc`, the reader and the compiler also have to
check the locals first, and renaming a local could silently change what a
chain means: a local named `push` would shadow the method. `do` keeps two
namespaces: messages come from the class, values from the scope.
`let inc [ … ]` would also store a block in a variable, which the language
currently forbids.

### Generators without yielded values

That is pure OO: a generator is an object whose state includes where it
stopped, and `gen step` changes only `gen`. Inputs and outputs are its fields
by convention. That removes yield types, answer types and pass-through
yields.

It also answers the `receive` question: **no `receive` or `send` keywords
are needed**. An actor is a generator driven by the runtime:

```
driver loop:
  put the next message in actor.inbox
  actor step
  deliver everything in actor.outbox, then clear it
```

The actor block becomes pure; the only impure code is the driver and its
mailboxes.

### `trace` in release mode

Elm's answer: `Debug.log` is allowed in development builds and is a compile
error in optimized builds, so it never ships.

### Debugging

- **`#line` directives** pointing to the `.noreturn` source let lldb put
  breakpoints and step in the source. Strings and arrays need small lldb
  formatters.
- **The protocol is the Debug Adapter Protocol (DAP).** VS Code speaks it,
  and CodeLLDB wraps lldb in it, so `#line` gives breakpoints in `.noreturn`
  files in VS Code with almost no work.
- **Later, the interpreter can implement DAP itself**: values shown as
  noreturn values, deterministic single-threaded actors.

### Compile-time classes: identity and copy-on-write

Classes are nominal today (an `IntArray` is not an `Array`), apart from
closed `Object` lists, compared as sets. Zig's answer keeps that:

- A class is created where its defining code runs, and it's nominal.
- Class-building calls are memoized on their arguments: `Array of Int` is
  the same class everywhere, as Zig's `ArrayList(u8)` is.
- Classes freeze when compile time ends, so copy-on-write never involves
  them at run time.

### How much code is the interpreter?

A tree-walking interpreter over the typed, lowered IR: perhaps 500–1500 lines
of TypeScript. Values are plain JS objects, value semantics are a deep copy
on every assignment, and generators come from writing the evaluator as a
`function*`.

### Should everything with constant arguments run at compile time?

No: implicit compile-time evaluation leads to slow or endless compiles and
huge outputs, and C text can't run at compile time. Class definitions are
always compile-time; anything else only when marked.

### How the interpreter helps testing

- **Differential testing**: every test runs interpreted and compiled, and the
  outputs must match. The deep-copy interpreter is an executable spec of
  value semantics, so a mismatch is an emitter or copy-analysis bug.
- **Speed**: most tests skip the C compile. (Corrected in 5: not a real
  argument.)
- **Fuzzing**: random small programs, both runs compared.
- **Tooling**: the REPL and the debugger.

### scriptc and Perry

From a quick search, not use:

- **scriptc** (Vercel Labs, experimental): runs the real TypeScript checker,
  lowers to a typed IR, emits C, compiles with clang. Version 0.0.x; one
  write-up reports an internal compiler error compiling the TypeScript
  compiler with it.
- **Perry**: written in Rust, SWC for parsing, LLVM for code generation;
  claims about 95% Node/TypeScript compatibility (its own figure).

Don't depend on either. Write plain strict TypeScript on Node with vitest,
which keeps both open as an experiment and is also the subset that ports by
hand.

Sources:
[vercel-labs/scriptc](https://github.com/vercel-labs/scriptc),
[InfoQ](https://infoq.com/news/2026/09/vercel-scriptc-node),
[DEV: scriptc](https://dev.to/remojansen/i-tried-to-compile-typescript-into-a-native-binary-with-scriptc-5d07),
[PerryTS/perry](https://github.com/PerryTS/perry),
[DEV: Perry](https://dev.to/crescevo/perry-compiles-typescript-directly-to-executables-using-swc-and-llvm-399e).

---

## 5

> > write gen.input, call step, read gen.output.
>
> Yes. The generator could be a generic Record defined in the prelude. That
> makes the input/output (or better in/out) a very clear convention that you
> can't miss by accident. If you don't want to use them, you define them as
> Nil. There doesn't need to be a separate state property visible to the
> block, since the block's frame is its state. Should the reciever be the
> output? The input can be the second parameter, so it is immutable.
> Obviously, the block/frame must be a property on the record too, or at
> least assocoated somehow, but I'm not sure it should be visible to
> noreturn. It would be interesting to manipulate the frame from outside the
> generator.
>
> > send becomes a push onto outbox.
>
> Right. It is a queue. Should the generator be able to clear it as well? To
> cancel messages. Or should only one message be vissible to the generator,
> and the driver outside handle the pushing?
>
> > This takes your alternative C to its end point.
>
> I really like it.
>
> > Debug.log is allowed in development builds and is a compile error in
> > optimized builds
>
> Yes. Should be a keyword, to it stands out in syntax highlighting. With a
> separate color.
>
> > I'd do #line early
>
> Sounds good.
>
> Come to think of it, are breakpoints close to generator yields? If the
> frame can be read, that's pretty much what a debugger does, right?
>
> > A tree-walking interpreter
>
> It would not support inline C. So a lot of the std is out. I'm just
> thinking.
>
> > The naive deep-copy interpreter is an executable spec of value
> > semantics, so any mismatch is an emitter bug or a copy-analysis bug.
> > That's the riskiest part of the compiler, and this is the most direct
> > check on it.
>
> That sounds like the interpreter should come first?
>
> > Speed. Most tests skip the C compile.
>
> Is the compile cycle slow today?
>
> > one write-up reports an internal compiler error when trying to compile
> > the TypeScript compiler with it
>
> Not a blocker. tsc must be one of the oldest, most complex ts codebases.
>
> > It claims about 95% Node/TypeScript compatibility
>
> I would be fine with 0% node and 75% ts. As long as it is a subset, not
> unexpected differences.
>
> > which libraries work
>
> From the sound of this conversation, I wouldn't really use any libraries
> at all.
>
> > Write plain strict TypeScript and run it on Node
>
> How is the startup time these days? The code style you suggest is how I
> already work.

### The generator as a prelude record

Receiver as the output, input as the second parameter:

```
let Counter Generator of Int Int          # in, out
let counter Counter run [ total step Int |
	loop
		total + step
		yield
]
counter.in := 5
counter step                              # counter.out is 5
```

One subtlety: `in` is read-only to the block, but the driver changes it
between steps, so code that reads it after a `yield` sees the new input.
That's the one place a read-only value changes under you.

Keeping the frame invisible: yes for the language, no for tools. Its shape
depends on where the generator stopped, so writing into it would break
typing; reading it is what debuggers, tests and serialization need. A saved
actor is its frame plus its resume point.

### The outbox

Let it be a queue the generator owns; it can push, pop or clear it. Cancel
then reaches only the current step's messages. A single message would cost
one yield per send. (Revised in 6.)

### Breakpoints vs yields

The same thing: a breakpoint is a yield the programmer didn't write, the
debugger is the driver, and inspecting variables is reading the frame. In
the interpreter, step mode makes every statement yield to the debugger. In
compiled C, a debug build could do the same, but `#line` plus lldb gets
there for free.

### The interpreter and C text

Pure primitives (arithmetic, conversions, math, string bytes) get a
TypeScript twin in a table keyed by class and method. I/O and threads aren't
interpreted; tests that need them run compiled only. Compile-time code has
the same restriction.

### Interpreter first?

Yes: the semantics are still moving, it's the spec the C backend is tested
against, and compile-time evaluation needs it anyway. Order: lexer → parser →
checker → IR → interpreter, then the C emitter. The interpreter should run
the same **lowered IR** the emitter reads, so differential tests isolate
emission and copy analysis. The heavy examples (Mandelbrot, the Reversi
search) will be slow interpreted; they're tested compiled.

### Is the compile cycle slow today?

No, that was overstated. Measured on `tests/match.noreturn` (3125 lines of
C): `noreturnc.py` 0.07 s, `cc -O2` 0.65 s, `cc -O0` 0.10 s. The suite runs
serially, about a minute; `-O0` and running in parallel would make it a few
seconds.

### scriptc, Perry, and being a subset

"A subset, never a different meaning" favours scriptc, since it uses the
real `tsc` checker: anything unsupported should fail at compile time. Perry
has its own semantics layer. The thing to check first is numbers: JS
`number` is a double.

### Node startup

The global Node was v18.12.1: `node -e 0` took 74 ms, and it can't run
`.ts` files. Node 23.6+ (and 22.18+) runs `.ts` directly by stripping
erasable syntax (no `enum`, `namespace` or constructor parameter properties;
`erasableSyntaxOnly` enforces it). Bun starts in roughly 10–20 ms if it ever
matters.

---

## 6

> > So code that reads in after a yield sees the new input.
>
> That is a bit weird. It might be better if the in/out state Record is the
> reciever. That would make the reciever "change under you", but at least it
> isn't an immutable parameter. And `yield` can be thought of as mutating
> the reciever. Not sure it makes sense.
>
> > Let it be a queue the generator owns.
>
> I am not convinced. If the actor needs to send multiple messages, it can
> easily do so by sending an array. Would access to the queue have an actual
> use case?
>
> I have node v26.15.0 with asdf. I suppose the slow part used to be
> stripping types before running ts directly became feasable?

### The in/out record as receiver

It makes sense, and it's better. It gives a simple rule: **the receiver is
the only thing that can change across a `yield`**. Locals and parameters
never change behind your back; the receiver can, because it is what the block
shares with whoever steps it. A `yield` is an exchange with the outside,
carried out through the receiver.

- `in`: the driver writes it before each step, the block reads it.
- `out`: the block writes it before each `yield`, the driver reads it, then
  resets it to `nil`.

### A single `out` instead of a queue

No real use for a queue: cancelling, inspecting pending messages and merging
duplicates can all be done before setting `out`, and both designs deliver at
the same moment. Each `yield` is one exchange: "here is what I send, give me
what comes next". `out` carries its destinations:
`Object of Envelope Envelopes Nil`.

### Node

asdf's global `~/.tool-versions` selects 18.12.1; a `.tool-versions` with
`nodejs 26.15.0` in the new project fixes it. Warm timings with Node 26:
`node -e 0` about 45 ms, a small `.ts` file about 85 ms, so type stripping
costs about 40 ms (loading a WebAssembly build of SWC).

The slow part used to be `ts-node`, which ran the full TypeScript compiler,
type checking included, on every start. `esbuild`, `tsx` and now Node only
remove types; checking moved to the editor and `tsc --noEmit`.

---

## 7

> write the design doc in docs/compiler-design.md

Written.

## 8

> I skimmed it.
>
> > let counter Counter run [ counter |
>
> The reciever should be destructured.
>
> Can you dump this whole conversation to a file there as well, for
> reference?

The example now destructures the receiver, `[ { in out } | … ]`, and the
design doc says the destructured fields change across a yield along with the
receiver. This file is the dump.
