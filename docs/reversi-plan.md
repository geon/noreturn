# Plan: reversi, and the language it needs

`examples/lib/reversi.noreturn` follows the original,
`../Othello-in-Typescript/src/othello.ts`: it should read like the
TypeScript, adapted to noreturn's idioms, not translated line by line.
Mutating in place is the idiom; the language has to make that work with the
rest of it, unions included.

What is built is in the spec and the git history; this lists what is left.

## Reversi

### Speed

The board is two bitboards, the player to move's pieces and the opponent's:
legal moves come from shifts and masks over all 64 squares at once, a move's
flips likewise, and undoMove restores the board from the history. Before,
with an array of squares, about 84% of a self-play game's time went to
finding legal moves. A game of a search four moves deep against the plain
heuristic went from 1.84 s to 0.13 s, playing the same moves.

Legal moves are Bits too, listed as `Coord`s only by the move sources, once
a move: the same game six moves deep went from 19.4 s to 15.5 s, and to
4.8 s once methods stopped retaining the globals they read (`weights`,
`shifts`): about 0.16 s a move. Before that, a leaf of the search (making
the move, finding the next legal moves, the heuristic, taking the move back)
took about 620 ns.

### The game's history

`doMove` pushes a history entry on every move of the game, so the game state's
history grows by one a move, and the search copies it, with the board, at the
first move of each `getMove`. The game never takes a move back: clear the
history where `getMove` hands the state to its evaluator, or leave it out of
the game's own moves.

### Players

The move sources in `examples/reversi.noreturn` read oddly and haven't been
looked at closely yet:

- `Computer` only wraps a `BestMover` to print its move; `Human` and `Computer`
  each print their own.
- `play` borrows `black` and `white` and `getMove` changes them, so each side's
  box is copied at its first move, and the caller's movers never see the
  changes. A receiver that owns the game and both players would avoid it.
- `play` is compiled once per pair of classes it is given. Move sources could
  be one closed Object, as `BoardEvaluator` is, with the move given back
  through a `Coord` receiver; but `Human` is the example's, so a union in the
  library can't hold it.

## Language

- **`fold` retains its source.** `frame fold shifts` retained `shifts` on
  every call of `legalMovesBits` and `flipsFrom`, so `Parallel`'s actors all
  counted on the one buffer: a game six moves deep took 15.5 s (146 s of
  CPU). Reversi now steps through the indices, `frame forRange directions`,
  and reads `shifts[direction]`: 0.84 s (5.8 s of CPU), and `MiniMax` 4.5 s.
  The retain keeps the source as it was given while the block may change the
  caller's variable through the frame; a source the block can't reach, such
  as a global, needs none, and the call could tell.
- **Copying String**: "String cannot be copied yet".
- **`while` reads poorly.** `frame while [ more { walking } | more := walking ]`
  restates a Bool the frame already has (`flipsFrom`, `play`).
  Candidates: `frame while walking [ … ]`, reading the receiver's variable
  before each pass (needs compiler support: arguments are copies), or walking
  a ray of `Coord`s declaratively instead of looping.
- **Names: a value that names a variable.** `fold` and the other value loops
  step through their source as it was given, and `for` is gone (`forRange`
  counts, `fold` steps through arrays and generators), so a loop that changes
  what it steps through, pushing while it goes, is a `while` over an index.
  A name, such as `#items`, its own class per name, would let a loop take the
  frame's variable rather than its value: a method is compiled once per name
  it is given, and `state.(name)` is a plain field read, checked at compile
  time:

      frame each #items [ { count items } item | items push 4 ]
      frame while #walking [ { walking current } | … ]

  Read before each pass, so the loop sees changes. This also answers `while`
  above. Like Swift's key paths and TypeScript's `keyof`; in meaning, Algol
  60's call by name, made explicit. Open: the syntax and the loop's name;
  whether a name can be stored in a variable (a union of names would
  dispatch at run time); paths such as `#board.mine`; names on any record,
  not just frames; and the class of `state.(name)` in a prelude method
  (class patterns, below).
- **The built-in `append` formats.** `text append value` writes value by its
  class's format, which the name doesn't say; it may want a rename.
- **`sum` adds onto its receiver** instead of resetting it to `0`, so it works
  for Floats too: it is really "add the sum". A way to name the receiver's
  class's prototype would let it reset itself.
- **Class patterns and method type variables.** `chunk`'s `source Item` works
  only because the receiver is an array of arrays, so `Item` is itself an
  array; the signature doesn't say so. Wanted: receiver `Array of (Array of E)`
  and source `Array of E`. `fold` wants the same: total of some class T, a
  source of some E.
- **Generators redesign.** `yield` only suspends; input and output are fields
  of the generator's own value, by convention. The output field is `value`, so
  `.yielded` becomes `.value`. Separate from reversi.
- **Narrowing ends at a union method.** After a method of the box runs, the box
  is no longer known to hold the member it was narrowed to, since the method
  may replace it; and a union has one method per name, so it can't define one
  per member. Both shaped the evaluators: the search recurses on the `MiniMax`
  record, and `evaluateMove` lives on `BoardEvaluatorBase`.

## Editor

- The VS Code grammar doesn't recognize `[ { a } x |` as a parameter list.
- Coloring called methods, through semantic tokens from the language server,
  since the grammar can't tell a message from a variable.
- Copies the hints don't mark: a literal's (left out: unavoidable), one through
  a generator's frame in `tests/yielding.noreturn`, and `original bump
  original`, a method given its own receiver.
