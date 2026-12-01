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
| Int            | 64-bit integer                          | `+ - * / %`, comparisons, conversions      |
| Float          | 64-bit IEEE 754                         | `+ - * /`, comparisons, rounding, `sqrt`   |
| Bool           | true or false                           | `! && \|\|`                                |
| Byte           | an Int from 0 to 255, in one byte       | read as an Int; storing checks the range   |
| Address        | a reference to a mailbox                | `actor`; the target of `frame send`        |
| Array          | elements of one class, growable         | `push pop put swap`, paths, iteration      |
| Record         | named fields, each of one class         | paths                                      |
| Object         | a box: any value, with its class        | `is`; unboxing with `:=`                   |
| Block          | code, and the values it captured        | run by the messages it is passed to        |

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

## Bodies and blocks

Brackets make one of two things, told apart by parameters:

- **A body**, `[ ... ]`, is code that belongs to the frame that made it, like a
  `{ }` in C. Frame messages run it on that frame: `if`, `while`, `for`. It can
  change the frame's variables, and it can't outlive the frame.
- **A block**, `[ a b | ... ]`, is a value. It runs as a frame of its own, and
  captures copies of the variables it uses from where it was made. Its first
  parameter is its receiver.

A block passed directly to a message takes its parameter classes from that
message: `numbers map [ n | n * 2 ]`. Declared classes must agree with it. A
condition is such a block, `[ answer f | ... ]`: its receiver is an unset Bool,
and `f` is the frame that runs it, read-only.

## Frames

A frame is a running method or block: its variables, and `frame`, the receiver
of control flow:

    frame if condition body
    frame ifElse condition body body
    frame while condition body
    frame for name source body          a source is an Array, a String or a Range
    frame stop                          ends the innermost while or for
    frame send address message
    frame receive name                  waits for a message to this frame

## Object

Object is the one place where a class is known only at run time.

- A value stored where an Object goes is boxed, with its class.
- `answer is v Point` tests the box's class, exactly.
- `p := v`, with p a Point, unboxes; the class is checked at run time.
- A message to an Object is looked up in the boxed value's class at run time.
- `Array of Object` holds boxes; any other array holds its elements unboxed.

## Actors

An actor is a value with a block that runs once per message sent to it:
`address actor state [ state message sender | ... ]`. The message is an Object,
and the sender is the Address of the frame that sent it. Every actor runs as a
coroutine with its own stack, so its block, and anything it calls, may
`receive` and wait. Built-in addresses: `console`, `network`, `files`.

## Modules

A file is a module. `import "path" Name other as alias` brings in its top-level
classes and values. Methods and formats belong to classes, so they come along
with the class. A module runs once, before the files that import it.

## Strings

`String` is `Array of Byte`: a copy made in the prelude, with text methods from
the library. A literal is a String holding its UTF-8 bytes.

## Not yet

- **Buffer as the primitive.** A fixed-size C array would be the one heap
  primitive, with Array a library Record of a Buffer and a length. That needs
  paths, iteration and inlining to work on library classes first.
- **Recursive classes.** A class that holds an array of itself needs to be named
  before it is complete.
- **A class parameter bound to a class made inside the generic class** (a Stack
  holding an `Array of Item`) needs class expressions; left out for now.
