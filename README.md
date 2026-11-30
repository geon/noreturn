# noreturn

An object-oriented language where nothing returns. Methods mutate their receiver; arguments are immutable.

## Statements

```
receiver message arg arg message arg
```

Messages chain implicitly. Indented lines continue the chain:

```
console
    print "hello"
    newline
```

Arguments are literals (`42`, `"text"`, `true`), names, or blocks `[ ... ]`. Use `;` to put several statements on one line.

## Locals and results

`let` binds a local to a copy of a value. Since there are no return values, you compute a result by mutating a receiver:

```
let n 0
n lengthOf xs sub 1      # n = length - 1
```

## Control flow

There is none built in. A Bool `select`s a block and becomes it, then the frame `run`s it:

```
let cond x
cond lessThan 10 select [ x add 1 ] [ x sub 1 ]
run cond
```

A block that ends with `run` on itself is a loop.

## Methods

```
method Array sum total      # receiver type, name, parameters
    ...                     # may mutate only self and its own locals
```

## Builtins

| Type | Messages |
|---|---|
| Any | `become x` |
| Int | `add` `sub` `mul` `div` `mod` · `lessThan` `greaterThan` `lessOrEqual` `greaterOrEqual` `equals` (Int becomes Bool) · `at array i` `lengthOf array` |
| Bool | `not` `and` `or` `select a b` |
| Array | `push v` `put i v` `swap i j` |
| Console | `print v` `newline` |

## Running

```
python3 noreturnc.py examples/quicksort.noreturn --run
```
