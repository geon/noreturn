# noreturn: the language

The definitions the compiler is built to. `static-types-plan.md` says how the
current compiler gets here; this file says what it gets to.

## Values

Everything is a value. Storing a value copies it: `let`, a field, an array
element, a message to an actor. A message changes only its receiver. An
argument is a copy too: a method may change its own parameters, which affects
only its copy.

Copies are cheap. Arguments are borrowed, and copied only if the method changes
them; heap data (arrays, boxes) is shared until one copy is changed.

## Primitives

A primitive is a representation the compiler knows: a C layout and the
operations on it, the built-in messages.

| Primitive      | Layout                                  | Built-in messages                          |
|----------------|-----------------------------------------|--------------------------------------------|
| Int            | 64-bit integer                          | `+ - * / %`, conversions                   |
| Float          | 64-bit IEEE 754                         | `+ - * /`, rounding, `sqrt`, conversions   |
| Bool           | true or false                           | `! && \|\|`, and the comparisons below     |
| Byte           | an Int from 0 to 255, in one byte       | read as an Int; storing checks the range   |
| Address        | a reference to a mailbox                | `actor`                                    |
| Array          | elements of one class, growable         | `push pop put swap`, paths, iteration      |
| Record         | named fields, each of one class         | paths                                      |
| Object         | a box: any value, with its class        | unboxing with `:=`                         |
| Block          | code, and copies of the values it uses  | run by the messages it is passed to        |

A comparison is a message to a Bool, which becomes its result:

    small < count 10            small becomes count < 10
    same == a b                 a and b of the same class
    isPoint is v Point          v's class is exactly Point

Every value is of exactly one class, and every class is made from one primitive.

## Classes

A class is a primitive plus:

- a name,
- a prototype: its default value, copied when the class is used as a value,
- methods,
- a format: how `append` writes its values,
- parameters: classes left open, which copies bind with `of`.

The built-in classes are the primitives themselves. A program makes classes
only by copying one at the top level:

    let Point Record                  a copy of Record...
        field x Int                   ...with fields
        field y Int
    let Points Array of Point         a copy of Array, binding its parameter
    let Point3 Point field z Int      a copy of Point, with one more field

A copy keeps its parent's primitive, fields, prototype, methods and format, and
may add methods, a format, fields (a Record) and bindings (`of`). A copy is a
class of its own: its values never go where its parent's are expected. To
convert between two classes, copy the parts: `mine collect theirs [ m x | m := x ]`.

A class without a prototype is abstract and can't be used as a value: Record
and Array themselves, a class with an unbound parameter, a Record with a field
of an abstract class.

### Parameters

A class declares its parameters with `param`, and `of` binds them, in order.
Array has one, `Item`. A parameter can be used as a class in the fields and
method parameters of the class and its copies.

    let Pair Record
        param First
        param Second
        field first First
        field second Second
    let Entry Pair of String Int

    Array define pushTwice [ items a Item b Item | items push a push b ]

## Messages and methods

A message is a name and arguments, sent to a receiver. It is either one of the
primitive's built-in messages or a method of the receiver's class.

A method is a block defined on a class:

    Point define translate [ p dx Int dy Int | p.x + dx; p.y + dy ]

- Its first parameter is the receiver, of the class it is defined on; every
  other parameter declares its class.
- A call must pass exactly those classes.
- Copies of the class have the method too. It is compiled once per class it is
  used on, so each copy gets code for its own layout.
- Which method runs is decided when compiling, from the receiver's class. Only
  a message to an Object is decided at run time.

## Control flow

Control flow is statements, not messages:

    if found [ ... ]
    ifElse ok [ ... ] [ ... ]
    unless done [ ... ]
    loop [ ... ]                     runs its body until a stop
    stop                             ends the innermost loop or for
    for n numbers [ ... ]            n is set to each element in turn
    send address message
    receive reply                    waits for a message to this frame
    spawn value [ v | ... ]          runs the block once, in an actor of its own
    endActor                         in an actor's handler: the actor ends, at once

A condition is a Bool variable, set by comparisons beforehand:

    let more false
    loop [
        more < i 10
        unless more [ stop ]
        ...
    ]

The source of `for` is an Array, a String or a Range.

## Bodies and blocks

Brackets make one of two things, told apart by parameters:

- **A body**, `[ ... ]`, is statements of the scope it is written in, like
  `{ }` in C. It is the argument of a control flow statement and nothing else.
  Its names are the variables of that scope, and a `let` in it declares one.
- **A block**, `[ a b | ... ]`, is a value: a scope of its own, like a C
  function. It sees its parameters, and copies of the values it uses from
  where it was made, taken when it is made. Its first parameter is its
  receiver.

A block passed directly to a message takes its parameter classes from that
message: `numbers map [ n | n * 2 ]`. Declared classes must agree with it.

A frame is a running method or block: its variables, and the place `receive`
waits on.

## Object

Object is the one place where a class is known only at run time.

- A value stored where an Object goes is boxed, with its class.
- `isPoint is v Point` tests the box's class, exactly.
- `p := v`, with p a Point, unboxes; the class is checked at run time.
- A message to an Object is looked up in the boxed value's class at run time.
- `Array of Object` holds boxes; any other array holds its elements unboxed.

## Actors

An actor is a value with a block that runs once per message sent to it:
`address actor state [ state message sender | ... ]`. The message is an Object,
and the sender is the Address of the frame that sent it. Every actor runs as a
coroutine with its own stack, so its block, and anything it calls, may
`receive` and wait. The one built-in address is `console`; the network is a
library of actors.

`endActor`, written in a handler's own body, ends the actor at once: the
handler returns, the messages still queued for it are dropped, and its
address reaches nothing from then on. Not in a method or a block with
parameters; nothing may follow it in its body. An actor that never runs it
lives as long as the program.

`spawn value [ v | ... ]` runs the block once in a new actor, with a copy of
value as its receiver; the actor ends when the block returns, or at an
`endActor` in it. Its address is never given out.

Actors run on one thread. Spreading them over a pool of threads would keep these
semantics, since messages are copies, but adds nothing to the language.

## Modules

A file is a module. `import "path" Name other as alias` brings in its top-level
classes and values. Methods and formats belong to classes, so they come along
with the class. A module runs once, before the files that import it.

The prelude and the standard library may write C in place: C text between
backticks is a statement, where `$name` stands for a variable. Programs can't.

## Strings

`String` is `Array of Byte`: a copy made in the prelude, with text methods from
the library. A literal is a String holding its UTF-8 bytes.

## Not yet

- **Control flow as messages.** The goal is control flow written as ordinary
  message sends, without a frame object. The obstacle: a body must change the
  variables of the scope it is written in, and under value semantics a value
  passed to a message can't reach back into its sender's scope.
- **Buffer as the primitive.** A fixed-size C array would be the one heap
  primitive, with Array a library Record of a Buffer and a length. That needs
  paths, iteration and inlining to work on library classes first.
- **Recursive classes.** A class that holds an array of itself needs to be named
  before it is complete.
- **A class parameter bound to a class made inside the generic class** (a Stack
  holding an `Array of Item`) needs class expressions; left out for now.
