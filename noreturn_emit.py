"""The back end: C where every value has the C type of its class.

It takes the program as the checker left it, so every variable and argument
has a class, and emits plain C: Ints are int64_t, arrays are counted buffers of
their elements, and a method is one C function per class it was checked for,
called directly. What it doesn't cover yet is a compile error ("not supported
yet: ...").

A block with parameters is a C function: its receiver, its parameters, then
the values it uses from where it is written, copied when the block is made.
A method given a block is a version of its own, and do calls it.

`append x` calls the format of x's class, decided when compiling: the class's
last `format`, or its nearest ancestor's. A format is compiled once per class
it writes, like a method, so the prelude's Array format becomes one function
per array class. Int, Float, Bool and String, while they keep the prelude's
formats, are written directly by the runtime.

A record is a C struct, held inline. A class is "managed" if its values hold
counted buffers: arrays, Strings, and records with such fields. Managed classes
get _retain, _release and _assign functions; storing a value retains it.

String is Array of Byte, NrString in the runtime. A Byte is a uint8_t: C widens
it where an Int is wanted, and the checker lets an Int into one only through
fromInt or as a literal that fits. A literal is a buffer made where it is first
used and held there, shared by every copy.

An Object is a box (NrBox): the value's class and the value; NULL is nil. A
value is boxed where it meets an Object, and unboxed, its class checked at run
time, where an Object meets a class. A message to an Object is a dispatch
function: a switch on the box's class, each case the message compiled for that
class. The classes that meet Object are known only once the whole program is
generated, so the cases, and the boxes' own functions, are made last.

Code that can wait is resumable: a `receive`, a `call`, and a method or block
that reaches one through what it calls. Such a frame (a method's version, a
block, a module's top level) is a struct on the heap, holding its parameters,
variables and the temporaries that last across a wait, and a step function: a switch on where it stopped,
with a case after each wait. A wait in a called frame returns to the worker
and leaves the caller's frame where it is, so a pointer into it, such as a
method's receiver, stays good. Every frame above a waiting one waits too, so
all of them are on the heap. A function constructs such a frame from what the
plain function would take, and the caller enters it (nr_enter). Which frames
wait is found by generating the program, noting each frame that turned out to
wait though it wasn't known to, and generating again until none does.
"""
import re

from noreturnc import CONVERSIONS, OPERATORS, BUILTINS, OPS, PRIMITIVE_BASES, CompileError, c_string, let_targets
from noreturn_types import block_key, is_block, use_key
from noreturn_types import C_NAME_RE, Scope, c_names

# The messages that take a block, and what the block's receiver is.

# The C type of each built-in class the back end knows.
C_TYPES = {"Int": "int64_t", "Float": "double", "Bool": "uint8_t", "Byte": "uint8_t",
           "String": "NrString *", "Object": "NrBox *", "Address": "int64_t", "Nil": "void *"}
PROTOTYPES = {"Int": "0", "Float": "0.0", "Bool": "0", "String": "NULL",
              "Object": "NULL", "Address": "-1", "Nil": "NULL", "Byte": "0"}  # an Address is nowhere until actor binds it
SCALARS = ("Int", "Float", "Bool", "Address", "Byte")
# How a method named for an operator is spelled in its C function's name.
OPERATOR_NAMES = {"+": "plus", "-": "minus", "*": "times", "/": "over", "%": "mod",
                  "!": "not", "&&": "and", "||": "or", "<": "less", ">": "greater",
                  "<=": "atMost", ">=": "atLeast", "==": "equals", "!=": "differs"}


def int_literal(n):
    """An Int as C: the smallest has no literal of its own in C."""
    return "INT64_MIN" if n == -2 ** 63 else f"{n}LL"


def not_yet(line, what):
    return CompileError(line, f"not supported yet: {what}")


def dedent_c(text):
    """C text's lines, without the blank ones around them or their common indentation."""
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    margin = min((len(l) - len(l.lstrip(" ")) for l in lines if l.strip()), default=0)
    return [l[margin:].rstrip() for l in lines]


# Control statements that change variables they name: which arguments.
CHANGED_BY_CONTROL = {"for": (0,), "receive": (0, 1), "call": (2,), "yield": (1,)}


def changed_names(stmts, acc):
    """Every variable a frame's statements change: the root of a statement's
    receiver, a let's target or a for's variable, in bodies too."""
    for s in stmts:
        if s.target[0] in ("var", "path"):
            acc.add(s.target[1])
        for m in s.msgs:
            if s.target == ("control",) and m.name in ("for", "receive"):
                acc.update(a.val for a in m.args[:2 if m.name == "receive" else 1])
            if s.target == ("control",) and m.name == "call":
                acc.add(m.args[2].val)
            if s.target == ("control",) and m.name == "yield" and len(m.args) > 1:
                acc.add(m.args[1].val)
            if s.target == ("control",) and m.name == "match":
                acc.update(a.val for a in m.args[2::3] if a.val)
            if s.target == ("control",) and m.name == "c":  # C text: it may change any variable it names
                acc.update(c_names(m.args[0].val))
            for a in m.args:
                if a.kind == "block" and a.val[0] is None:
                    changed_names(a.val[1], acc)
    return acc


class Emitter:
    def __init__(self, comp, waiting=frozenset()):
        self.comp = comp
        self.waiting = waiting  # the keys of the frames that wait (Frame.key)
        self.missed = set()     # frames found to wait that weren't in waiting
        self.checker = comp.checker
        self.classes = comp.checker.classes
        self.functions = []  # (prototype, lines)
        self.types = []      # C lines declaring the program's classes, in the order they were created
        self.made = set()    # the classes declared so far
        self.pass_tags = {}  # a class a yield passes out with -> its number in NrGen's pass
        self.globals = []    # C declarations of exported values and methods' captures
        # (id of the method's block, class, use_keys of what it is given) -> C function
        self.method_names = {}
        self.block_frames = {}  # a block's key -> the Frame of its C function
        self.literals = {}  # text -> its static NrString
        self.box_prototypes = {}  # class -> its static box holding its prototype
        self.top_done = {}  # a module's scope -> its shared values, once its top level is generated
        # The top-level values methods read, or other modules import: members of
        # NrShared. [(member, C type, class)]
        self.shared = []
        # class -> (format block, its scope for the class, C function): those the
        # checker checked, and those a box's append needs.
        self.formats = {cls: (block, scope, f"nr_f_{cls}")
                        for cls, (block, scope) in self.checker.format_scopes.items()}
        self.dynamic = []  # classes that meet Object; NR_CLS_<class> is its position + 1, Nil 0
        self.union_fields = {}   # (closed Object, field, ref) -> the C function reaching it
        self.union_numbers = {}  # closed Object -> its number, in those functions' names
        self.appends = {}  # class -> C lines writing a box of it, for nr_append_Object
        self.equals = set()  # classes whose nr_eq_<class> is generated
        self.closed_checks = set()  # the nr_in_<closed Object> functions made
        self.compares_objects = False  # == on Objects: nr_eq_Object is generated last
        self.frame_types = []    # typedefs of the frames passed as values: nr_V_<frame class>
        self.frame_structs = []  # and their structs, made as their functions are generated
        self.counter = 0

    def new_name(self, prefix):
        self.counter += 1
        return f"{prefix}{self.counter}"

    def display(self, cls):
        return self.comp.display.get(cls, cls)

    # -- classes

    def dyn(self, cls):
        """Whether values of cls are boxes: Object, or a closed Object."""
        return self.classes.dynamic(cls)

    def pass_tag(self, cls):
        """The number NrGen's pass has while a yield of cls passes out."""
        return self.pass_tags.setdefault(cls, len(self.pass_tags) + 1)

    def plain(self, cls):
        """The class as C sees it. An address is a number whatever messages it
        takes, so every copy of Address is Address here: the checker has
        checked what is sent to it, and a box holding one is an Address's."""
        return "Address" if self.classes.is_address(cls) else cls

    def scalar(self, cls):
        """The class as C holds it: a copy of Int, Float, Byte or Bool is its
        primitive. Its methods, format and box are still its own."""
        cls = self.plain(cls)
        base = self.classes.base(cls)
        return base if base in PRIMITIVE_BASES else cls

    def frame_type(self, cls):
        """The C struct holding a frame's variables, for a frame passed as a value."""
        name = f"nr_V_{cls}"
        line = f"typedef struct {name} {name};"
        if line not in self.frame_types:
            self.frame_types.append(line)
        return name

    def ctype(self, cls, line):
        cls = self.scalar(cls)
        if cls in C_TYPES:
            return C_TYPES[cls]
        if cls in self.classes.frames:
            return self.frame_type(cls)
        if self.dyn(cls):
            return "NrBox *"
        if cls in self.made:
            if self.classes.is_generator(cls):
                return f"nr_G_{cls} *"
            return f"nr_A_{cls} *" if self.classes.is_array(cls) else f"nr_R_{cls}"
        raise not_yet(line, f"values of class {self.display(cls) if isinstance(cls, str) else cls[0]}")

    def prototype(self, cls, line):
        cls = self.scalar(cls)
        self.ctype(cls, line)
        if cls in PROTOTYPES:
            return PROTOTYPES[cls]
        if self.dyn(cls):  # a closed Object that may hold nil
            return "NULL"
        if self.classes.is_record(cls):
            protos = [self.field_prototype(cls, name, line) for name, _ in self.classes.fields[cls]] or ["0"]
            return f"((nr_R_{cls}){{{', '.join(protos)}}})"
        return "NULL"

    def field_prototype(self, cls, name, line):
        """What a record's prototype holds in a field: its default, or its class's prototype."""
        d = self.classes.default(cls, name)
        if d is None:
            return self.prototype(self.classes.field(cls, name)[1], line)
        if d.val == "nil":
            return "NULL"
        if d.kind == "name" and d.val[0].isupper():  # a class, in the field's closed Object
            return self.box_prototype(d.val, line)
        if d.kind == "int":
            return int_literal(d.val)
        return repr(d.val) if d.kind == "float" else ("1" if d.val == "true" else "0")

    def box_prototype(self, cls, line):
        """A box holding cls's prototype, as a C expression: a static box made
        when compiling, one per class. Its count starts too high for releases
        to ever free it, and above 1, so a change copies it first."""
        if cls not in self.box_prototypes:
            self.box(cls, line)
            name = self.new_name("nr_proto")
            self.box_prototypes[cls] = name
            ct = self.ctype(cls, line)
            self.globals.append(f"static struct {{ NrBox h; {ct} v; }} {name} = "
                                f"{{{{1L << 60, NR_CLS_{self.plain(cls)}}}, {self.prototype(cls, line)}}};")
        return f"((NrBox *)&{self.box_prototypes[cls]})"

    def fields(self, cls):
        """A record's [(C member, class)]."""
        out = []
        for name, _ in self.classes.fields[cls]:
            _, f = self.classes.field(cls, name)
            out.append((f"f_{name}", self.plain(f)))
        return out

    def member(self, cls, name):
        return f"f_{name}"

    def array(self, cls):
        """The C prefix of an array class's functions (_len, _at, _push ...)."""
        return "NrString" if cls == "String" else f"nr_A_{cls}"

    def managed(self, cls):
        """The C prefix of a class's _retain, _release and _assign, or None for
        a class whose values hold no counted buffer."""
        if self.dyn(cls):
            return "nr_Object"
        if self.classes.is_array(cls):
            return self.array(cls)
        if self.classes.is_generator(cls):
            return f"nr_G_{cls}"
        if self.classes.is_record(cls) and any(self.managed(f) for _, f in self.fields(cls)):
            return f"nr_R_{cls}"
        return None

    def declare(self, cls, line):
        """The C declarations of a class created with let: an array's NR_ARRAY, a
        record's struct and, if it is managed, its functions."""
        if self.classes.is_generator(cls):
            self.declare_generator(cls, line)
            return
        if self.classes.is_array(cls):
            elem = self.classes.elem[cls]  # Byte, not the Int it reads as
            fn = self.managed(elem)
            if fn:
                self.types.append(f"NR_ARRAY_OF(nr_A_{cls}, {self.ctype(elem, line)}, {fn}_retain, {fn}_release)")
            else:
                self.types.append(f"NR_ARRAY(nr_A_{cls}, {self.ctype(elem, line)})")
            self.made.add(cls)
            return
        fields = self.fields(cls)
        members = [f"{self.ctype(f, line)} {m};" for m, f in fields] or ["char nr_empty;"]
        self.types.append(f"typedef struct {{ {' '.join(members)} }} nr_R_{cls};")
        self.made.add(cls)
        r = f"nr_R_{cls}"
        if not self.managed(cls):
            return
        held = [(self.managed(f), m) for m, f in fields if self.managed(f)]
        retain = " ".join(f"{fn}_retain(v.{m});" for fn, m in held)
        release = " ".join(f"{fn}_release(v.{m});" for fn, m in held)
        self.types.append(f"NR_FN inline void {r}_retain({r} v) {{ {retain} }}")
        self.types.append(f"NR_FN inline void {r}_release({r} v) {{ {release} }}")
        self.types.append(f"NR_FN inline void {r}_assign({r} *p, {r} v) {{ {r}_retain(v); {r}_release(*p); *p = v; }}")

    def declare_generator(self, cls, line):
        """A generator class: an NrGen, then what was last yielded and the
        answer to it, each of its own class; and its functions."""
        g = f"nr_G_{cls}"
        yields, answers = self.classes.generator_of(cls)
        yt, at = self.ctype(yields, line), self.ctype(answers, line)
        self.types.append(f"typedef struct {g} {{ NrGen g; {yt} yielded; {at} answer; }} {g};")
        slots = []
        for slot, c in (("yielded", yields), ("answer", answers)):
            fn = self.managed(c)
            if fn:
                slots.append(f"if (retain) {fn}_retain(x->{slot}); else {fn}_release(x->{slot});")
        self.types.append(f"NR_FN void {g}_slots(NrGen *b, int retain) {{ {g} *x = ({g} *)b; "
                          f"(void)x; (void)retain; {' '.join(slots)} }}")
        self.types.append(f"NR_FN inline void {g}_retain({g} *v) {{ nr_gen_retain((NrGen *)v); }}")
        self.types.append(f"NR_FN inline void {g}_release({g} *v) {{ nr_gen_release((NrGen *)v); }}")
        self.types.append(f"NR_FN inline void {g}_assign({g} **p, {g} *v) "
                          f"{{ {g}_retain(v); {g}_release(*p); *p = v; }}")
        self.types.append(f"NR_FN inline void {g}_unique({g} **p) "
                          f"{{ NrGen *b = (NrGen *)*p; nr_gen_unique(&b); *p = ({g} *)b; }}")
        self.types.append(f"NR_FN inline {yt} {g}_yielded(const {g} *v) "
                          f"{{ return v ? v->yielded : {self.prototype(yields, line)}; }}")
        self.made.add(cls)

    def gather_classes(self):
        for module in self.comp.modules:
            for s in module.stmts:
                if s.target[0] != "class":
                    continue
                cls = s.target[1]
                # An address is a number, and a copy of Int is an Int: they need no declaration.
                if s.let and self.classes.has_prototype(cls) and not self.dyn(cls) \
                        and not self.classes.is_address(cls) and self.scalar(cls) == cls:
                    self.declare(cls, s.line)
        defined = {}
        for module in self.comp.modules:
            for s in module.stmts:
                for m in s.msgs if s.target[0] == "class" else []:
                    if m.name != "define":
                        continue
                    key = (s.target[1], m.args[0].val)
                    if key in defined:
                        raise CompileError(m.line, f"{self.display(key[0])} define {key[1]}: defined twice; "
                                                   "a call runs the one version for its class")
                    defined[key] = True
                    for cls, given, scope in self.checker.method_instances.get(id(m.args[1]), []):
                        # A version for an abstract class is never called: no value has its class.
                        # A closed Object without Nil has no prototype, but holds the value it starts as.
                        if self.classes.has_prototype(cls) or cls in self.classes.frames \
                                or cls in self.classes.closed:
                            fn = f"nr_m_{cls}_{OPERATOR_NAMES.get(m.args[0].val, m.args[0].val)}"
                            generator = self.yields_to(scope)
                            if given or generator:
                                fn = self.new_name(fn + "_")
                            self.method_names[self.method_key(m.args[1], cls, given, generator)] = fn

    @staticmethod
    def method_key(block, cls, given, generator=None):
        """What tells a method's versions apart: its receiver class, what its
        parameters typed by use are given, and the generator class it yields
        to, if it yields."""
        return (id(block), cls, tuple(map(use_key, given)), generator)

    @staticmethod
    def yields_to(scope):
        """The generator class a method's version yields to, or None if it doesn't yield."""
        return scope.generator if scope.yields else None

    # -- the program

    def generate(self, runtime):
        self.gather_classes()
        for module in self.comp.modules:
            for s in module.stmts:
                for m in s.msgs if s.target[0] == "class" else []:
                    if m.name == "define":
                        self.gen_method(m)
        for cls, (block, scope, fn) in list(self.formats.items()):
            params, stmts = block.val
            Frame(self, fn, scope, params[0], params[1:], stmts, cls="String").generate()
        last = len(self.comp.modules) - 1
        program = []  # the program's step: each module's top level, then the main program's
        for k, module in enumerate(self.comp.modules):
            fn = "nr_main" if k == last else f"nr_module{k}"
            top = Frame(self, fn, self.checker.scopes[k], None, [], module.stmts, top=True, key=("top", k))
            top.generate()
            self.top_done[self.checker.scopes[k]] = set(self.checker.scopes[k].shared)
            if top.waits:
                program.append(f"    f->at = {k + 1}; return nr_enter(f, {fn}());")
                program.append(f"    case {k + 1}:;")
            else:
                program.append(f"    {fn}();")
        self.finish_objects()
        out = ["/* Generated by noreturnc. */", runtime, ""]
        for module in self.comp.modules:  # dependencies first, so a library sees what its imports declare
            for text in module.declarations:
                out.extend(dedent_c(text))
                out.append("")
        out.append("typedef struct NrShared NrShared;")
        out.extend(self.frame_types)
        out.extend(self.types)
        out.extend(self.frame_structs)
        out.extend(self.shared_lines())
        out.append("enum { NR_CLS_Nil" + "".join(f", NR_CLS_{c}" for c in self.dynamic) + " };")
        out.append("")
        out.extend(self.globals)
        out.append("")
        out.extend(proto + ";" for proto, _ in self.functions)
        out.append("")
        out.extend(self.actor_functions())
        out.append("")
        for _, lines in self.functions:
            out.extend(lines)
            out.append("")
        # The program is an actor, its Program's first frame this step; the
        # process's thread waits for the end.
        out.extend(["static int nr_program(NrFrame *f) {", "    switch (f->at) {", "    case 0:;"] + program
                   + ["    }", "    nr_main_ended = 1;", "    return NR_DONE;", "}"])
        out.extend(["static const NrFrameOps nr_program_ops = "
                    "{ sizeof(NrFrame), nr_frame_copy_nothing, nr_frame_holds_nothing };",
                    "int main(int argc, char **argv) {",
                    "    nr_start(argc, argv);",
                    "    NrFrame *f = nr_frame(sizeof(NrFrame), nr_program);",
                    "    f->ops = &nr_program_ops;",
                    "    nr_run_main(nr_actor_new(f));",
                    "    return 0;",
                    "}"])
        return "\n".join(out) + "\n"

    def actor_functions(self):
        """What the runtime asks of the prelude's Actor: a new one, whose
        Program has top as its first frame; its turn; and freeing it."""
        g, a = "nr_G_Program", "nr_R_Actor"
        block = self.classes.find_method("Actor", "turn")
        turn = self.method_names[self.method_key(block, "Actor", ())]
        return [f"static void *nr_actor_new(NrFrame *top) {{",
                f"    {g} *g = nr_alloc(sizeof *g);",
                f"    g->g.rc = 1; g->g.size = sizeof *g; g->g.slots = {g}_slots; g->g.top = top;",
                "    g->g.pass = 0; g->g.pass_message = g->g.pass_answer = NULL;",
                f"    g->yielded = {self.prototype('Wait', 0)}; g->answer = {self.prototype('Received', 0)};",
                f"    {a} *actor = nr_alloc(sizeof *actor);",
                f"    *actor = {self.prototype('Actor', 0)};",
                "    actor->f_program = g;",
                "    return actor;",
                "}",
                f"static void nr_actor_turn(void *actor) {{ {turn}(({a} *)actor); }}",
                f"static void nr_actor_free(void *actor) {{ {a}_release(*({a} *)actor); free(actor); }}"]

    # -- made when needed: formats only boxes need, and blocks

    def ensure_format(self, cls, line):
        """The format append runs for cls. One the checker didn't reach is for a
        class only ever appended from a box: checked and compiled now."""
        cls = self.plain(cls)
        if cls in self.formats:
            return
        self.checker.need_format(cls, line)
        block, scope = self.checker.format_scopes[cls]
        fn = f"nr_f_{cls}"
        self.formats[cls] = (block, scope, fn)
        params, stmts = block.val
        Frame(self, fn, scope, params[0], params[1:], stmts, cls="String").generate()

    def literal(self, text):
        """A String literal as a C expression: its buffer, borrowed. A static
        buffer made when compiling, one per text, which its own reference keeps
        from ever being freed or changed in place."""
        n = len(text.encode("utf-8"))
        if not n:
            return "NULL"
        if text not in self.literals:
            self.literals[text] = name = self.new_name("nr_lit")
            self.globals.append(f"static NrString {name} = {{1, {n}, {n}, {{{c_string(text)}}}}};")
        return f"(&{self.literals[text]})"

    def shared_member(self, scope, name):
        """A module's top-level value in NrShared."""
        return f"g{self.checker.scopes.index(scope)}_{name}"

    def shared_lines(self):
        """NrShared: the top-level values that methods, blocks, actors and other
        files read. None of them changes after its let, so every actor reads
        the one value, without a copy or a count."""
        members = " ".join(f"{ct} {m};" for m, ct, _ in self.shared)
        return [f"struct NrShared {{ char unused; {members} }};", "static NrShared nr_shared_main;"]

    def block_frame(self, t, line):
        """The Frame of a block's C function, generated the first time it is
        needed: once for each block, wherever it is run."""
        key = block_key(t)
        if key not in self.block_frames:
            _, a, creator = t
            scope = self.checker.scope_for(a, creator)
            if scope is None:
                raise not_yet(line, "a block run with more than one set of classes")
            params, stmts = a.val
            child = Frame(self, self.new_name("nr_block"), scope, params[0], params[1:], stmts,
                          key=("block", key))
            self.block_frames[key] = child
            child.generate()
        return self.block_frames[key]

    # -- equality: two values of a class are equal if what they hold is

    def eq(self, cls, x, y, line):
        """A C expression: whether x and y, of class cls, are equal. Inside
        arrays and records, Objects of different classes are just unequal."""
        cls = self.scalar(cls)
        if cls == "Nil":  # holds nothing: always NULL
            return "1"
        if cls in SCALARS:
            return f"({x} == {y})"
        if self.dyn(cls):
            self.compares_objects = True
            return f"nr_eq_Object({x}, {y})"
        record = self.classes.is_record(cls)
        if cls not in self.equals:
            self.equals.add(cls)
            ct = self.ctype(cls, line)
            if record:
                proto = f"NR_FN int nr_eq_{cls}(const {ct} *a, const {ct} *b)"
                same = [self.eq(f, f"a->{m}", f"b->{m}", line) for m, f in self.fields(cls)] or ["1"]
                body = [f"    return {' && '.join(same)};"]
            elif self.classes.is_array(cls):
                arr = self.array(cls)
                proto = f"NR_FN int nr_eq_{cls}(const {arr} *a, const {arr} *b)"
                body = ["    if (a == b) return 1;", f"    long n = {arr}_len(a);",
                        f"    if (n != {arr}_len(b)) return 0;"]
                if self.classes.holds_bytes(cls):
                    body.append("    return n == 0 || memcmp(a->data, b->data, (size_t)n) == 0;")
                else:
                    elem = self.classes.elem[cls]
                    body.append(f"    for (long k = 0; k < n; k++) "
                                f"if (!{self.eq(elem, 'a->data[k]', 'b->data[k]', line)}) return 0;")
                    body.append("    return 1;")
            else:
                raise not_yet(line, f"comparing {self.display(cls)} values")
            self.functions.append((proto, [proto + " {"] + body + ["}"]))
        return f"nr_eq_{cls}(&{x}, &{y})" if record else f"nr_eq_{cls}({x}, {y})"

    # -- Object

    def closed_check(self, cls):
        """The function checking a box holds one of a closed Object's classes."""
        fn = f"nr_in_{cls}"
        if fn not in self.closed_checks:
            self.closed_checks.add(fn)
            ids = [self.class_id(c) for c in self.classes.closed[cls]]
            proto = f"NR_FN NrBox *{fn}(NrBox *b, const char *fmt)"
            test = " && ".join(f"c != {i}" for i in ids)
            self.functions.append((proto, [proto + " {", "    int c = nr_class_of(b);",
                                           f"    if ({test}) nr_fail(fmt, nr_class_name(c));",
                                           "    return b;", "}"]))
        return fn

    def class_id(self, cls):
        cls = self.plain(cls)
        if cls == "Nil":
            return "NR_CLS_Nil"
        if cls not in self.dynamic:
            self.dynamic.append(cls)
        return f"NR_CLS_{cls}"

    def box(self, cls, line):
        """The function boxing a value of cls."""
        cls = self.plain(cls)
        self.ctype(cls, line)
        self.class_id(cls)
        return f"nr_box_{cls}"

    def unbox(self, cls, line):
        """The function checking a box holds cls, and reading its value."""
        cls = self.plain(cls)
        self.ctype(cls, line)
        self.class_id(cls)
        return f"nr_unbox_{cls}"

    def union_field(self, union, name, line, ref):
        """The function reading (or, ref, making the box unique and pointing
        to) field name of the value a box of the closed Object union holds:
        every class of union has it. Made once per union and field."""
        key = (union, name, ref)
        if key in self.union_fields:
            return self.union_fields[key]
        number = self.union_numbers.setdefault(union, len(self.union_numbers))
        fn = f"nr_U{number}_{'ref' if ref else 'get'}_{name}"
        self.union_fields[key] = fn
        ct = self.ctype(self.plain(self.classes.shared_field(union, name)), line)
        if ref:
            proto = f"NR_FN {ct} *{fn}(NrBox **p)"
            cases = [f"    case {self.class_id(m)}: return &{self.boxref(m, line)}(p)->{self.member(m, name)};"
                     for m in self.classes.closed[union]]
            body = ["    switch (nr_class_of(*p)) {"] + cases + ["    }"]
        else:
            proto = f"NR_FN {ct} {fn}(NrBox *b)"
            cases = [f"    case {self.class_id(m)}: "
                     f"return (*({self.ctype(m, line)} *)NR_PAYLOAD(b)).{self.member(m, name)};"
                     for m in self.classes.closed[union]]
            body = ["    switch (nr_class_of(b)) {"] + cases + ["    }"]
        message = c_string(f".{name}: an empty box")
        tail = [f"    nr_fail({message});", "    return NULL;" if ref else f"    {{ static {ct} none; return none; }}", "}"]
        self.functions.append((proto, [proto + " {"] + body + tail))
        return fn

    def boxref(self, cls, line):
        """The function making a box of cls unique, and pointing to its value."""
        self.box(cls, line)
        return f"nr_boxref_{self.plain(cls)}"

    def gen_append_case(self, cls):
        """How nr_append_Object writes a box of cls: by cls's format."""
        frame = Frame(self, "nr_append_Object", Scope(), None, [], [])
        try:
            value = f"(*({self.ctype(cls, 0)} *)NR_PAYLOAD(b))"
            frame.gen_append("s", (value, cls), None, 0)
        except CompileError as e:
            return [f"nr_fail({c_string(e.msg)});"]
        return frame.lines

    def finish_objects(self):
        """nr_append_Object, with a case for every class that is ever boxed (writing
        one may box more, so until no new class turns up), then the functions of
        the boxes themselves. A box is only stored, sent, appended, compared and
        matched, so these are all the functions that switch on its class."""
        progress = True
        while progress:
            progress = False
            for cls in list(self.dynamic):
                if cls not in self.appends:
                    self.appends[cls] = self.gen_append_case(cls)
                    progress = True
        proto = "static void nr_append_Object(NrString **s, NrBox *b)"
        body = ["    switch (nr_class_of(b)) {", "    case NR_CLS_Nil: nr_str_append(s, \"nil\", 3); break;"]
        for cls, lines in self.appends.items():
            body.append(f"    case NR_CLS_{cls}: {{")
            body.extend("        " + x for x in lines)
            body.append("        break; }")
        body.append("    }")
        self.functions.append((proto, [proto + " {"] + body + ["}"]))
        names = ["    case NR_CLS_Nil: return \"Nil\";"]
        release = []
        for cls in self.dynamic:
            names.append(f"    case NR_CLS_{cls}: return {c_string(self.display(cls))};")
            try:
                ct = self.ctype(cls, 0)
            except CompileError:
                continue
            fn, v = self.managed(cls), f"(*({ct} *)NR_PAYLOAD(b))"
            if fn:
                release.append(f"    case NR_CLS_{cls}: {fn}_release({v}); break;")
            proto = f"NR_FN NrBox *nr_box_{cls}({ct} v)"
            self.functions.append((proto, [proto + " {", f"    NrBox *b = nr_box_new(NR_CLS_{cls}, sizeof({ct}));",
                                           f"    {v} = v;" + (f" {fn}_retain(v);" if fn else ""),
                                           "    return b;", "}"]))
            proto = f"NR_FN {ct} *nr_boxref_{cls}(NrBox **p)"
            self.functions.append((proto, [proto + " {", "    if (NR_RC((*p)->rc) > 1) {",
                                           f"        NrBox *b = nr_box_{cls}(*({ct} *)NR_PAYLOAD(*p));",
                                           "        nr_Object_release(*p);", "        *p = b;", "    }",
                                           f"    return ({ct} *)NR_PAYLOAD(*p);", "}"]))
            proto = f"NR_FN {ct} nr_unbox_{cls}(NrBox *b, const char *fmt)"
            self.functions.append((proto, [proto + " {", f"    if (nr_class_of(b) != NR_CLS_{cls}) "
                                                         "nr_fail(fmt, nr_class_name(nr_class_of(b)));",
                                           f"    return {v};", "}"]))
        if self.compares_objects:
            cases = []
            for cls in self.dynamic:
                try:
                    ct = self.ctype(cls, 0)
                    v = f"(*({ct} *)NR_PAYLOAD(" + "{}))"
                    cases.append(f"    case NR_CLS_{cls}: return {self.eq(cls, v.format('a'), v.format('b'), 0)};")
                except CompileError:
                    pass
            proto = "NR_FN int nr_eq_Object(NrBox *a, NrBox *b)"
            self.functions.append((proto, [proto + " {", "    if (a == b) return 1;",
                                           "    if (nr_class_of(a) != nr_class_of(b)) return 0;",
                                           "    switch (nr_class_of(a)) {"] + cases + ["    }", "    return 1;", "}"]))
            proto = "NR_FN int nr_eq_objects(NrBox *a, NrBox *b, const char *op)"
            self.functions.append((proto, [proto + " {", "    if (nr_class_of(a) != nr_class_of(b))",
                                           "        nr_fail(\"'%s': cannot compare %s with %s\", op, "
                                           "nr_class_name(nr_class_of(a)), nr_class_name(nr_class_of(b)));",
                                           "    return nr_eq_Object(a, b);", "}"]))
        proto = "static const char *nr_class_name(int cls)"
        self.functions.append((proto, [proto + " {", "    switch (cls) {"] + names
                               + ["    }", "    return \"Object\";", "}"]))
        proto = "NR_FN void nr_Object_release(NrBox *b)"
        self.functions.append((proto, [proto + " {", "    if (!b || NR_DEC(b->rc)) return;", "    switch (b->cls) {"]
                               + release + ["    }", "    free(b);", "}"]))

    def gen_method(self, m):
        block = m.args[1]
        params, stmts = block.val
        for cls, given, scope in self.checker.method_instances.get(id(block), []):
            key = self.method_key(block, cls, given, self.yields_to(scope))
            name = self.method_names.get(key)
            if name:
                Frame(self, name, scope, params[0], params[1:], stmts, cls=cls, key=key).generate()


class Frame:
    """One C function: a module's top level, or one version of a method."""

    def __init__(self, em, fn, scope, receiver, params, body, top=False, cls=None, block=False, key=None):
        self.em = em
        # What identifies the frame in em.waiting; None for a format, which can't wait.
        self.key = key
        self.waits = key in em.waiting
        # A frame passed as a value keeps its variables in a struct, V, that
        # blocks given it reach through a pointer: a C local, or in a waiting
        # frame's own struct.
        self.framed = scope.frame_class is not None
        # Where its variables are: C locals, V, or a waiting frame's struct.
        self.F = ("F->V." if self.waits else "V.") if self.framed else ("F->" if self.waits else "")
        self.fields = []   # a waiting frame's temporaries that last across a wait: [(C type, name)]
        # A waiting frame's temporaries, until generate() places them: name ->
        # (C type, the line declaring it). Its code names each @@name@@ meanwhile.
        self.pending = {}
        self.labels = []   # the lines of the step's cases
        self.cases = []    # (line, number) of the cases a frame stops at: an entered frame's, a yield's
        # A waiting frame's temporaries that hold a value of their own, retained
        # where they are set and released when done with: name -> the prefix
        # of their _retain and _release. A copy of the frame retains them too.
        self.owned = {}
        self.places = set()  # temporaries pointing at a place: moved when the frame is copied
        self.spans = {}    # a temporary kept in the struct -> (its declaration's line, its last use)
        self.entered = set()  # the lines entering a frame that waits
        self.loops = []    # (first line, last line) of each C loop
        self.resumes = 0   # the step's cases so far
        self.classes = em.classes
        self.fn = fn
        self.scope = scope
        self.receiver = receiver
        self.params = params
        self.body = body
        self.top = top
        self.cls = cls  # a method's receiver class
        self.block = block  # a block with parameters: its captures are C parameters
        # Names from outside the frame: a method's top-level values, copied from
        # their globals as it starts, and a block's values from where it is
        # written, its C parameters. name -> class
        self.captures = {}
        # A Block parameter: the block's Frame. The values the block uses come
        # as C parameters bk_<param>_<name>, passed on to its function.
        self.block_params = {p: em.block_frame(t, t[1].line) for p in params
                             for t in [scope.vars.get(p)] if is_block(t)}
        self.locals = []
        for name in let_targets(body, []):
            if name not in self.locals and name not in params and name != receiver and not name[0].isupper():
                self.locals.append(name)
        changed = self.changed = changed_names(body, set())
        # Records come by const pointer; one the body changes is copied into a
        # local. So does a frame, which is only read.
        self.record_params = [p for p in params if self.classes.is_record(scope.vars.get(p))
                              or scope.vars.get(p) in self.classes.frames]
        # A parameter the body changes is the method's own: what it holds is
        # retained. In a frame passed as a value, any of them may be changed.
        self.owned_params = [p for p in params if (p in changed or self.framed)
                             and (self.em.managed(self.vtype(p, 0)) or p in self.record_params)
                             and scope.vars.get(p) not in self.classes.frames]
        self.lines = []
        self.temps = 0
        self.depth = 1

    # -- names

    def vtype(self, name, line):
        t = self.scope.vars.get(name)
        if t is None:
            t = self.scope.lookup(name)
            if t is None:
                raise CompileError(line, f"'{name}' is used before its let")
            top = self.scope
            while top.parent is not None:
                top = top.parent
            if name in self.em.comp.top_changes[self.em.checker.scopes.index(top)]:
                raise CompileError(line, f"'{name}' changes after its let at the top level, so only the top "
                                         f"level sees it, not methods or blocks: give it to them as an argument, "
                                         f"or through the frame")
            self.captures[name] = t
            if is_block(t):  # a block's Block parameter, or one it uses: passed on like one
                self.block_params[name] = self.em.block_frame(t, line)
        return self.em.plain(t)

    def var(self, name, line):
        """The C lvalue of a variable, and its class."""
        if name == "frame":  # the struct of this frame's variables
            return self.F[:-1], self.scope.frame_class
        t = self.vtype(name, line)
        if name == self.receiver:
            return self.self_value(), t
        if self.top and name in self.scope.shared:
            # A global: methods read it as it is when they run, other modules import it.
            return f"nr_shared_main.{self.em.shared_member(self.scope, name)}", t
        if name in self.record_params and name not in self.owned_params:
            return f"(*{self.F}pv_{name})", t
        if name in self.captures and name not in self.changed and self.block and self.classes.is_record(t):
            return f"(*{self.F}pv_{name})", t
        return f"{self.F}v_{name}", t

    def self_value(self):
        return f"(*{self.F}self)"

    def place(self, c):
        """A pointer to the place c, a variable's C lvalue."""
        return f"{self.F}self" if c == self.self_value() else f"&{c}"

    def temp(self):
        self.temps += 1
        return f"t{self.temps}"

    def decl(self, ctype, init, depth):
        """A new temporary of C type ctype, set to init: a C local, or in a
        waiting frame, if it lasts across a wait, a member of its struct
        (decided by place_temps)."""
        name = self.temp()
        if self.waits:
            self.pending[name] = (ctype, len(self.lines))
            self.emit(f"@@{name}@@ = {init};", depth)
            return f"@@{name}@@"
        self.emit(f"{ctype} {name} = {init};", depth)
        return name

    def own(self, c, fn):
        """The temporary c holds a value of its own, released by fn_release."""
        if c.startswith("@@"):
            self.owned[c.strip("@")] = fn

    def loop_lines(self, start):
        """A C loop, its header at line start, has just been closed."""
        self.loops.append((start, len(self.lines) - 1))

    def place_temps(self):
        """Each temporary of a waiting frame is a C local, unless a case of
        the step lies after its declaration and up to its last use: a jump
        there would find a local unset. A use inside a loop that began after
        the declaration lasts to the loop's end, as the loop goes round. One
        given to a frame that waits lasts until it is done: the callee may
        hold a pointer to it (a record argument)."""
        uses = {}
        for i, line in enumerate(self.lines):
            for name in re.findall(r"@@(t\d+)@@", line):
                uses.setdefault(name, []).append(i)
        local = {}
        for name, (ctype, at) in self.pending.items():
            last = max(i + 1 if i in self.entered else i for i in uses[name])
            for start, end in self.loops:
                if start > at and any(start <= i <= end for i in uses[name]):
                    last = max(last, end)
            if any(at < c <= last for c in self.labels):
                self.fields.append((ctype, name))
                self.spans[name] = (at, last)
            else:
                local[name] = ctype
        for name, (ctype, at) in self.pending.items():
            if name in local:
                sep = "" if ctype.endswith("*") else " "
                self.lines[at] = self.lines[at].replace(f"@@{name}@@", f"{ctype}{sep}{name}", 1)
        self.lines = [re.sub(r"@@(t\d+)@@", lambda m: m.group(1) if m.group(1) in local else f"F->{m.group(1)}", l)
                      for l in self.lines]

    def resume(self, line):
        """A new case of the step function, for going on after a wait: its
        number. A frame not known to wait is noted, to be generated again."""
        if not self.waits:
            if self.key is None:
                raise not_yet(line, "waiting in a format")
            self.em.missed.add(self.key)
        self.resumes += 1
        return self.resumes

    def enter(self, call, line, depth):
        """Call a frame that waits: call constructs it. Goes on when it is done."""
        k = self.resume(line)
        self.entered.add(len(self.lines))
        self.emit(f"F->h.at = {k}; return nr_enter(&F->h, {call});", depth)
        self.label(k, depth)

    def label(self, k, depth):
        """Case k of the step, where the frame goes on after it stopped."""
        self.labels.append(len(self.lines))
        self.cases.append((len(self.lines), k))
        self.emit(f"case {k}:;", depth)

    def emit(self, line, depth=None):
        if depth is None:
            depth = self.depth
        self.depth = depth
        self.lines.append("    " * depth + line)

    # -- expressions

    def expr(self, a):
        """(C expression, class) for an argument. Heap values are borrowed."""
        line = a.line
        if a.kind == "int":
            return int_literal(a.val), "Int"
        if a.kind == "float":
            return repr(a.val), "Float"
        if a.kind == "str":
            return self.em.literal(a.val), "String"
        if a.kind == "path":
            return self.path_read(a.val[0], a.val[1], line)
        name = a.val
        if name in ("true", "false"):
            return ("1" if name == "true" else "0"), "Bool"
        if name == "nil":
            return "NULL", "Nil"
        if name[0].isupper():
            name = self.em.checker.class_named(name, self.scope, line)
            return self.em.prototype(name, line), self.em.plain(name)
        c, t = self.var(name, line)
        if t == "Nil":  # holds nothing: read as nil itself
            return "NULL", t
        narrow = self.narrowing(a)
        if -1 in narrow:
            t = self.em.plain(narrow[-1])
            c = self.unboxed(c, t, line)
        return c, t

    def index(self, g, line):
        """An Index, as a C expression."""
        if g.arg.kind == "int":
            return f"{g.arg.val}LL"
        c, t = self.expr(g.arg)
        return c

    def narrowing(self, node):
        """Where the path node (its segments, an argument or a statement's
        target) is narrowed: {position: class}, the class the box at that
        segment holds; -1 is its root variable."""
        found = self.em.checker.narrowed.get(id(node))
        return found[1] if found is not None and found[0] is node else {}

    def unboxed(self, c, cls, line):
        """The value a box c, narrowed to cls, holds: right after its header."""
        return f"(*({self.em.ctype(cls, line)} *)NR_PAYLOAD({c}))"

    def path_read(self, root, segs, line):
        c, t = self.var(root, line)
        narrow = self.narrowing(segs)
        if -1 in narrow:
            t = self.em.plain(narrow[-1])
            c = self.unboxed(c, t, line)
        return self.path_read_from(c, t, segs, line, narrow)

    def path_read_from(self, c, t, segs, line, narrow=None):
        """(C expression, class) of the value segs name in c, of class t; a box
        narrowed is read as the value it holds, right after its header."""
        for k, g in enumerate(segs):
            c, t = self.step_read(c, t, g, line)
            if narrow and k in narrow:
                t = self.em.plain(narrow[k])
                c = self.unboxed(c, t, line)
        return c, t

    def step_read(self, c, t, g, line):
        if t in self.classes.frames:
            c, t = self.frame_member(c, t, g)
        elif self.classes.is_array(t):
            arr = self.em.array(t)
            if g == "length":
                c, t = f"{arr}_len({c})", "Int"
            else:
                c, t = f"{arr}_at({c}, {self.index(g, line)})", self.em.plain(self.classes.element(t))
        elif self.classes.is_record(t) and self.classes.field(t, g):
            c, t = f"{c}.{self.em.member(t, g)}", self.em.plain(self.classes.field(t, g)[1])
        elif self.classes.is_generator(t) and g == "done":
            c, t = f"nr_gen_ended((const NrGen *){c})", "Bool"
        elif self.classes.is_generator(t) and g == "yielded":
            c, t = f"nr_G_{t}_yielded({c})", self.em.plain(self.classes.generator_of(t)[0])
        elif isinstance(g, str) and t in self.classes.closed and self.classes.shared_field(t, g):
            c, t = f"{self.em.union_field(t, g, line, False)}({c})", self.em.plain(self.classes.shared_field(t, g))
        else:
            raise not_yet(line, f"the path step .{g} into {self.em.display(t)}")
        return c, t

    def frame_member(self, c, t, name):
        """The variable name of the frame c, a struct of frame class t, and its
        class. Its receiver is a pointer; a file's shared values are globals."""
        scope = self.classes.frames[t]
        vt = self.em.plain(scope.vars[name])
        if name == scope.receiver_name:
            return f"(*({c}).self)", vt
        if scope.parent is None and name in scope.shared:
            return f"nr_shared_main.{self.em.shared_member(scope, name)}", vt
        if vt in self.classes.frames:  # a frame it was given to read: never copied, so a pointer
            return f"(*({c}).pv_{name})", vt
        return f"({c}).v_{name}", vt

    def path_ref(self, root, segs, line, node=None):
        c, t = self.var(root, line)
        narrow = self.narrowing(segs if node is None else node)
        p = self.place(c)
        if -1 in narrow:
            t = self.em.plain(narrow[-1])
            p = f"{self.em.boxref(t, line)}({p})"
        return self.path_ref_from(p, t, segs, line, narrow)

    def path_ref_from(self, p, t, segs, line, narrow=None):
        """(C pointer to the place segs name from the place p of class t, made
        unique, and its class). A box narrowed is made unique too, and the
        pointer goes to the value it holds."""
        for k, g in enumerate(segs):
            p, t = self.step_ref(p, t, g, line)
            if narrow and k in narrow:
                t = self.em.plain(narrow[k])
                p = f"{self.em.boxref(t, line)}({p})"
        return p, t

    def step_ref(self, p, t, g, line):
        if t in self.classes.frames:
            scope = self.classes.frames[t]
            if g != scope.receiver_name and self.em.plain(scope.vars[g]) in self.classes.frames:
                raise CompileError(line, f"{g} is a frame given to read: a path through it can't change it")
            c, t = self.frame_member(f"(*{p})", t, g)
            p = f"&{c}"
        elif self.classes.is_array(t):
            p, t = f"{self.em.array(t)}_ref({p}, {self.index(g, line)})", self.em.plain(self.classes.element(t))
        elif self.classes.is_record(t) and self.classes.field(t, g):
            p, t = f"&({p})->{self.em.member(t, g)}", self.em.plain(self.classes.field(t, g)[1])
        elif self.classes.is_generator(t):
            raise CompileError(line, f"a generator's .{g} is read, not changed")
        elif isinstance(g, str) and t in self.classes.closed and self.classes.shared_field(t, g):
            p, t = f"{self.em.union_field(t, g, line, True)}({p})", self.em.plain(self.classes.shared_field(t, g))
        else:
            raise not_yet(line, f"changing .{g} of {self.em.display(t)}")
        return p, t

    # -- statements

    def gen_stmts(self, stmts, depth):
        for s in stmts:
            self.gen_stmt(s, depth)

    def gen_stmt(self, s, depth):
        kind = s.target[0]
        if kind == "class":  # classes are C types, and their methods functions of their own
            return
        if kind == "import":  # a copy of each value, as its module left it
            _, exporter, pairs = s.target
            for name, alias in pairs:
                if not name[0].isupper():
                    c, t = self.var(alias, s.line)
                    self.copy_to(c, t, f"nr_shared_main.g{exporter}_{name}", depth)
            return
        self.emit(f"/* line {s.line} */", depth)
        if kind == "control":
            for m in s.msgs:
                self.gen_control(m, depth)
            return
        if s.let:
            name, value = s.let
            c, t = self.var(name, s.line)
            self.store(c, t, value, name, depth)
        if kind == "var":
            p, t = self.path_ref(s.target[1], [], s.line, s.target)
            for m in s.msgs:
                self.gen_send(p, t, m, depth)
        else:
            _, root, segs = s.target
            for m in s.msgs:
                if m.name == "match":
                    p, t = self.path_ref(root, segs, s.line)
                    self.gen_match_message(p, m, depth)
                    continue
                if self.scope.generator and self.waits_through_array(root, segs, m, s.line):
                    self.send_copied(root, segs, m, s.line, depth)
                    continue
                # The arguments are read before the place is made unique.
                args = self.args(m, depth)
                p, t = self.path_ref(root, segs, s.line)
                self.emit("{", depth)
                pe = self.decl(f"{self.em.ctype(t, s.line)} *", p, depth + 1)
                self.places.add(pe.strip("@"))
                self.send(pe, t, m, args, depth + 1)
                self.emit("}", depth)

    def waits_through_array(self, root, segs, m, line):
        """Whether m, sent to the place segs name, calls a method that waits,
        through an array's element: a pointer to the element, held across a
        yield, would point into a buffer a copy of the generator shares."""
        _, t = self.var(root, line)
        narrow = self.narrowing(segs)
        t = self.em.plain(narrow[-1]) if -1 in narrow else t
        through = False
        for k, g in enumerate(segs):
            through = through or self.classes.is_array(t)
            _, t = self.step_read("x", t, g, line)
            if k in narrow:
                t = self.em.plain(narrow[k])
        if not through or (m.name in BUILTINS and m.name not in OPERATORS):
            return False
        found = self.callee(t, m)
        return found is not None and found[2] in self.em.waiting

    def send_copied(self, root, segs, m, line, depth):
        """m sent to a copy of the element segs name, which goes back once the
        method is done, to the element as it is then: a frame, which a copy of
        the generator copies, holds it meanwhile."""
        args = self.args(m, depth)
        c, t = self.path_read(root, segs, line)
        self.emit("{", depth)
        held = self.decl(self.em.ctype(t, line), c, depth + 1)
        heap = self.em.managed(t)
        if heap:
            self.emit(f"{heap}_retain({held});", depth + 1)
            self.own(held, heap)
        self.send(f"&{held}", t, m, args, depth + 1)
        p, _ = self.path_ref(root, segs, line)
        if heap:
            self.emit(f"{heap}_assign({p}, {held}); {heap}_release({held});", depth + 1)
        else:
            self.emit(f"*{p} = {held};", depth + 1)
        self.emit("}", depth)

    def copy_to(self, target, t, c, depth):
        fn = self.em.managed(t)
        self.emit(f"{fn}_assign(&{target}, {c});" if fn else f"{target} = {c};", depth)

    def store(self, target, t, value, name, depth):
        """let name value: target becomes a copy of the value."""
        c, vt = self.expr(value)
        release = []
        if self.em.dyn(t):
            c = self.convert(c, vt, t, f"let {name}: it holds {self.em.display(t)}, cannot hold %s", depth, release)
            if t == "Object":
                self.emit(f"nr_Object_let(&{target}, {c}, {c_string(name)});", depth)
            else:
                self.emit(f"nr_Object_assign(&{target}, {c});", depth)
        else:
            c = self.convert(c, vt, t, f"let {name}: it holds {self.em.display(t)}, cannot hold %s", depth, release)
            heap = self.em.managed(t)
            self.emit(f"{heap}_assign(&{target}, {c});" if heap else f"{target} = {c};", depth)
        for line in release:
            self.emit(line, depth)

    def convert(self, c, frm, to, fmt, depth, release):
        """c, of class frm, as a value of class to. It is boxed where it meets an
        Object, into a box the caller releases (added to release). An Object is
        unboxed where it meets a class: fmt is the error if the box holds
        another, with %s for the class it holds."""
        dyn = self.em.dyn
        if frm == "Byte" and dyn(to):
            frm = "Int"  # a Byte goes into a box as the Int it reads as
        if frm == to or not (dyn(to) or dyn(frm)):
            return c
        if dyn(to) and dyn(frm):  # a box already: check it may be here
            closed = self.classes.closed
            if to in closed and not (frm in closed and set(closed[frm]) <= set(closed[to])):
                fmt = fmt or f"this is {self.em.display(to)}, cannot hold %s"
                return self.decl("NrBox *", f"{self.em.closed_check(to)}({c}, {c_string(fmt)})", depth)
            return c
        if dyn(to):
            if frm == "Nil":
                return "NULL"
            tmp = self.decl("NrBox *", f"{self.em.box(frm, 0)}({c})", depth)
            self.own(tmp, "nr_Object")
            release.append(f"nr_Object_release({tmp});")
            return tmp
        if to == "Nil":  # nil is no box: anything else is the wrong class
            self.emit(f"if ({c}) nr_fail({c_string(fmt)}, nr_class_name(nr_class_of({c})));", depth)
            return "NULL"
        return self.decl(self.em.ctype(to, 0), f"{self.em.unbox(to, 0)}({c}, {c_string(fmt)})", depth)

    def append_literal(self, p, text, depth):
        n = len(text.encode("utf-8"))
        self.emit(f"nr_str_append({p}, {c_string(text)}, {n});", depth)

    def args(self, m, depth):
        """Evaluate a message's arguments into temporaries: [(C name, class)].
        A literal String that append writes stays as it is."""
        out = []
        for k, a in enumerate(m.args):
            if m.name == "is" and k == 1:  # the class to test for
                out.append((a.val, "Class"))
                continue
            if a.kind == "str" and m.name == "append":
                out.append((a, "String literal"))
                continue
            if a.kind == "block":
                out.append((self.make_block(a, m, depth), "Block"))
                continue
            if a.kind == "name" and is_block(self.scope.lookup(a.val)):
                self.vtype(a.val, a.line)
                out.append((self.block_param(a.val), "Block"))
                continue
            if a.kind == "path":  # a block in a frame: it uses nothing, so it is its function
                t = self.em.checker.type_of(a, self.scope)
                if is_block(t):
                    out.append(((self.em.block_frame(t, a.line).fn, [], [], [], t), "Block"))
                    continue
            c, t = self.expr(a)
            if t in self.classes.frames:  # never copied: passed by pointer
                out.append((c, t))
                continue
            # A literal is taken once too: it is a buffer of its own.
            constant = a.kind in ("int", "float") or (a.kind == "name" and (a.val in ("true", "false")
                                                                             or a.val[0].isupper()))
            if not constant and c != "NULL":
                # Taken now: the message may replace the variable it came from.
                c = self.decl(self.em.ctype(t, a.line), c, depth)
            out.append((c, t))
        return out

    def make_block(self, a, m, depth):
        """A block with parameters written as an argument: its C function, and
        copies of the values it uses, taken now. Returns (function, [C argument],
        [C lines releasing the copies], [(copy, class)], its class)."""
        t = ("Block", a, self.scope)
        child = self.em.block_frame(t, a.line)
        cargs, release, copies = [], [], []
        for name, ct in child.captures.items():
            if is_block(ct):
                cargs.extend(self.block_param(name)[1])
            if is_block(ct) or not child.block:  # a block reads the top level as a method does
                continue
            c, _ = self.var(name, a.line)
            tmp = self.decl(self.em.ctype(ct, a.line), c, depth)
            copies.append((tmp, ct))
            fn = self.em.managed(ct)
            if fn:
                self.emit(f"{fn}_retain({tmp});", depth)
                self.own(tmp, fn)
                release.append(f"{fn}_release({tmp});")
            cargs.append(f"&{tmp}" if self.classes.is_record(ct) else tmp)
        return child.fn, cargs, release, copies, t

    def block_param(self, name):
        """A Block parameter given on: like make_block, with the values the
        block uses as they came."""
        child = self.block_params[name]
        cargs = [f"{self.F}bk_{name}_{c}" for c, _ in child.used()]
        return child.fn, cargs, [], [], self.scope.lookup(name)

    def gen_send(self, p, t, m, depth):
        if m.name == "match":
            self.gen_match_message(p, m, depth)
            return
        if m.name in ("&&", "||") and self.em.scalar(t) == "Bool" and not self.classes.find_method(t, m.name):
            # The argument is read only if the receiver doesn't decide: a
            # path through an array isn't checked or read for nothing.
            x = p[1:] if p.startswith("&") else f"(*{p})"
            self.emit(f"if ({'' if m.name == '&&' else '!'}{x}) {{", depth)
            (c, _), = self.args(m, depth + 1)
            self.emit(f"{x} = {c};", depth + 1)
            self.emit("}", depth)
            return
        args = self.args(m, depth)
        self.send(p, t, m, args, depth)

    def gen_match_message(self, p, m, depth):
        """receiver match value, then cases: an if chain on the box's class,
        each case's block called on the receiver. A case reads and changes the
        value through its path, in the box."""
        subject, cases = m.args[0], m.args[1:]
        c, t = self.expr(subject)
        self.emit("{", depth)
        cls_of = self.decl("int", f"nr_class_of({c})", depth + 1)
        for k in range(0, len(cases), 2):
            case, block = cases[k], cases[k + 1]
            child = self.em.block_frame(("Block", block, self.scope), block.line)
            if case.val == "else":
                self.emit("} else {" if k else "{", depth + 1)
                self.invoke(child.fn, [p], child.waits, m.line, depth + 2)
                continue
            self.emit(f"{'} else ' if k else ''}if ({cls_of} == {self.em.class_id(case.val)}) {{", depth + 1)
            if case.val != "Nil":
                self.em.boxref(case.val, m.line)
            self.invoke(child.fn, [p], child.waits, m.line, depth + 2)
        self.emit("}", depth + 1)
        self.emit("}", depth)

    def send(self, p, t, m, args, depth):
        """Send m to the value at C pointer p, of class t. An argument that holds
        buffers may share one with the receiver (`piles push piles.0`, `g grab g`):
        it is held for the message, so changing the receiver copies that buffer
        first and the argument stays as it was."""
        held = [(self.em.managed(at), c) for c, at in args
                if at not in ("String literal", "Class") and c != "NULL" and self.em.managed(at)]
        if not self.em.managed(t):
            held = []
        for fn, c in held:
            self.emit(f"{fn}_retain({c});", depth)
            self.own(c, fn)
        self.send_now(p, t, m, args, depth)
        for fn, c in held:
            self.emit(f"{fn}_release({c});", depth)
        for c, at in args:
            if at == "Block":
                for line in c[2]:
                    self.emit(line, depth)

    def send_now(self, p, t, m, args, depth):
        name, line = m.name, m.line
        if id(m) in self.em.checker.dispatches and t in self.classes.closed:
            # Every class of the closed Object t has the method: the value in
            # the box gets it, the box made unique first. An if chain, not a
            # switch: a method that waits resumes at a case label of the
            # frame's own switch, which a switch around it would take.
            for n, member in enumerate(self.classes.closed[t]):
                opening = "if" if n == 0 else "} else if"
                self.emit(f"{opening} (nr_class_of(*{p}) == {self.em.class_id(member)}) {{", depth)
                r = self.decl(f"{self.em.ctype(member, line)} *", f"{self.em.boxref(member, line)}({p})", depth + 1)
                self.send_now(r, self.em.plain(member), m, args, depth + 1)
            self.emit("}", depth)
            return
        x = p[1:] if p.startswith("&") else f"(*{p})"
        a = [c for c, _ in args]
        ts = [k for _, k in args]
        release = []
        if name in OPERATORS and isinstance(t, str) and self.classes.find_method(t, name):
            self.gen_call(p, t, m, args, depth)  # the class's own operator
        elif name == ":=":
            heap = self.em.managed(t)
            if self.em.dyn(t):
                v = self.convert(a[0], ts[0], t, f":=: this is {self.em.display(t)}, cannot hold %s", depth, release)
                # An Object keeps the class it holds; a closed Object takes any of its classes.
                setter = "nr_Object_set" if t == "Object" else "nr_Object_assign"
                self.emit(f"{setter}({p}, {v});", depth)
            else:
                v = self.convert(a[0], ts[0], t, f":=: this is {self.em.display(t)}, cannot hold %s", depth, release)
                self.emit(f"{heap}_assign({p}, {v});" if heap else f"{x} = {v};", depth)
        elif name == "is":
            cls = a[1]
            if not self.em.dyn(ts[0]):
                self.emit(f"{x} = {int(ts[0] == cls)};", depth)
            elif cls == "Object":  # no value is exactly an Object
                self.emit(f"{x} = 0;", depth)
            else:
                self.emit(f"{x} = nr_class_of({a[0]}) == {self.em.class_id(cls)};", depth)
        elif name in ("+", "-", "*", "/", "%") and self.em.scalar(t) in ("Int", "Float", "Byte"):
            if self.em.scalar(t) == "Byte" and name in ("/", "%"):  # wraps as it goes back
                self.emit(f"{x} = (uint8_t)nr_{'div' if name == '/' else 'mod'}({x}, {a[0]});", depth)
            elif self.em.scalar(t) == "Int" and name in ("/", "%"):
                self.emit(f"{x} = nr_{'div' if name == '/' else 'mod'}({x}, {a[0]});", depth)
            else:
                self.emit(f"{x} {name}= {a[0]};", depth)
        elif name in ("==", "!=") and not (self.em.scalar(ts[0]) in SCALARS and self.em.scalar(ts[1]) in SCALARS):
            l, r = ("Object" if self.em.dyn(k) else k for k in ts)  # a closed Object is a box too
            if l == "Object" and r == "Object":
                same = f"nr_eq_objects({a[0]}, {a[1]}, {c_string(name)})"
                self.em.compares_objects = True
            else:
                if r == "Nil":
                    a[1], r = "NULL", "Object"
                if l == "Nil":
                    a[0], l = "NULL", "Object"
                cls = r if l == "Object" else l
                u = [self.convert(c, k, cls, f"'{name}': cannot compare " + ("%s with " + self.em.display(cls)
                     if k2 == 0 else self.em.display(cls) + " with %s"), depth, release)
                     for k2, (c, k) in enumerate(zip(a[:2], (l, r)))]
                if cls == "Object":
                    same = f"nr_eq_objects({u[0]}, {u[1]}, {c_string(name)})"
                    self.em.compares_objects = True
                else:
                    same = self.em.eq(cls, u[0], u[1], line)
            self.emit(f"{x} = {'!' if name == '!=' else ''}{same};", depth)
        elif name in CONVERSIONS and CONVERSIONS[name] == self.em.scalar(t):
            self.emit(f"{x} = {a[0]};", depth)  # between copies of one primitive
        elif name in OPS:
            if self.em.scalar(ts[0]) not in SCALARS:
                raise not_yet(line, f"comparing {self.em.display(ts[0])} values")
            self.emit(f"{x} = {a[0]} {name} {a[1]};", depth)
        elif name == "!":
            self.emit(f"{x} = !{x};", depth)
        elif name in ("&&", "||"):
            self.emit(f"{x} = {x} {name} {a[0]};", depth)
        elif name == "run" and t == "Address":
            self.gen_run(p, args, line, depth)
        elif name == "run" and self.classes.is_generator(t):
            self.gen_generator_run(p, t, args, line, depth)
        elif name == "step" and self.classes.is_generator(t) and not self.classes.find_method(t, name):
            self.gen_step(p, t, args, depth, release)
        elif name in ("push", "pop", "put", "swap", "concat", "clear") and self.classes.is_array(t):
            arr = self.em.array(t)
            if name in ("push", "put"):
                elem = self.classes.element(t)
                a[-1] = self.convert(a[-1], ts[-1], elem, f"{name}: {self.em.display(t)} holds "
                                     f"{self.em.display(elem)}, got %s", depth, release)
            if name == "pop":
                self.emit(f"{arr}_pop({p}, {c_string(self.em.display(t))});", depth)
            elif name == "clear":
                self.emit(f"{arr}_clear({p});", depth)
            elif name in ("push", "put") and self.classes.holds_bytes(t):
                a[-1] = f"(uint8_t){a[-1]}"
                self.emit(f"{arr}_{name}({', '.join([p] + a)});", depth)
            else:
                self.emit(f"{arr}_{name}({', '.join([p] + a)});", depth)
        elif name == "append" and t == "String":
            self.gen_append(p, args[0], m, depth)
        elif name == "appendFields" and t == "String":
            self.gen_append_fields(p, args[0], m, depth)
        elif name == "do":
            self.gen_do(p, m, args, depth)
        elif name in BUILTINS:
            raise not_yet(line, f"the message {name}")
        else:
            self.gen_call(p, t, m, args, depth)
        for r in release:
            self.emit(r, depth)

    def gen_run(self, p, args, line, depth):
        """address run value [ v | ... ]: a new actor, whose Program's first
        frame holds a copy of value and of the values the block uses, and
        the actor's copy of the top-level values its methods read; its step
        runs the block on them and releases them. Its turn starts it."""
        (state, st), ((fn, _, _, copies, t), _) = args
        waits = self.em.block_frame(t, line).waits
        env, run = self.em.new_name("nr_env"), self.em.new_name("nr_run")
        member = {state: "state"}
        member.update((c, f"c{k}") for k, (c, _) in enumerate(copies))
        held = [(state, st)] + copies
        members = ["NrFrame h;"] + [f"{self.em.ctype(t, line)} {member[c]};" for c, t in held]
        self.em.types.append(f"typedef struct {{ {' '.join(members)} }} {env};")
        given = ["&e->state"] + [f"&e->{member[c]}" if self.classes.is_record(t) else f"e->{member[c]}"
                                 for c, t in copies]
        call = f"{fn}({', '.join(given)})"
        managed = [(self.em.managed(t), member[c]) for c, t in held if self.em.managed(t)]
        proto = f"static int {run}(NrFrame *f)"
        lines = [proto + " {", f"    {env} *e = ({env} *)f;"]
        if waits:
            lines += ["    if (f->at == 0) { f->at = 1; return nr_enter(f, " + call + "); }"]
        else:
            lines += [f"    {call};"]
        lines += [f"    {fn_}_release(e->{m});" for fn_, m in managed]
        lines += ["    return NR_DONE;", "}"]
        # Dropped only if the program ends while it runs: what it holds goes too.
        lines += [f"static void {run}_drop(NrFrame *f) {{", f"    {env} *e = ({env} *)f; (void)e;"]
        lines += [f"    {fn_}_release(e->{m});" for fn_, m in managed] + ["}"]
        lines.append(f"static const NrFrameOps {run}_ops = {{ sizeof({env}), nr_frame_copy_nothing, {run}_drop }};")
        self.em.functions.append((proto, lines))
        e = self.temp()
        self.emit(f"{{ {env} *{e} = nr_frame(sizeof *{e}, {run}); {e}->h.ops = &{run}_ops;", depth)
        for c, t in held:
            fn_ = self.em.managed(t)
            self.emit(f"{e}->{member[c]} = {c};" + (f" {fn_}_retain({c});" if fn_ else ""), depth + 1)
        self.emit(f"nr_run({p}, nr_actor_new(&{e}->h)); }}", depth)

    def gen_generator_run(self, p, t, args, line, depth):
        """generator run value [ v a b | ... ] a b: a new generator, whose first
        frame holds copies of value and of a and b and runs the block on them,
        run to its first yield; it replaces the receiver."""
        (state, st), ((fn, _, _, copies, bt), _) = args[:2]
        extras = args[2:]
        g = f"nr_G_{t}"
        yields, answers = self.classes.generator_of(t)
        waits = self.em.block_frame(bt, line).waits
        env, run = self.em.new_name("nr_env"), self.em.new_name("nr_run")
        held = [(state, st, "state")] + [(c, ct, f"a{k}") for k, (c, ct) in enumerate(extras)] \
            + [(c, ct, f"c{k}") for k, (c, ct) in enumerate(copies)]
        members = ["NrFrame h;"] + [f"{self.em.ctype(ct, line)} {m};" for _, ct, m in held]
        self.em.types.append(f"typedef struct {{ {' '.join(members)} }} {env};")
        given = ["&e->state"] + [f"&e->{m}" if self.classes.is_record(ct) else f"e->{m}" for _, ct, m in held[1:]]
        call = f"{fn}({', '.join(given)})"
        managed = [(self.em.managed(ct), m) for _, ct, m in held if self.em.managed(ct)]
        proto = f"static int {run}(NrFrame *f)"
        lines = [proto + " {", f"    {env} *e = ({env} *)f;"]
        if waits:
            lines.append("    if (f->at == 0) { f->at = 1; return nr_enter(f, " + call + "); }")
        else:
            lines.append(f"    {call};")
        lines += [f"    {fn_}_release(e->{m});" for fn_, m in managed] + ["    return NR_DONE;", "}"]
        # It holds its copies for as long as the block runs: a copy of the
        # generator retains them, and dropping it releases them.
        for what, how in (("copy", "retain"), ("drop", "release")):
            params = "NrFrame *f, NrCopy *c" if what == "copy" else "NrFrame *f"
            lines += [f"static void {run}_{what}({params}) {{", f"    {env} *e = ({env} *)f; (void)e;"
                      + (" (void)c;" if what == "copy" else "")]
            lines += [f"    {fn_}_{how}(e->{m});" for fn_, m in managed] + ["}"]
        lines.append(f"static const NrFrameOps {run}_ops = {{ sizeof({env}), {run}_copy, {run}_drop }};")
        self.em.functions.append((proto, lines))
        gv, e = self.temp(), self.temp()
        self.emit(f"{{ {g} *{gv} = nr_alloc(sizeof *{gv});", depth)
        self.emit(f"{gv}->g.rc = 1; {gv}->g.size = sizeof *{gv}; {gv}->g.slots = {g}_slots;", depth + 1)
        self.emit(f"{gv}->g.pass = 0; {gv}->g.pass_message = {gv}->g.pass_answer = NULL;", depth + 1)
        self.emit(f"{gv}->yielded = {self.em.prototype(yields, line)}; "
                  f"{gv}->answer = {self.em.prototype(answers, line)};", depth + 1)
        self.emit(f"{env} *{e} = nr_frame(sizeof *{e}, {run}); {e}->h.ops = &{run}_ops;", depth + 1)
        for c, ct, m in held:
            fn_ = self.em.managed(ct)
            self.emit(f"{e}->{m} = {c};" + (f" {fn_}_retain({c});" if fn_ else ""), depth + 1)
        self.emit(f"{gv}->g.top = &{e}->h;", depth + 1)
        self.emit(f"nr_gen_step(&{gv}->g);", depth + 1)
        x = p[1:] if p.startswith("&") else f"(*{p})"
        self.emit(f"{g}_release({x}); {x} = {gv}; }}", depth)
        self.pass_on(x, t, line, depth)

    def gen_step(self, p, t, args, depth, release):
        """generator step answer: the answer to what it yielded, and on to its
        next yield. A generator shared with a copy is copied first."""
        g = f"nr_G_{t}"
        x = p[1:] if p.startswith("&") else f"(*{p})"
        self.emit(f"{g}_unique({p});", depth)
        self.emit(f'if (nr_gen_ended((const NrGen *){x})) nr_fail("step: the generator has ended");', depth)
        if args:
            answers = self.em.plain(self.classes.generator_of(t)[1])
            (c, at), = args
            v = self.convert(c, at, answers, f"step: {self.em.display(t)} is answered with "
                             f"{self.em.display(answers)}, got %s", depth, release)
            heap = self.em.managed(answers)
            self.emit(f"{heap}_assign(&{x}->answer, {v});" if heap else f"{x}->answer = {v};", depth)
        self.emit(f"nr_gen_step(&{x}->g);", depth)
        self.pass_on(x, t, None, depth)

    def pass_on(self, x, t, line, depth):
        """The generator x, of class t, was just stepped: while it stopped at
        a yield that passes out, yield its message here in turn, to the
        generator running this code, and step it again with the answer. If
        that generator's class names the message's class, its driver gets
        the message; else it passes on, out through whoever steps it, and
        the answer comes back the same way. x is read again after each stop:
        what goes on may be a copy."""
        passing = self.em.checker.passes.get(t)
        if not passing:
            return
        gen = self.scope.generator
        here = f"(({self.em.ctype(gen, line)})nr_gen_current)"
        yields, answers = (self.em.plain(c) for c in self.classes.generator_of(gen))
        g = f"nr_G_{t}"
        start = len(self.lines)
        self.emit(f"while ({x}->g.pass) {{", depth)
        for request, (answer, _) in sorted(passing.items()):
            rt = self.em.ctype(request, line)
            self.emit(f"if ({x}->g.pass == {self.em.pass_tag(request)}) {{", depth + 1)
            message = f"(*({rt} *){x}->g.pass_message)"
            at = self.em.ctype(answer, line) if answer != "Nil" else None
            where = f"(*({at} *){x}->g.pass_answer)"
            heap = self.em.managed(answer) if at else None
            k = self.resume(line)
            if self.em.checker.takes(self.classes.generator_of(gen)[0], request):
                release = []
                v = self.convert(message, request, yields, f"yield: {self.em.display(gen)} yields "
                                 f"{self.em.display(yields)}, got %s", depth + 2, release)
                fn = self.em.managed(yields)
                self.emit(f"{fn}_assign(&{here}->yielded, {v});" if fn else f"{here}->yielded = {v};", depth + 2)
                for r in release:
                    self.emit(r, depth + 2)
                self.emit(f"F->h.at = {k}; return NR_YIELD;", depth + 2)
                self.label(k, depth + 2)
                self.emit(f"{g}_unique(&{x});", depth + 2)
                if at:
                    release = []
                    v = self.convert(f"{here}->answer", answers, answer, f"step: the answer to a "
                                     f"{self.em.display(request)} is {self.em.display(answer)}, got %s",
                                     depth + 2, release)
                    self.emit(f"{heap}_assign(&{where}, {v});" if heap else f"{where} = {v};", depth + 2)
                    for r in release:
                        self.emit(r, depth + 2)
            else:
                # Its answer comes back here, from the generator stepping this one.
                held = self.decl(at, self.em.prototype(answer, line), depth + 2) if at else None
                if heap:
                    self.own(held, heap)
                self.emit(f"nr_gen_current->pass = {self.em.pass_tag(request)}; "
                          f"nr_gen_current->pass_message = {x}->g.pass_message; "
                          f"nr_gen_current->pass_answer = {'&' + held if held else 'NULL'};", depth + 2)
                self.emit(f"F->h.at = {k}; return NR_YIELD;", depth + 2)
                self.label(k, depth + 2)
                self.emit(f"{g}_unique(&{x});", depth + 2)
                if heap:  # moved down, so held is empty again
                    self.emit(f"{{ {at} old = {where}; {where} = {held}; {held} = "
                              f"{self.em.prototype(answer, line)}; {heap}_release(old); }}", depth + 2)
                elif held:
                    self.emit(f"{where} = {held};", depth + 2)
            self.emit("}", depth + 1)
        self.emit(f"nr_gen_step(&{x}->g);", depth + 1)
        self.emit("}", depth)
        self.loop_lines(start)

    def gen_yield(self, m, depth):
        """yield message answer: message into the generator being stepped, as
        what it yielded; the frame stops, and goes on when the generator is
        stepped again, with the answer it was given. The generator is read
        again then: what goes on may be a copy."""
        gen = self.scope.generator
        g = f"(({self.em.ctype(gen, m.line)})nr_gen_current)"
        yields, answers = (self.em.plain(c) for c in self.classes.generator_of(gen))
        c, t = self.expr(m.args[0])
        if not self.em.checker.takes(self.classes.generator_of(gen)[0], t, m.args[0]):
            self.gen_passing_yield(m, c, t, depth)
            return
        release = []
        self.emit("{", depth)
        v = self.convert(c, t, yields, f"yield: {self.em.display(gen)} yields {self.em.display(yields)}, got %s",
                         depth + 1, release)
        heap = self.em.managed(yields)
        self.emit(f"{heap}_assign(&{g}->yielded, {v});" if heap else f"{g}->yielded = {v};", depth + 1)
        for r in release:
            self.emit(r, depth + 1)
        self.emit("}", depth)
        k = self.resume(m.line)
        self.emit(f"F->h.at = {k}; return NR_YIELD;", depth)
        self.label(k, depth)
        if len(m.args) > 1:
            target, vt = self.var(m.args[1].val, m.line)
            heap = self.em.managed(vt)
            self.emit(f"{heap}_assign(&{target}, {g}->answer);" if heap else f"{target} = {g}->answer;", depth)

    def gen_passing_yield(self, m, c, t, depth):
        """yield message answer, of a class the generator's class doesn't
        name: the frame keeps a copy of the message, and the generator says
        where it and the answer are, for its stepper to pass out."""
        t = self.em.plain(t)
        message = self.decl(self.em.ctype(t, m.line), c, depth)
        heap = self.em.managed(t)
        if heap:
            self.emit(f"{heap}_retain({message});", depth)
            self.own(message, heap)
        answer = "NULL"
        if len(m.args) > 1:
            answer = "&" + self.var(m.args[1].val, m.line)[0]
        self.emit(f"nr_gen_current->pass = {self.em.pass_tag(t)}; nr_gen_current->pass_message = &{message}; "
                  f"nr_gen_current->pass_answer = {answer};", depth)
        k = self.resume(m.line)
        self.emit(f"F->h.at = {k}; return NR_YIELD;", depth)
        self.label(k, depth)
        # Kept until here, so it is in the frame while the generator is stopped.
        self.emit(f"{heap}_release({message});" if heap else f"(void){message};", depth)

    def gen_append(self, p, arg, m, depth):
        c, t = arg
        t = self.em.plain(t)
        if t == "String literal":
            self.append_literal(p, c.val, depth)
            return
        if t == "Nil":
            self.append_literal(p, "nil", depth)
            return
        if self.em.dyn(t):  # by the format of the class the box holds
            self.emit(f"nr_append_Object({p}, {c});", depth)
            return
        self.em.ensure_format(t, m.line if m else 0)
        self.emit(f"{self.em.formats[t][2]}({p}, {'&' if self.classes.is_record(t) else ''}{c});", depth)

    def gen_append_fields(self, p, arg, m, depth):
        """{x: 3, y: 4}: each field by its own class's format."""
        c, t = arg
        if not self.classes.is_record(t):
            raise CompileError(m.line, f"appendFields: expected a record, got {self.em.display(t)}")
        if not self.classes.fields[t]:  # {}: the record itself is never read
            self.emit(f"(void){c};", depth)
        self.append_literal(p, "{", depth)
        for k, (name, _) in enumerate(self.classes.fields[t]):
            self.append_literal(p, (", " if k else "") + name + ": ", depth)
            fc = self.classes.field(t, name)[1]
            self.gen_append(p, (f"{c}.{self.em.member(t, name)}", fc), m, depth)
        self.append_literal(p, "}", depth)

    def gen_do(self, p, m, args, depth):
        """x do f a b: the block's function, called on x."""
        (fn, caps, _, _, t), _ = args[0]
        a = []
        for c, at in args[1:]:
            a.append(f"&{c}" if self.classes.is_record(at) or at in self.classes.frames else c)
        self.invoke(fn, [p] + a + caps, self.em.block_frame(t, m.line).waits, m.line, depth)

    def invoke(self, fn, cargs, waits, line, depth):
        """Call a method's or block's function: directly, or entering its
        frame if it waits."""
        call = f"{fn}({', '.join(cargs)})"
        if waits:
            self.enter(call, line, depth)
        else:
            self.emit(call + ";", depth)

    def callee(self, t, m):
        """The method m calls on a value of class t: (its block, its declared
        parameter classes, the key of the version called), or None for a
        built-in message."""
        block = self.classes.find_method(t, m.name)
        if block is None:
            return None
        declared = [c if c in (None, "Block") else self.classes.resolve(t, c) or "Object"
                    for c in block.param_classes[1:]]
        given = tuple(self.em.checker.type_of(a, self.scope) for a, want in zip(m.args, declared)
                      if want in (None, "Block"))
        yields = self.em.checker.method_yields.get((m.name, t, tuple(map(use_key, given))))
        key = self.em.method_key(block, t, given, self.scope.generator if yields else None)
        return block, declared, key

    def gen_call(self, p, t, m, args, depth):
        """A method of the receiver's class: its version for that class, and for
        what its parameters typed by use are given, and the generator it yields
        to, called directly."""
        found = self.callee(t, m)
        if found is None:
            raise CompileError(m.line, f"{self.em.display(t)} does not understand '{m.name}'")
        block, declared, key = found
        fn = self.em.method_names.get(key)
        if fn is None:
            raise CompileError(m.line, f"{self.em.display(t)} {m.name}: no version was checked")
        a, release = [], []
        for (c, at), want, param in zip(args, declared, block.val[0][1:]):
            if want == "Block":
                a.extend(c[1])
                continue
            if want is None:  # typed by use: the version takes the class given
                a.append(f"&{c}" if self.classes.is_record(at) or at in self.classes.frames else c)
                continue
            if (at != want and not self.em.checker.fits(want, at) and not (self.em.scalar(want) == "Byte" and at == "Int")
                    and self.em.scalar(want) != self.em.scalar(at)):  # a literal into a copy: the checker saw it
                raise CompileError(m.line, f"{m.name}: {param} is {self.em.display(want)}, got {self.em.display(at)}")
            c = self.convert(c, at, want, f"{m.name}: {param} is {self.em.display(want)}, got %s", depth, release)
            a.append(f"&{c}" if self.classes.is_record(want) else c)
        self.invoke(fn, [p] + a, key in self.em.waiting, m.line, depth)
        for r in release:
            self.emit(r, depth)

    # -- control flow

    def cond(self, a):
        """A condition, as a C expression."""
        c, t = self.expr(a)
        if self.em.scalar(t) != "Bool":
            raise CompileError(a.line, f"expected a Bool, got {self.em.display(t)}")
        return c

    def gen_control(self, m, depth):
        a = m.args
        if m.name in ("if", "unless"):
            neg = "!" if m.name == "unless" else ""
            self.emit(f"if ({neg}({self.cond(a[0])})) {{", depth)
            self.gen_stmts(a[1].val[1], depth + 1)
            self.emit("}", depth)
        elif m.name == "ifElse":
            self.emit(f"if ({self.cond(a[0])}) {{", depth)
            self.gen_stmts(a[1].val[1], depth + 1)
            self.emit("} else {", depth)
            self.gen_stmts(a[2].val[1], depth + 1)
            self.emit("}", depth)
        elif m.name == "loop":
            start = len(self.lines)
            self.emit("for (;;) {", depth)
            self.gen_stmts(a[0].val[1], depth + 1)
            self.emit("}", depth)
            self.loop_lines(start)
        elif m.name == "stop":
            self.emit("break;", depth)
        elif m.name == "for":
            self.gen_for(m, depth)
        elif m.name in ("send", "call"):  # the message is an Object
            to, tt = self.expr(a[0])
            release = []
            to = self.convert(to, tt, "Address", f"{m.name}: address must be Address, got %s", depth, release)
            if tt != "Address" and not self.em.dyn(tt):
                raise CompileError(m.line, f"{m.name}: expected an Address, got {self.em.display(tt)}")
            c, t = self.expr(a[1])
            body = self.convert(c, t, "Object", None, depth, release)
            if m.name == "send" and self.scope.generator == "Program":
                # The actor's own turn would send it at once and step on:
                # done here, so code that sends needn't be a waiting frame.
                self.emit(f"nr_send({to}, {body});", depth)
                for r in release:
                    self.emit(r, depth)
            elif m.name == "send":  # whoever steps the generator sees it, then the actor's turn sends it
                self.emit("{", depth)
                received = self.gen_wait(3, to, body, m.line, depth + 1)
                self.emit(f"nr_R_Received_release({received});", depth + 1)  # nothing is answered
                for r in release:
                    self.emit(r, depth + 1)
                self.emit("}", depth)
            else:  # the actor's turn sends it, from a reply address of its own
                self.emit("{", depth)
                received = self.gen_wait(2, to, body, m.line, depth + 1)
                for r in release:
                    self.emit(r, depth + 1)
                got = self.decl("NrBox *", f"{received}.f_message", depth + 1)
                self.emit(f"{received}.f_message = NULL;", depth + 1)
                self.gen_take(a[2].val, got, "call", m.line, depth + 1)
                self.emit("}", depth)
        elif m.name == "receive":
            self.emit("{", depth)
            received = self.gen_wait(1, "-1", "NULL", m.line, depth + 1)
            if len(a) > 1:
                self.emit(f"{self.var(a[1].val, m.line)[0]} = {received}.f_sender;", depth + 1)
            got = self.decl("NrBox *", f"{received}.f_message", depth + 1)
            self.emit(f"{received}.f_message = NULL;", depth + 1)
            self.gen_take(a[0].val, got, "receive", m.line, depth + 1)
            self.emit("}", depth)
        elif m.name == "match":
            self.gen_match(m, depth)
        elif m.name == "yield":
            self.gen_yield(m, depth)
        elif m.name == "c":
            self.gen_c(m, depth)
        else:
            raise not_yet(m.line, m.name)

    def gen_wait(self, kind, to, body, line, depth):
        """receive (kind 1), call (kind 2, of to with body, borrowed) or send
        (kind 3, the same): a yield of a Wait, to the actor's turn or a generator on the way that
        names Wait. Returns a temporary holding what was Received, whose
        message the caller takes."""
        gen = self.scope.generator
        wait = self.decl("nr_R_Wait", self.em.prototype("Wait", line), depth)
        self.emit(f"{wait}.f_kind = {kind}; {wait}.f_to = {to}; {wait}.f_message = {body}; "
                  f"nr_Object_retain({body});", depth)
        received = self.decl("nr_R_Received", self.em.prototype("Received", line), depth)
        yields = self.classes.generator_of(gen)[0]
        k = self.resume(line)
        if self.em.checker.takes(yields, "Wait"):
            here = f"(({self.em.ctype(gen, line)})nr_gen_current)"
            release = []
            v = self.convert(wait, "Wait", self.em.plain(yields), None, depth, release)
            self.emit(f"{self.em.managed(yields)}_assign(&{here}->yielded, {v});", depth)
            for r in release:
                self.emit(r, depth)
            self.emit(f"nr_R_Wait_release({wait}); F->h.at = {k}; return NR_YIELD;", depth)
            self.label(k, depth)
            self.emit(f"nr_R_Received_assign(&{received}, {here}->answer);", depth)
        else:
            # It passes out: the frame keeps the Wait and a place for the answer meanwhile.
            self.own(wait, "nr_R_Wait")
            self.own(received, "nr_R_Received")
            self.emit(f"nr_gen_current->pass = {self.em.pass_tag('Wait')}; "
                      f"nr_gen_current->pass_message = &{wait}; nr_gen_current->pass_answer = &{received};", depth)
            self.emit(f"F->h.at = {k}; return NR_YIELD;", depth)
            self.label(k, depth)
            self.emit(f"nr_R_Wait_release({wait});", depth)
        return received

    def gen_take(self, name, got, how, line, depth):
        """A received box into variable name, checked against its class, and released."""
        target, t = self.var(name, line)
        if t == "Object":
            self.emit(f"nr_Object_assign(&{target}, {got});", depth)
        else:
            release = []
            v = self.convert(got, "Object", t, f"{how} {name}: it holds {self.em.display(t)}, "
                             "cannot hold %s", depth, release)
            heap = self.em.managed(t)
            self.emit(f"{heap}_assign(&{target}, {v});" if heap else f"{target} = {v};", depth)
        self.emit(f"nr_Object_release({got});", depth)

    def gen_match(self, m, depth):
        """An if chain on the box's class, not a C switch: a stop in a case must
        leave the loop. The box is held until its case has taken the value, and
        let go before the body runs, since the body may change the subject."""
        subject, cases = m.args[0], m.args[1:]
        c, t = self.expr(subject)
        self.emit("{", depth)
        box = self.decl("NrBox *", c, depth + 1)
        self.emit(f"nr_Object_retain({box});", depth + 1)
        self.own(box, "nr_Object")
        cls_of = self.decl("int", f"nr_class_of({box})", depth + 1)
        has_else = False
        for k, (case, var, body) in enumerate(zip(cases[::3], cases[1::3], cases[2::3])):
            opening = "" if k == 0 else "} else "
            if case.kind == "symbol":
                has_else = True
                self.emit(f"{opening}{{" if k else "{", depth + 1)
            else:
                self.emit(f"{opening}if ({cls_of} == {self.em.class_id(case.val)}) {{", depth + 1)
                if var.val:
                    target, vt = self.var(var.val, m.line)
                    if self.em.dyn(vt):
                        self.emit(f"nr_Object_assign(&{target}, {box});", depth + 2)
                    else:
                        release = []
                        v = self.convert(box, t, vt, f"match: expected {self.em.display(vt)}, got %s",
                                         depth + 2, release)
                        heap = self.em.managed(vt)
                        self.emit(f"{heap}_assign(&{target}, {v});" if heap else f"{target} = {v};", depth + 2)
                        for r in release:
                            self.emit(r, depth + 2)
            self.emit(f"nr_Object_release({box});", depth + 2)
            self.gen_stmts(body.val[1], depth + 2)
        if not has_else:  # every class has a case; a box can hold no other
            self.emit(f"}} else nr_Object_release({box});", depth + 1)
        else:
            self.emit("}", depth + 1)
        self.emit("}", depth)

    def gen_c(self, m, depth):
        """C text in place, in a block of its own, each $name its variable's C lvalue."""
        def sub(match):
            return self.var(match.group(1), m.line)[0]
        self.emit("{", depth)
        for line in dedent_c(m.args[0].val):
            self.emit(C_NAME_RE.sub(sub, line).rstrip(), depth + 1)
        self.emit("}", depth)

    def gen_for(self, m, depth):
        name, source, body = m.args
        var, vt = self.var(name.val, m.line)
        c, t = self.expr(source)
        if self.classes.inherits(t, "Range"):  # the prelude's: a plain C loop
            self.emit("{", depth)
            r = self.decl(self.em.ctype(t, m.line), c, depth + 1)
            n = self.decl("long", f"nr_range_len({r}.f_from, {r}.f_until, {r}.f_step)", depth + 1)
            x = self.decl("int64_t", f"{r}.f_from", depth + 1)
            k = self.decl("long", "0", depth + 1)
            start = len(self.lines)
            self.emit(f"for (; {k} < {n}; {k}++, {x} += {r}.f_step) {{", depth + 1)
            self.emit(f"{var} = {x};", depth + 2)
            self.gen_stmts(body.val[1], depth + 2)
            self.emit("} }", depth + 1)
            self.loop_lines(start)
        elif self.classes.is_array(t):
            arr = self.em.array(t)
            # The loop holds the array as it was, so the body may change the variable.
            self.emit("{", depth)
            src = self.decl(f"{arr} *", c, depth + 1)
            self.emit(f"{arr}_retain({src});", depth + 1)
            self.own(src, arr)
            k = self.decl("long", "0", depth + 1)
            start = len(self.lines)
            self.emit(f"for (; {k} < {arr}_len({src}); {k}++) {{", depth + 1)
            fn = self.em.managed(vt)
            if fn:
                self.emit(f"{fn}_assign(&{var}, {src}->data[{k}]);", depth + 2)
            else:
                self.emit(f"{var} = {src}->data[{k}];", depth + 2)
            self.gen_stmts(body.val[1], depth + 2)
            self.emit("}", depth + 1)
            self.loop_lines(start)
            self.emit(f"{arr}_release({src}); }}", depth + 1)
        elif self.classes.is_generator(t):
            # The loop steps a copy, so the variable stays as it was; the copy
            # shares the generator until its first step.
            g = f"nr_G_{t}"
            self.emit("{", depth)
            src = self.decl(f"{g} *", c, depth + 1)
            self.emit(f"{g}_retain({src});", depth + 1)
            self.own(src, g)
            start = len(self.lines)
            self.emit(f"while (!nr_gen_ended((const NrGen *){src})) {{", depth + 1)
            fn = self.em.managed(vt)
            if fn:
                self.emit(f"{fn}_assign(&{var}, {src}->yielded);", depth + 2)
            else:
                self.emit(f"{var} = {src}->yielded;", depth + 2)
            self.gen_stmts(body.val[1], depth + 2)
            self.emit(f"{g}_unique(&{src});", depth + 2)
            self.emit(f"nr_gen_step(&{src}->g);", depth + 2)
            self.pass_on(src, t, m.line, depth + 2)
            self.emit("}", depth + 1)
            self.loop_lines(start)
            self.emit(f"{g}_release({src}); }}", depth + 1)
        else:
            raise not_yet(m.line, f"for over {self.em.display(t)}")

    # -- the function

    def used(self):
        """What a block's function takes after its parameters: [(name, class)],
        the values it uses, and for a block it uses, what that one takes."""
        out = []
        for name, t in self.captures.items():
            if is_block(t):
                out.extend((f"{name}_{n}", ct) for n, ct in self.block_params[name].used())
            elif self.block:
                out.append((name, t))
        return out

    def block_c_params(self, p):
        """The C parameters for the values block p uses: [(C type, name)]."""
        out = []
        for name, t in self.block_params[p].used():
            record = self.classes.is_record(t)
            out.append((f"{'const ' if record else ''}{self.em.ctype(t, 0)} {'*' if record else ''}", f"bk_{p}_{name}"))
        return out

    def c_params(self):
        """The function's C parameters: [(C type, name)]."""
        if self.top:
            return []
        rcls = self.cls or self.vtype(self.receiver, 0)
        # Nothing else reaches a frame given as the receiver: no write through
        # another pointer, such as into an array's bytes, changes its variables.
        ps = [(f"{self.em.ctype(rcls, 0)} *{' restrict ' if rcls in self.classes.frames else ''}", "self")]
        for p in self.params:
            t = self.vtype(p, 0)
            if p in self.block_params:
                ps.extend(self.block_c_params(p))
            elif p in self.record_params:
                ps.append((f"const {self.em.ctype(t, 0)} *", f"pv_{p}"))
            else:
                ps.append((f"{self.em.ctype(t, 0)} ", f"v_{p}"))
        if self.block:  # the values it uses, copied where it was made
            for name, t in self.captures.items():
                if is_block(t):
                    ps.extend(self.block_c_params(name))
                elif self.classes.is_record(t):
                    ps.append((f"const {self.em.ctype(t, 0)} *", f"pv_{name}"))
                else:
                    ps.append((f"{self.em.ctype(t, 0)} ", f"v_{name}"))
        return ps

    def generate(self):
        self.gen_stmts(self.body, 1)
        if self.waits:
            self.place_temps()
        ps = self.c_params()
        listed = ", ".join(t + n for t, n in ps) or "void"
        # Unused is no warning: the prelude's methods are in every program.
        proto = f"static {'NrFrame *' if self.waits else 'void '}{self.fn}({listed})"
        if not self.top:
            proto = "NR_FN " + proto[len("static "):]
        if self.key and self.key[0] == "block" and not self.waits:
            # A block is called from the one method version it was given to.
            # Inlined there, a recursive method's frame stays in registers:
            # left to itself, the C compiler may inline the method into the
            # block instead, and keep the frame in memory at every level.
            proto = proto.replace("NR_FN ", "NR_FN __attribute__((always_inline)) inline ", 1)
        F = self.F
        # Variables kept in a struct, not as C locals: a waiting frame's, and a
        # frame passed as a value. [(C type, name)], besides the parameters.
        members = []
        out = []
        if self.framed and not self.waits:
            out.append(f"    {self.em.frame_type(self.scope.frame_class)} V;")
            out += [f"    V.{n} = {n};" for _, n in ps]
        for p in self.owned_params:
            t = self.vtype(p, 0)
            if p in self.record_params:
                members.append((self.em.ctype(t, 0), f"v_{p}"))
                out.append(f"    {F or self.em.ctype(t, 0) + ' '}v_{p} = *{F}pv_{p};")
            if self.em.managed(t):
                out.append(f"    {self.em.managed(t)}_retain({F}v_{p});")
        for name in self.locals:
            t = self.vtype(name, 0)
            if self.top and name in self.scope.shared:
                member = self.em.shared_member(self.scope, name)
                self.em.shared.append((member, self.em.ctype(t, 0), t))
                out.append(f"    nr_shared_main.{member} = {self.em.prototype(t, 0)};")
            elif F:
                members.append((self.em.ctype(t, 0), f"v_{name}"))
                out.append(f"    {F}v_{name} = {self.em.prototype(t, 0)};")
            else:
                out.append(f"    {self.em.ctype(t, 0)} v_{name} = {self.em.prototype(t, 0)}; (void)v_{name};")
        # A method's copy of a top-level value, taken as it starts; a block's
        # copy of a value it changes. A frame borrows one it only reads, as it
        # does an argument: the value never changes after its let, and globals
        # are never freed. One it changes is its own: it retains it.
        mine = [n for n, t in self.captures.items() if not is_block(t) and (not self.block or n in self.changed)]
        owned_captures = [n for n in mine if n in self.changed]
        for name in mine:
            t = self.vtype(name, 0)
            if not self.block:
                found = self.scope
                while name not in found.vars:
                    found = found.parent
                if found in self.em.top_done and name not in self.em.top_done[found]:
                    raise not_yet(0, f"{name}: a top-level value first read by a format only a box needs")
                members.append((self.em.ctype(t, 0), f"v_{name}"))
                out.append(f"    {F or self.em.ctype(t, 0) + ' '}v_{name} = "
                           f"nr_shared_main.{self.em.shared_member(found, name)};"
                           + ("" if F else f" (void)v_{name};"))  # changed only, perhaps: its own copy
            elif self.classes.is_record(t):
                members.append((self.em.ctype(t, 0), f"v_{name}"))
                out.append(f"    {F or self.em.ctype(t, 0) + ' '}v_{name} = *{F}pv_{name};")
            if self.em.managed(t) and name in owned_captures:
                out.append(f"    {self.em.managed(t)}_retain({F}v_{name});")
        out.extend(self.lines)
        # A module's globals stay: other modules import them, and its methods read them.
        held = [n for n in self.locals if not self.top or self.fn == "nr_main" or n not in self.scope.shared]
        end = []
        for name in held + self.owned_params + owned_captures:
            heap = self.em.managed(self.vtype(name, 0))
            if heap:
                end.append(f"    {heap}_release({self.var(name, 0)[0]});")
        variables = [(t.rstrip(), n) for t, n in ps] + members
        if self.framed:
            listed_vars = " ".join(f"{t}{'' if t.endswith('*') else ' '}{n};" for t, n in variables) or "char nr_empty;"
            self.em.frame_structs.append(f"struct {self.em.frame_type(self.scope.frame_class)} {{ {listed_vars} }};")
        if not self.waits:
            self.em.functions.append((proto, [proto + " {"] + out + end + ["}"]))
            return
        # A struct holding everything, a step that runs it from where it
        # stopped, and the function that makes the frame.
        struct, step = f"nr_F_{self.fn}", f"{self.fn}_step"
        held_in = ([(self.em.frame_type(self.scope.frame_class), "V")] if self.framed else variables) + self.fields
        fields = " ".join(f"{t}{'' if t.endswith('*') else ' '}{n};" for t, n in held_in)
        lines = [f"struct {struct} {{ NrFrame h; {fields} }};",
                 f"static int {step}(NrFrame *nr_f) {{",
                 f"    struct {struct} *F = (struct {struct} *)nr_f;",
                 "    switch (F->h.at) {",
                 "    case 0:;"]
        lines += out + ["    }"] + end + ["    return NR_DONE;", "}"]
        lines += self.copy_and_drop(struct, ps, held + self.owned_params + owned_captures)
        lines += [proto + " {", f"    struct {struct} *F = nr_frame(sizeof *F, {step});",
                  f"    F->h.ops = &{self.fn}_ops;"]
        lines += [f"    {F}{n} = {n};" for _, n in ps] + ["    return &F->h;", "}"]
        self.em.functions.append((proto, lines))

    def copy_and_drop(self, struct, ps, owned):
        """A waiting frame's copy and drop functions, and its NrFrameOps: for
        a generator, which is copied and dropped part way. A copy moves the
        pointers into frames (its receiver, a record parameter, a place it is
        changing) to the copies, and retains its variables' values and the
        temporaries that hold values of their own where it stopped."""
        pointers = [f"{self.F}{n}" for t, n in ps
                    if n == "self" or n.startswith("pv_") or (n.startswith("bk_") and t.startswith("const "))]
        pointers += [f"F->{n}" for _, n in self.fields if n in self.places]
        values = [(heap, self.var(name, 0)[0]) for name in owned
                  for heap in [self.em.managed(self.vtype(name, 0))] if heap]
        stopped = []  # (case, [(prefix, temporary)]) for each case the frame may stop at
        for line, k in self.cases:
            live = [(fn, f"F->{n}") for n, fn in self.owned.items()
                    if n in self.spans and self.spans[n][0] < line <= self.spans[n][1]]
            if live:
                stopped.append((k, live))
        lines = []
        for what, how in (("copy", "retain"), ("drop", "release")):
            params = "NrFrame *nr_f, NrCopy *nr_c" if what == "copy" else "NrFrame *nr_f"
            lines += [f"static void {self.fn}_{what}({params}) {{",
                      f"    struct {struct} *F = (struct {struct} *)nr_f; (void)F;"
                      + (" (void)nr_c;" if what == "copy" else "")]
            if what == "copy":
                lines += [f"    {p} = (__typeof__({p}))nr_reloc(nr_c, {p});" for p in pointers]
            lines += [f"    {heap}_{how}({v});" for heap, v in values]
            if stopped:
                lines.append("    switch (F->h.at) {")
                for k, live in stopped:
                    lines.append(f"    case {k}: " + " ".join(f"{fn}_{how}({v});" for fn, v in live) + " break;")
                lines.append("    }")
            lines.append("}")
        lines.append(f"static const NrFrameOps {self.fn}_ops = {{ sizeof(struct {struct}), "
                     f"{self.fn}_copy, {self.fn}_drop }};")
        return lines


def top_level_changes(checker):
    """For each file, the top-level values that change after their let: the
    main program's own variables, which only its top level sees. A value
    nothing changes is a constant, which methods, blocks, actors and the files
    importing it read, all from one place. A message changes its receiver if
    it is built in or a body of it may (the copy analysis's summaries); a block
    changes a top-level value through the frame, by a name it destructures or
    a path through one of its parameters, not one it reads directly, which is
    its own copy."""
    from noreturn_copies import Walk
    walk = Walk(checker)

    def changing(msgs):
        return any(m.name is not None and (m.name not in walk.names or walk.receiver_changes.get(m.name))
                   for m in msgs)

    def scan(stmts, names, found, block=None):
        for s in stmts:
            kind = s.target[0]
            if kind in ("class", "import"):
                continue
            if kind == "control":
                for m in s.msgs:
                    named = CHANGED_BY_CONTROL.get(m.name, ())
                    found.update(a.val for k, a in enumerate(m.args)
                                 if k in named and a.kind == "name" and reaches(a.val, names, block))
                    if m.name == "c":  # C text may change any variable it names
                        found.update(n for n in c_names(m.args[0].val) if reaches(n, names, block))
            elif not s.let and changing(s.msgs):
                root = s.target[1]
                if reaches(root, names, block):
                    found.add(root)
                elif kind == "path" and block is not None and root in block[0]:
                    first = s.target[2][0] if s.target[2] else None
                    if isinstance(first, str) and first in names:
                        found.add(first)  # pass.inside + 1
            for m in s.msgs:
                for a in m.args:
                    if a.kind == "block":
                        params, body = a.val
                        if params is None:
                            scan(body, names, found, block)
                        else:
                            destructured = set()
                            for given in a.destructures.values():
                                destructured |= names if given == "*" else set(given)
                            scan(body, names, found, (set(params), destructured))

    def reaches(name, names, block):
        """Whether name, changed here, is the top-level value: at the top
        level, or in a block that destructured it."""
        return name in names and (block is None or name in block[1])

    changes = []
    for module, scope in zip(checker.modules, checker.scopes):
        names = {n for n in scope.vars if not n[0].isupper()}
        found = set()
        scan(module.stmts, names, found)
        changes.append(found)
    for module in checker.modules:
        for s in module.stmts:
            if s.target[0] == "import":
                _, exporter, pairs = s.target
                for name, _ in pairs:
                    if name in changes[exporter]:
                        raise CompileError(s.line, f"{name} changes after its let in "
                                                   f"{checker.modules[exporter].label}, so only that file's "
                                                   f"top level sees it: a value other files import never changes")
    return changes


def generate(comp, runtime):
    comp.top_changes = top_level_changes(comp.checker)
    waiting = set()
    while True:
        em = Emitter(comp, frozenset(waiting))
        out = em.generate(runtime)
        if not em.missed:
            return out
        waiting |= em.missed
