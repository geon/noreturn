# noreturn

An object-oriented language where nothing returns. A message mutates its receiver; arguments are immutable copies.

## Statements

```
receiver message arg arg message arg
```

Messages chain. Indented lines continue the chain:

```
numbers
    push 1
    push 2
```

`let` binds a local, and the chain continues on it:

```
let last numbers.length sub 1
```

## Paths

`items.index` is element `index` of `items`. `items.length` is its length. `p.x` is field `x` of the record `p`. Paths go as deep as the values do: `ps.i.x`.

A path can be a receiver. The message changes what is inside the local, and nothing else:

```
ps.0.x add 1        # x of the first Point in ps
ps.i translate 1 2
```

Every value behaves as a copy, so this changes `ps` and no other copy of it. It happens in place: a container is copied only if something else holds it too.

## Types

A value never changes its class. The first `let` fixes a local's class, and `:=` replaces a value with another of the same class:

```
let count 0
count := 5
flags.index := false
```

Capitalized names are classes. A program makes its own at the top level, by copying `Array` and giving it an element class:

```
let IntArray Array of Int
let numbers IntArray       # a class used as a value is a copy of its prototype
```

`IntArray` inherits everything defined on `Array`.

Copying `Object` makes a class of records. `field` gives it fields, each with a class, where the class is created:

```
let Point Object
    field x Int
    field y Int

let Point3 Point field z Int      # x and y, then z

let Points Array of Point

let Line Object
    field start Point
    field end Point
```

A new record holds each field's prototype: `let p Point` is `{x: 0, y: 0}`. A record is a value like any other: `let q p` is a copy, and `==` compares the fields. A record class can't hold one of its own: its prototype would never end. See `examples/records.noreturn`.

Every class holds a prototype: `0` for `Int`, `false` for `Bool`, empty for `Text`, and `of` gives an array class an empty array. A class without one is abstract and can't be used as a value. `Object` and `Array` are abstract; an array of anything is `Array of Object`. So is a record with a field of an abstract class. `Address`'s prototype is nowhere; `actor` binds an address to an actor.

The compiler checks classes before the program runs. A method is checked once per receiver class, and every call must pass the same argument classes. `Object` is the exception: messages, received values and the elements of an `Array of Object` are `Object`s, which the runtime checks instead.

Where the classes are proven, the compiler emits plain C: Int and Bool arithmetic and comparisons, direct access to typed arrays, and ordinary C loops for `frame while` with a block written in place.

## Blocks and methods

`[ ... ]` is a block. With parameters, the first one is the receiver, the only thing it may mutate:

```
Array define quicksort [ items first last |
    ...
]

numbers filter [ n | n lessThan limit ]
```

Blocks capture outer variables by value.

## Control flow

`frame` is the current frame. It runs blocks on itself:

```
frame if [ answer f | answer < f.index f.last ] [ ... ]
frame ifElse condition [ ... ] [ ... ]
frame while [ answer f | answer < f.index f.items.length ] [ ... ]
```

A condition is a block. Its receiver is an unset `Bool`, which `<`, `>`, `<=`, `>=`, `==`, `!=` or `is` sets, once. `f` is a copy of the frame, taken at every test. `f.items.index` reads `items.index` inside `f`. `==` and `!=` compare what two values of the same class hold: records, arrays and texts element by element.

## Actors

An address is a plain value you can pass around. A new one is nowhere. `actor` makes its receiver the address of a new actor, with an initial state and a handler. The handler's receiver is the actor's state:

```
let counter Address
counter actor 0 [ total amount sender | total add amount ]

frame send counter 5        # the sending frame's address goes along as sender
frame receive reply         # suspends this frame until a message arrives
```

Every actor runs as a coroutine with its own stack, so a handler may `receive` too. A waiting frame doesn't hold up anyone else: frames resume in whatever order their messages arrive, and a busy actor gets one message per turn. See `examples/tasks.noreturn`.

`console` is the address of an actor that prints every message it gets:

```
let line Text
line append "total: " append total
frame send console line
```

`network` is the address of the network. Send it `[ port listener ]` to listen on `127.0.0.1:port`. The listener then gets a connection's address when a client connects, each line as `Text` (from the connection), and `nil` when it disconnects. Send a connection `Text` to write to it, or `nil` to close it. Send a connection its own address to attach it: from then on its lines and its `nil` go to the sending frame, which can `receive` them one by one. That way each client can get a session of its own, written as straight-line code. See `examples/chat.noreturn`.

## Running

```
python3 noreturnc.py examples/quicksort.noreturn --run
./run_tests.sh
```
