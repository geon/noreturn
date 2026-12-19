# noreturn

An object-oriented language where nothing returns. A message mutates its receiver; arguments are copies, which a method may change without affecting the caller.

## Statements

```
receiver message arg arg message arg
```

Each message takes as many arguments as the receiver's class says, so the chain splits by the receiver's class: `z set 1.0 2.0` on a `Complex` takes two, `color set 255 165 0` on an `Srgb` three. Messages chain. Indented lines continue the chain:

```
numbers
	push 1
	push 2
```

`let` binds a local, and the chain continues on it:

```
let last numbers.length - 1
```

Arithmetic and logic are messages named after their C operators: `+`, `-`, `*`, `/`, `%`, and `!`, `&&`, `||`. A chain sends them one after another, so it reads strictly left to right, with no precedence: `x + 1 * 2` adds 1, then doubles. They are messages like any other: a class can define its own, as `Complex` does with `+`, `-`, `*` and `/`, except where the class has them built in. `-` followed directly by a digit is a negative number, so subtracting needs the space: `x - 1`.

## Paths

`items[index]` is element `index` of `items`. `items.length` is its length. `point.x` is field `x` of the record `point`. Paths go as deep as the values do: `points[index].x`. An index is a number, a variable or a path of its own: `items[0]`, `items[order[0]]`, `items[range.first]`.

A path can be a receiver. The message changes what is inside the local, and nothing else:

```
ps[0].x + 1       # x of the first Point in ps
ps[i] translate 1 2
```

Every value behaves as a copy, so this changes `ps` and no other copy of it. It happens in place: a container is copied only if something else holds it too.

## Types

A value never changes its class. The first `let` fixes a local's class, and `:=` replaces a value with another of the same class:

```
let count 0
count := 5
flags[index] := false
```

Capitalized names are classes. A program makes its own at the top level, by copying `Array` and giving it an element class:

```
let IntArray Array of Int
let numbers IntArray       # a class used as a value is a copy of its prototype
```

`IntArray` has everything defined on `Array`. A copy is a class of its own, though: an `IntArray` is not an `Array`, and a value of one class never goes where another is expected.

Int, Float, Byte and Bool can be copied too, to say what a number means: `let Player Int`, `let Meters Float`. A copy and its primitive go into each other, and a literal goes into any copy, but two copies don't mix: `cell := player` is a compile error, and `cell fromInt player` converts (`fromFloat`, `fromByte` and `fromBool` likewise). The operators read any copy of their primitive, and the receiver keeps its class, so `worth * cell * player` is fine. A copy has its primitive's methods and format, costs nothing in C, and is its own class in a box (`tests/copies.noreturn`).

Copying `Record` makes a class of records. `field` gives it fields, each with a class, where the class is created:

```
let Point Record
	field x Int
	field y Int

let Point3 Point field z Int      # x and y, then z

let Points Array of Point

let Line Record
	field start Point
	field end Point
```

A new record holds each field's prototype: `let p Point` is `{x: 0, y: 0}`. A field can start at another number or Bool, written after its class: `field step Int 1`, and an Object field can start as nil: `field message Object nil`. A record is a value like any other: `let q p` is a copy, and `==` compares the fields. A record class can't hold one of its own: its prototype would never end. See `examples/records.noreturn`.

A class can leave classes open with `param`, and copies bind them with `of`, in order. Fields and method parameters of the class and its copies can use a parameter's name as a class:

```
let Pair Record
	param First
	param Second
	field first First
	field second Second
Pair define set [ pair a First b Second | pair.first := a; pair.second := b ]

let Entry Pair of String Int        # set takes a String and an Int
```

`Array` is declared the same way, in the prelude: `Array param Item`. So `Array of Int` binds `Item`, and a method on `Array` can take an element: `Array define pushTwice [ items a Item b Item | ... ]`. A class with a parameter still open is abstract. In a method's body a class parameter means its binding: `let spare Item` is a copy of the element class's prototype. See `examples/generics.noreturn`.

Every class holds a prototype: `0` for `Int`, `0.0` for `Float`, `false` for `Bool`, empty for `String`, and `of` gives an array class an empty array. A class without one is abstract and can't be used as a value. `Object`, `Record` and `Array` are abstract; an array of anything is `Array of Object`. So is a record with a field of an abstract class, and a class with an unbound parameter. `Address`'s prototype is nowhere; `run` binds an address to a new actor.

The compiler checks classes before the program runs. A method declares the classes of its parameters, and every call must pass exactly those classes. Its body is checked and compiled once for each class it is used on, so each version knows the classes it works with, and a call whose receiver's class is known calls its version directly. `Object` is the exception: messages, received values and the elements of an `Array of Object` are `Object`s, whose class is known only at run time. An Object is opaque: it can be stored, sent, appended and compared, and nothing else. `match` is the only way to the value inside, with a case per class. In a case, the matched variable or path is of the case's class:

```
receive message
frame match message
	Address [ { members message } | members push message ]
	String [ { members message } | frame fold members [ { message } member | send member message ] ]
	else [ _ | ]                    # an Object can be anything: its match needs an else
```

An Object can be closed to a list of classes: `let Shape Object of Circle Square Nil` holds only those, so storing anything else is a compile error, and a `match` on it must cover each of them, or have an `else`. Covering each, `Nil` included, is the safer of the two: a class added to the list later is then a compile error at every match that doesn't handle it. So where the classes a value can be are known, such as the answer to a `call` or the messages an actor takes (`Address of Shape`), declare them, rather than taking a plain Object and an `else`. The list is a set, sorted, so two lists with the same members are the same class. `isPoint is value Point` tests a value's exact class.

A message to an Object, a path through one (`message.x`) or an Object where a class is wanted is a compile error outside a match case, so every message is checked before the program runs. In a case, a change goes into the value in its box, copied first if another variable shares the box:

```
frame match things[0]
	Point [ { things } | things[0].x + 1 ]
	else [ _ | ]
```

The narrowing lasts until the path is replaced with `:=`, which may put any class there. A loop that reads the path as the case's class and then replaces it is a compile error: the next time round, the read would see the new class.

A closed Object has methods of its own, whose receiver is the box, so they may replace it with another of its classes. A receiver declared as one of the classes starts narrowed to it, and the method is called only where the receiver is that class, so a move is only made in a game that is being played:

```
let State Object of Playing Over Nil
State define move [ state Playing |
	state.left - 1
	let last Bool == state.left 0
	frame if last [ { state } | let over Over; over.winner := state.player; state := over ]
]
frame match state
	Playing [ { state } | state move ]      # after it, state may be an Over: a State again
	else [ _ | ]
```

What every class of a closed Object has is reached on the union itself: a field all of them have (`state.player`, when `Playing` and `Over` are copies of one record), and a method all of them have, which goes to the value's own class. A union with `Nil` shares nothing, since `Nil` has nothing, so one without it starts as a value: `let state State := playing`. A union's method may not share its name with one of its classes' methods.

The one place an Object's class is checked at run time is where a message comes in: `receive` or `call` into a variable of a declared class (`let reply Answer` then `call room nil reply`) stops the program if the message is of another class.

Every class compiles to one C type: an Int is an `int64_t`, a Float a `double`, a record a C struct held inline, and an `Array of X` a counted buffer of X's, shared until changed. Only an Object is boxed, with its class beside the value. So arithmetic, comparisons and paths are plain C, `while`, `forRange` and `fold` are C loops calling their blocks directly, and a method is one C function per class it is used on.

## Numbers

`Int` is a 64-bit integer. `Float` is a 64-bit IEEE 754 number, written with a point or an exponent: `1.5`, `-0.25`, `6.02e23`. `+`, `-`, `*` and `/` work on both, and `<`, `>`, `<=`, `>=` compare both, but never one with the other. Since a value never changes its class, converting is a message to a value of the other class:

```
let real 0.0
real fromInt count     # the Float closest to count
let whole 0
whole fromFloat real   # real without its fraction; an error if it doesn't fit
```

An Int can be written in hexadecimal too: `0xFF`, `-0x10`. A literal that doesn't fit an Int is a compile error. An Int wraps when it overflows: the largest plus 1 is the smallest. `%` is for Ints, and so are the bitwise `bitAnd`, `bitOr`, `bitXor`, `bitNot`, `shiftLeft` and `shiftRight` (which keeps the sign, so it divides by a power of 2 rounding down), on the Int's 64 bits in two's complement; `count bitCount bits` counts the set bits, and `index lowestBitIndex bits` finds the lowest (64 if none is). For integers too large for an Int, `std/bigint` has `BigInt`. `fromInt` and `fromFloat` are prelude methods written in C text; `std/math` adds `sqrt`, `floor`, `ceil`, `round`, `truncate` and more. Float division follows IEEE 754: dividing by zero gives an infinity, and NaN equals nothing, itself included. A Float is written with the fewest digits that read back as the same number, always with a point or an exponent: `2.0`, `0.1`. See `examples/floats.noreturn`.

## Arrays and ranges

Array and record literals are written as formats write values:

```
let numbers Ints := [1, 2, 3]
let corner Point := {x: 4, y: 5}
let path Points := [origin, corner, {x: 7}]    # y left out: 0, as in a new Point
path push {y: 8}
```

A literal takes its class from where it goes: the variable's with `:=`, the array's elements with `push`, or the parameter's, if the method declares one; anywhere else it is an error. Elements and field values are numbers, Strings, names, paths and literals, not expressions. A record literal going into a closed Object is the one record class of it that has those fields. A literal may run over several lines, and a comma may follow its last element. An empty one is written as its class: `numbers := Ints`.

An array understands `push`, `pop` (drop the last element), `put`, `swap`, `concat` (push every element of another array of its class), `clear` (drop every element) and `filter`. `length` is built in: the compiler reads `items.length` as a path step, so it isn't a field declared anywhere, and it can't be assigned. A `String` has a `length` too: `line.length`.

To work through an array, the receiver is the destination, the source is an argument, and a block works on one element:

```
squares fastMap [ square | square + 1 ]                        # change every element in place
labels map squares [ label square | label append square ]      # the receiver's dropped, then one new element per source element
all concat more                                                # every element of more pushed onto all
total fold squares [ sum square | sum + square ]               # the receiver takes in every element
firstBig find squares [ answer square | answer > square 40 ]   # the first element answering true
anyBig some frame squares [ answer { limit } square | answer > square limit ]   # true if any element does
total sum squares                                              # each element added onto total
squares each [ square | send stdout square ]                   # on a copy: for sending, not changing
```

`find`'s and `some`'s blocks are conditions, like `filter`'s, and both stop at the first match. `some` is given the frame too, which its block gets after its answer: a block sees only its parameters and the top level, so that is how it reads the frame's variables, here `limit`. If there is none, the receiver keeps its value, so `find` can start as "not found", like `-1`, and a new `Bool` for `some` stays `false`. `sum` adds onto what its receiver holds, so it works for Ints and Floats alike: `let halfTotal Float sum halves`.

`map` starts each new element as a copy of its class's prototype and lets the block fill it in, so it can change the class: Ints in, Strings out. `fastMap` changes the elements where they are, with no copy: prefer it when the class stays. `flatMap` is `map` with an array per element, the arrays joined; like `some`, its block gets the frame after its receiver: `flips flatMap frame offSets [ toward { board } offSet | ... ]`. Messages chain on the receiver, so a pipeline reads left to right:

```
let names Strings
	map people [ name person | name append person.name ]
	filter [ keep name | keep != name.length 0 ]
```

A source is an array or a `Range`: the Ints from `from` up to, but not including, `until`, `by` at a time. Range is a record made in the prelude, with fields `from`, `until` and `step` (which starts at 1) and methods `from`, `until` and `by` that set them. A negative step counts down:

```
let ten Range until 10                    # 0 to 9
let odds Range from 1 until 10 by 2       # 1, 3, 5, 7, 9
let disks Range from 13 until -1 by -1    # 13 down to 0
let squares Ints map ten [ square number | square := number * number ]
```

All of them are prelude methods, written with `do` (see Blocks and methods), and they call the block directly. See `examples/pipelines.noreturn`.

A block can change only its receiver. When a loop has to change several variables as it goes, its receiver is `frame`, the variables around it (see Frames):

```
frame forRange runs [ top run |
	...
	let wrong Bool != count 669
	top if wrong [ top | top.allCorrect := false ]
]
```

`forRange` steps through a `Range`'s Ints, a plain C `for` over its three Ints. An array or a generator is stepped through with `fold`, `each`, `map` and the rest, which take it as a value: they step through it as it was given, so changing the array inside doesn't change the steps.

## Strings

A `String` is a sequence of bytes, not of characters: a literal holds its UTF-8 bytes, and `length` and positions count bytes. Like any value it is a copy: `let path "notes"` makes one, and `path append ".txt"` changes that copy only. `==` compares two Strings by their bytes.

```
parts split line " "              # push the pieces between separators
colon indexOf header ":"          # where it first is; unchanged if nowhere, so start at -1
at indexOfFrom header ":" 5       # the same, at or after 5
name slice header 0 colon         # the bytes from 0 up to, not including, colon
name toLowerCase                  # ASCII letters
value trim                        # drop spaces, tabs and line ends from both ends
size parse value                  # the Int (or Float) value spells; unchanged if it isn't one
space isSpace text[0]             # a space, a tab, a carriage return or a newline
```

These are methods written in noreturn, in `prelude.noreturn`, not built into the compiler. So they take what their parameters declare: a String received as an Object is taken out with `match` before it is passed. `split` with an empty separator gives the whole text as one piece. A `slice` outside the text stops the program at the first byte it can't read. Float's `parse` is C text: reading a Float exactly needs C.

A `String` is an `Array of Byte`, so everything an array does works on its bytes: `text[0]`, `push`, `pop`, `put`, `swap`, `concat`, `clear`, `fastMap`, `filter`, and `each`, `map`, `find` and `fold`. A Byte is a class of its own, 0 to 255, for variables and fields too. It goes wherever an Int does, losing nothing, but an Int becomes a Byte only explicitly: `let low Byte fromInt 300` keeps the low 8 bits, 44, and `fromFloat` drops the fraction first. An Int literal from 0 to 255 is stored as it is (`text[0] := 72`); `text push 300` is a compile error, as is pushing any Int variable. Arithmetic on a Byte wraps modulo 256: a byte holding 0 becomes 255 after `- 1`. So reading a byte gives a Byte: to do arithmetic that may go below 0 or above 255, take it as an Int: `let digit Int := text[index]`. A String can't be copied into a class of its own yet.

## Formatting

`append` writes a value into a `String`. A class says how its values are written with `format`, a block whose receiver is the `String` being built:

```
Point format [ text p |
	text append "(" append p.x append ", " append p.y append ")"
]

Line format [ text l |
	text append l.start append " -> " append l.end    # each end by Point's format
]
```

Copies of the class use it too, unless they have their own. Which format writes a class is decided when compiling: its last `format` in the program, so an `append` written before the `format` statement uses it too.

Every built-in class gets its format block from `prelude.noreturn`, which is compiled ahead of every program. They are ordinary blocks, written with primitive messages that write without dispatching: `appendDecimal` (an Int), `appendFloat`, `appendString` (a String) and `appendAddress`, prelude methods in C text, and `appendFields` (a record as `{x: 3, y: 4}`), which is built in since it is made for each record class. `Record`'s block uses `appendFields`, so that is how a record class without its own format is written. `Array`'s block is a plain loop.

A program replaces a built-in class's format like any other. To write the number itself, the block uses the primitive, since `append` would ask Int's format again:

```
Int format [ text n |
	let negative Bool < n 0
	text if negative [ text | text append "minus " ]
	let magnitude n
	magnitude if negative [ magnitude | magnitude * -1 ]
	text appendDecimal magnitude
]
```

Where a class still has the prelude's format, the compiler calls its primitive directly: `line append count` costs no dispatch.

See `examples/format.noreturn`.

## Blocks and methods

`[ ... ]` is a block. Its first parameter is the receiver, the only thing it may change. A class name after a parameter declares its class:

```
Array define quicksort [ items first Int last Int |
	...
]

numbers filter [ keep n | keep < n limit ]
```

A method declares its parameters' classes, but not the receiver's, which is the class the method is defined on. A parameter without a class takes whatever class it is given: the method is compiled once for each, like a template. A class without what the method needs is an error in the method's body, followed by the calls that gave it that class, as C++ lists where a template was required from. The prelude's `fold` steps through any source:

```
Object define fold [ total source f Block |
	for element source [ total do f element ]    # the prelude's own for statement
]
```

A method defined on `Object` is understood by every class. An error that a call causes in another file's method is reported at the call, with the method's line. A block written where a message runs it, like `filter`'s, gets its classes from the message; declaring them is allowed, and must agree.

A block sees its parameters, its own variables and its file's top-level values, never the variables of the code around it: what it needs comes through its receiver, often a frame. A top-level value that methods, blocks, actors or other files read never changes after its `let`, so they all read the one value; give it its value in the `let`, chaining messages or with a literal (`let unit Point := {x: 1, y: 1}`). A top-level value that does change is the main program's own: only the top level sees it, and code that needs it gets it as an argument or through the frame. Like a parameter, what a method changes is its own copy.

A method takes a block with a `Block` parameter, and runs it on a value with `do`. Whatever follows the block in the statement is passed to it:

```
Int define times [ count action Block |
	let index 0
	frame while [ more method | more < method.index method.count ] [ method |
		method.index do method.action method.count   # action on index, with count
		method.index + 1
	]
]

let rounds 3
rounds times [ round total Int |
	let line String
	line append round append " of " append total
	send stdout line
]
```

A block's parameter classes come from how it is run: `index do action count` runs it on an Int with an Int, so its parameters are Ints. A method is compiled once for each block it is given, and `do` is a direct call to the block's function. A block can be passed on to other methods, and reached through a frame by blocks inside them, but it can't be stored: not in a variable, a field or an array, and not sent. It runs while the method it was given to runs, and no longer.

## Control flow

Control flow is messages, defined in the prelude, that run blocks on their receiver:

```
frame if found [ pass | ... ]
frame ifElse ok [ pass | ... ] [ pass | ... ]
frame unless done [ pass | ... ]
frame while [ more pass | ... ] [ pass | ... ]   # the first block sets more; the second runs while it is true
frame forRange rows [ pass y | ... ]            # y is each Int of the Range in turn
frame fold numbers [ pass number | ... ]         # number is each element in turn
frame loop [ pass | ... ]                        # for good: an actor serving messages
frame match shape  Circle [ { shape } | ... ]  else [ _ | ... ]   # shape is a Circle in its case
```

A condition is any Bool: a variable, a field, `true`. A comparison is a message to a Bool, which becomes its result: `small < count 10` sets `small`. The same goes for `>`, `<=`, `>=`, `==`, `!=`, and `is`, which tests a class: `isPoint is v Point`. `==` and `!=` compare what two values of the same class hold: records, arrays and Strings element by element. A `Bool` used as a value is `false`, so a condition is usually one line before its statement:

```
frame fold items [ method item |
	let small Bool < item 10
	frame if small [ pass | pass.method.count + 1 ]
]
```

### Frames

`frame` is the current frame: the variables of the running method, block or file, as a value whose fields are those variables. A block given a frame as its receiver changes those variables through it, `pass.count + 1`, and a block inside it reaches one frame further out, `pass.method.count`. A frame is never copied: it goes where a receiver goes, or as an argument that is only read, and `let saved frame` is an error.

A block can destructure its receiver instead of naming it: `{ count limit }` in the receiver's place gives the block those variables of the frame (or fields of a record) by name, and `{ * }` gives it all of them. Changing one changes the receiver's. A nested block destructures the names its enclosing block destructured too, so no `pass.method` chains build up:

```
frame fold items [ { count limit } item |
	let small Bool < item limit
	frame if small [ { count } | count + 1 ]
]
points fastMap [ { x y } | y := x * 2 ]
```

Any parameter can be destructured, not just the receiver. A block whose receiver is something else gets the frame as a parameter, and destructures that: `while`'s condition (`frame while [ more { walking } | more := walking ] [ ... ]`), and `some`'s block, which gets the frame after its answer. A parameter is named or destructured, not both; a destructured name can't also be a parameter or a `let` of the block (`tests/destructuring.noreturn`).

There is no `stop`. A loop that can end early is a `while`, whose first block reads a variable the second one sets:

```
let going true
frame while [ more actor | more := actor.going ] [ actor |
	receive message
	let done Bool is message Nil
	frame if done [ pass | pass.actor.going := false ]
]
```

The prelude writes these messages with statements only it can use, whose bodies are statements of the method around them: `if`, `ifElse`, `unless`, `loop`, `stop`, `for` and `match`.

## Generators

A generator is a block run part way: it stops at each `yield`, and goes on from there when it is stepped. `run` makes one from a value and a block, like an actor, and runs it to its first yield; arguments after the block go to the block's parameters:

```
let Numbers Generator of Int          # yields Ints

let fibs Numbers run 0 [ number limit Int |
	let next 1
	frame while [ more pass | more < pass.number pass.limit ] [ pass |
		yield pass.number             # stops here until the next step
		let sum pass.number + pass.next
		pass.number := pass.next
		pass.next := sum
	]
] 100

frame fold fibs [ top number | ... ]  # 0 1 1 2 3 ... 89
fibs step                             # on to its next yield
let now fibs.yielded                  # 1; fibs.done is true once the block has ended
```

A method can yield too, to the generator its caller runs in, so a recursive walk is a recursive method: `disks hanoi 1 3 2`, called in a generator's block, yields every move (`tests/yielding.noreturn`). Calling a method that yields outside a generator is a compile error.

A yield of a class the generator's class doesn't name passes out, through whoever steps it, to the nearest generator whose class names it: a `Generator of Int` can `yield "log line"` to the `Generator of String` stepping it, or ask `let reply 0` then `yield "how many?" reply` of one answered with Ints. The yield says what the answer is (`tests/passing.noreturn`).

Actors run on generators: an actor's block is a generator, `receive`, `call` and `send` yield what it waits for (a send in the actor's own code is sent at once), and the prelude's `Actor turn`, written in noreturn, answers from the mailboxes. So a generator can call an actor (the call passes out to the actor stepping it), and a generator whose class names the prelude's `Wait` answers receives and calls itself: `std/http`'s `readFrom`, unchanged, can read a request from an array (`tests/actors_on_generators.noreturn`).

A generator can be answered: `Generator of Int Int` is stepped with an Int, which `yield total amount` puts in amount. A generator is a value, so a copy goes on from where it was, on its own: `let saved lexer`, try something, and `lexer := saved` to go back. See `tests/generators.noreturn`.

## Actors

An address is a plain value you can pass around. A new one is nowhere. `run` makes its receiver the address of a new actor, which runs a block once, on its own copy of a value. Like any block it sees nothing of the code around it, so the value is what it needs from there, often a record. An actor that needs nothing gets `Nil`, and calls the parameter `_`. The actor declares its state with `let`. The block takes messages with `receive`, so an actor that serves many messages loops:

```
let counter Address run Nil [ _ |
	let total 0
	frame loop [ actor |
		receive amount sender     # waits for the next message; sender is who sent it
		actor.total + amount
	]
]

send counter 5              # the sending actor's address goes along as sender
receive reply               # suspends this actor until a message arrives
```

The actor's variables are the block's own, so they last as long as it runs. It starts at the next turn, without waiting for a message, and ends when the block returns: messages still queued for it are dropped. A session that serves one client is straight-line code:

```
let session Address run client [ client |
	send client 0             # ask the connection for a line
	receive line              # this session waits; others go on
	...
]
```

Every actor runs as a task, and so does the main program, on a pool of threads: up to one per processor, or as many as the environment variable `NR_THREADS` says. Actors run side by side, and beside the main program; since they share no values, nothing an actor holds changes while it runs. A waiting actor doesn't hold up anyone else: actors resume in whatever order their messages arrive, and an actor that takes a message lets the others have a turn first, so a busy one can't starve them. Messages from one sender to one address arrive in the order they were sent; between senders there is no order. An actor has no stack of its own: code that can wait (a `receive`, a `call`, or a method or block that reaches one through what it calls) is compiled to keep its variables in a frame on the heap, and goes on from there when its message comes; the rest is plain C on the thread's stack. So starting an actor is a few allocations, and a waiting one costs a few hundred bytes: `examples/mandelbrot_pixels.noreturn` has 480,000 alive at once. See `examples/tasks.noreturn`.

An address can say what it takes. `Address of M` takes only M, so sending anything else is a compile error, and the actor's block receives M, with no `else` needed when it matches a closed Object:

```
let RoomMessage Object of Address String Leave
let Room Address of RoomMessage

let room Room run Nil [ _ |
	let members AddressArray
	frame loop [ actor |
		receive message           # a RoomMessage
		frame match message
			Address [ { members message } | members push message ]
			String [ { members message } | frame fold members [ { message } member | send member message ] ]
			Leave [ { members message } | ... ]
	]
]
send room 2.5                     # compile error: room takes RoomMessage, not Float
```

An address that takes more can be held where one that takes less is wanted, and a plain `Address` takes anything, so it goes anywhere; not the other way round. `sender` is a plain Address, so a reply is checked only when it is received, as is an address that went through an Object.

`receive` in the block reads the actor's own mailbox, so requests and replies to its own requests arrive in one queue. To ask and wait for the answer alone, use `call`: it sends from an address made for the call, waits for the first message to it, and frees it, so requests that arrive meanwhile wait their turn in the actor's mailbox:

```
let shop Address run Nil [ _ |
	frame loop [ actor |
		receive order sender
		let price 0
		call prices order price   # only prices' answer comes here; an Int, checked as it arrives
		send sender price
	]
]
```

A second reply to a call's address reaches nothing. An actor that ends before it answers, or had ended already, answers `nil`, so a call never waits for an answer that can't come; `std/http` reads a request this way, and gets `nil` from a connection whose client left. See `tests/calls.noreturn`.

Only actors have mailboxes; the main program counts as one. A method or a block has no address of its own: it runs as part of the actor that calls it, so a `send` in a method carries the actor's address, and a `receive` in a method takes the actor's next message. A method that needs one particular answer uses `call`.

When an actor ends, or a connection closes, its address reaches nothing anymore: messages sent to it are dropped. Its mailbox is reused for a new address, which old copies never reach. A reused mailbox's address is written with its generation: `address 4.2`. See `examples/mailboxes.noreturn`.

The `stdio` library's `stdout` and `stderr` are the addresses of actors that print every message they get, as `append` writes it, on a line of its own, to standard output and standard error. They print as the message is sent, so what was sent before a run-time error comes out ahead of it:

```
import "stdio" stdout

let line String
line append "total: " append total
send stdout line
```

`stdio`'s `stdin` reads standard input a line at a time. It is asked the way a network connection is: `call stdin nil line` gets the next line, without its line end, or `nil` at the end of the input. See `examples/reversi.noreturn`.

Files are read and written by the `files` library, whose methods are written in C (see C text, below). Relative paths start from the working directory:

```
import "files"
contents readFile "notes.txt"          # the file's bytes; unchanged if it can't be read
written writeFile "notes.txt" text     # true if the file was written, replacing it
```

Those two wait for the file, and so does the actor that calls them; other actors go on. The library's `files` actor doesn't wait: it starts an actor for each request, which answers the sender when the file is done, while the sender goes on. A `ReadFile` is answered with the contents, or `nil` if the file can't be read; a `WriteFile` with whether it was written:

```
import "files" files ReadFile WriteFile
let read ReadFile
read.path := "notes.txt"
send files read
receive contents
```

Answers come as their files are done, not in the order they were asked for. See `examples/files.noreturn`.

The `network` library listens for TCP connections. Its `network` is an actor: send it a `Listen` to listen on `127.0.0.1` at its `port`:

```
import "network" Listen network
let listen Listen
listen.port := 8080
listen.listener := lobby
send network listen
```

The listener then gets a `Connection` when a client connects, and `nil` from it if the client leaves before anyone attaches or asks. A `Connection` is an `Address of ConnectionMessage`, which is `Object of String Int Attach Close`, so sending it anything else is a compile error. Send it a `String` to write to it, or a `Close` to close it once what was sent before is written. A connection keeps what it reads until an actor attaches it or asks for it. Send it an `Attach` to attach it: from then on each line, and `nil` when the client leaves, goes to the sending actor, which can `receive` them one by one. Or ask for one thing at a time with an Int, `0` for the next line and `n` for the next n bytes: `call connection 0 line` gets the String, or `nil` if the client has left. That way each client can get a session of its own, written as straight-line code. See `examples/chat.noreturn`, and `std/http.noreturn` for a protocol that reads lines and then a body of known length.

Each connection is an actor written in `std/network.noreturn`, with C text for the system calls. The runtime's only part is waiting: an actor that calls `nr_watch_events` on a socket gets `nil`, from nowhere, when the socket can be read or written. Sockets don't block: a connection writes what its socket takes and waits for room for the rest, so a client that is slow to read holds up only its own connection. A connection closed with `nil` closes once what was sent to it before is written.

## C text

The prelude and the libraries in `std/` may write C in place: C text between backticks is a statement. Each `$name` stands for that variable. This is how `std/files.noreturn` reads a file:

```
String define readFile [ contents path String |
	`
		char *p = nr_c_path($path);
		FILE *f = fopen(p, "rb");
		...
		if (!ferror(f)) NrString_assign(&$contents, text);
	`
]
```

C text works with the C types the compiler gives each class (`int64_t` for an Int, `NrString *` for a String) and the runtime's functions, so it must keep their rules: a String is replaced with `NrString_assign`, never changed in place while it may be shared. The checker can't see into it. A program's own files can't use it.

`declare` followed by C text, at the top level, puts the C at file scope instead, ahead of every function the program compiles to: includes, types and functions for the library's C text to use, in import order. `std/files.noreturn` declares its C functions for reading and writing files this way. C text that makes a call which may block for long, such as reading a file, wraps it in `nr_blocking_begin()` and `nr_blocking_end()`: meanwhile its worker thread steps aside, and if other actors are waiting to run, a spare thread (up to 256) runs them. Spares no longer needed wait 100 ms, in case the next blocking call needs them, and then end.

## Modules

A file can import classes and values from another file:

```
import "./lib/geometry" Point as Vec Points origin
import "./lib/tally" tally
import "math"
```

`.noreturn` is implied. A path starting with `./` or `../` is relative to the importing file. Any other path names a library, looked for in each directory given with `-I`, then in each directory of the `NORETURN_PATH` environment variable (separated by `:`), then in the standard library, `std/`.

The standard library has:

- `stdio`: `stdout` and `stderr`, and `stdin`, for lines of standard input
- `random`: `Random`, pseudorandom numbers by xoshiro256**, seeded by SplitMix64: `seed`, `nextInt`, `nextFloat`, `nextBits`; see `tests/random.noreturn`. And the `entropy` actor: `call entropy nil bits` gets 64 random bits from the system, for what must not be guessed
- `time`: the `clock` actor: `call clock nil now` gets the wall clock's time in nanoseconds, to seed a random number generator; see `tests/time.noreturn`
- `uuid`: the `uuids` actor: `call uuids nil id` gets a new UUID of version 7 as text, which starts with the time, so ids sort by when they were made, and whose random bits come from `entropy`, so they can't be guessed; see `examples/http_reversi.noreturn`
- `process`: `process.arguments`, the command line after the program's name, and `process exit status`; see `examples/mandelbrot.noreturn`
- `math`:
  - `abs`, `neg`, `min` and `max`, for Ints and Floats
  - roots, for Floats: `sqrt`, `cbrt`
  - rounding, for Floats: `floor`, `ceil`, `round`, `truncate`
  - trigonometry, for Floats, in radians: `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2`, and `pi`
  - exponentials and logarithms, for Floats: `exp`, `log`, `pow`, `tanh`
- `complex`: the `Complex` record, with `+`, `-`, `*`, `/`, `square`, `norm`, `modulus` and more; written `1.0+2.0i`
- `bigint`: `BigInt`, an integer of any size, with an Int's arithmetic: `+`, `-`, `*`, `/`, `%`, `abs`, `neg`, `min`, `max`, `shiftLeft`, `shiftRight`, `parse`, `fromInt`, `fromFloat`, and `compare` for ordering; see `examples/factorial.noreturn`
- `quicksort`: for arrays
- `chunk`: an array cut into pieces of one length: `rows chunk text 80`
- `files`: `readFile` and `writeFile`, and the `files` actor
- `image`: palettized images: `Image`, `plot`, `pixelAt`
- `srgb`: the `Srgb` color, red, green and blue from 0 to 255, with `set` and `fromHex 0xRRGGBB`, and the sRGB transfer functions
- `oklab`: the `Oklab` color, for mixing and comparing: `fromSrgb`, `fromOklab`, `mix`, and `+`, `-`, `*`, `/`
- `bmp`: an `Image` as an 8-bit BMP file: `appendBMP`, `writeBMP`; see `examples/mandelbrot.noreturn`
- `network`: TCP connections
- `http`: HTTP/1.1 requests and responses; see `examples/http.noreturn`, and `examples/http_reversi.noreturn`, Reversi against a search that runs on the server

Every top-level name in a file can be imported: capitalized names are classes, lowercase names are values. `as` renames, in the importing file only; the class is still `Point` everywhere else, in error messages and when it is written out. Names that aren't imported stay private, so two files can each have their own `Board`.

An imported value is a copy, like any value. An imported `Address` reaches the same actor, so a module-level actor is how files share a service.

A module runs once, before any file that imports it, however many files do. `import "math"` with no names just makes sure it has run: that is how a library that only adds methods is used. Imports can't form a cycle.

Methods and formats belong to their class, not to a file: once a module has run, its `Int define double` works everywhere. The number of arguments a method takes is program-wide too, by name.

The whole program is still checked and compiled together, into one C file. See `examples/modules.noreturn` and `examples/lib/`.

## Running

```
python3 noreturnc.py examples/quicksort.noreturn --run
python3 noreturnc.py program.noreturn -I my-libraries --run
python3 noreturnc.py examples/mandelbrot.noreturn --run mandelbrot.bmp   # after --run: the program's arguments
./run_tests.sh
benchmarks/run.py
```

Everything built goes to `build/`, at the source's path: `examples/quicksort.noreturn` becomes `build/examples/quicksort.c` and the executable `build/examples/quicksort`. Programs still run from the repository root, since paths like `examples/http.html` are read from the working directory.

The examples, tests and libraries follow the style in `docs/style.md`.

`benchmarks/run.py` runs benchmarks from Are We Fast Yet (Sieve, Permute, Queens, Towers, Bounce, NBody), and Headers, a String benchmark shaped like reading HTTP headers, each in noreturn (`examples/<name>.noreturn`) and as a C baseline of the same structure (`benchmarks/<name>.c`). It checks that both print the same result and shows their times. Against C, on one machine: Permute 1.0x, NBody 1.2x, Bounce and Towers 1.5x, Queens 1.9x, Sieve 2.1x, Headers 3.3x.

## Editors

`noreturn_lsp.py` is a language server, over standard input and output: go to definition, find references and hover for values, classes, class parameters, fields and methods, and the first compile error as a diagnostic. It takes `-I` like the compiler. Each open file is checked as the main file of a program, with what it imports. Find references also looks in the other files of the workspace that name the symbol: each is checked as a program of its own, and its uses of what is defined at the same place count, so the uses of an exported class or method are found in the files that import it. Code that its own file's program never reaches, such as a library method only the importing files call, is looked up in those files' programs: definition, references and hover there say what it means in them. A name in a method has a class per class the method is checked for, and hover shows each. A method no call reaches, whose parameters take their classes from the call, is resolved by scope alone. It lists a file's top level (classes, fields, methods, values) and finds a method by name, or as `Class.name`, across the workspace.

It also marks each change that may copy what it changes, as an information diagnostic saying where the value was shared: `b push 2` after `let b a` copies, since `a` holds the buffer too and nothing is moved on its last use. So do a change to a parameter (arguments are borrowed), a change to an array a loop is stepping through, and a for over a generator (it steps its own copy). Changing before sharing, or sharing later, avoids the copy. A literal's copy isn't marked: its bytes go into a buffer either way. `tests/copy_hints.noreturn` shows each case.

`editors/claude` is a Claude Code plugin that runs it (see its README).

`editors/vscode` is a VS Code extension that runs it:

```
cd editors/vscode
npm install
npx @vscode/vsce package -o noreturn.vsix
code --install-extension noreturn.vsix
```

Any other editor with an LSP client runs `python3 noreturn_lsp.py` for `.noreturn` files.
