"""Static type checking for noreturn.

Every expression gets a class at compile time. A value never changes class,
so a local's class is fixed by its first `let`, and every message leaves its
receiver's class as it was.

Types are class names ("Int", "IntArray", ...), or one of
    ("Block", arg, scope)       a block, checked where it is used

"Object" is dynamic: the compiler accepts it anywhere and the runtime checks
it. Messages, the elements of an Array of Object and received values are Objects.

A method is checked once per receiver class (as the Self compiler did),
with its parameter classes taken from the first call. A later call with
other argument classes is an error.
"""
import re

from noreturnc import Arg, Stmt, CLASS_MESSAGES, CONTROL, CONTROL_MESSAGES, CONVERSIONS, DESTRUCTURED, is_hidden, Index, OPERATORS, BUILTIN_CLASSES, BUILTINS, LITERALS, OPS, PRIMITIVE_BASES, CompileError, Msg

OBJECT = "Object"


C_NAME_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")


def c_names(text):
    """The variables C text names, as $name."""
    return C_NAME_RE.findall(text)


class OutsideGenerator(CompileError):
    """A method that yields, called where no generator runs it."""


# The prelude's classes for actors: an actor's block runs as a Program, which
# yields a Wait for receive and call and is answered with what was Received.
PROGRAM, WAIT, RECEIVED = "Program", "Wait", "Received"


class Scope:
    """The variables of one frame. A method's or block's parent is the top
    level of its file, whose values it reads; a block also knows the scope it
    was written in, its creator, for error messages."""

    def __init__(self, parent=None, accepts=OBJECT, cls=None, creator=None):
        self.vars = {}
        self.parent = parent
        self.creator = creator
        self.cls = cls  # a method's receiver class: what its class parameters mean
        self.receiver_name = None  # its receiver parameter; None at a file's top level
        self.frame_class = None    # the class of `frame` here, once something uses it
        self.destructures = {}     # a block's: each destructured parameter's { a b } names, or "*"
        self.accepts = accepts  # the class of the messages receive gets here: an actor's
        self.generator = None   # the generator class a yield here goes to: a run block's, and its blocks'
        self.yields = False     # something here yields: a yield, or a call to a method that yields
        self.method_name = None  # a method's scope: its name, and where the call that checked it is
        self.called_at = None
        # A module's top-level values that methods and formats read, or other
        # modules import: the back end makes them globals.
        self.shared = set()

    def lookup(self, name):
        s, method = self, False
        while s:
            if name in s.vars:
                if method and s.parent is None:
                    s.shared.add(name)
                return s.vars[name]
            method = method or s.cls is not None or s.creator is not None
            s = s.parent
        return None

    def receiver_class(self):
        s = self
        while s:
            if s.cls:
                return s.cls
            s = s.parent
        return None


class Classes:
    """The class hierarchy: built-in classes plus, at the top level,
    `let X Array of Y` (arrays) and `let X Object field a Y` (records)."""

    def __init__(self, program, closed=None):
        self.parent = {c: OBJECT for c in BUILTIN_CLASSES}
        self.parent[OBJECT] = None
        # Closed Objects (`Object of A B`): canonical class -> its members, sorted.
        # Values are boxes, as an Object's; only the classes they may hold differ.
        self.closed = dict(closed or {})
        for c in self.closed:
            self.parent[c] = OBJECT
        # String is Array of Byte. Built in rather than made in the prelude while
        # the old back end gives Strings a representation of their own.
        self.parent["String"] = "Array"
        self.elem = {"String": "Byte"}
        # record class -> [(field name, class)], inherited fields first.
        self.fields = {"Record": []}
        self.defaults = {}  # (record class, field name) -> the literal its prototype holds
        self.methods = {}  # (class, method name) -> the block Arg
        self.formats = []  # (class, block Arg): how append writes the class's values
        self.frames = {}   # a frame's class -> the scope whose variables are its fields
        self.params = {}    # class -> the parameters it declares, in order
        self.bindings = {}  # class -> {parameter: class}, bound by its `of`
        self.messages = {}  # a copy of Address -> the class of the messages it takes, bound by its `of`
        self.generators = {}  # a copy of Generator -> (what it yields, what it is answered with), bound by its `of`
        for s in program:
            if s.target[0] != "class":
                continue
            cls = s.target[1]
            if cls in self.closed and s.let:
                continue  # its let made it a closed Object, gathered already
            if (cls in self.closed and any(m.name != "define" for m in s.msgs)) or (
                    cls == OBJECT and any(m.name != "define" for m in s.msgs)):
                raise CompileError(s.line, f"a closed Object has no format of its own; its classes have theirs")
            if s.let:
                parent = s.let[1].val
                if parent in self.fields:
                    self.fields[cls] = list(self.fields[parent])
                elif self.inherits(parent, "String"):
                    raise CompileError(s.line, "String cannot be copied yet")
                elif not any(self.inherits(parent, c) for c in ("Array", "Address", "Generator") + PRIMITIVE_BASES):
                    raise CompileError(s.line, f"only Record, Array, Address, Generator, Int, Float, Byte, Bool "
                                               f"and their copies can be copied into a new class, not {parent}")
                self.parent[cls] = parent
                if parent in self.elem:
                    self.elem[cls] = self.elem[parent]
            for m in s.msgs:
                if m.name == "format":
                    block = m.args[0]
                    if block.kind != "block" or not block.val[0] or len(block.val[0]) != 2:
                        raise CompileError(m.line, "format needs a block [ text value | ... ]")
                    self.formats.append((cls, block))
                elif m.name == "param":
                    name = m.args[0].val
                    if not s.let and cls not in BUILTIN_CLASSES:
                        raise CompileError(m.line, f"parameters are declared where the class is created: "
                                                   f"let {cls} ... param {name}")
                    if name in self.parent:
                        raise CompileError(m.line, f"param {name}: {name} is already a class")
                    if name in self.params_of(cls):
                        raise CompileError(m.line, f"{cls} already has a parameter {name}")
                    self.params.setdefault(cls, []).append(name)
                elif m.name == "field":
                    name, fcls = m.args[0].val, m.args[1].val
                    if cls not in self.fields:
                        raise CompileError(m.line, f"only a copy of Record can get fields, not {cls}")
                    if not s.let:
                        raise CompileError(m.line, f"fields are given where the class is created: let {cls} ... field {name} ...")
                    if fcls == cls:
                        raise CompileError(m.line, f"{cls} cannot hold a {cls}: its prototype would never end")
                    if fcls not in self.parent and not self.is_param(cls, fcls):
                        raise CompileError(m.line, f"field {name}: {fcls} is created later; create it before {cls}")
                    if any(n == name for n, _ in self.fields[cls]):
                        raise CompileError(m.line, f"{cls} already has a field '{name}'")
                    self.fields[cls].append((name, fcls))
                    if len(m.args) > 2 and m.args[2].kind == "name" and m.args[2].val[0].isupper():
                        # `field evaluator Evaluator Heuristic`: a closed Object that starts
                        # holding the prototype of one of its classes.
                        d = m.args[2]
                        if fcls not in self.closed or d.val not in self.closed[fcls]:
                            raise CompileError(m.line, f"field {name}: {d.val} can start only a closed Object "
                                                       f"that holds it, not {fcls}")
                        if d.val == cls:
                            raise CompileError(m.line, f"field {name}: {cls} cannot start holding a {cls}: "
                                                       "its prototype would never end")
                        self.defaults[(cls, name)] = d
                    elif len(m.args) > 2:
                        d = m.args[2]
                        given = {"int": "Int", "float": "Float"}.get(d.kind, "Bool")
                        if d.val == "nil" and fcls == OBJECT:
                            given = OBJECT  # `field message Object nil`: an Object that starts as nil
                        if given != self.base(fcls) and not (given == "Int" and self.base(fcls) == "Byte"):
                            raise CompileError(m.line, f"field {name}: {fcls}, so it can't start as {d.val}")
                        self.defaults[(cls, name)] = d
                elif m.name == "of":
                    # Bind the class's parameters, in order: the first ones still unbound.
                    if not s.let:
                        raise CompileError(m.line, f"of binds parameters where the class is created: "
                                                   f"let {cls} {self.parent[cls]} of ...")
                    if self.inherits(cls, "Address"):
                        if len(m.args) != 1 or self.accepts(cls) != OBJECT:
                            raise CompileError(m.line, f"{cls} takes one class of messages; for several, "
                                                       f"close an Object over them: let Messages Object of "
                                                       f"A B, then let {cls} Address of Messages")
                        self.messages[cls] = m.args[0].val
                        continue
                    if self.inherits(cls, "Generator"):
                        if len(m.args) > 2 or self.generator_of(cls):
                            raise CompileError(m.line, f"{cls} takes what it yields and, if it is answered, "
                                                       f"the class of the answers: let {cls} Generator of Int, "
                                                       f"or Generator of Token Answer")
                        for a in m.args:
                            if a.val not in self.parent:
                                raise CompileError(m.line, f"{cls}: {a.val} is created later; create it before {cls}")
                        given = [a.val for a in m.args]
                        self.generators[cls] = (given[0], given[1] if len(given) > 1 else "Nil")
                        continue
                    open_params = self.unbound(cls)
                    given = [a.val for a in m.args]
                    if not open_params:
                        raise CompileError(m.line, f"{cls} has no parameters left to bind")
                    if len(given) > len(open_params):
                        raise CompileError(m.line, f"{cls} has {len(open_params)} parameters left to bind "
                                                   f"({' '.join(open_params)}), not {len(given)}")
                    for p, c in zip(open_params, given):
                        self.bindings.setdefault(cls, {})[p] = c
                        if self.inherits(cls, "Array") and p == self.params.get("Array", [None])[0]:
                            self.elem[cls] = c  # an array's elements are of Array's first parameter
                elif m.name == "define":
                    block = m.args[1]
                    if block.kind != "block" or not block.val[0]:
                        raise CompileError(m.line, "define needs a block whose first parameter is the receiver")
                    params, declared = block.val[0], block.param_classes
                    if declared[0] and cls not in self.closed:
                        raise CompileError(m.line, f"{params[0]} is the receiver: its class is {cls}, "
                                                   "so it isn't declared")
                    if declared[0] and declared[0] not in self.closed[cls]:
                        raise CompileError(m.line, f"{params[0]}: a receiver declared narrower than its union is "
                                                   f"one of its classes ({' '.join(self.closed[cls])}), "
                                                   f"not {declared[0]}")
                    for p, c in zip(params[1:], declared[1:]):
                        if c and c not in self.parent and not self.is_param(cls, c) and c != "Block":
                            raise CompileError(m.line, f"{m.args[0].val}: {c} is not a parameter of {cls}")
                    self.methods[(cls, m.args[0].val)] = block
        if "Array" in self.params:  # String's elements, built in, are its Item too
            self.bindings.setdefault("String", {})[self.params["Array"][0]] = "Byte"
        for (cls, name), block in list(self.methods.items()):
            if cls in self.closed:
                for member in self.closed[cls]:
                    if self.find_method(member, name) is not None:
                        raise CompileError(block.line, f"{name}: {member}, one of {cls}'s classes, has a "
                                                       f"method {name} too; give one of them another name, "
                                                       "so that which runs is never in doubt")

    def default(self, cls, name):
        """The literal a record class's prototype holds in field name, or None
        for its class's prototype."""
        c = cls
        while c:
            if (c, name) in self.defaults:
                return self.defaults[(c, name)]
            c = self.parent.get(c)
        return None

    def params_of(self, cls):
        """The parameters of a class: its ancestors' first, then its own."""
        chain = []
        while cls:
            chain.append(cls)
            cls = self.parent.get(cls)
        return [p for c in reversed(chain) for p in self.params.get(c, [])]

    def is_param(self, cls, name):
        return name in self.params_of(cls)

    def resolve(self, cls, name):
        """What a class name means in cls: a parameter's binding, None for a
        parameter still unbound, or the name itself for an ordinary class."""
        if not self.is_param(cls, name):
            return name
        c = cls
        while c:
            if name in self.bindings.get(c, {}):
                return self.bindings[c][name]
            c = self.parent.get(c)
        return None

    def unbound(self, cls):
        return [p for p in self.params_of(cls) if self.resolve(cls, p) is None]

    def all_params(self):
        return {p for ps in self.params.values() for p in ps}

    def inherits(self, cls, base):
        while cls:
            if cls == base:
                return True
            cls = self.parent.get(cls)
        return False

    def base(self, t):
        """The primitive a copy of Int, Float, Byte or Bool is, as C holds it
        and the built-in messages read it; t itself for any other class."""
        c = t
        while isinstance(c, str) and c:
            if c in PRIMITIVE_BASES:
                return c
            c = self.parent.get(c)
        return t

    def is_address(self, t):
        return isinstance(t, str) and self.inherits(t, "Address")

    def accepts(self, t):
        """The class of the messages an address of class t takes: Object for a
        plain Address."""
        while t and t not in self.messages:
            t = self.parent.get(t)
        return self.messages.get(t, OBJECT)

    def takes_all(self, address, wanted):
        """Whether an address of class `address` takes every message one of class
        `wanted` may be sent: what goes to an Address of A may go to one of A B,
        but not the other way."""
        have, want = self.accepts(address), self.accepts(wanted)
        if have == OBJECT:
            return True
        if want == OBJECT:
            return False
        return set(self.closed.get(want, [want])) <= set(self.closed.get(have, [have]))

    def dynamic(self, t):
        """Whether values of t are boxes whose class is known at run time: Object,
        or a closed Object."""
        return t == OBJECT or (isinstance(t, str) and t in self.closed)

    def holds(self, t, cls):
        """Whether a value of class cls can be in a box of class t."""
        return t == OBJECT or cls in self.closed.get(t, (cls,))

    def holds_all(self, t, u):
        """Whether every value a box of class u may hold fits in one of class t,
        both dynamic."""
        if t == OBJECT:
            return True
        if u == OBJECT:
            return False
        return set(self.closed[u]) <= set(self.closed[t])

    def is_generator(self, t):
        return isinstance(t, str) and self.inherits(t, "Generator")

    def generator_of(self, t):
        """(what a generator class yields, what it is answered with), or None
        while its `of` hasn't said."""
        while t and t not in self.generators:
            t = self.parent.get(t)
        return self.generators.get(t)

    def is_array(self, t):
        return isinstance(t, str) and self.inherits(t, "Array")

    def element(self, t):
        """The class of an array's elements."""
        return self.elem.get(t, OBJECT)

    def holds_bytes(self, t):
        """Whether an array holds Bytes: an element is stored modulo 256."""
        return self.elem.get(t) == "Byte"

    def is_record(self, t):
        return isinstance(t, str) and t in self.fields

    def source_element(self, t):
        """The class of what for, map, fold and find step through in t, or
        None if t is no source: an array's elements, or a Range's Ints."""
        if self.is_array(t):
            return self.element(t)
        if isinstance(t, str) and self.inherits(t, "Range"):
            return "Int"
        if self.is_generator(t) and self.generator_of(t) and self.generator_of(t)[1] == "Nil":
            return self.generator_of(t)[0]  # what it yields, stepped with nothing
        return None

    def field(self, t, name):
        """(slot, class) of a record's field, or None. A field declared with a
        parameter has its binding's class; Object while unbound."""
        for k, (n, c) in enumerate(self.fields[t]):
            if n == name:
                return k, self.resolve(t, c) or OBJECT
        return None

    def has_prototype(self, cls, seen=()):
        """Whether a class used as a value has an instance to copy. Object, Record,
        Array until `of`, records with a field of an abstract class, and the
        classes only syntax creates have none: they are abstract."""
        if self.is_array(cls):
            return cls in self.elem
        if self.is_record(cls):
            if cls in seen:  # a field's default class holds this one again: it would never end
                return False
            return (cls != "Record" and not self.unbound(cls)
                    and all(self.has_prototype(self.resolve(cls, c), seen + (cls,))
                            or self.default_has_prototype(cls, n, seen + (cls,))
                            for n, c in self.fields[cls]))
        if cls in self.closed:  # its prototype is nil, if it may hold nil
            return "Nil" in self.closed[cls]
        if self.is_generator(cls):  # an ended generator, once it says what it yields
            return self.generator_of(cls) is not None
        return cls not in (OBJECT, "Block") and cls not in self.frames

    def default_has_prototype(self, cls, name, seen=()):
        """Whether field name of cls has a default its prototype can hold: a
        literal, or a class with a prototype of its own."""
        d = self.default(cls, name)
        if d is None:
            return False
        return not (d.kind == "name" and d.val[0].isupper()) or self.has_prototype(d.val, seen)

    def abstract_reason(self, cls):
        """Why a class has no prototype, for error messages."""
        if cls == "Array":
            return "; give a copy an element class, as in: let Items Array of Object"
        if self.is_generator(cls):
            return f"; give a copy what it yields, as in: let Numbers {cls} of Int"
        if self.unbound(cls):
            return f"; bind its parameters with of: let Mine {cls} of {' '.join(self.unbound(cls))}"
        if self.is_record(cls):
            for n, c in self.fields[cls]:
                if not self.has_prototype(self.resolve(cls, c)) and not self.default_has_prototype(cls, n):
                    d = self.default(cls, n)
                    if d is not None:
                        return f"; its field {n} starts holding {d.val}, which has none"
                    return f"; its field {n} holds {c}, which has none"
        return ""

    def shared_field(self, cls, name):
        """The class of field name, if every class of the closed Object cls
        has it, of one class; else None."""
        found = set()
        for member in self.closed.get(cls, []):
            f = self.field(member, name) if self.is_record(member) else None
            if f is None:
                return None
            found.add(f[1])
        return found.pop() if len(found) == 1 else None

    def shared_method(self, cls, name):
        """Whether every class of the closed Object cls has a method name,
        taking as many arguments, and cls has none of its own."""
        if cls not in self.closed or (cls, name) in self.methods:
            return False
        blocks = [self.find_method(member, name) for member in self.closed[cls]]
        return all(blocks) and len({len(b.val[0]) for b in blocks}) == 1

    def find_method(self, cls, name):
        if cls in self.closed:  # its own methods only: Object's take a value of any class
            return self.methods.get((cls, name))
        c = cls
        while c:
            if (c, name) in self.methods:
                return self.methods[(c, name)]
            c = self.parent.get(c)
        return None


def name_of(t):
    return t if isinstance(t, str) else t[0]


def is_block(t):
    """A block's class: ("Block", the block, the scope it was written in)."""
    return isinstance(t, tuple) and t[0] == "Block"


def block_key(t):
    """What tells blocks apart: where it is written, and in which scope."""
    return (id(t[1]), id(t[2]))


def use_key(t):
    """What tells the versions of a method apart, for a parameter typed by use."""
    return block_key(t) if is_block(t) else t



class Narrowing:
    """A match case's, or a method's whose receiver is declared narrower than
    its union: the path steps (a variable of the scope home, and the steps
    after it) holds cls, whether read there or through home's frame. It ends
    where the path is replaced: by :=, or by a method of the union, which may
    replace it. Reads and that end note the loops they are inside."""

    def __init__(self, home, steps, cls, outside):
        self.home, self.steps, self.cls = home, steps, cls
        self.outside = outside  # how many loops are around where it starts
        self.active = True
        self.reads = []      # per narrowed read, the loops being checked
        self.ended_in = None
        self.ended_by = None  # the message that replaced it

class Checker:
    def __init__(self, modules, closed):
        """modules: each with .stmts, in the order they run (dependencies first).
        Classes are program-wide; each module's top level has a scope of its own.
        closed: each closed Object class, canonical, and its members."""
        self.modules = modules
        self.program = [s for m in modules for s in m.stmts]
        self.classes = Classes(self.program, closed)
        self.scopes = []
        for _ in modules:
            self.scopes.append(Scope())
            self.scopes[-1].generator = PROGRAM  # the main program is an actor
        self.main = self.scopes[-1]
        # A method or format block sees the top level of the module that defines it.
        self.block_module = {}
        for k, m in enumerate(modules):
            for s in m.stmts:
                if s.target[0] == "class":
                    for msg in s.msgs:
                        if msg.name in ("define", "format"):
                            self.block_module[id(msg.args[-1])] = k
        self.checked_methods = set()  # (method name, receiver class, given): bodies already checked
        # (method name, receiver class, given) -> whether that version yields,
        # once its first check has said. One that yields is checked again per
        # generator class it yields to: (name, class, given, generator) in
        # checked_methods.
        self.method_yields = {}
        # generator class -> {request class: (answer class, line)}: what a
        # generator of that class can yield that its class doesn't name. It
        # passes out through whoever steps it, to the nearest generator whose
        # class names it; the yield says the answer's class.
        self.passes = {}
        # (generator class, the request classes it passed then, line): each
        # step checked, to see that no generator checked later passes more.
        self.pass_sites = []
        self.journal = None  # while it is a list: the method instances made, to take back
        self.checked_blocks = set()
        # (id of a block Arg, id of the scope it is written in) -> every scope it was
        # checked in. A block inside a method is checked once per class the method is.
        self.block_scopes = {}
        # id of a method's block -> [(class, what its parameters typed by use are
        # given, scope)]: the method is compiled once per class, and per block or
        # class given to those.
        self.method_instances = {}
        # How many loop and for bodies enclose the statement being checked:
        # where stop may go.
        self.loops = 0
        # The match cases being checked: each narrows its matched path.
        self.narrowings = []
        # The loops being checked, innermost last: what a narrowed read is inside.
        self.repeating = []
        # Messages sent to a closed Object, matched to its class: by id.
        self.dispatches = set()
        self.statements = []   # the statement being checked, innermost last: (its list, it)
        self.literals = 0      # hidden variables made for literals so far
        # Paths a match narrowed: id(segments) -> (segments, {position: class}),
        # the class the box at segments[position] holds there.
        self.narrowed = {}
        # The classes code appends: the back end compiles their formats.
        # Not recorded while a format is checked once for all its class's copies.
        # class -> (its format block, the scope it was checked in for the class):
        # the formats code appends with, checked at the first append, as a
        # method is at its first call. The back end compiles each.
        self.format_scopes = {}

    def scope_for(self, block, creator):
        """The scope a block with parameters was checked in, written in the scope
        creator, if there is exactly one. The code generator compiles such a block
        with static types."""
        scopes = self.block_scopes.get((id(block), id(creator)), [])
        return scopes[0] if len(scopes) == 1 else None

    # -- compatibility

    def fits(self, expected, actual):
        """Can a value of class `actual` go where `expected` is needed? Only a value
        of that exact class: a copy of a class is a class of its own, except
        that a copy of Int, Float, Byte or Bool and the primitive itself go into
        each other. An Object
        takes any value, a closed Object a value of one of its classes, and a
        box goes into a box that holds all it may hold. A box never goes where
        a class is needed: match takes its value out."""
        d = self.classes.dynamic
        if is_block(expected) or is_block(actual):
            return False  # a block goes only where a block is run: check_function
        if actual in self.classes.frames or expected in self.classes.frames:
            return expected == actual  # a frame is never stored, not even in an Object
        if self.classes.base(actual) == "Byte" and self.classes.base(expected) != "Byte":
            actual = "Int"  # a Byte, or a copy of one, goes anywhere an Int does: nothing is lost
        base = self.classes.base(expected)
        if base in PRIMITIVE_BASES and base == self.classes.base(actual) and base in (expected, actual):
            return True  # a primitive and a copy of it go into each other; two copies don't
        if d(expected) and d(actual):
            return self.classes.holds_all(expected, actual)
        if d(expected):
            return self.classes.holds(expected, actual)
        if d(actual):
            return False
        if self.classes.is_address(expected) and self.classes.is_address(actual):
            return self.classes.takes_all(actual, expected)
        return expected == actual

    def same(self, a, b):
        """For := and let: what fits."""
        return self.fits(a, b)

    def reads(self, primitive, actual):
        """Whether a built-in message that reads a primitive (an operator, a
        condition, an index) may read a value of class actual: any copy of
        that primitive, or of a Byte where an Int is read."""
        b = self.classes.base(actual)
        return b == primitive or (primitive == "Int" and b == "Byte")

    def expect_reads(self, primitive, actual, line, what):
        self.opaque(actual, line, what)
        if not self.reads(primitive, actual):
            raise CompileError(line, f"{what}: expected {primitive} or a copy of it, got {name_of(actual)}")

    @staticmethod
    def literal_of(arg):
        """The primitive a literal argument is, or None for anything else."""
        if arg is None:
            return None
        if arg.kind in ("int", "float"):
            return {"int": "Int", "float": "Float"}[arg.kind]
        if arg.kind == "name" and arg.val in ("true", "false"):
            return "Bool"
        return None

    def opaque(self, t, line, what):
        """An Object is used only as a whole: stored, sent, appended, compared,
        matched. Everything else takes its value out with match first."""
        if self.classes.dynamic(t):
            raise CompileError(line, f"{what}: this is {name_of(t)}; match it first, as in: "
                                     "frame match value  Point [ { value } | ... ]")

    def expect_address(self, t, line, what):
        self.opaque(t, line, what)
        if not self.classes.is_address(t):
            raise CompileError(line, f"{what}: expected an Address, got {name_of(t)}")

    def stores(self, expected, actual, arg):
        """Whether the argument arg, of class actual, may be stored where expected
        is: what fits, or an Int literal from 0 to 255 into a Byte."""
        if self.fits(expected, actual):
            return True
        base, literal = self.classes.base(expected), self.literal_of(arg)
        if literal is not None and literal == base and expected != base:
            return True  # a literal goes into any copy of its primitive
        return (base == "Byte" and actual == "Int" and literal == "Int" and 0 <= arg.val <= 255)

    def expect_store(self, expected, actual, arg, line, what):
        """Like expect, for storing arg: an Int goes into a Byte only through
        fromInt, unless it is a literal that fits."""
        if self.stores(expected, actual, arg):
            return
        if self.classes.base(expected) == "Byte" and actual == "Int":
            if arg is not None and arg.kind == "int":
                raise CompileError(line, f"{what}: {arg.val} doesn't fit a Byte, 0 to 255; "
                                         "fromInt keeps its low 8 bits")
            raise CompileError(line, f"{what}: expected Byte, got Int; convert with fromInt, "
                                     "which keeps the low 8 bits")
        self.expect(expected, actual, line, what)

    def expect(self, expected, actual, line, what):
        if not self.classes.dynamic(expected):
            self.opaque(actual, line, what)
        if not self.fits(expected, actual):
            base = self.classes.base(expected)
            hint = ""
            if base in PRIMITIVE_BASES and base == self.classes.base(actual):
                hint = f"; two copies of {base} don't mix: convert with from{base}"
            raise CompileError(line, f"{what}: expected {name_of(expected)}, got {name_of(actual)}{hint}")

    # -- the program

    def home(self, block):
        """The top-level scope a method or format block was written in."""
        return self.scopes[self.block_module.get(id(block), len(self.scopes) - 1)]

    def frame_class(self, scope):
        """The class of `frame` in scope: a class of its own, whose fields are
        the scope's variables."""
        if scope.frame_class is None:
            name = f"Frame__{len(self.classes.frames)}"
            self.classes.frames[name] = scope
            self.classes.parent[name] = OBJECT
            scope.frame_class = name
        return scope.frame_class

    def unknown(self, name, scope, line):
        """The error for a name scope doesn't have: a variable of the code
        around a block, or one used before its let."""
        block = scope
        while block is not None and block.creator is not None:
            around = block.creator
            while around is not None and around.parent is not None:  # not the file's top level: that is seen
                if name in around.vars:
                    return CompileError(line, f"'{name}' is a variable of the code around this block, which "
                                              f"a block doesn't see; give the block that frame: "
                                              f"frame if ... [ pass | pass.{name} ... ]")
                around = around.parent
            block = block.creator
        return CompileError(line, f"'{name}' is used before its let")

    def check(self):
        for module, scope in zip(self.modules, self.scopes):
            self.check_stmts(module.stmts, scope)
        # Methods no call reached are still checked: on each copy of the class
        # that defines them, which they may send what only the copies understand,
        # or on the class itself if it has none. Not on one with a parameter still
        # unbound: those are checked per binding. Nor is one taking a block or a
        # parameter without a class: it is checked with each one it is given.
        for (cls, name), block in self.classes.methods.items():
            if self.classes.unbound(cls) or {None, "Block"} & set(block.param_classes[1:]):
                continue
            if any(n == name and self.classes.inherits(c, cls) for n, c, *_ in self.checked_methods):
                continue  # a call reached it, on the class or a copy
            copies = [c for c in self.classes.parent
                      if c != cls and self.classes.inherits(c, cls) and not self.classes.unbound(c)
                      and self.classes.find_method(c, name) is block]
            for owner in copies or [cls]:
                declared = [self.classes.resolve(owner, c) or OBJECT for c in block.param_classes[1:]]
                journal, self.journal = self.journal, []
                try:
                    self.check_method(name, owner, declared, block.line)
                except OutsideGenerator:
                    # It yields, and no generator calls it: nothing runs it.
                    for block_id, instance in self.journal:
                        self.method_instances[block_id].remove(instance)
                finally:
                    self.journal = journal
        for gen, passed, line in self.pass_sites:
            late = set(self.passes.get(gen, {})) - passed
            if late:
                request = sorted(late)[0]
                raise CompileError(line, f"a {gen} stepped here can also yield {request} (line "
                                         f"{int(self.passes[gen][request][1])}), which is checked after this "
                                         "step; make that generator before stepping one")
        # A format no append reached is still checked, on the class it is given to.
        for cls, block in self.classes.formats:
            if cls not in self.format_scopes:
                frames = len(self.classes.frames)
                scope = self.check_format(block, cls)
                if len(self.classes.frames) > frames:  # kept: its frames are classes the program has
                    self.format_scopes[cls] = (block, scope)

    def format_for(self, cls):
        """The format block append runs for a value of cls: the last one given to
        cls or its nearest ancestor that has one, or None."""
        c = cls
        while c:
            found = [block for k, block in self.classes.formats if k == c]
            if found:
                return found[-1]
            c = self.classes.parent.get(c)
        return None

    def need_format(self, cls, line):
        """The format append runs for a value of cls, checked once per class. A
        box is written by the format of the class it holds, Nil as nil."""
        if self.classes.dynamic(cls) or cls == "Nil":
            return
        if self.classes.is_address(cls):  # every copy of Address is written as one
            cls = "Address"
        if cls in self.format_scopes:
            return
        block = self.format_for(cls)
        if block is None:
            raise CompileError(line, f"append: {cls} has no format")
        self.format_scopes[cls] = (block, None)  # a format may append its own class
        self.format_scopes[cls] = (block, self.check_format(block, cls))

    def check_format(self, block, cls):
        """Check a format block for one class, as a method is checked per class.
        Returns the scope it was checked in."""
        scope = Scope(self.home(block), cls=cls)
        scope.receiver_name = block.val[0][0]
        scope.vars.update(zip(block.val[0], ["String", cls]))
        loops, self.loops = self.loops, 0
        self.check_stmts(block.val[1], scope)
        self.loops = loops
        return scope

    def check_stmts(self, stmts, scope):
        # A literal adds statements around the one it is in: the walk goes on
        # after that one, wherever it is now.
        k = 0
        while k < len(stmts):
            s = stmts[k]
            self.statements.append((stmts, s))
            try:
                self.check_stmt(s, scope)
            except CompileError as e:
                if getattr(e, "site", None) is None:
                    e.site = scope  # where it failed: a method's body, or a block's
                raise
            finally:
                self.statements.pop()
            k = next(n for n, other in enumerate(stmts) if other is s) + 1

    def check_stmt(self, s, scope):
        kind = s.target[0]
        if kind == "class":
            return  # gathered by Classes; method bodies are checked per call
        if kind == "import":  # imported values are copies, of the exporter's classes
            _, exporter, pairs = s.target
            for name, alias in pairs:
                if not name[0].isupper():
                    scope.vars[alias] = self.scopes[exporter].vars.get(name, OBJECT)
                    self.scopes[exporter].shared.add(name)
            return
        if kind == "control":
            for m in s.msgs:
                self.check_control(m, scope)
            return
        if s.let:
            name, value = s.let
            first = s.words[0] if s.words else s.msgs[0] if s.msgs else None
            given = first is not None and getattr(first, "val", getattr(first, "name", None)) == ":="
            if (given and value.kind == "name" and value.val[0].isupper()
                    and self.class_named(value.val, scope, value.line) in self.classes.closed):
                # let state State := playing: a closed Object without nil starts as
                # the value given, so it needs no prototype.
                t = self.class_named(value.val, scope, value.line)
            else:
                t = self.type_of(value, scope)
            if is_block(t):
                raise CompileError(s.line, f"let {name}: a block is not kept; it goes to do, to a Block "
                                           "parameter, or to map, fold and find")
            if t in self.classes.frames:
                raise CompileError(s.line, f"let {name}: a frame is never copied; it is given to a message")
            if self.alias(scope, name) is not None:
                raise CompileError(s.line, f"let {name}: {name} is destructured from a parameter of the block; "
                                           "change it, or give the new variable another name")
            old = scope.vars.get(name)
            if old is not None and not self.same(old, t):
                raise CompileError(s.line, f"let {name}: it holds {name_of(old)}, cannot hold {name_of(t)}")
            if old is None or old == OBJECT:
                scope.vars[name] = t
        if kind in ("var", "path"):
            found = self.alias(scope, s.target[1])
            if found is not None:
                rest = s.target[2] if kind == "path" else []
                s.target = ("path", found[0], found[1:] + rest)
                kind = "path"
        first = s.words[0] if s.words else s.msgs[0] if s.msgs else None
        word = None if first is None else getattr(first, "val", getattr(first, "name", None))
        through_union = []

        def replacing(member, union):
            """Whether the statement replaces the narrowed value: := does, and so
            does a method of its union, which takes the box."""
            if word == ":=":
                return True
            if self.classes.find_method(member, word) is not None or word in BUILTINS:
                return False
            if union in self.classes.closed and self.classes.find_method(union, word) is not None:
                through_union.append(member)
                return True
            return False

        if kind == "var":
            t = self.path_type(s.target[1], [], scope, s.line, replacing, key=s.target)
        else:
            _, root, segs = s.target
            t = self.path_type(root, segs, scope, s.line, replacing)
        for n in self.narrowings:
            if n.ended_in is not None and not n.active and n.ended_by is None:
                n.ended_by = word
                self.check_loop_end(n, s.line)
        root = s.target[1]
        if root not in ("frame", scope.receiver_name) and scope.lookup(root) in self.classes.frames:
            raise CompileError(s.line, f"{root} is a frame given as an argument: it is read, not changed; "
                                       "a frame is changed by the block it is the receiver of")
        self.split_chain(s, t)
        if through_union and s.msgs:
            s.msgs[0].narrowed_from = through_union[0]  # the receiver was narrowed to it
        for position, m in enumerate(s.msgs):
            self.check_msg(t, m, scope)
            if position > 0:
                self.check_reads_receiver(s, m, s.msgs[position - 1])

    def check_loop_end(self, n, line):
        """A replacement that ends a narrowing in a loop: the loop runs again,
        so a read of the path before it, in that loop, would see whatever
        replaced it."""
        for loop in n.ended_in:
            if any(loop in read for read in n.reads):
                raise CompileError(line, f"{n.ended_by}: the loop around this read the value as {n.cls} "
                                         "before; the next time round, it may be another class. Match "
                                         "again inside the loop")

    def check_reads_receiver(self, s, m, before):
        """Past the first message of a chain, an argument may not read the
        path the chain is sent to: an earlier message has changed it, as in
        `state := Over fromPlaying state`, where the argument reads the new
        prototype, not the old state. The frame is never replaced."""
        receiver = (s.target[1], s.target[2] if s.target[0] == "path" else [])
        if receiver[0] == "frame":
            return
        for a in m.args:
            if a.kind == "name":
                read = (a.val, [])
            elif a.kind == "path":
                read = (a.val[0], a.val[1])
            else:
                continue
            if read[0] != receiver[0]:
                continue
            shorter = min(len(read[1]), len(receiver[1]))
            if all(str(x) == str(y) for x, y in zip(read[1][:shorter], receiver[1][:shorter])):
                shown = lambda path: path[0] + "".join(str(g) if isinstance(g, Index) else "." + g for g in path[1])
                raise CompileError(a.line, f"{m.name} {shown(read)}: reads {shown(receiver)} after {before.name} "
                                           f"has changed it; to read it as it was, keep it with let before "
                                           "the chain")

    def split_chain(self, s, t):
        """Split a statement's words into messages to its receiver, of class t:
        each message takes as many arguments as t's method of that name has
        parameters after the receiver, or as the built-in message takes. A
        statement checked again, in a method checked for another class, must
        split the same way."""
        if s.words is None:
            return
        msgs, k, words = [], 0, s.words
        while k < len(words):
            w = words[k]
            if w.kind in ("int", "float") and w.val < 0:
                raise CompileError(w.line, f"expected a message, got the number {w.val}; "
                                           f"to subtract, write - {-w.val}")
            if w.kind not in ("name", "op"):
                what = "a block" if w.kind == "block" else repr(w.val)
                raise CompileError(w.line, f"expected a message, got {what}")
            name = w.val
            if (name in CONTROL and name not in CONTROL_MESSAGES) or name == "define" or name in CLASS_MESSAGES:
                raise CompileError(w.line, f"'{name}' is not a message for values")
            if name in ("do", "match") or (name == "run" and self.classes.is_generator(t)):
                # x do f a b: the block, then the rest of the statement; so is
                # a generator's run, whose block takes what follows it
                n = len(words) - k - 1
                if n == 0 or (name == "run" and n < 2):
                    raise CompileError(w.line, f"missing argument for '{name}'")
            else:
                n = self.arity(t, name, w.line)
            args = words[k + 1:k + 1 + n]
            if len(args) < n:
                raise CompileError(w.line, f"missing argument for '{name}'")
            for a in args:
                if a.kind == "op":
                    raise CompileError(a.line, f"expected an argument for '{name}', got {a.val!r}")
            if name == "is" and not (args[1].kind == "name" and args[1].val[0].isupper()):
                raise CompileError(w.line, f"expected a class, got {args[1].val!r}")
            msgs.append(Msg(name, args, w.line, w.col))
            k += 1 + n
        shape = [(m.name, len(m.args)) for m in msgs]
        if s.msgs and s.msgs[0].name is not None:  # split before, for another class
            if [(m.name, len(m.args)) for m in s.msgs] != shape:
                raise CompileError(s.line, f"this chain reads differently for {name_of(t)} than for the "
                                           "class it was first checked with")
            return
        s.msgs = msgs

    def arity(self, t, name, line):
        """How many arguments the message name takes, sent to a value of class t."""
        if isinstance(t, str) and (not self.classes.dynamic(t) or t in self.classes.closed):
            block = self.classes.find_method(t, name)
            if block is not None:
                return len(block.val[0]) - 1
            if self.classes.shared_method(t, name):
                return len(self.classes.find_method(self.classes.closed[t][0], name).val[0]) - 1
        if name == "step" and self.classes.is_generator(t) and self.classes.generator_of(t):
            return 0 if self.classes.generator_of(t)[1] == "Nil" else 1  # the answer
        if name in BUILTINS:
            return BUILTINS[name]
        if name in CONVERSIONS and self.classes.base(t) == CONVERSIONS[name]:
            return 1
        self.opaque(t, line, name)
        raise CompileError(line, f"{name_of(t)} does not understand '{name}'")

    # -- expressions

    def type_of(self, a, scope):
        """The class of an argument."""
        if a.kind == "int":
            return "Int"
        if a.kind == "float":
            return "Float"
        if a.kind == "str":
            return "String"
        if a.kind == "path":
            found = self.alias(scope, a.val[0])
            if found is not None:
                a.val = (found[0], found[1:] + a.val[1])
            return self.path_type(a.val[0], a.val[1], scope, a.line)
        if a.kind == "block":
            params, stmts = a.val
            if params is None:
                raise CompileError(a.line, "a block takes parameters, its receiver first: [ pass | ... ]")
            return ("Block", a, scope)
        name = a.val
        if name in LITERALS:
            return {"true": "Bool", "false": "Bool", "nil": "Nil"}[name]
        if name[0].isupper():  # a class used as a value: a copy of its prototype
            name = self.class_named(name, scope, a.line)
            if name in self.classes.parent and not self.classes.has_prototype(name):
                raise CompileError(a.line, f"{name} is abstract: it has no instance to copy"
                                           f"{self.classes.abstract_reason(name)}")
            return name
        if name == "frame":
            return self.frame_class(scope)
        found = self.alias(scope, name)
        if found is not None:  # from now on a path through the receiver
            a.kind, a.val = "path", (found[0], found[1:])
            return self.path_type(a.val[0], a.val[1], scope, a.line)
        return self.path_type(name, [], scope, a.line, key=a)

    # -- literals

    def literal_class(self, t, name, k, line):
        """The class a literal given as argument k of message name, to a t, is
        to be: the receiver's for :=, its element class for push, or the
        parameter's declared class."""
        if name == ":=":
            return t
        if name == "push" and self.classes.is_array(t):
            return self.classes.element(t)
        block = self.classes.find_method(t, name) if isinstance(t, str) else None
        declared = block.param_classes[k + 1] if block is not None and k + 1 < len(block.param_classes) else None
        if declared is not None and declared != "Block":
            return self.classes.resolve(t, declared) or declared
        raise CompileError(line, f"{name}: a literal needs to know its class: give it with := to a variable "
                                 "that has one, to push, or to a parameter declared with one")

    def literal(self, a, want, scope):
        """The literal a, of class want, as a hidden variable: statements that
        make it go before the statement it is in, checked now, and one after
        it lets go of the value. Returns the argument naming it."""
        if want in self.classes.closed:
            want = self.literal_member(a, want)
        stmts, current = self.statements[-1]
        self.literals += 1
        hidden = f"literal{self.literals}__"
        line = a.line

        def name(text):
            return Arg("name", text, line)

        def add(stmt):
            stmts.insert(next(n for n, other in enumerate(stmts) if other is current), stmt)
            self.check_stmt(stmt, scope)

        add(Stmt(("var", hidden), (hidden, name(want)), [], line, []))
        if a.kind == "array":
            if not self.classes.is_array(want):
                raise CompileError(line, f"[ ... ]: this is {name_of(want)}, not an array")
            element = self.classes.element(want)
            for value in a.val:
                if value.kind in ("array", "record"):
                    value = self.literal(value, element, scope)
                add(Stmt(("var", hidden), None, [], line, [Arg("name", "push", line), value]))
        else:
            if not self.classes.is_record(want):
                raise CompileError(line, f"{{ ... }}: this is {name_of(want)}, not a record")
            for field, value, (at_line, at_col) in a.val:
                found = self.classes.field(want, field)
                if found is None:
                    raise CompileError(at_line, f"{{{field}: ...}}: {name_of(want)} has no field {field}")
                if value.kind in ("array", "record"):
                    value = self.literal(value, found[1], scope)
                # At the field's name: where the language server notes the field.
                add(Stmt(("path", hidden, [field]), None, [], at_line, [Arg("op", ":=", at_line), value], at_col))
        # Once the statement has taken the value, the hidden variable holds it
        # no longer, so a change to it copies nothing.
        after = Stmt(("var", hidden), None, [], line, [Arg("op", ":=", line), name(want)])
        stmts.insert(next(n for n, other in enumerate(stmts) if other is current) + 1, after)
        return Arg("name", hidden, line)

    def literal_member(self, a, union):
        """Of a closed Object, the one record class a record literal's fields
        fit."""
        if a.kind != "record":
            raise CompileError(a.line, f"[ ... ]: a literal for {name_of(union)} is a record literal")
        given = {field for field, _, _ in a.val}
        fitting = [member for member in self.classes.closed[union] if self.classes.is_record(member)
                   and given <= {f for f, _ in self.classes.fields.get(member, ())}]
        if len(fitting) != 1:
            which = "none does" if not fitting else " and ".join(name_of(m) for m in fitting) + " both do"
            raise CompileError(a.line, f"{{ ... }}: of {name_of(union)}, a record literal must fit one record "
                                       f"class with those fields, and {which}")
        return fitting[0]

    # -- destructuring

    def reach(self, t, name):
        """The path segments from a value of class t to its variable or field
        name: [name], or longer through a frame whose block destructured name
        from one of its parameters. None if t has no such name."""
        if t in self.classes.frames:
            frame = self.classes.frames[t]
            if name in frame.vars:
                return [name]
            for hidden, names in frame.destructures.items():
                if names == "*" or name in names:
                    rest = self.reach(frame.vars[hidden], name)
                    if rest is not None:
                        return [hidden] + rest
            return None
        if isinstance(t, str) and self.classes.is_record(t) and self.classes.field(t, name):
            return [name]
        return None

    def receiver_kind(self, t):
        return "the frame" if t in self.classes.frames else name_of(t)

    def alias(self, scope, name):
        """The path a name destructured in scope stands for: a parameter's
        variable or field, as [root, segment, ...]. None if it isn't one."""
        if name in scope.vars:
            return None
        for hidden, names in scope.destructures.items():
            if names == "*" or name in names:
                rest = self.reach(scope.vars[hidden], name)
                if rest is not None:
                    return [hidden] + rest
        return None

    def not_destructured(self, scope, name, line, what):
        """call and receive declare the variable they fill, as let does: one
        named like a destructured name would hide it, and the answer would
        never reach the variable outside the block."""
        if self.alias(scope, name) is not None:
            raise CompileError(line, f"{what} into {name}: {name} is destructured from a parameter of the "
                                     f"block; {what} into a new variable, then assign it to {name}")

    def class_named(self, name, scope, line):
        """What a class name means here: in a method, one of its receiver's class
        parameters means its binding."""
        if name in self.classes.parent or name not in self.classes.all_params():
            return name
        cls = scope.receiver_class()
        found = self.classes.resolve(cls, name) if cls and self.classes.is_param(cls, name) else None
        if found is None:
            raise CompileError(line, f"{name} is a class parameter: it means a class only in a method "
                                     "of a class it is bound in")
        return found

    def path_type(self, root, segs, scope, line, replacing=None, key=None):
        """The class of the value root.segs names. Where it walks a path that
        is narrowed, the box there is the narrowed class; unless the path ends
        there and replacing(narrowed class, union) says the statement replaces
        that box, which ends the narrowing. Narrowing is recorded under key,
        the node: segs, unless given."""
        key = segs if key is None else key
        home = scope
        while home is not None and root not in home.vars:
            home = home.parent
        t = self.frame_class(scope) if root == "frame" else home.vars[root] if home else None
        if t is None:
            raise self.unknown(root, scope, line)

        def narrow(n, position, union):
            if position == len(segs) - 1 and replacing is not None and replacing(n.cls, union):
                n.active = False
                n.ended_in = self.repeating[n.outside:]
                return union
            n.reads.append(list(self.repeating))
            self.narrowed.setdefault(id(key), (key, {}))[1][position] = n.cls
            return n.cls

        def again(position, union):
            """As recorded, for a path typed again after it was checked."""
            recorded = self.narrowed.get(id(key))
            if recorded is not None and recorded[0] is key and position in recorded[1]:
                return recorded[1][position]
            return union

        following = []  # [narrowing, steps matched so far]
        if root != "frame":
            for n in self.narrowings:
                if n.active and n.home is home and str(n.steps[0]) == root:
                    if len(n.steps) == 1:
                        t = narrow(n, -1, t)
                    else:
                        following.append([n, 1])
            t = again(-1, t)
        k = 0
        while k < len(segs):
            g = segs[k]
            k += 1
            before = t
            t = self.step_type(t, g, segs, k, root, scope, line)
            if t is None:  # a destructured name, put back as the path it stands for
                t = before
                k -= 1
                continue
            entered = self.classes.frames.get(before)
            if entered is not None:
                following += [[n, 0] for n in self.narrowings if n.active and n.home is entered]
            t = again(k - 1, t)
            still = []
            for n, matched in following:
                if str(n.steps[matched]) != str(g):
                    continue
                if matched + 1 < len(n.steps):
                    still.append([n, matched + 1])
                else:
                    t = narrow(n, k - 1, t)
            following = still
        return t

    def step_type(self, t, g, segs, k, root, scope, line):
        """The class one step g, at segs[k - 1], leads to from t; None where g
        was a destructured name, replaced in segs by its path."""
        if isinstance(g, Index) and not self.classes.is_array(t):
            self.opaque(t, line, str(g))
            raise CompileError(line, f"{g}: only an array is indexed, not {name_of(t)}")
        if t in self.classes.frames:  # a variable of that frame
            found = self.classes.frames[t].vars.get(g)
            if found is None:
                # One its block destructured: the path goes on through that block's receiver.
                through = self.reach(t, g)
                if through is None:
                    raise CompileError(line, f"the frame has no variable '{g}'")
                segs[k - 1:k] = through
                return None
            t = found
        elif self.classes.is_array(t):
            if g == "length":
                return "Int"
            if not isinstance(g, Index):
                before = "".join(str(x) if isinstance(x, Index) else f".{x}"
                                 for x in segs[:k - 1] if not is_hidden(x))
                shown = (root if not is_hidden(root) else "") + before
                shown = shown.lstrip(".")
                raise CompileError(line, f"an index goes in brackets: {shown}[{g}], not {shown}.{g}")
            self.expect_reads("Int", self.type_of(g.arg, scope), line, f"index {g}")
            t = self.classes.element(t)
        elif self.classes.is_record(t):
            f = self.classes.field(t, g)
            if f is None:
                raise CompileError(line, f"{t} has no field '{g}'")
            t = f[1]
        elif self.classes.is_generator(t) and g in ("yielded", "done"):
            t = self.classes.generator_of(t)[0] if g == "yielded" else "Bool"
        elif isinstance(g, str) and t in self.classes.closed and self.classes.shared_field(t, g):
            t = self.classes.shared_field(t, g)  # every class has it: read and changed in the box
        else:
            if isinstance(g, str) and t in self.classes.closed:
                lacking = [m for m in self.classes.closed[t]
                           if not (self.classes.is_record(m) and self.classes.field(m, g))]
                if lacking and len(lacking) < len(self.classes.closed[t]):
                    raise CompileError(line, f".{g}: {' and '.join(lacking)}, of {name_of(t)}, "
                                             f"{'has' if len(lacking) == 1 else 'have'} no field {g}; match "
                                             "it first, as in: frame match value  Point [ { value } | ... ]")
            self.opaque(t, line, f".{g}")
            raise CompileError(line, f"cannot step into {name_of(t)} with .{g}")
        return t

    # -- blocks with parameters

    def check_function(self, fn, param_types, line, what, accepts=None, generator=False):
        """Check a block with parameters, given the classes of its parameters.
        A block runs in the actor that made it, so receive there gets what that
        actor takes, unless accepts (a run block's) says otherwise. Its yields
        go where its creator's do, unless generator (a run block's: a
        generator class, or None for an actor's) says otherwise."""
        if not is_block(fn):
            raise CompileError(line, f"{what}: expected a block with parameters, got {name_of(fn)}")
        _, arg, creator = fn
        if accepts is None:
            accepts = creator.accepts
        if generator is False:
            generator = creator.generator
        params, stmts = arg.val
        if len(params) != len(param_types):
            def count(n):
                return f"{n} parameter{'' if n == 1 else 's'}"
            # Reported at the block: the message running it may be in a library.
            given = " ".join(name_of(t) for t in param_types)
            raise CompileError(arg.line, f"the block needs {count(len(param_types))}, it has {len(params)}: "
                                         f"{what} runs it with {given}")
        # Where a message gives the block its classes, a declared class must say the same.
        for p, declared, given in zip(params, arg.param_classes or [], param_types):
            if declared and declared != name_of(given):
                raise CompileError(line, f"{what}: {p} is declared {declared}, but here it is {name_of(given)}")
        key = (id(arg), id(creator), tuple(map(name_of, param_types)), accepts, generator)
        if key in self.checked_blocks:
            return
        self.checked_blocks.add(key)
        # A block sees its parameters and its file's top level, not its creator's variables.
        top = creator
        while top.parent is not None:
            top = top.parent
        scope = Scope(top, accepts, cls=creator.receiver_class(), creator=creator)
        scope.generator = generator
        scope.receiver_name = params[0]
        scope.vars.update(zip(params, param_types))
        scope.destructures = arg.destructures
        for hidden, names in arg.destructures.items():
            given = scope.vars[hidden]
            for name in names if names != "*" else ():
                if self.reach(given, name) is None:
                    raise CompileError(arg.line, f"{{ {name} }}: {self.receiver_kind(given)} "
                                                 f"has no '{name}'")
        self.block_scopes.setdefault((id(arg), id(creator)), []).append(scope)
        loops, self.loops = self.loops, 0  # its own frame: no loop of ours to stop
        self.check_stmts(stmts, scope)
        self.loops = loops

    def check_method(self, name, cls, arg_types, line, arg_nodes=(), generator=None):
        """Check a call of a method, made where generator (a class, or None)
        runs. Returns whether that version of the method yields: None while
        that isn't known yet, inside its own first check."""
        block = self.classes.find_method(cls, name)
        if block is None:
            raise CompileError(line, f"{cls} does not understand '{name}'")
        params, stmts = block.val
        # A parameter's class may be one of cls's parameters: here it means its binding.
        # One without a class takes the class it is given.
        declared = [c if c in (None, "Block") else self.classes.resolve(cls, c) or OBJECT
                    for c in block.param_classes[1:]]
        nodes = list(arg_nodes) + [None] * (len(arg_types) - len(arg_nodes))
        for p, want, got, node in zip(params[1:], declared, arg_types, nodes):
            if want is None:
                continue
            if want == "Block":
                if not is_block(got):
                    raise CompileError(line, f"{name}: {p} is a Block, got {name_of(got)}")
                continue
            if not self.classes.dynamic(want):
                self.opaque(got, line, f"{name}: {p}")
            if self.classes.base(want) == "Byte" or not self.fits(want, got):
                self.expect_store(want, got, node, line, f"{name}: {p}")
        # The body is checked once per receiver class, with the declared classes,
        # and once per block given to a Block parameter (it runs that block) and
        # per class given to a parameter without one.
        types, given = [cls], []
        for want, got in zip(declared, arg_types):
            types.append(got if want in (None, "Block") else want)
            if want in (None, "Block"):
                given.append(got)
        given = tuple(given)
        # A version that yields is checked once per generator class it yields
        # to; the first check, with its caller's, says whether it does.
        base = (name, cls, tuple(map(use_key, given)))
        yields = self.method_yields.get(base)
        if yields is False:
            return False
        if yields and generator is None:
            raise OutsideGenerator(line, f"{name} yields, so it runs only in a generator's block, "
                                         "or in a method one runs")
        key = base + (generator,) if yields else base
        if key in self.checked_methods:
            return yields
        self.checked_methods.add(key)
        scope = Scope(self.home(block), cls=cls)
        scope.generator = generator
        scope.method_name, scope.called_at = name, line
        scope.receiver_name = params[0]
        scope.vars.update(zip(params, types))
        instance = (cls, given, scope)
        self.method_instances.setdefault(id(block), []).append(instance)
        if self.journal is not None:
            self.journal.append((id(block), instance))
        loops, self.loops = self.loops, 0
        # A receiver declared narrower than its union starts narrowed.
        narrowing = None
        if block.param_classes[0]:
            narrowing = Narrowing(scope, [params[0]], block.param_classes[0], len(self.repeating))
            self.narrowings.append(narrowing)
        try:
            self.check_stmts(stmts, scope)
        except CompileError as e:
            # Checked for classes the call gave it: the call says where they came from.
            untyped = [(p, got) for p, want, got in zip(params[1:], declared, arg_types) if want is None]
            # Not in a block the caller wrote and gave it: there, the error is the caller's own.
            site = getattr(e, "site", None)
            while site is not None and site is not scope:
                site = site.creator
            if (untyped or given) and site is scope:
                where = getattr(line, "file", None)
                said = ", ".join(f"{p} {name_of(got)}" for p, got in untyped)
                e.chain.append((f"in {name_of(cls)} {name}{', given ' + said if said else ''}, called at "
                                f"{where + ', ' if where else ''}line {int(line)}", line))
            e.site = None  # from here, the statement making this call is where it failed
            # A method of another file, failing for what this call gives it: the
            # call is where to look, and the method's line says why.
            if e.file == getattr(line, "file", None):
                raise
            moved = type(e)(line, f"{name}: {e.msg} (at {e.file or 'the main file'}, line {int(e.line)})")
            moved.chain = e.chain
            raise moved
        finally:
            if narrowing is not None:
                self.narrowings.remove(narrowing)
        self.loops = loops
        if key == base:
            self.method_yields[base] = scope.yields
            if scope.yields:
                self.checked_methods.add(base + (generator,))
        return scope.yields

    def mark_yields(self, scope):
        """Something in scope yields: so does each scope it is written in, up to
        its method or file."""
        while scope is not None:
            scope.yields = True
            scope = scope.creator

    # -- messages

    def check_body(self, a, scope, loop=False):
        """A body: statements of this scope. In a loop's body, stop ends the loop."""
        self.loops += loop
        if loop:
            self.repeating.append(object())
        try:
            self.check_stmts(a.val[1], scope)
        finally:
            if loop:
                self.repeating.pop()
        self.loops -= loop

    def check_control(self, m, scope):
        """Control flow statements."""
        a = m.args
        if m.name in ("if", "unless"):
            self.expect("Bool", self.type_of(a[0], scope), m.line, f"{m.name} condition")
            self.check_body(a[1], scope)
        elif m.name == "ifElse":
            self.expect("Bool", self.type_of(a[0], scope), m.line, f"{m.name} condition")
            # Only one body runs: each starts narrowed as before the ifElse, and
            # a narrowing either ends is ended after it.
            before = [(n, n.active, n.ended_in, n.ended_by) for n in self.narrowings]
            self.check_body(a[1], scope)
            first = [(n.active, n.ended_in, n.ended_by) for n, *_ in before]
            for n, active, ended_in, ended_by in before:
                n.active, n.ended_in, n.ended_by = active, ended_in, ended_by
            self.check_body(a[2], scope)
            for (n, *_), (active, ended_in, ended_by) in zip(before, first):
                if n.active and not active:
                    n.active, n.ended_in, n.ended_by = active, ended_in, ended_by
        elif m.name == "loop":
            self.check_body(a[0], scope, loop=True)
        elif m.name == "for":
            name = a[0].val
            elem = self.classes.source_element(self.type_of(a[1], scope))
            if elem is None:
                raise CompileError(m.line, f"for: expected an array, a Range, a String or a generator "
                                           f"stepped with nothing to step through, "
                                           f"got {name_of(self.type_of(a[1], scope))}")
            old = scope.vars.get(name)
            if old is not None and not self.same(old, elem):
                raise CompileError(m.line, f"for {name}: it holds {name_of(old)}, cannot hold {name_of(elem)}")
            if old is None or old == OBJECT:
                scope.vars[name] = elem
            self.check_body(a[2], scope, loop=True)
            source = self.type_of(a[1], scope)
            if self.classes.is_generator(source):
                self.check_step(source, scope, m.line, "for")
        elif m.name == "stop":
            if not self.loops:
                raise CompileError(m.line, "stop: only inside the body of a loop or a for")
        elif m.name == "yield":
            self.check_yield(m, scope)
        elif m.name in ("send", "call"):
            self.check_wait(scope, m.line, m.name)
            if m.name == "call":
                self.not_destructured(scope, a[2].val, m.line, "call")
            to = self.type_of(a[0], scope)
            self.expect_address(to, m.line, m.name)
            want, given = self.classes.accepts(to), self.type_of(a[1], scope)
            if not self.fits(want, given):
                raise CompileError(m.line, f"{m.name}: {a[0].val if a[0].kind == 'name' else 'it'} takes "
                                           f"{name_of(want)}, not {name_of(given)}")
            if m.name == "call" and a[2].val not in scope.vars:
                scope.vars[a[2].val] = OBJECT  # an address says what it takes, not what it answers
        elif m.name == "receive":
            self.check_wait(scope, m.line, "receive")
            for variable in a[:2]:
                self.not_destructured(scope, variable.val, m.line, "receive")
            name = a[0].val
            if name not in scope.vars:
                scope.vars[name] = scope.accepts  # what the actor takes: checked as it comes
            if len(a) > 1:  # receive message sender
                old = scope.vars.get(a[1].val)
                if old is not None and old != "Address":
                    raise CompileError(m.line, f"receive {name} {a[1].val}: {a[1].val} holds {name_of(old)}, "
                                               "cannot hold the sender's Address")
                scope.vars[a[1].val] = "Address"
        elif m.name == "match":
            self.check_match(m, scope)
        elif m.name == "c":
            for name in c_names(a[0].val):
                if scope.lookup(name) is None:
                    raise CompileError(m.line, f"C text: ${name} is no variable here")

    def takes(self, yields, cls, arg=None):
        """Whether a generator yielding yields takes a yield of cls, rather
        than letting it pass out. A Wait only where it is named, not by an
        Object: it goes to the actor unless a generator says it handles it."""
        if cls == WAIT:
            return yields == WAIT or WAIT in self.classes.closed.get(yields, ())
        return self.stores(yields, cls, arg)

    def check_wait(self, scope, line, what):
        """receive, call or send: a yield of a Wait, answered with what was
        Received (nothing, for a send). It goes to the actor running this,
        unless a generator on the way names Wait."""
        gen = scope.generator
        if gen is None:
            raise OutsideGenerator(line, f"{what} goes through the actor running it, so it runs only in an actor")
        self.mark_yields(scope)
        yields, answers = self.classes.generator_of(gen)
        if self.takes(yields, WAIT):
            if answers != RECEIVED:
                raise CompileError(line, f"{what}: {gen} yields {WAIT}, so it is answered with {RECEIVED}, "
                                         f"not {answers}")
        else:
            self.add_pass(gen, WAIT, RECEIVED, line)

    def check_passing(self, m, scope, message):
        """yield message answer, where the generator's class doesn't name
        message's class: it passes out to whoever names it, and answer must
        already say what it is answered with."""
        gen = scope.generator
        yields = self.classes.generator_of(gen)[0]
        if not isinstance(message, str) or self.classes.dynamic(message) or message in self.classes.frames:
            self.expect_store(yields, message, m.args[0], m.line, f"yield: {gen} yields {yields}, so")
        answer = "Nil"
        if len(m.args) > 1:
            name = m.args[1].val
            answer = scope.vars.get(name)
            if answer is None:
                raise CompileError(m.line, f"yield: {gen} yields {yields}, not {message}, so this passes out "
                                           f"to a generator that yields {message}; give {name} its class "
                                           f"first (let {name} ...): it is what the answer must be")
        self.add_pass(gen, message, answer, m.line)

    def add_pass(self, gen, request, answer, line):
        """A generator of class gen can yield request, answered with answer."""
        known = self.passes.setdefault(gen, {})
        if request in known and known[request][0] != answer:
            raise CompileError(line, f"yield: a {gen} yields {request} answered with {name_of(known[request][0])} "
                                     f"at line {int(known[request][1])}, and with {name_of(answer)} here")
        known.setdefault(request, (answer, line))

    def check_step(self, gen, scope, line, what):
        """A generator of class gen is stepped here: what it yields that its
        class doesn't name is yielded here in turn, to the generator running
        this code. Its class answers it if it names it, else it passes on."""
        passing = self.passes.get(gen, {})
        self.pass_sites.append((gen, set(passing), line))
        if not passing:
            return
        outer = scope.generator
        for request, (answer, at) in passing.items():
            if outer is None or (outer == PROGRAM and request != WAIT):
                raise OutsideGenerator(line, f"{what}: a {gen} can yield {request} (line {int(at)}), which "
                                             f"{gen} doesn't name; it is stepped only in a generator whose "
                                             f"class names {request}")
            yields, answers = self.classes.generator_of(outer)
            if self.takes(yields, request):
                if answer != "Nil" and not self.fits(answer, answers):
                    raise CompileError(line, f"{what}: a {gen} can yield {request} (line {int(at)}), answered "
                                             f"with {name_of(answer)}; {outer} is answered with {answers}")
            else:
                self.add_pass(outer, request, answer, at)
        self.mark_yields(scope)

    def check_yield(self, m, scope):
        """yield message, or yield message answer: message goes to whoever steps
        the generator, as what it yields; the answer comes back as its answer
        class. In a generator's run block, the blocks written in it, and the
        methods they call, which yield to their caller's generator. An
        actor's own Program takes only what receive and call yield."""
        if scope.generator in (None, PROGRAM):
            method = scope
            while method.creator is not None:
                method = method.creator
            if method.method_name:
                raise OutsideGenerator(m.line, f"yield: {method.method_name} yields, so it runs only in a "
                                               f"generator's block, or in a method one runs; it is called "
                                               f"outside one at line {int(method.called_at)}")
            raise CompileError(m.line, "yield: only in a generator's block, the blocks written in it and "
                                       "the methods they call; as in: let numbers Numbers run 0 [ number | "
                                       "... yield number ]")
        self.mark_yields(scope)
        yields, answers = self.classes.generator_of(scope.generator)
        message = self.type_of(m.args[0], scope)
        if not self.takes(yields, message, m.args[0]):
            self.check_passing(m, scope, message)
            return
        if len(m.args) > 1:
            if answers == "Nil":
                raise CompileError(m.line, f"yield: {scope.generator} is answered with nothing; "
                                           f"yield {m.args[0].val if m.args[0].kind == 'name' else '...'} alone")
            name = m.args[1].val
            old = scope.vars.get(name)
            if old is not None and not self.same(old, answers):
                raise CompileError(m.line, f"yield: {name} holds {name_of(old)}, cannot hold {answers}")
            if old is None or old == OBJECT:
                scope.vars[name] = answers

    def check_match(self, m, scope):
        """match value, then cases. A case's class is one the value can be
        exactly; a closed Object's cases cover its classes, unless an else
        takes the rest, and a plain Object's need the else."""
        subject, cases = m.args[0], m.args[1:]
        t = self.type_of(subject, scope)
        if not self.classes.dynamic(t):
            raise CompileError(m.line, f"match: this is always {name_of(t)}; match takes an Object")
        seen, has_else = [], False
        for case, var, body in zip(cases[::3], cases[1::3], cases[2::3]):
            if case.kind == "symbol":  # else
                if has_else:
                    raise CompileError(case.line, "match: one else at most")
                has_else = True
            else:
                cls = case.val
                if has_else:
                    raise CompileError(case.line, f"match: {cls} comes after else, so it never runs")
                if cls in seen:
                    raise CompileError(case.line, f"match: {cls} twice")
                if not self.classes.holds(t, cls):
                    raise CompileError(case.line, f"match: {name_of(t)} cannot hold {cls}")
                if self.classes.dynamic(cls) or not self.classes.has_prototype(cls):
                    raise CompileError(case.line, f"match: no value is exactly {name_of(cls)}")
                seen.append(cls)
                if var.val:
                    if cls == "Nil":
                        raise CompileError(case.line, "match: Nil takes no parameter; it has nothing to hold")
                    old = scope.vars.get(var.val)
                    if old is not None and not self.same(old, cls):
                        raise CompileError(case.line, f"match: {var.val} holds {name_of(old)}, cannot hold {cls}")
                    if old is None or old == OBJECT:
                        scope.vars[var.val] = cls
            self.check_body(body, scope)
        if t == OBJECT:
            if not has_else:
                raise CompileError(m.line, "match: an Object can be any class; add an else [ ... ]")
        else:
            rest = [c for c in self.classes.closed[t] if c not in seen]
            if rest and not has_else:
                raise CompileError(m.line, f"match: {name_of(t)} can also be {' '.join(rest)}; "
                                           f"add {'their cases' if len(rest) > 1 else 'its case'} or an else [ ... ]")
            if not rest and has_else:
                raise CompileError(m.line, f"match: every class of {name_of(t)} has a case, so else never runs")

    def check_match_message(self, t, m, scope):
        """receiver match value, then cases: a class and a block run on the
        receiver with the value as that class, or else and a block run on the
        receiver. A closed Object's cases cover its classes, unless an else
        takes the rest; a plain Object's need the else."""
        subject = self.type_of(m.args[0], scope)
        if not self.classes.dynamic(subject):
            raise CompileError(m.line, f"match: this is always {name_of(subject)}; match takes an Object")
        # The path matched, from a variable of this frame: what a case narrows.
        a = m.args[0]
        steps = [a.val] if a.kind == "name" else [a.val[0]] + list(a.val[1]) if a.kind == "path" else None
        cases = m.args[1:]
        if not cases:
            raise CompileError(m.line, "match: expected cases, as in: frame match value  Int [ pass number | ... ]  "
                                       "else [ pass | ... ]")
        seen, has_else = [], False
        for k in range(0, len(cases), 2):
            case = cases[k]
            block = cases[k + 1] if k + 1 < len(cases) else None
            if case.kind != "name" or not (case.val == "else" or case.val[0].isupper()):
                raise CompileError(case.line, f"match: expected a class or else, got {case.val!r}")
            if block is None or block.kind != "block" or block.val[0] is None:
                raise CompileError(case.line, f"match: expected a block after {case.val}: "
                                              f"{case.val} [ {{ value }} | ... ]")
            if len(block.val[0]) > 1:
                matched = a.val if a.kind == "name" else "value"
                raise CompileError(block.line, f"match: a case's block takes the frame only; in it, "
                                               f"{matched} is {case.val}, and changes in place: "
                                               f"{case.val} [ {{ {matched} }} | ... ]")
            if case.val == "else":
                if has_else:
                    raise CompileError(case.line, "match: one else at most")
                has_else = True
                self.check_function(("Block", block, scope), [t], case.line, "match's else")
                continue
            cls = case.val
            if has_else:
                raise CompileError(case.line, f"match: {cls} comes after else, so it never runs")
            if cls in seen:
                raise CompileError(case.line, f"match: {cls} twice")
            if not self.classes.holds(subject, cls):
                raise CompileError(case.line, f"match: {name_of(subject)} cannot hold {cls}")
            if self.classes.dynamic(cls) or not self.classes.has_prototype(cls):
                raise CompileError(case.line, f"match: no value is exactly {name_of(cls)}")
            seen.append(cls)
            narrowing = None
            if cls != "Nil" and steps is not None:
                narrowing = Narrowing(scope, steps, cls, len(self.repeating))
                self.narrowings.append(narrowing)
            try:
                self.check_function(("Block", block, scope), [t], case.line, f"match's {cls} case")
            finally:
                if narrowing is not None:
                    self.narrowings.remove(narrowing)
        if subject == OBJECT:
            if not has_else:
                raise CompileError(m.line, "match: an Object can be any class; add an else [ pass | ... ]")
        else:
            rest = [c for c in self.classes.closed[subject] if c not in seen]
            if rest and not has_else:
                raise CompileError(m.line, f"match: {name_of(subject)} can also be {' '.join(rest)}; "
                                           f"add {'their cases' if len(rest) > 1 else 'its case'} or an else [ pass | ... ]")
            if not rest and has_else:
                raise CompileError(m.line, f"match: every class of {name_of(subject)} has a case, so else never runs")

    def check_msg(self, t, m, scope):
        name, line = m.name, m.line
        if name == "is":  # isPoint is v Point
            self.expect("Bool", t, line, "is receiver")
            self.type_of(m.args[0], scope)
            return
        if name == "match":
            self.check_match_message(t, m, scope)
            return
        for k, a in enumerate(m.args):
            if a.kind in ("array", "record"):
                m.args[k] = self.literal(a, self.literal_class(t, name, k, line), scope)
                # A statement checked again is split again from its words: it
                # finds the hidden variable there.
                words = self.statements[-1][1].words or []
                for n, word in enumerate(words):
                    if word is a:
                        words[n] = m.args[k]
        args = [self.type_of(a, scope) for a in m.args]
        # A frame given as the receiver is reached only through it: the C
        # compiler is told so.
        if t in self.classes.frames and any(isinstance(g, str) and g in self.classes.frames for g in args):
            raise CompileError(line, f"{name}: a message to a frame can't be given a frame too")
        if name in OPERATORS and isinstance(t, str) and self.classes.find_method(t, name):
            if self.check_method(name, t, args, line, m.args, scope.generator):  # the class's own operator
                self.mark_yields(scope)
            return
        # A block goes to a method's Block parameter, or to a message that runs it.
        runs = {"do": 0, "run": 1}
        for k, at in enumerate(args):
            if is_block(at) and name in BUILTINS and runs.get(name) != k:
                raise CompileError(line, f"{name}: a block goes only to do, to a Block parameter, "
                                         "or to run")
        own = isinstance(t, str) and t in self.classes.closed and self.classes.find_method(t, name)
        if isinstance(t, str) and self.classes.shared_method(t, name):
            # Every class has it: the compiled code matches the box's class, and
            # sends it to the value in the box.
            self.dispatches.add(id(m))
            for member in self.classes.closed[t]:
                if self.check_method(name, member, args, line, m.args, scope.generator):
                    self.mark_yields(scope)
            return
        if name != ":=" and not own:
            self.opaque(t, line, name)
        if name == ":=":
            if self.classes.dynamic(args[0]) and not self.classes.dynamic(t):
                self.opaque(args[0], line, ":=")
            if self.classes.base(t) in PRIMITIVE_BASES:
                self.expect_store(t, args[0], m.args[0], line, ":=")
            elif not self.same(t, args[0]):
                why = ""
                if self.classes.is_address(t) and self.classes.is_address(args[0]):
                    why = (f": {name_of(t)} may be sent {name_of(self.classes.accepts(t))}, "
                           f"and {name_of(args[0])} takes only {name_of(self.classes.accepts(args[0]))}")
                raise CompileError(line, f":=: this is {name_of(t)}, cannot hold {name_of(args[0])}{why}")
        elif name in ("+", "-", "*", "/"):
            # Ints or Floats, never mixed: convert with fromInt and fromFloat. An
            # operator reads any copy of its primitive; the receiver keeps its class.
            if self.classes.base(t) == "Float":
                self.expect_reads("Float", args[0], line, name)
            else:
                self.expect_reads("Int", t, line, f"{name} receiver (an Int, a Byte or a Float)")
                self.expect_reads("Int", args[0], line, name)
        elif name == "%":
            self.expect_reads("Int", t, line, "% receiver")
            self.expect_reads("Int", args[0], line, "%")
        elif name in OPS:
            self.expect_reads("Bool", t, line, f"{name} receiver")
            base = self.classes.base
            if name in ("==", "!="):
                addresses = self.classes.is_address(args[0]) and self.classes.is_address(args[1])
                numbers = all(base(a) in PRIMITIVE_BASES for a in args) and (
                    self.reads(base(args[0]), args[1]) or self.reads(base(args[1]), args[0]))
                if (not addresses and not numbers
                        and not self.same(args[0], args[1]) and not self.same(args[1], args[0])):
                    raise CompileError(line, f"{name}: cannot compare {name_of(args[0])} with {name_of(args[1])}")
            else:
                a, b = args
                if base(a) == "Float" or base(b) == "Float":
                    self.expect_reads("Float", a, line, name)
                    self.expect_reads("Float", b, line, name)
                else:
                    self.expect_reads("Int", a, line, name)
                    self.expect_reads("Int", b, line, name)
        elif name == "!":
            self.expect_reads("Bool", t, line, "!")
        elif name in ("&&", "||"):
            self.expect_reads("Bool", t, line, name)
            self.expect_reads("Bool", args[0], line, name)
        elif name in CONVERSIONS and CONVERSIONS[name] == self.classes.base(t):
            # cell fromInt player: between copies of one primitive
            self.expect_reads(CONVERSIONS[name], args[0], line, name)
        elif name == "do":  # x do f a b: the block runs on x, with a and b
            repeats = self.loops > 0  # inside a loop of the method running it
            if repeats:
                self.repeating.append(object())
            try:
                self.check_function(args[0], [t] + args[1:], line, "do")
            finally:
                if repeats:
                    self.repeating.pop()
        elif name == "run" and self.classes.is_generator(t):
            # The block runs on a copy of the value, with the arguments after it;
            # its yields go to this generator.
            if any(g in self.classes.frames for g in [args[0]] + args[2:]):
                raise CompileError(line, "run: a frame goes only where a receiver goes; "
                                         "a generator would outlive it")
            self.check_function(args[1], [args[0]] + args[2:], line, "run", OBJECT, t)
            self.check_step(t, scope, line, "run")
        elif name == "run":
            self.expect_address(t, line, "run receiver")
            # The block is the actor's: what it receives is what the address takes.
            self.check_function(args[1], [args[0]], line, "run", self.classes.accepts(t), PROGRAM)
        elif name == "step" and self.classes.is_generator(t) and not self.classes.find_method(t, name):
            answers = self.classes.generator_of(t)[1]
            if args:
                self.expect_store(answers, args[0], m.args[0], line, f"step: {t} is answered with {answers}, so")
            self.check_step(t, scope, line, "step")
        elif name in ("push", "pop", "put", "swap", "concat", "clear"):
            if not self.classes.is_array(t):
                raise CompileError(line, f"{name}: the receiver must be an array, got {name_of(t)}")
            elem = self.classes.element(t)
            if name in ("pop", "clear"):
                pass
            elif name == "concat":
                # The same class, so the elements are copied as they are.
                if args[0] != t:
                    raise CompileError(line, f"concat: expected {name_of(t)}, got {name_of(args[0])}")
            elif name == "push":
                self.expect_store(elem, args[0], m.args[0], line, f"push into {t}")
            elif name == "put":
                self.expect_reads("Int", args[0], line, "put index")
                self.expect_store(elem, args[1], m.args[1], line, f"put into {t}")
            else:
                self.expect_reads("Int", args[0], line, "swap")
                self.expect_reads("Int", args[1], line, "swap")
        elif name == "append":
            self.expect("String", t, line, "append")
            if isinstance(args[0], str):
                self.need_format(args[0], line)
        elif name == "appendFields":
            self.expect("String", t, line, name)
            a = args[0]
            if not self.classes.dynamic(a) and not self.classes.is_record(a):
                raise CompileError(line, f"appendFields: expected a record, got {name_of(a)}")
            elif not self.classes.dynamic(a):
                # Each field is written by its class's format.
                for n, _ in self.classes.fields[a]:
                    self.need_format(self.classes.field(a, n)[1], line)
        else:
            if not isinstance(t, str):
                raise CompileError(line, f"{name_of(t)} does not understand '{name}'")
            if own:
                # A union's method taking a receiver narrower than the union: the
                # receiver must be narrowed to that class where it is called.
                block = self.classes.find_method(t, name)
                wants = block.param_classes[0]
                holds = getattr(m, "narrowed_from", None)
                if wants and holds != wants:
                    said = holds or f"any of {' '.join(self.classes.closed[t])}"
                    raise CompileError(line, f"{name} takes its receiver as {wants}, and here it is {said}; "
                                             f"call it in a match case: {wants} [ {{ ... }} | ... {name} ... ]")
            if self.check_method(name, t, args, line, m.args, scope.generator):
                self.mark_yields(scope)


def check(modules, closed=None):
    checker = Checker(modules, closed or {})
    checker.check()
    return checker
