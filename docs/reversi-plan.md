# Plan: reversi, and the language it needs

`examples/lib/reversi.noreturn` follows the original,
`../Othello-in-Typescript/src/othello.ts`: it should read like the
TypeScript, adapted to noreturn's idioms, not translated line by line.
Mutating in place is the idiom; the language has to make that work with the
rest of it, unions included.

What is built is in the spec and the git history; this lists what is left.

## Reversi

### Speed

A profile of a self-play game four moves deep (`sample`, idle pool threads
left out) puts about 84% of the time in finding legal moves, split evenly
between `updateLegalMoves`, after every move, and the heuristic, which finds
the opponent's. `directionFlipsFrom` alone is 45%, malloc and free 8%, the
heuristic's weighted sum 6%, and `makeMove` and `undoMove` together about 1%.
So making and taking back moves on one state barely beats copying the state
per move (3%): both are small next to finding the moves.

`moveIsLegal` used to call `directionFlipsFrom`, which collects the flips of a
direction into a new `Coords`, to learn only whether the row is closed. It
calls `closesRow` now, the same walk keeping nothing: 37% faster on a
self-play game three moves deep.

What is left is the scan itself: 64 squares, up to 8 directions each, twice
per position at the leaves, for the player's moves and the opponent's, and
the heuristic needs both counts. In order of effort:

1. **Skip squares that can't be legal.** A move must be next to one of the
   opponent's pieces, and most empty squares aren't, early in the game most
   of all. Unmeasured, and maybe small: `closesRow` already stops after one
   step where the neighbour isn't the opponent's, so such a square costs eight
   reads now.
2. **Bitboards.** Each player's pieces as a 64-bit mask, legal moves by shifts
   and masks: the usual fast way for Othello, and a rewrite of the board.

Once finding moves is cheap, making and taking them back starts to matter
again: a board copy is then a much larger part of a move.

Tried or worked out, and not worth it:

- **Counting the opponent's moves instead of listing them**, in the
  heuristic: no difference. One array of about ten moves per position is
  nothing next to the scan that finds them.
- **Legal moves that carry their flips**, so `makeMove` doesn't find them
  again: most moves found are never made (the leaves' lists are only counted),
  about 20 found per move made, and finding every flip of a move walks all
  eight directions where `closesRow` stops at the first. `makeMove`'s own
  `allFlipsFrom` was under 1% of the time before `closesRow`.
- **Board indices instead of `Coord`s**: about 3%.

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

- **Copying String**: "String cannot be copied yet".
- **`while` reads poorly.** `frame while [ more { walking } | more := walking ]`
  restates a Bool the frame already has (`directionFlipsFrom`, `play`).
  Candidates: `frame while walking [ … ]`, reading the receiver's variable
  before each pass (needs compiler support: arguments are copies), or walking
  a ray of `Coord`s declaratively instead of looping.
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
