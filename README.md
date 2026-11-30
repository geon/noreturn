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

`items.index` is element `index` of `items`. `items.length` is its length.

## Arrays

An array holds values of one type. `of` fixes the type; otherwise the first element does. `of Object` allows any type:

```
let members Array
members of Address
```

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

A condition is a block. Its receiver is a fresh `UninitializedBool`, which `<`, `>`, `<=`, `>=`, `==` or `!=` turns into a `Bool`, once. `f` is a copy of the frame, taken at every test. `f.items.index` reads `items.index` inside `f`.

## Actors

An address is a plain value you can pass around. An actor is bound to one with an initial state and a handler. The handler's receiver is the actor's state:

```
let counter Address
frame actor counter 0 [ total amount sender | total add amount ]

frame send counter 5        # the sending frame's address goes along as sender
frame receive reply         # suspends this frame until a message arrives
```

`console` is the address of an actor that prints every message it gets:

```
let line Text
line append "total: " append total
frame send console line
```

`network` is the address of the network. Send it `[ port listener ]` to listen on `127.0.0.1:port`. The listener then gets a connection's address when a client connects, each line as `Text` (from the connection), and `nil` when it disconnects. Send a connection `Text` to write to it, or `nil` to close it. See `examples/chat.noreturn`.

## Running

```
python3 noreturnc.py examples/quicksort.noreturn --run
./run_tests.sh
```
