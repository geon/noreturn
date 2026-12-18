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

An array literal `[a, b]` or a record literal `{x: a, y: b}` is an argument of
:=, of an array's push, or of a parameter declared with a class: it is a value
of that class, the receiver's for :=, the element class for push. Its elements
and field values are numbers, Strings, names, paths and literals; fields left
out keep the prototype's values. Into a closed Object, a record literal is the
one record class of it with all its fields. The checker makes a literal a
hidden variable, filled in by statements before the one it is in, and let go of
after it.

## Primitives

A primitive is a representation the compiler knows: a C layout and the
operations on it, the built-in messages.

| Primitive      | Layout                                  | Built-in messages                          |
|----------------|-----------------------------------------|--------------------------------------------|
| Int            | 64-bit integer, wrapping on overflow    | `+ - * / %`, conversions                   |
| Float          | 64-bit IEEE 754                         | `+ - * /`, rounding, `sqrt`, conversions   |
| Bool           | true or false                           | `! && \|\|`, and the comparisons below     |
| Byte           | 0 to 255, in one byte, wrapping         | `+ - * / %`, `fromInt`, `fromFloat`        |
| Address        | a reference to a mailbox                | `actor`                                    |
| Generator      | a block run part way, stopped at a yield | `run`, `step`, `.yielded`, `.done`, `fold` |
| Array          | elements of one class, growable         | `push pop put swap concat clear`, paths, iteration |
| Record         | named fields, each of one class         | paths                                      |
| Object         | a box: any value, with its class        | `match`                                    |
| Block          | code: a function of its parameters      | `do`; passed to methods, never stored      |

A comparison is a message to a Bool, which becomes its result:

    small < count 10            small becomes count < 10
    same == first second        first and second of the same class
    isPoint is value Point      value's class is exactly Point

`ok && valid` reads valid only if ok is true, and `ok || valid` only if ok is
false, so `fits && board.free[index]` doesn't read the array when fits is false.

A path reads or changes what is inside a value: `point.x` is a field,
`cells[index]` an element, `cells.length` the length. An index is an Int
literal, a variable or a path, and may be a copy of Int: `cells[3]`,
`cells[order[0]]`, `board.cells[move.square]`. `cells.3` and `cells.index` are
errors: a step after a dot is always a name.

Every value is of exactly one class, and every class is made from one primitive.

A Byte goes wherever an Int is wanted, and into a box as an Int: nothing is
lost. An Int goes where a Byte is wanted only through `fromInt`, which keeps
its low 8 bits, or as a literal from 0 to 255. Int and Float never mix:
`fromInt` and `fromFloat` convert.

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
    let Range Record                  (the prelude's) a field may start at a
        field step Int 1              number or a Bool other than 0 or false
    let Received Record               (the prelude's) an Object field may
        field message Object nil      start as nil, so the record has a prototype
    let Deeper Record                 a closed Object field may start holding
        field inner Tree Leaf         one of its classes' prototypes, so a
    let Tree Object of Leaf Deeper    record may hold the Object holding it
    let Player Int                    a copy of Int: a number that says what it is

A copy keeps its parent's primitive, fields, prototype, methods and format, and
may add methods, a format, fields (a Record) and bindings (`of`). A copy is a
class of its own: its values never go where its parent's are expected. To
convert between two classes, copy the parts: `mine map theirs [ item element | item := element ]`.

Copies of Int, Float, Byte and Bool are the exception, since a number has no
parts to copy:

- A copy and its primitive go into each other (`:=`, arguments, fields), and
  a literal goes into any copy of its primitive. Two copies don't mix:
  `cell := player` is an error; `cell fromInt player` converts, as do
  `fromFloat`, `fromByte` and `fromBool`, each between copies of its primitive.
- The built-in operators read any copy of their primitive, and the receiver
  keeps its class: with `worth` an Int, `worth * cell * player` is an Int.
  `==` and the comparisons compare any two copies of one primitive.
- A copy keeps its primitive's methods and format. In C it is the primitive
  itself; in a box it is its own class, so `match` tells a Player from an Int.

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

    Array define pushTwice [ items first Item second Item | items push first push second ]

## Messages and methods

A message is a name and arguments, sent to a receiver. It is either one of the
primitive's built-in messages or a method of the receiver's class.

A method is a block defined on a class:

    Point define translate [ point dx Int dy Int | point.x + dx; point.y + dy ]

- Its first parameter is the receiver, of the class it is defined on; every
  other parameter declares its class.
- A call must pass exactly those classes.
- Copies of the class have the method too. It is compiled once per class it is
  used on, so each copy gets code for its own layout. So a base class's method
  may send what only its copies understand, if only copies are sent it. One
  no call reaches is still checked: on each copy of its class, or on the class
  itself if it has none. A closed Object of the copies runs it too, as any
  method they all have (tests/base_methods).
- Which method runs is decided when compiling, from the receiver's class.
- So is how many arguments a message takes: the receiver class's method's
  parameters after the receiver, or the built-in message's. Two classes may
  give one name different numbers (`Complex set re im`, `Srgb set r g b`).
  A method checked for several classes must read the same way for each.
- An operator is a message like any other, spelled with symbols. A class may
  define one as a method, with the operator's arity, unless the class has it
  built in: `+ - * /` (Int, Float, Byte), `%` (Int, Byte), and `! && ||` and
  the comparisons (Bool). `std/complex` defines `+ - * /`. `:=` is reserved:
  it replaces a value of any class the same way.
- A statement sends its messages to the receiver one after another, each to
  what the one before left: `points push first push second`. So past the first
  message, an argument may not read the receiver or anything inside it: an
  earlier message has changed it. `state := Over fromPlaying state` would give
  `fromPlaying` the new prototype, not the old state; it is a compile error.
  Keep the old value with `let` first. The first message may read its
  receiver: `number.negative != number.negative other.negative`, and even
  `whole slice whole 1 4`, where the method gets the argument as it was.

## Frames and blocks

A block, `[ receiver parameter ... | ... ]`, is code with parameters. It sees
its parameters, its own `let`s and the top-level values of its file that
never change, and nothing else: not the variables of the code around it. Its first parameter
is its receiver, the one value it may change. Every pair of brackets is a
block: there are no bodies, and a block without parameters is an error.

A frame holds one running method's, block's or file's variables: its
parameters, its `let`s, and what `receive` and `call` bind. `frame`
is the current one. A frame is a value whose fields are its variables, so a
block that is given a frame as its receiver changes that frame's variables:

    Int define countSmall [ count numbers Ints limit Int |
        frame fold numbers [ method number |
            let small Bool < number method.limit
            frame if small [ pass | pass.method.count + 1 ]
        ]
    ]

Inside the `fold` block, `frame` is that block's own frame: `method`,
`number` and `small`. The `if` block reaches the method's variables through
it, `pass.method.count`. A frame is never copied: it goes where a receiver
goes, or as an argument that is only read, but not both in one message.
`let saved frame` and `let other pass.method` are errors, and a path through
a frame reads or changes the variable it ends at.

A block may destructure its receiver instead of naming it: `{ a b }` in the
receiver's place names the receiver's variables (a frame's) or fields (a
record's) the block uses, and `{ * }` names all of them. Each name stands for
the receiver's own variable, as a path through the hidden receiver would, so
changing it changes the receiver. A frame's destructured names are its
variables too, for a block nested in it, so nesting doesn't build chains:

    Int define countSmall [ count numbers Ints limit Int |
        frame fold numbers [ { count limit } number |
            let small Bool < number limit
            frame if small [ { count } | count + 1 ]
        ]
    ]

Any other parameter can be destructured the same way, such as a frame given
to the block as an argument: `while` gives its condition block the frame after
its answer, and so does `some`:

    frame while [ more { walking } | more := walking ] [ { walking } | ... ]
    legal some frame offSets [ answer { board player } offSet | ... ]

A parameter is named or destructured, not both. A name destructured from two
parameters, or also a parameter, or declared by a `let` in the block, is an
error. A destructured name hides a top-level value of the same name.

A block passed directly to a message takes its parameter classes from that
message: `doubles map numbers [ double number | double := number * 2 ]`.
Declared classes must agree with it.

A method takes a block with a parameter declared `Block`, and runs it with
`do`: `item do action first second` runs action on item, with first and
second, everything after action in the statement. The block's parameter
classes are those of item, first and second. A method is compiled once per
block it is given, and `do` is a direct C call. A block goes down only: to
`do`, to a `Block` parameter and to `run`, and is reached through a frame by
the blocks inside the method it was given to. It is never stored in a variable,
a field, an array or a box, and never sent, so it can't outlive the call it
was given to. A block run with two sets of classes in one place isn't
supported yet.

## Control flow

Control flow is messages, defined in the prelude, each running blocks on its
receiver:

    frame if found [ pass | ... ]                runs the block if found is true
    frame unless done [ pass | ... ]             if done is false
    frame ifElse ok [ pass | ... ] [ pass | ... ]
    frame while [ more pass | ... ] [ pass | ... ]
                                                 before each pass, the first block sets more,
                                                 a Bool that starts false; the second runs
                                                 while it is true
    frame forRange rows [ pass y | ... ]         the block once per Int of the Range, in order
    frame fold numbers [ pass number | ... ]     the block once per element, in order
    frame loop [ pass | ... ]                    the block again and again, for good

Their receiver is often `frame`, but any value will do: `count if found [
count | count + 1 ]`. A condition is a Bool, set beforehand:
`let small Bool < number limit`. `forRange` takes a Range. `fold` takes an
Array, a String, a Range or a generator, as a value: it steps through it as it
was given, whatever the block changes.

`match` takes an Object or a closed Object, a variable or a path, and runs the
first case naming its class exactly, on its receiver:

    frame match shape
        Circle [ { shape } | ... ]               shape is a Circle here
        Nil [ _ | ... ]
        else [ _ | ... ]                         any other class

A closed Object's cases cover every class it holds, unless an `else` takes
the rest; an Object can be any class, so its match needs an `else`. A case
for a class the value can't hold, a repeated case and an `else` that never
runs are compile errors. A case's block takes the frame only.

In a case, the matched path is of the case's class, wherever the case's
blocks reach it: it reads as that class, takes that class's messages, and
changes in place, in the box. A box another variable shares is copied first.
The narrowing ends at the path's first `:=`, which may put any member there.
In a loop inside the case, a read of the path as the case's class followed by
its `:=` is a compile error: the next time round, the read would see what
`:=` put there.

Messages between actors are statements:

    send address message
    receive reply                    waits for a message to this actor
    receive reply sender             and binds the Address to reply to
    call address message answer      sends from a reply address of its own, and waits
                                     for the first message to it: the answer

There is no `stop`: a loop that can end early is a `while` whose first block
reads a variable the second one sets.

The prelude writes the control flow messages with primitives only it can use,
as it writes others in C: `if`, `ifElse`, `unless`, `loop`, `stop` and `for`
statements, whose bodies are statements of the method around them.

A method parameter without a class is typed by use, like a block's: the
method is compiled once per class it is given. A class that lacks what the
method sends it fails in the method's body; the error says so there, then
lists the calls that gave it that class, innermost first:

    line 9: Plain does not understand 'evaluate'
      in Mover getMove, given evaluator Plain, called at line 15
      in Int play, given evaluator Plain, called at line 22

An error in a block a call gives the method is the block's own, and has no
such list. In a method's body, a class
parameter of its receiver's class means its binding. With these, `each`,
`fastMap`, `map`, `filter`, `fold` and `find` are prelude methods; `fold` and
`find` are defined on `Object`, which every class inherits from, so every
class understands them.

Methods and blocks have variables but no address: they run as part of the
actor that calls them (the main program counts as an actor). A send in a
method carries the actor's address, and a receive in a method reads the
actor's mailbox.

`call` doesn't use the actor's address: it makes a reply address for the
call, sends the
message from it, waits for the first message to it, and frees it, so a
second reply reaches nothing. The answer goes into its variable, checked
against the variable's class as it arrives; a new variable is an Object,
since an address says what it takes, not what it answers. If the address
reaches nothing, or stops reaching anything before it answers (the actor
ends), the answer is nil. A call to stdout or stderr stops the program: they
never answer.

## Object

Object is the one place where a class is known only at run time. A box is
opaque: it is used only as a whole.

- A value stored where an Object goes is boxed, with its class.
- A box can be stored, sent, received, appended (by the format of the class it
  holds) and compared with `==` and `!=`.
- `isPoint is value Point` tests the box's class, exactly.
- In a `match` case, the matched path is the class its box holds. That is the
  only way to the value: elsewhere, a message to a box, a path through one
  (`value.x`), or a box where a class is wanted is a compile error.
- `Array of Object` holds boxes; any other array holds its elements unboxed.
- A box changes class only by being replaced. A match case changes the value
  inside it in place, copying the box first if it is shared. `:=` keeps an Object's class, except where it
  still holds nil: a field that starts as nil takes any class, as `let` does.

### Closed Objects

`let Shape Object of Circle Square Nil` is an Object that holds only those
classes. The list is a set: it is sorted, a nested closed Object adds its own
members, a repeat counts once, and a list naming `Object` is plain Object. Two
lists with the same members are the same class, whatever their names; it
reads as `Object of Circle Nil Square`.

- Its values are boxes, like Object's. Storing a member boxes it; storing any
  other class is a compile error.
- `:=` takes any member, changing the box's class.
- A closed Object goes where a wider one goes as it is: one that holds all
  its members. Nothing else goes into it, except a message that `receive` or
  `call` puts into a variable of its class: that is checked as it comes in.
- It is abstract unless `Nil` is a member; then its prototype is nil. An
  abstract one starts as a value: `let state State := playing`. A field of
  one may name the member it starts holding, `field inner Tree Leaf`: the
  record's prototype holds a box of Leaf's. That member may not be the record
  itself, or hold it again by its own defaults. This is how a record holds a
  closed Object it is a member of, as a search holds the evaluator it
  searches with: tests/recursive_union.
- It has no fields or format of its own. It has methods of its own, whose
  receiver is the box: they may replace it with any of its classes.
- A method's receiver may be declared narrower, as one of the classes:
  `State define move [ state Playing | ... ]`. The body starts with the
  receiver narrowed, as in a match case, and may still replace it. It is
  called only where the receiver is narrowed to that class: in its match
  case, or in another method that takes it so.
- Sent to a narrowed path, a message its class doesn't understand goes to the
  union's method of that name. That ends the narrowing, as `:=` does: the
  method may have replaced the value.
- What every class has is reached on the union, with no match: a field every
  class has, of one class (`state.player`, from a parent they share), read and
  changed in the box; and a method every class has, taking as many arguments:
  the compiled code matches the box's class and sends it to the value. A
  union with Nil shares no field and no method: Nil has none.
- A union's method may not have the name of one of its classes' methods: which
  runs would be in doubt. It is a compile error at the union's `define`.
- `let state State := playing` starts a closed Object as the value given, so
  one without Nil, which has no prototype, can be a variable.

## Generators

A generator is a block run part way, stopped at a `yield`: a value, like any
other. `Generator of Y` yields values of class Y and is stepped with nothing;
`Generator of Y A` is answered with values of class A.

    let Numbers Generator of Int
    let fibs Numbers run 0 [ number limit Int | ... yield number ... ] 100

- `run` makes the receiver a new generator, which runs the block on a copy
  of the value, with the arguments after the block, up to its first yield.
  A block sees nothing around it, so they are what it needs.
- `yield message` hands message to whoever steps the generator, and waits;
  `yield message answer` binds the answer it is stepped with. A yield goes
  in a generator's block, the blocks written in it, and the methods they
  call: a method that yields yields to its caller's generator, and is
  compiled once per generator class it yields to. Calling one where no
  generator runs it is a compile error.
- `gen step`, or `gen step answer`, runs it to its next yield or to the end
  of its block. `gen.yielded` is what it last yielded (its class's prototype
  before any), and `gen.done` is true once the block has ended. Stepping one
  that has ended stops the program.
- `frame fold gen [ pass value | ... ]` steps a copy once per value it yields,
  for a generator stepped with nothing; gen stays as it was.
- A copy goes on from where it was, independently: `let saved gen`, then
  stepping either leaves the other as it was. Copies share it until one is
  stepped, which copies it first.
- A yield of a class the generator's class doesn't name passes out: whoever
  steps the generator (`run`, `step` or a `fold` over it) yields it in turn, to the
  generator running that code, and steps it again with the answer that comes
  back. It goes out to the nearest generator whose class names its class,
  whose driver answers it. The yield says what the answer is: in
  `yield message answer`, answer must already have a class (`let reply 0`),
  and the class that names it must be answered with that class. A yield
  without an answer may pass to one answered with anything. Stepping one
  that can pass something no generator around names is a compile error, as
  is one generator class passing the same class with two answer classes.
- A generator class's prototype has ended. Plain `Generator` is abstract.
- `receive` and `call` are yields too, of the prelude's `Wait`, answered with
  what was `Received`. In a generator they pass out, through whoever steps
  it, to the actor, unless a generator class on the way names `Wait` (an
  Object doesn't: only `Wait`, or a closed Object listing it); its driver
  then answers them itself, as a test double: tests/actors_on_generators
  runs std/http's `readFrom` on lines from an array. `send` is a yield of a
  Wait as well, answered at once: in a generator it goes to whoever steps
  it, and a driver naming Wait gets it instead of the mailbox. In an
  actor's own code it is sent at once.

## Actors

`address run value [ state | ... ]` makes address a new actor, which runs the
block once, on a copy of value, on one of the pool's threads. The block runs
as a generator, the actor's program, and `receive` and `call` are yields
of what it waits for, which the prelude's `Actor turn` answers from the
mailboxes. The main program is an actor too. An actor has no stack of its
own: code that can wait (a `receive`, a `call`, or a method or block that
reaches one) keeps its variables in frames on the heap, so a waiting actor
costs a few hundred bytes. Only actors have mailboxes: the address is the actor's, every
`send` in the block, and in the methods it calls, carries it as the sender,
and every `receive` there reads its mailbox. An actor that serves many
messages loops around `receive`. Messages are Objects. The actor ends when
the block returns: the messages still queued for it are dropped, and its
address reaches nothing from then on. An actor that takes a message lets
the others have a turn first. `sender` is where to reply: the sending
actor, or a call's reply address. No address is built in: stdout, stderr and the network are libraries
(`import "stdio" stdout stderr`).

`let Room Address of M` makes an address class that takes only M: `send`
to one checks the message fits M, and run's block receives M (a new
variable that `receive` binds has class M; elsewhere, Object). Where an
Address of M is wanted, one of N goes if N takes all M can be (N is M, a
closed Object with M's classes, or Object): a plain Address takes Object, so
it goes anywhere, and nothing else goes where a plain Address is wanted.
`==` compares any two addresses. At run time an address is an Address
whatever it takes, so `sender`, and an address that went through an Object,
are checked only where they are received.

Actors run on a pool of threads, one per processor (`NR_THREADS` chooses),
side by side and beside the main program. Since messages are copies and
actors share no values, nothing an actor holds changes while it runs.
Messages from one sender to one address arrive in the order they were sent;
between senders there is no order. A system call that blocks, such as
reading a file, holds up only its actor: the library marks it, and while it
lasts a spare thread runs the other actors.

## Modules

A top-level value is either a constant or the main program's own. One that
methods, formats, blocks or other files read must not change after its `let`;
it is a compile error. Every actor then reads the one value, without a copy.
One that changes after its `let` is seen only by its file's top level;
code that needs it gets it as an argument or through the frame. A method
that changes a top-level value changes a copy of its own. A file is a module. `import "path" Name other as alias` brings in its top-level
classes and values. Methods and formats belong to classes, so they come along
with the class. A module runs once, before the files that import it.

The prelude and the standard library may write C in place: C text between
backticks is a statement, where `$name` stands for a variable. Programs can't.

## Strings

`String` is `Array of Byte`: a copy made in the prelude, with text methods from
the library. A literal is a String holding its UTF-8 bytes.

## Not yet

- **Buffer as the primitive.** A fixed-size C array would be the one heap
  primitive, with Array a library Record of a Buffer and a length. That needs
  paths, iteration and inlining to work on library classes first.
- **Recursive classes.** A class that holds an array of itself needs to be named
  before it is complete. A closed Object holding a record that holds it works
  already, with a field that names the member it starts holding.
- **A class parameter bound to a class made inside the generic class** (a Stack
  holding an `Array of Item`) needs class expressions; left out for now.
