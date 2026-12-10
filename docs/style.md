# noreturn: code style

How the programs in `examples/`, `tests/`, `std/` and the prelude are written.

## Names

Values have descriptive names: locals, parameters, receivers, block and case
parameters, `for` variables and an actor's state.

    let count 0                       not: let n 0
    Array define each [ items action Block | ... ]      not: [ items f Block ]

- A single letter needs a very good reason: `x`, `y`, `z` for coordinates,
  `u`, `v` for surface coordinates, `z` for the complex number in a formula
  that calls it that, `i`, `j` for a pair of indexes used together. Even most
  indexes are `index`, not `i`.
- A parameter is named for its purpose in the method, not for where the
  caller got it: `pushLittleEndian [ out value Int bytes Int ]`.
- A method changes its parameters directly; they are its own copies. Copy one
  first (`let remaining count`) only if the original is read again afterwards.
- A temporary says what it holds: `dySquared`, not `t`.
- A value that is set before it is read starts as its class:
  `let written Bool writeFile path text`, `let ok Bool`. A literal start,
  `let allCorrect true`, says that start value matters.
- An actor that needs nothing from where it is made starts with
  `run Nil [ _ | ... ]`, and `_` is never read or changed; one that does is
  given it: `run spot [ spot | ... ]`. The actor declares its state with `let`
  at the top of the block.
- A block given a frame destructures the variables it uses, whether the frame
  is its receiver or a parameter: `frame if small [ { count } | count + 1 ]`,
  `frame while [ more { walking } | more := walking ]`, or `{ * }` when it
  uses many.
  One that needs the receiver as a whole names it for whose frame it is:
  `method`, `top` (the file's), `actor` (a run block's), `pass` (a loop's
  block), `branch` (an `if`'s), `format`. A match case destructures the
  matched variable, which is of the case's class there; a block that uses
  nothing of its receiver names it `_`.
- Classes are capitalized, an array class is the plural of its element
  (`let Points Array of Point`), and values are camelCase.

## Comments

Comments explain the program: the algorithm, the invariants, why. They don't
explain the language; that belongs in the README and `docs/spec.md`.

    # Everything before boundary is smaller than the pivot.

A file starts with its name and what it is for. A library file follows that
with short usage lines, one message each, and what it does:

    # math.noreturn: abs, neg, min and max for Ints and Floats.
    #
    #     number abs          number becomes its distance from 0

A method's comment starts with how it is called, with the method's own
parameter names, then what it does:

    # `position indexOf text needle`: where needle first occurs. Unchanged if it doesn't.

## Layout

- One statement per line. `;` only joins short statements in a one-line block.
- Indent with tabs, one per level; the compiler rejects spaces before a
  line's first token. Spaces only align things within a line, such as
  trailing comments. A block that doesn't fit on its line opens with `[` at
  the end of it and closes with `]` on a line of its own.
- A condition is a Bool computed on the line before the statement that uses
  it, named for what it means:

  ```
  frame for items [ method item |
  	let small Bool < item method.limit
  	frame if small [ pass | pass.method.count + 1 ]
  ]
  ```

- Trailing comments in a group of lines line up in one column.
- A chain of messages that doesn't fit continues on indented lines, one
  message each.

## Examples

Each example in `examples/` has a `.expected` file with its output, compared
by `run_tests.sh`. Prefer checking a result in the program (`allCorrect`) to
printing large amounts of output.
