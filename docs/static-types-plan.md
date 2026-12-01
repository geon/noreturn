# Plan: static classes, plain C

The language this leads to is defined in `spec.md`.

## Goal

A language small enough that checking is a single pass with no inference, where
every class has one C representation and `Array of X` compiles to a plain C
array of X. Dynamic behaviour exists exactly where a program writes `Object`.

## The language after the change

### Classes and their C types

| Class                | C representation                                               |
|----------------------|----------------------------------------------------------------|
| Int, Float           | `int64_t`, `double`                                            |
| Bool, Byte           | `uint8_t`                                                      |
| Address              | `int64_t` (slot and generation, as now)                        |
| a record             | a C struct, stored inline: in locals, fields and arrays        |
| `Array of X`         | a refcounted `{ rc, len, cap, X *data }`, X stored inline      |
| String               | `Array of Byte`, defined in the prelude                        |
| Object               | a refcounted box: the value's class and the value              |
| a block with params  | a C function and a struct of the values it captured            |

### Passing and storing

- A receiver is passed by pointer and changed in place.
- Arguments are passed by read-only pointer (scalars by value). The method
  borrows them: no copy, no refcount traffic. Safe because arguments are
  immutable and the caller is suspended for the duration of the call.
- A value is copied when it is stored: `let`, a field, an array, an actor
  message. For a record that is a struct copy; for an array, String or box it
  shares the data and bumps its count.
- Changing shared heap data copies it first (copy-on-write, as now).
- Records that contain heap data get generated copy and drop functions.

### Declared parameter classes

Methods and blocks declare their parameters' classes; the receiver's class is
the class the method is defined on.

    Point define translate [ p dx Int dy Int | ... ]

A block written where a message expects one (`map`, `collect`, `if`, a
condition) gets its parameter classes from that message, so its classes can
be left out. That is checking against a known signature, not inference.

### Copying classes, and generics

`let Point3 Point field z Int` copies Point: its fields, methods and format.
A Point3 is not a Point: there is no substitution. Methods are compiled once
per class they are used with.

A class can name a parameter class, bound by copies with `of`. Array is the
built-in instance of this.

    let Pair Record
        param First
        param Second
        field first First
        field second Second
    let Entry Pair of String Int

A class declares its own parameters, and `of` binds them in order; Array's one
parameter is `Item`. A class with an unbound parameter is abstract. Its methods
are checked and compiled per binding. There are no class expressions: a field's
class is a name.

### Object

- Storing a value where an Object goes boxes it, keeping its class.
- `answer is v Point` tests a box's class (exactly: a Point3 is not a Point).
- `p := v` unboxes into a typed variable, checked at run time.
- Sending a message to an Object dispatches at run time. The compiler knows
  every class that is ever boxed, and compiles their methods and formats for
  dynamic dispatch.
- Actor messages are Objects, so actors can still accept several classes.

### Control flow

Control flow is statements (`if`, `ifElse`, `unless`, `loop`, `stop`, `for`,
`send`, `receive`), and a condition is a Bool variable set by comparisons. The
frame as a receiver, conditions as blocks, and frame snapshots go away. Each
statement maps to its C counterpart.

### What goes away

- Inferring parameter classes from the first call; checking a method once per
  call signature.
- Passing a copy of a class where the original class is expected.
- Tagged `Value`s everywhere, and with them the runtime's generic paths and
  most fast-path special cases (guards, scalar-array checks, Range scalar
  replacement, record reuse, append bypass).
- Most of the 49 built-in messages: String operations move to the library,
  written over `Array of Byte`.

## The compiler after the change

- **Front end**: lexer, parser and modules as now.
- **Checker**: one pass. A class table (fields, parameter classes, copies),
  declared signatures, the class of every expression, and boxing points marked
  where a value meets Object. Generic methods are checked per binding.
- **Back end**: emits typed C. One C struct per record class and per frame; one
  C function per method per class; direct calls for known classes, a dispatch
  table only for Object receivers. Array and String operations are generated
  per element class, or written as macros over the element type.
- **Runtime**: shrinks to Object boxes and dispatch, the scheduler and
  coroutines, mailboxes, the network, files, and the formatting primitives
  that need C (Float formatting and parsing).

## Stages

Each stage ends with every example and test passing and the benchmarks run.

1. **Language changes on the current compiler.** (Done: declared parameter
   classes, no substitution, exact `is`, records copied from `Record`,
   control flow as statements, `param` and `of` for any class, explicit
   unboxing of Objects for typed arguments and array elements.) Declared parameter classes
   (the checker uses them instead of inferring); no substitution of copies;
   `is` tests the exact class; `param` and `of` for any class. Update the
   examples and the standard library. Still the old back end, so behaviour can
   be compared.
2. **Every function typed.** (Done.) The existing checker already checks in
   one pass with declared classes; what was missing was compiling a method once
   per class it is checked for. Each version is registered on its class, and a
   call whose receiver's class is known calls its version directly. Now no
   method or block is compiled without static types; only Object is dynamic.
   Proven Ints, Floats, Bools and Addresses are no longer released on return.
   Marking the points where values are boxed into Object moves to stage 3,
   which is the first consumer of it.
3. **The new back end, without Object or actors.** Int, Float, Bool, Byte,
   records, arrays, methods, blocks, conditions, loops, modules. Sieve, Queens,
   Permute, Towers, Bounce and NBody move to it; compare their speed with C.
4. **Object, formats and Strings.** Boxes and dynamic dispatch; `append` and
   `format` with static dispatch; String as `Array of Byte`; String operations
   moved into the prelude and std. The pipelines, records, format, modules and
   files examples move.
5. **Actors and I/O.** Coroutines, mailboxes, the network and files on the new
   back end. Actors, tasks, mailboxes, Chat and HTTP move.
6. **Remove the old back end** and the parts of the runtime only it used.

## Open questions

- **Recursive classes.** A Tree holding an `Array of Tree` needs a class to be
  named before it is complete. Generics make this more pressing.
- **Several parameter classes** (a Map needs a key and a value). One is enough
  for Array and Stack; more can come later.
- **Errors in generic code** surface per binding. Keep the messages pointing at
  both the generic code and the binding that broke it.
- **Large records copied often by `let`.** If that shows up, the compiler
  could box large record classes behind copy-on-write, per class.
- **Blocks as values.** A block stored in a variable and called later needs a
  declared signature; decide whether its class names its parameter classes
  (`Block of Int`), and add a general way to call one.
