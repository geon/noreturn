# Plan: reversi, and the language it needs

`examples/lib/reversi.noreturn` (commit 1fbc277) drifted from the original,
`../Othello-in-Typescript/src/othello.ts`: methods were renamed, concerns mixed,
and the code is harder to follow than the TypeScript for no good reason. A
first cleanup attempt is in `git stash@{0}` (with `todo.md` among its untracked
files). Going through it change by change showed where the language falls
short. This plan is the outcome: the language changes first, then reversi
rewritten on top of them.

The goal for reversi: read like the TypeScript, adapted to noreturn's idioms,
not translated line by line. Mutating in place is the idiom; the language has
to make that work with the rest of it, unions included.

## Language changes, in order

### 1. Destructuring block receivers — done

`[ { a b } x | … ]` names the receiver's variables (a frame's) or fields (a
record's) the block uses; `{ * }` names all of them. The names stand for the
receiver's own, so changing one changes the receiver, and a block nested in
one destructures the names it destructured, so `outer.outer.outer.x` chains
are gone. A block names its receiver or destructures it, not both; a
destructured name can't also be a parameter or a `let` of the block. See
`tests/destructuring.noreturn`, the spec's "Frames and blocks", and
`docs/style.md`, which now says to destructure frames.

This settles how frame variables are named: the stash's uniform `outer` is no
longer needed.

The examples and `std/` use it (except reversi, which is rewritten below). Left:

- The VS Code grammar doesn't yet recognize `[ { a } x |` as a parameter list.
- A `while`'s condition block gets the frame as a parameter, not as its
  receiver, so it still names it: `[ more method | more := method.reading ]`.
  Destructuring a parameter other than the receiver would cover it.

### 2. Every class can be copied, primitives included — done

`let Player Int`, `let Meters Float`, `let Shade Byte`, `let Flag Bool`: a
copy of a primitive is a class of its own, so `Player`, `Cell` and `Board` can
say what they mean. See `tests/copies.noreturn` and the spec's "Classes".

Mixing:

- A copy and its primitive go into each other (`:=`, arguments, fields), and a
  literal goes into any copy. Two copies don't: `cell := player` is an error.
  First planned as exact classes for `:=`, arguments and fields; that broke
  every method a copy inherits from its primitive (`Int format`'s
  `appendDecimal`, `min`), so the simpler rule won: what it still catches,
  two copies mixed up, is the mistake that matters.
- `cell fromInt player` converts between copies (`fromFloat`, `fromByte`,
  `fromBool` likewise). This replaces the planned `Cell fromPlayer`.
- A built-in operator reads any copy of its primitive; the receiver keeps its
  class. `worth * cell * player` is an Int.
- A copy keeps its primitive's methods and format, is the primitive in C, and
  is its own class in a box.

Not yet: copying String ("String cannot be copied yet").

### 3. `array[n]` indexing — done

`cells[index]`, `board.cells[move.square]`, `cells[order[0]]`: the index is an
Int literal, a variable or a path (any copy of Int too), not an expression. It
replaced dot-indexing (`cells.27`, `cells.index`), which is now an error naming
the bracket form. The rule that an index must be a local of the block is gone,
so destructured names index too; `towers` and `std/bigint` dropped their last
named frames that existed only for that. `[` right after a name, with no
space, is an index; a block always has a space before it. See
`tests/indexing.noreturn`.

### 4. An argument may not read its own receiver's path — done, narrowed

`:=` is a message in a chain, so
`outer.gameState := GameStateGameOver fromGameStatePlaying outer.gameState`
assigns the prototype, then sends `fromGameStatePlaying` to the new value with
that same value as its argument. Chaining stays: `inside := left && right` and
`score := 0 fold …` rely on it. A compile error when an argument reads the
receiver's own path catches the trap. Write the conversion as two lines, with
`let`.

Done for messages past the first of a chain, which is where the trap is: an
earlier message has changed the receiver. The first message may read it.
Forbidding that too would have broken correct code: `number.negative !=
number.negative other.negative` in `std/bigint`, and tests of a method given
its own receiver (`whole slice whole 1 4`, `grid push grid[0]`,
`original bump original`), which value semantics make work at the cost of a
copy; the copy hints mark those. Compile errors are tested in
`tests/errors/`.

### 5. Closed Objects that work with mutation in place — done

- **Methods of their own** — done, with narrower receivers
  (`tests/union_methods.noreturn`). A method on a closed Object's class has
  the box as its receiver, and may assign it another member. Its methods are
  its own only: Object's prelude methods don't apply to it. A message sent to
  a narrowed path that its class doesn't understand goes to the union's
  method, which ends the narrowing like `:=`. Narrowing now also applies to a
  variable read in its own scope, which a narrowed receiver needs.
- **A receiver declared narrower than the union** — done.
  `GameState define doMove [ gameState GameStatePlaying position Coord | … ]`:
  the caller must hold the path narrowed to `GameStatePlaying`; the body starts
  narrowed; it may still assign any member. This is what made the TypeScript
  safe: you can only move in a game that is being played.
- **`match` narrows the matched path in place** — done (`tests/narrowing.noreturn`,
  and every match in the repository rewritten). No copy parameter: in a case,
  the matched path is that case's class, and writes through it change the real
  value (copy-on-write if the box is shared). Narrowing lasts until the path's
  first assignment in text order; an assignment in a loop body ends it for the
  whole body; passing the narrowed path where the union is expected (such as
  the receiver of a union method) counts as an assignment. No typestate.
  As built: a box is made unique before a write through it (`nr_boxref_X`),
  and the match no longer holds the box during the case. Narrowing is
  recorded per path in the source, so the emitter, the language server and
  the copy hints see it too. A `do` inside a method's loop counts as a loop,
  so `frame for`, `frame while` and the prelude's loops are covered.
- **What all members share is reachable on the union** — done
  (`tests/union_shared.noreturn`). A union with Nil shares nothing, so
  `let state State := playing` now starts one without Nil. A field every member
  has (from a common parent, such as `GameStateBase`'s `board` and `player`)
  is a path on the union; a message every member understands is sent to the
  union, and the compiler emits the `match` that dispatches it. No vtables.
- **A union method whose name a member's method also has is a compile error** — done,
  reported at the union's `define`. Shadowing silently is how surprises start.

### 6. Duck-typing errors say where the class came from — done

A parameter without a class is typed by use: a method is compiled per class it
is given, so any class with the methods it sends works (static duck typing).
When one doesn't, the error is reported inside the method, far from the
decision. Report the chain instead, like C++'s "required from here": "`Foo`
has no `evaluate`, sent in `BestMover getMove` (line 40), with `Foo` given at
`play` (line 120)". Declared interfaces can come later if this isn't enough.

As built: the error stays at the failing line, followed by one line per call
that gave a class to a parameter without one, innermost first
(`tests/errors/typed_by_use_chain.noreturn`). A call adds a line only when the
error is in the method's own body or a block written in it, so an error in a
block given to the prelude's `for` or `each` has no chain.

### 7. Prelude and README — done

- `Bool define some [ found source test Block | … ]`: true as soon as the block
  answers true for an element, and stops there (JS `Array.some`).
- `sum` adds onto its receiver instead of resetting it to `0`, so it works for
  Floats too: `let total Float sum floats`. (It is really "add the sum";
  acceptable for now. A way to name the receiver's class's prototype would let
  it reset itself.)
- The README says `length` is built in on arrays: it is a reserved word the
  compiler resolves as a path, not a field declared anywhere.

### 8. From reviewing the rewrite — done

- `collect` is gone: it kept the receiver's elements, so it was unclear whether
  they mattered. `items map source [ item element | … ]` now drops them first
  and builds one item per element, so it can change the class. The old
  in-place `map` is `fastMap`: it works on the elements where they are, with no
  copy, which a `map` that may change the class can't do. Built in, like
  `push`: `items concat source` pushes every element of an array of the same
  class, making room once; `items clear` drops them all, letting go of a shared
  buffer instead of copying it.
- `items flatMap context source [ part context element | … ]`: like `map`,
  but the block fills an array per element and the arrays are joined. It gets
  the frame like `some` does. `allFlipsFrom` tried it and went back to `for`
  and `concat`, which read better there.
- `Board place cell position`, cell first.
- `readFile` reads a regular file in one `fread`, into room for its size; only
  pipes, devices and growing files go round the loop.

## Later

- **`while` reads poorly.** `frame while [ more { walking } | more := walking ]`
  restates a Bool the frame already has (`directionFlipsFrom`, `play`). Left as
  it is for now. Candidates: `frame while walking [ … ]`, reading the receiver's
  variable before each pass (needs compiler support: arguments are copies), or
  walking a ray of `Coord`s declaratively instead of looping.
- **The built-in `append` formats.** `text append value` writes value by its
  class's format, which the name doesn't say; it may want a rename.

- **Class patterns and method type variables.** `chunk`'s `source Item` works
  only because the receiver is an array of arrays, so `Item` is itself an
  array; the signature doesn't say so. Wanted: receiver `Array of (Array of E)`
  and source `Array of E`. `fold` wants the same: total of some class T, a
  source of some E.
- **Generators redesign.** `yield` only suspends; input and output are fields
  of the generator's own value, by convention. The output field is `value`, so
  `.yielded` becomes `.value`. Separate from reversi.
- **Built-in `==` on records**, comparing fields, if defining it per record
  turns out to be common.
- Editor: coloring called methods, through semantic tokens from the language
  server, since the grammar can't tell a message from a variable; the grammar
  also doesn't know `[ { a } x |` yet. (From `todo.md`.) Finding a module's
  exports is done: document and workspace symbols.
- Copy hints — done: the language server marks each change that may copy
  (`noreturn_copies.py`, `tests/copy_hints.noreturn`). Checked against a
  runtime that counts the buffers it copies, per line: every copy in the tests
  and examples is marked, at its line or at the call that leads to it, except
  a literal's (left out: unavoidable), one through a generator's frame in
  `tests/yielding.noreturn`, and `original bump original`, a method given its
  own receiver. Some marks are cautious: a method called on a shared record is
  taken to change it.
- Object and array literals — done: `let coord Coord := {x: 1, y: 2}`;
  `offSets`, `weights` and `startBoard` are written as in TypeScript
  (`tests/literals.noreturn`).

## Reversi, rewritten — done

Built as below, except:

- **Moves are made in place on `GameStatePlaying`, the record.** `makeMove`
  places, flips, pushes a history entry and switches the player; `undoMove`
  pops it. A search makes and takes back its moves on one state, which it
  holds: the evaluator is the receiver, with the state and the score as its
  fields, so the state needs no `value` field. (Copying the state per move
  instead, as TS `doMove` returns a new one, cost about 3% on a self-play game
  three moves deep.) Within a search, game over is "no legal moves".
  `GameState`'s `doMove` makes the move on the narrowed record and turns it
  into a `GameStateGameOver` when no one can move.
- **`moveIsLegal` stops at the first direction**, with `some`, which gives its
  block the frame: `legal some frame offSets [ answer { board player position }
  offSet | ... ]`. Any block parameter can be destructured now, so `while`
  conditions destructure the frame too.
- **No `Coord ==`.** The built-in `==` already compares records field by field.
  `Coord -` (TS `subCoord`) isn't needed: the flips are collected, not walked back.
- **Board evaluators** (TS `EvaluateBoard`) are one class,
  `let BoardEvaluator Object of Heuristic MiniMax`: each has a `gameState` and
  a `score` field, and `evaluate` reads the one and leaves the other. TS
  `miniMax(depth, evaluator)` is a `MiniMax` holding a depth and any
  `BoardEvaluator`, itself one: a closed Object may now hold a record that
  holds it, with `field evaluator BoardEvaluator Heuristic` naming what the
  prototype starts holding. Where it stops, it hands its state to the inner
  evaluator and takes it back after, so the next move doesn't copy the board.
  Its search recurses on itself a move less deep. `evaluateMove` (TS
  `evaluateMove`) is defined on `BoardEvaluatorBase`, the record both are
  copies of, so it is compiled for each and calls its `evaluate`; the checker
  now checks a base's method on its copies, not on the base.
  `BestMover` (TS `getBestMove`) holds a `BoardEvaluator`: `getMoveHeuristic`
  is a `Heuristic`, `getMoveMinimax3` a `MiniMax` of depth 3.
- **The game starts** with `GameStatePlaying start`: `startBoard`, black, and
  `updateLegalMoves`.
- **`play` chooses the move in an `ifElse` and makes it once after.** A
  `doMove` in each branch works too now: each of `ifElse`'s blocks starts
  narrowed as before it.
- **The console** announces every move from the move sources' `getMove`. A
  pass shows as one side moving twice; the old "can't move, and passes" line is
  gone.
- **`tests/reversi_game.noreturn`** plays a seeded game between a `BestMover` and
  a `RandomMover`.

Bugs this turned up, fixed: methods on a closed Object without `Nil` were never
generated, and a dispatched message to a method that waits put its resume label
inside a C `switch`. Also fixed: a narrowing ended in one of `ifElse`'s blocks
ended it in the other (`tests/narrowing_branches.noreturn`).

Following `othello.ts`, with its names unless noted. The library does no input
or output; the console front end is `examples/reversi.noreturn`.

### Comments

No file header listing the API, and no usage lines repeating a method's name
and parameters ("`flips flipsToward cells player index direction`: …"): the
code is right there. A comment says what the code doesn't. Fix the stash's
`eouter5`, a find-and-replace accident for `e^5`.

### Types

- `let Player Int`, `let Cell Int`, `let Board Array of Cell`: separate classes
  that say what they mean (needs change 2). `Int` rather than `Byte`: `Byte` is
  unsigned, and a word costs nothing here.
- `Coord`, a record of `x` and `y`, as in `coord.ts`. `Coord fromIndex` and
  `Int fromCoord` are the only conversions between indices and coordinates;
  nothing else computes `dy * 8 + dx`. `Coord` defines `+` and `-` for stepping
  (TS `addCoord`, `subCoord`) and `==` (TS `coordsAreEqual`).
- Coordinates throughout. Indices only where measuring shows they help.
- `offSets`: the eight directions, as `Coord`s.

### Walking the board

- No off-board sentinel: `pieceAt` returning 2 is gone. Leaving the board is a
  check, as TS `stepIsLegal` does.
- `directionFlipsFrom board player position offSet`: the `Coord`s of the
  opponent's pieces a move at position would flip in one direction; empty if
  the row isn't closed. TypeScript repeats this walk in `moveIsLegal` and
  `doMove`; here it is one method.
- `allFlipsFrom board player position`: the same over all eight directions.
- `moveIsLegal board player position`: the square is empty, and `some` offset
  has flips. Stops at the first.
- `legalMovesFor board player` (TS `getLegalMoves`): the `LegalMoves`, an empty
  array if there are none.

### Game state

As in TypeScript:

```
let GameStateBase Record
	field board Board
	field player Player
	field history …            # see doMove
let GameStatePlaying GameStateBase
	field legalMoves LegalMoves
let GameStateGameOver GameStateBase
	field winner Object of Player Nil    # Nil: a draw
let GameState Object of GameStatePlaying GameStateGameOver
```

The state is changed in place, and stays one `GameState` through `play` and
the minimax search, which keeps the logic as clear as in TypeScript. Needs
change 5.

- `updateLegalMoves` (TS `makeGameState`), on `GameState` with a
  `GameStatePlaying` receiver: the player's legal moves; if there are none, the
  opponent's; if they have none either, the state becomes a
  `GameStateGameOver`, with its `winner` set, so callers need no rules to know
  who won. `GameStateGameOver fromGameStatePlaying` may do the conversion.
- `switchPlayer`, likewise: `opponent`, then `updateLegalMoves`. The game
  starts from `startBoard` and player 1 with `updateLegalMoves` alone.
- `doMove position`, likewise: place the piece, flip `allFlipsFrom`, push a
  history entry, `switchPlayer`.
- `undoMove`, on any `GameState`: pop the history entry and restore. An entry
  holds the position, the flipped `Coord`s, the previous player and the
  previous legal moves; keeping the old legal moves costs nothing, since
  `updateLegalMoves` builds a new array. The history lives in the state
  because a method changes only its receiver: `doMove` can't hand back an undo
  record.
- `startBoard`, as in TypeScript.
- `pieceBalance` (TS `getPieceBalance`): `score sum board`, times the player.
- `heuristicScore`, on a `GameStatePlaying`: the board weighted by `weights`
  (kept rather than TS's `heuristicScores`, too close to `heuristicScore`),
  plus the difference in legal moves, `tanh` of it over 20.

### Players

TypeScript has two abstractions, and so does this:

- **Move sources** (TS `GetMoveFunction`): records with a `getMove gameState`
  method, each keeping its own state, such as a `Random`. The move source is
  the receiver, so its state advances; the chosen move is left in its `value`
  field, the conventional name for a receiver's one output (a record or array
  if there are several). Human, random, heuristic, minimax. The human's
  `getMove` just does `call stdin`: waiting is free inside an actor, so
  nothing needs to be async.
- **Board evaluators** (TS `EvaluateBoard`): `heuristicScore`, and a minimax
  record holding a depth and an inner evaluator, the way `miniMax` wraps one.
  `evaluateMove` and `getBestMove` as in TypeScript, using `doMove` and
  `undoMove` on the one state. The committed `moveValue`, which merged
  `evaluateMove` and `miniMax`, is gone.
- `pickMove` and the softmax, `moveTemperature` as in TypeScript.

`gameState play black white` plays the receiver to game over. `black` and
`white` have no declared class, so `play` is compiled per pair of move
sources it is given, and a new move source needs no change to the library.
Black and white may be different classes; whose turn it is picks between
them. A front end that chooses the sides at run time, from the command line,
puts the move sources it offers in a closed Object of its own and passes that
for both; `getMove` dispatches on it (change 5).

### The console front end

`examples/reversi.noreturn` keeps everything that reads or writes:
`parseSquare`, `appendSquare`, `appendSide`, `squareMark` and the board's
format.

- `parseSquare` gives an `Object of Coord Nil`: `Nil` when the text names no
  square, instead of leaving its receiver unchanged.
- `squareMark` asks whether the square is one of the legal moves with `some`
  and `Coord ==`.
- The side choices (black, white, computer) make the closed Object of move
  sources.
