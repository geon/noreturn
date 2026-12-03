"""The typed back end: C where every value has the C type of its class.

Selected with `noreturnc.py --typed`. It takes the program as the checker left
it, so every variable and argument has a class, and emits plain C: Ints are
int64_t, arrays are counted buffers of their elements, and a method is one C
function per class it was checked for, called directly.

It covers stage 3's first slices of docs/static-types-plan.md. Anything else
is a compile error rather than a quiet fallback to the old back end.

A block with parameters, passed to each, map, collect, fold, find or filter,
is a C function: its receiver, its parameters, then the values it uses from
where it is written, copied when the block is made. The message is a C loop
calling it.

`append x` calls the format of x's class, decided when compiling: the class's
last `format`, or its nearest ancestor's. A format is compiled once per class
it writes, like a method, so the prelude's Array format becomes one function
per array class. Int, Float, Bool and String, while they keep the prelude's
formats, are written directly by the runtime.

A record is a C struct, held inline. A class is "managed" if its values hold
counted buffers: arrays, Strings, and records with such fields. Managed classes
get _retain, _release and _assign functions; storing a value retains it.

String is Array of Byte, NrString in the runtime. A Byte reads as an Int, and
storing one checks it is 0 to 255. A literal is a buffer made where it is first
used and held there, shared by every copy.

An Object is a box (NrBox): the value's class and the value; NULL is nil. A
value is boxed where it meets an Object, and unboxed, its class checked at run
time, where an Object meets a class. A message to an Object is a dispatch
function: a switch on the box's class, each case the message compiled for that
class. The classes that meet Object are known only once the whole program is
generated, so the cases, and the boxes' own functions, are made last.
"""
from noreturnc import BUILTINS, LITERALS, OPS, CompileError, c_string, let_targets
from noreturn_types import Scope

# The classes the runtime writes itself while they keep the prelude's format.
DIRECT_APPEND = {"Int": "nr_str_append_int", "Float": "nr_str_append_float", "Bool": "nr_str_append_bool",
                 "String": "nr_str_append_str", "Address": "nr_str_append_address"}
# The formatting primitives the prelude's formats call, by the class they write.
PRIMITIVES = {"appendDecimal": "Int", "appendFloat": "Float", "appendString": "String", "appendAddress": "Address"}
# The messages that take a block, and what the block's receiver is.
BLOCK_MESSAGES = ("each", "map", "collect", "fold", "find", "filter")

# The C type of each built-in class the back end knows.
C_TYPES = {"Int": "int64_t", "Float": "double", "Bool": "uint8_t", "Byte": "uint8_t", "Range": "NrRange",
           "String": "NrString *", "Object": "NrBox *", "Address": "int64_t"}
PROTOTYPES = {"Int": "0", "Float": "0.0", "Bool": "0", "Range": "((NrRange){0, 0, 1})", "String": "NULL",
              "Object": "NULL", "Address": "-1"}  # an Address is nowhere until actor binds it
SCALARS = ("Int", "Float", "Bool", "Address")
RANGE_FIELDS = {"from": "from", "until": "until", "by": "step"}
FLOAT_OPS = {"sqrt": "sqrt", "floor": "floor", "ceil": "ceil", "round": "round", "truncate": "trunc"}


def literal(text):
    """A String literal as a C expression: its buffer, borrowed."""
    return f"NR_LIT({c_string(text)}, {len(text.encode('utf-8'))})"


def not_yet(line, what):
    return CompileError(line, f"not in the typed back end yet: {what}")


class Site:
    """Something done to an Object: a C function switching on the box's class.
    kind is "send" (a message, after the path steps rest), "read" (the value
    at the end of rest, boxed) or "append" (writing an Object into a String).
    cases: class -> C lines, filled in as classes turn up."""

    def __init__(self, fn, kind, m=None, rest=(), params=(), indexes=(), line=0):
        self.fn, self.kind, self.m, self.rest, self.line = fn, kind, m, list(rest), line
        self.params = list(params)    # [(C parameter, class)]: the message's arguments
        self.indexes = list(indexes)  # Int variables the path steps index with
        self.cases = {}


def changed_names(stmts, acc):
    """Every variable a frame's statements change: the root of a statement's
    receiver, a let's target or a for's variable, in bodies too."""
    for s in stmts:
        if s.target[0] in ("var", "path"):
            acc.add(s.target[1])
        for m in s.msgs:
            if s.target == ("frame",) and m.name in ("for", "receive"):
                acc.add(m.args[0].val)
            for a in m.args:
                if a.kind == "block" and a.val[0] is None:
                    changed_names(a.val[1], acc)
    return acc


class Emitter:
    def __init__(self, comp):
        self.comp = comp
        self.checker = comp.checker
        self.classes = comp.checker.classes
        self.functions = []  # (prototype, lines)
        self.types = []      # C lines declaring the program's classes, in the order they were created
        self.made = set()    # the classes declared so far
        self.globals = []    # C declarations of exported values and methods' captures
        self.exports = {}    # module index -> its top-level locals, as nr_x<index>_<name>
        self.captures = {}   # a method version's C function -> [(name, class)] it copies at its define
        # Classes whose format the program replaced: append would have to run it.
        prelude = {id(m.args[0]) for s in comp.modules[0].stmts for m in s.msgs if m.name == "format"}
        self.custom_formats = {c for c, block in self.classes.formats if id(block) not in prelude}
        self.method_names = {}  # (id of the method's block, class) -> C function
        self.formats = {}  # class -> (format block, its scope for the class, C function)
        self.formats_made = False  # after this, a format is generated as soon as it is needed
        self.dynamic = []  # classes that meet Object; NR_CLS_<class> is its position + 1, Nil 0
        self.sites = []    # [Site]
        self.uses_files = False  # nr_files_answer reads and writes, rather than failing
        self.uses_network = False  # the nr_net_ functions box and read, rather than finding nothing
        self.equals = set()  # classes whose nr_eq_<class> is generated
        self.compares_objects = False  # == on Objects: nr_eq_Object is generated last
        self.counter = 0

    def new_name(self, prefix):
        self.counter += 1
        return f"{prefix}{self.counter}"

    def display(self, cls):
        return self.comp.display.get(cls, cls)

    # -- classes

    def ctype(self, cls, line):
        if cls in C_TYPES:
            return C_TYPES[cls]
        if cls in ("FileWrite", "Listen") and cls not in self.made:  # built-in records, declared when used
            self.declare(cls, line)
        if cls in self.made:
            return f"nr_A_{cls} *" if self.classes.is_array(cls) else f"nr_R_{cls}"
        raise not_yet(line, f"values of class {self.display(cls) if isinstance(cls, str) else cls[0]}")

    def prototype(self, cls, line):
        self.ctype(cls, line)
        if cls in PROTOTYPES:
            return PROTOTYPES[cls]
        if self.classes.is_record(cls):
            protos = [self.prototype(f, line) for _, f in self.fields(cls)] or ["0"]
            return f"((nr_R_{cls}){{{', '.join(protos)}}})"
        return "NULL"

    def fields(self, cls):
        """A record's [(C member, class)]."""
        out = []
        for name, _ in self.classes.fields[cls]:
            _, f = self.classes.field(cls, name)
            out.append((name if cls == "Range" else f"f_{name}", f))
        return out

    def member(self, cls, name):
        return name if cls == "Range" else f"f_{name}"

    def array(self, cls):
        """The C prefix of an array class's functions (_len, _at, _push ...)."""
        return "NrString" if cls == "String" else f"nr_A_{cls}"

    def managed(self, cls):
        """The C prefix of a class's _retain, _release and _assign, or None for
        a class whose values hold no counted buffer."""
        if cls == "Object":
            return "nr_Object"
        if self.classes.is_array(cls):
            return self.array(cls)
        if self.classes.is_record(cls) and cls != "Range" and any(self.managed(f) for _, f in self.fields(cls)):
            return f"nr_R_{cls}"
        return None

    def declare(self, cls, line):
        """The C declarations of a class created with let: an array's NR_ARRAY, a
        record's struct and, if it is managed, its functions."""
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

    def gather_classes(self):
        for module in self.comp.modules:
            for s in module.stmts:
                if s.target[0] != "class":
                    continue
                cls = s.target[1]
                if s.let and self.classes.has_prototype(cls):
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
                                                   "the typed back end calls one version per class")
                    defined[key] = True
                    for cls, scope in self.checker.method_instances.get(id(m.args[1]), []):
                        # A version for an abstract class is never called: no value has its class.
                        if self.classes.has_prototype(cls):
                            self.method_names[(id(m.args[1]), cls)] = f"nr_m_{cls}_{m.args[0].val}"

    # -- the program

    def check_formats(self):
        """Check the format of every class code appends, once per class, until
        the formats themselves append nothing new."""
        checker = self.checker
        done = set()
        while checker.appended.keys() - done:
            cls = min(checker.appended.keys() - done)
            done.add(cls)
            if (cls in DIRECT_APPEND and cls not in self.custom_formats) or cls in ("Object", "Nil"):
                continue
            block = checker.format_for(cls)
            if block is None or cls == "Object":
                raise not_yet(checker.appended[cls], f"append of {self.display(cls)}")
            self.formats[cls] = (block, checker.check_format(block, cls), f"nr_f_{cls}")

    def generate(self, runtime):
        self.check_formats()
        self.gather_classes()
        # Methods and formats first: the top levels copy what they capture at
        # their define and format statements.
        for module in self.comp.modules:
            for s in module.stmts:
                for m in s.msgs if s.target[0] == "class" else []:
                    if m.name == "define":
                        self.gen_method(m)
        for cls, (block, scope, fn) in list(self.formats.items()):
            params, stmts = block.val
            Frame(self, fn, scope, params[0], params[1:], stmts, cls="String").generate()
        self.formats_made = True
        last = len(self.comp.modules) - 1
        for k, module in enumerate(self.comp.modules):
            fn = "nr_main" if k == last else f"nr_module{k}"
            Frame(self, fn, self.checker.scopes[k], None, [], module.stmts, top=True,
                  module=None if k == last else k).generate()
        self.finish_objects()
        out = ["/* Generated by noreturnc --typed. */", runtime, ""]
        out.extend(self.types)
        out.append("enum { NR_CLS_Nil" + "".join(f", NR_CLS_{c}" for c in self.dynamic) + " };")
        out.append("")
        out.extend(self.globals)
        out.append("")
        out.extend(proto + ";" for proto, _ in self.functions)
        out.append("")
        for _, lines in self.functions:
            out.extend(lines)
            out.append("")
        calls = " ".join(f"nr_module{k}();" for k in range(len(self.comp.modules) - 1))
        out.append(f"int main(void) {{ nr_start(); {calls} nr_main(); return 0; }}")
        return "\n".join(out) + "\n"

    # -- made when needed: formats, and method versions an Object dispatch calls

    def ensure_format(self, cls, line):
        """The format append runs for cls, checked and compiled if it isn't yet."""
        if (cls in DIRECT_APPEND and cls not in self.custom_formats) or cls in self.formats:
            return
        block = self.checker.format_for(cls)
        if block is None:
            raise not_yet(line, f"append of {self.display(cls)}")
        fn = f"nr_f_{cls}"
        self.formats[cls] = (block, self.checker.check_format(block, cls), fn)
        if self.formats_made:
            params, stmts = block.val
            Frame(self, fn, self.formats[cls][1], params[0], params[1:], stmts, cls="String").generate()

    def ensure_method(self, block, cls, name, line):
        """The C function of a method's version for cls, checked and compiled if
        no call reached it while checking: one an Object dispatch calls."""
        key = (id(block), cls)
        if key in self.method_names:
            return self.method_names[key]
        declared = [self.classes.resolve(cls, c) or "Object" for c in block.param_classes[1:]]
        self.checker.check_method(name, cls, declared, line)
        scope = next(sc for c, sc in self.checker.method_instances[id(block)] if c == cls)
        fn = self.method_names[key] = f"nr_m_{cls}_{name}"
        params, stmts = block.val
        Frame(self, fn, scope, params[0], params[1:], stmts, cls=cls).generate()
        if self.captures.get(fn):
            raise not_yet(line, f"{name} on {self.display(cls)} through an Object: it uses top-level values")
        return fn

    # -- equality: two values of a class are equal if what they hold is

    def eq(self, cls, x, y, line):
        """A C expression: whether x and y, of class cls, are equal. Inside
        arrays and records, Objects of different classes are just unequal."""
        if cls in SCALARS:
            return f"({x} == {y})"
        if cls == "Object":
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

    def class_id(self, cls):
        if cls == "Nil":
            return "NR_CLS_Nil"
        if cls not in self.dynamic:
            self.dynamic.append(cls)
        return f"NR_CLS_{cls}"

    def box(self, cls, line):
        """The function boxing a value of cls."""
        self.ctype(cls, line)
        self.class_id(cls)
        return f"nr_box_{cls}"

    def unbox(self, cls, line):
        """The function checking a box holds cls, and reading its value."""
        self.ctype(cls, line)
        self.class_id(cls)
        return f"nr_unbox_{cls}"

    def site(self, kind, m=None, rest=(), params=(), indexes=(), line=0):
        if kind == "append":
            found = [s for s in self.sites if s.kind == "append"]
            if found:
                return found[0].fn
            site = Site("nr_append_Object", kind)
        else:
            site = Site(self.new_name("nr_read" if kind == "read" else "nr_dispatch"), kind, m, rest, params,
                        indexes, line)
        self.sites.append(site)
        return site.fn

    def gen_case(self, site, cls):
        """One case of a dispatch: the message, or the append, for a box of cls."""
        scope = Scope()
        scope.vars.update({g: "Int" for g in site.indexes})
        frame = Frame(self, site.fn, scope, None, [], [])
        line = site.m.line if site.m else site.line
        try:
            value = f"(*({self.ctype(cls, line)} *)NR_PAYLOAD(b))"
        except CompileError:
            return [f"nr_fail(\"{self.display(cls)} cannot be boxed here yet\");"]
        if site.kind == "append":
            try:
                frame.gen_append("s", (value, cls), None, 0)
            except CompileError as e:
                return [f"nr_fail({c_string(e.msg)});"]
            return frame.lines
        m = site.m
        try:
            if site.kind == "read":
                c, t = frame.path_read_from(value, cls, site.rest, line)
                release = []
                got = frame.convert(c, t, "Object", None, 0, release)
                if not release:  # an Object already: the caller's own reference
                    frame.emit(f"nr_Object_retain({got});", 0)
                frame.flush(0)
                frame.emit(f"return {got};", 0)
                return frame.lines
            p, t, rest = frame.path_ref_from(f"&{value}", cls, site.rest, line)
        except CompileError:
            # As the old runtime says it: the first step that fails.
            t = cls
            for g in site.rest:
                if self.classes.is_record(t) and isinstance(g, str) and self.classes.field(t, g):
                    t = self.classes.field(t, g)[1]
                elif self.classes.is_array(t):
                    t = self.classes.element(t)
                else:
                    break
            if self.classes.is_record(t):
                return [f"nr_fail(\"path: %s has no field '%s'\", {c_string(self.display(t))}, {c_string(str(g))});"]
            return [f"nr_fail(\"path: cannot step into %s\", {c_string(self.display(t))});"]
        args = [(f"(*{c})" if self.classes.is_record(at) else c, at) for c, at in site.params]
        try:
            frame.send_now(p, t, m, args, 0, rest)
        except CompileError as e:
            unknown = (m.name not in BUILTINS and self.classes.find_method(t, m.name) is None) \
                or e.msg == f"not in the typed back end yet: the message {m.name}"
            if unknown:
                return [f"nr_fail(\"%s does not understand '%s'\", {c_string(self.display(t))}, "
                        f"{c_string(m.name)});"]
            return [f"nr_fail({c_string(e.msg)});"]
        return frame.lines

    def gen_network(self):
        """What the runtime's network needs to know of the program's classes:
        boxing the lines it reads and the connections it makes, reading the Int
        or Address sent to a connection, and the fields of a Listen."""
        net = self.uses_network
        if net:
            text, address, n, listen = (self.class_id(c) for c in ("String", "Address", "Int", "Listen"))
            self.ctype("Listen", 0)
        def fn(proto, body, none):
            self.functions.append((proto, [proto + " {"] + (body if net else [f"    (void)b; return {none};"]) + ["}"]))
        fn("NR_FN NrBox *nr_net_text(NrString *b)", net and [f"    return nr_box_String(b);"], "NULL")
        fn("NR_FN NrBox *nr_net_address(int64_t b)", net and [f"    return nr_box_Address(b);"], "NULL")
        fn("NR_FN int nr_net_int(NrBox *b, int64_t *v)",
           net and [f"    if (nr_class_of(b) != {n}) return 0;",
                    "    *v = *(int64_t *)NR_PAYLOAD(b);",
                    "    return 1;"], "(void)v, 0")
        fn("NR_FN int nr_net_is_address(NrBox *b, int64_t *v)",
           net and [f"    if (nr_class_of(b) != {address}) return 0;",
                    "    *v = *(int64_t *)NR_PAYLOAD(b);",
                    "    return 1;"], "(void)v, 0")
        fn("NR_FN int nr_net_listen_request(NrBox *b, int64_t *port, int64_t *listener)",
           net and [f"    if (nr_class_of(b) != {listen}) return 0;",
                    "    nr_R_Listen *l = NR_PAYLOAD(b);",
                    "    *port = l->f_port;",
                    "    *listener = l->f_listener;",
                    "    return 1;"], "(void)port, (void)listener, 0")

    def finish_objects(self):
        """Fill in the dispatch cases, until no new class meets Object, then the
        functions of the boxes themselves."""
        self.site("append")  # the console writes any message
        answer = ["    switch (nr_class_of(request)) {"]
        if self.uses_files:
            text, write = self.class_id("String"), self.class_id("FileWrite")
            self.class_id("Bool")  # the answer to a write
            self.ctype("FileWrite", 0)
            answer += [f"    case {text}: {{",
                       "        NrString *t = NULL;",
                       "        if (!nr_file_read(*(NrString **)NR_PAYLOAD(request), &t)) { NrString_release(t); return NULL; }",
                       "        NrBox *b = nr_box_String(t);",
                       "        NrString_release(t);",
                       "        return b; }",
                       f"    case {write}: {{",
                       "        nr_R_FileWrite *w = NR_PAYLOAD(request);",
                       "        return nr_box_Bool(nr_file_write(w->f_path, w->f_text)); }"]
        answer += ["    }",
                   "    nr_fail(\"files: expected a path to read, or a FileWrite, got %s\", "
                   "nr_class_name(nr_class_of(request)));",
                   "    return NULL;"]
        proto = "NR_FN NrBox *nr_files_answer(NrBox *request)"
        self.functions.append((proto, [proto + " {"] + answer + ["}"]))
        self.gen_network()
        progress = True
        while progress:
            progress = False
            for site in list(self.sites):
                for cls in list(self.dynamic):
                    if cls not in site.cases:
                        site.cases[cls] = self.gen_case(site, cls)
                        progress = True
        for site in self.sites:
            if site.kind == "append":
                proto = f"static void {site.fn}(NrString **s, NrBox *b)"
                body = ["    switch (nr_class_of(b)) {",
                        "    case NR_CLS_Nil: nr_str_append(s, \"nil\", 3); break;"]
            elif site.kind == "read":
                ps = ["NrBox *b"] + [f"int64_t v_{g}" for g in site.indexes]
                proto = f"static NrBox *{site.fn}({', '.join(ps)})"
                body = ["    switch (nr_class_of(b)) {"]
            else:
                ps = ["NrBox **p"] + [f"const {self.ctype(at, 0)} *{c}" if self.classes.is_record(at)
                                       else f"{self.ctype(at, 0)} {c}" for c, at in site.params]
                ps += [f"int64_t v_{g}" for g in site.indexes]
                proto = f"static void {site.fn}({', '.join(ps)})"
                what = "path: cannot step into %s" if site.rest else f"%s does not understand '{site.m.name}'"
                body = ["    nr_Object_unique(p);", "    NrBox *b = *p;", "    switch (nr_class_of(b)) {"]
            for cls, lines in site.cases.items():
                body.append(f"    case NR_CLS_{cls}: {{")
                body.extend("        " + x for x in lines)
                body.append("        break; }")
            if site.kind == "read":
                body.append("    default: nr_fail(\"path: cannot step into %s\", nr_class_name(nr_class_of(b)));")
                body.append("    }")
                body.append("    return NULL;")
            elif site.kind != "append":
                body.append(f"    default: nr_fail({c_string(what)}, nr_class_name(nr_class_of(b)));")
                body.append("    }")
            else:
                body.append("    }")
            self.functions.append((proto, [proto + " {"] + body + ["}"]))
        names = ["    case NR_CLS_Nil: return \"Nil\";"]
        release, size, retain = [], [], []
        for cls in self.dynamic:
            names.append(f"    case NR_CLS_{cls}: return {c_string(self.display(cls))};")
            try:
                ct = self.ctype(cls, 0)
            except CompileError:
                continue
            fn, v = self.managed(cls), f"(*({ct} *)NR_PAYLOAD(b))"
            size.append(f"    case NR_CLS_{cls}: size = sizeof({ct}); break;")
            if fn:
                release.append(f"    case NR_CLS_{cls}: {fn}_release({v}); break;")
                retain.append(f"    case NR_CLS_{cls}: {fn}_retain({v}); break;")
            proto = f"NR_FN NrBox *nr_box_{cls}({ct} v)"
            self.functions.append((proto, [proto + " {", f"    NrBox *b = nr_box_new(NR_CLS_{cls}, sizeof({ct}));",
                                           f"    {v} = v;" + (f" {fn}_retain(v);" if fn else ""),
                                           "    return b;", "}"]))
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
        self.functions.append((proto, [proto + " {", "    if (!b || --b->rc) return;", "    switch (b->cls) {"]
                               + release + ["    }", "    free(b);", "}"]))
        proto = "NR_FN void nr_Object_unique(NrBox **p)"
        self.functions.append((proto, [proto + " {", "    NrBox *b = *p;", "    if (!b || b->rc == 1) return;",
                                       "    size_t size = 0;", "    switch (b->cls) {"] + size + [
                                       "    }", "    NrBox *c = nr_alloc(sizeof(NrBox) + size);",
                                       "    memcpy(c, b, sizeof(NrBox) + size);", "    c->rc = 1;",
                                       "    b->rc--;", "    *p = b = c;", "    switch (b->cls) {"] + retain
                               + ["    }", "}"]))

    def gen_method(self, m):
        block = m.args[1]
        params, stmts = block.val
        for cls, scope in self.checker.method_instances.get(id(block), []):
            name = self.method_names.get((id(block), cls))
            if name:
                Frame(self, name, scope, params[0], params[1:], stmts, cls=cls).generate()


class Frame:
    """One C function: a module's top level, or one version of a method."""

    def __init__(self, em, fn, scope, receiver, params, body, top=False, cls=None, module=None, block=False):
        self.em = em
        self.classes = em.classes
        self.fn = fn
        self.scope = scope
        self.receiver = receiver
        self.params = params
        self.body = body
        self.top = top
        self.cls = cls  # a method's receiver class
        self.module = module  # a module's top level, but not the main file's: its index
        self.block = block  # a block with parameters: its captures are C parameters
        # Names from outside the frame: a method's top-level values, a block's
        # values from where it is written. name -> class
        self.captures = {}
        self.locals = []
        for name in let_targets(body, []):
            if name not in self.locals and name not in params and name != receiver and not name[0].isupper():
                self.locals.append(name)
        changed = self.changed = changed_names(body, set())
        # Records come by const pointer; one the body changes is copied into a local.
        self.record_params = [p for p in params if self.classes.is_record(self.vtype(p, 0))]
        # A parameter the body changes is the method's own: what it holds is retained.
        self.owned_params = [p for p in params if p in changed
                             and (self.em.managed(self.vtype(p, 0)) or p in self.record_params)]
        self.lines = []
        self.temps = 0
        self.uses_mailbox = False  # it sends or receives: my_addr, its address, made on first use
        self.pending = []  # releases of boxes read through Objects, after the statement
        self.depth = 1

    # -- names

    def vtype(self, name, line):
        t = self.scope.vars.get(name)
        if t is None:
            if name in ("console", "network", "files"):
                return "Address"
            t = self.scope.lookup(name)
            if t is None:
                raise CompileError(line, f"'{name}' is used before its let")
            # A top-level value in a method: copied when the method's define runs.
            self.captures[name] = t
        return t
        return t

    def var(self, name, line):
        """The C lvalue of a variable, and its class."""
        t = self.vtype(name, line)
        if name == "console" and t == "Address":
            return "NR_CONSOLE_ADDR", t
        if name == "files" and t == "Address":
            self.em.uses_files = True
            return "NR_FILES_ADDR", t
        if name == "network" and t == "Address":
            self.em.uses_network = True
            return "NR_NETWORK_ADDR", t
        if name == self.receiver:
            return "(*self)", t
        if name in self.record_params and name not in self.owned_params:
            return f"(*pv_{name})", t
        if name in self.captures and name not in self.changed:
            if not self.block:
                return f"nr_c_{self.fn}_{name}", t
            if self.classes.is_record(t):
                return f"(*pv_{name})", t
        return f"v_{name}", t

    def temp(self):
        self.temps += 1
        return f"t{self.temps}"

    def int_var(self, name):
        return (self.scope.vars.get(name) or self.scope.lookup(name)) == "Int"

    def flush(self, depth):
        """Release what the statement's reads through Objects boxed."""
        for r in self.pending:
            self.emit(r, depth)
        self.pending = []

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
            return f"{a.val}LL", "Int"
        if a.kind == "float":
            return repr(a.val), "Float"
        if a.kind == "str":
            return literal(a.val), "String"
        if a.kind == "path":
            return self.path_read(a.val[0], a.val[1], line)
        if a.kind == "block":
            raise not_yet(line, "blocks with parameters")
        name = a.val
        if name in ("true", "false"):
            return ("1" if name == "true" else "0"), "Bool"
        if name == "nil":
            return "NULL", "Nil"
        if name[0].isupper():
            return self.em.prototype(name, line), name
        c, t = self.var(name, line)
        if not isinstance(t, str):
            raise not_yet(line, f"{name}, a block")
        return c, t

    def index(self, g, line):
        if isinstance(g, int):
            return f"{g}LL"
        c, t = self.var(g, line)
        return c

    def path_read(self, root, segs, line):
        c, t = self.var(root, line)
        return self.path_read_from(c, t, segs, line)

    def path_read_from(self, c, t, segs, line):
        """(C expression, class) of the value segs name in c, of class t. Past an
        Object, a read function gives it boxed: released after the statement."""
        for k, g in enumerate(segs):
            if t == "Object":
                rest = segs[k:]
                indexes = [x for x in rest if isinstance(x, str) and self.int_var(x)]
                fn = self.em.site("read", None, rest, (), indexes, line)
                tmp = self.temp()
                args = [c] + [self.var(x, line)[0] for x in indexes]
                self.emit(f"NrBox *{tmp} = {fn}({', '.join(args)});")
                self.pending.append(f"nr_Object_release({tmp});")
                return tmp, "Object"
            if self.classes.is_array(t):
                arr = self.em.array(t)
                if g == "length":
                    c, t = f"{arr}_len({c})", "Int"
                else:
                    c, t = f"{arr}_at({c}, {self.index(g, line)})", self.classes.element(t)
            elif self.classes.is_record(t) and isinstance(g, str) and self.classes.field(t, g):
                c, t = f"{c}.{self.em.member(t, g)}", self.classes.field(t, g)[1]
            else:
                raise not_yet(line, f"the path step .{g} into {self.em.display(t)}")
        return c, t

    def path_ref(self, root, segs, line):
        c, t = self.var(root, line)
        return self.path_ref_from(f"&{c}" if c != "(*self)" else "self", t, segs, line)

    def path_ref_from(self, p, t, segs, line):
        """(C pointer to the place segs name from the place p of class t, made
        unique, its class, the steps left). The walk stops at an Object: the
        steps after it depend on the class of what it holds."""
        for k, g in enumerate(segs):
            if t == "Object":
                return p, t, segs[k:]
            if self.classes.is_array(t):
                p, t = f"{self.em.array(t)}_ref({p}, {self.index(g, line)})", self.classes.element(t)
            elif self.classes.is_record(t) and isinstance(g, str) and self.classes.field(t, g):
                p, t = f"&({p})->{self.em.member(t, g)}", self.classes.field(t, g)[1]
            else:
                raise not_yet(line, f"changing .{g} of {self.em.display(t)}")
        return p, t, []

    # -- statements

    def gen_stmts(self, stmts, depth):
        for s in stmts:
            self.gen_stmt(s, depth)

    def gen_stmt(self, s, depth):
        self.gen_stmt_now(s, depth)
        self.flush(depth)

    def gen_stmt_now(self, s, depth):
        kind = s.target[0]
        if kind == "class":
            # Classes are C types and their methods functions of their own; a
            # define copies the top-level values its method uses, as they are now.
            for m in s.msgs:
                fns = []
                if m.name == "define":
                    fns = [self.em.method_names[(id(m.args[1]), cls)]
                           for cls, _ in self.em.checker.method_instances.get(id(m.args[1]), [])
                           if (id(m.args[1]), cls) in self.em.method_names]
                elif m.name == "format":
                    fns = [fn for block, _, fn in self.em.formats.values() if block is m.args[0]]
                for fn in fns:
                    for name, t in self.em.captures.get(fn, []):
                        c, _ = self.var(name, m.line)
                        self.copy_to(f"nr_c_{fn}_{name}", t, c, depth)
            return
        if kind == "import":  # a copy of each value, as its module left it
            _, exporter, pairs = s.target
            for name, alias in pairs:
                if not name[0].isupper():
                    c, t = self.var(alias, s.line)
                    self.copy_to(c, t, f"nr_x{exporter}_{name}", depth)
            return
        self.emit(f"/* line {s.line} */", depth)
        if kind == "frame":
            for m in s.msgs:
                self.gen_control(m, depth)
            return
        if s.let:
            name, value = s.let
            c, t = self.var(name, s.line)
            self.store(c, t, value, name, depth)
        if kind == "var":
            c, t = self.var(s.target[1], s.line)
            for m in s.msgs:
                self.gen_send(f"&{c}" if c != "(*self)" else "self", t, m, depth)
        else:
            _, root, segs = s.target
            for m in s.msgs:
                # The arguments are read before the place is made unique.
                args = self.args(m, depth)
                p, t, rest = self.path_ref(root, segs, s.line)
                pe = self.temp()
                self.emit(f"{{ {self.em.ctype(t, s.line)} *{pe} = {p};", depth)
                self.send(pe, t, m, args, depth + 1, rest)
                self.emit("}", depth)

    def copy_to(self, target, t, c, depth):
        fn = self.em.managed(t)
        self.emit(f"{fn}_assign(&{target}, {c});" if fn else f"{target} = {c};", depth)

    def store(self, target, t, value, name, depth):
        """let name value: target becomes a copy of the value."""
        c, vt = self.expr(value)
        release = []
        if t == "Object":
            c = self.convert(c, vt, t, None, depth, release)
            self.emit(f"nr_Object_let(&{target}, {c}, {c_string(name)});", depth)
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
        if frm == to or (to != "Object" and frm != "Object"):
            return c
        tmp = self.temp()
        if to == "Object":
            if frm == "Nil":
                return "NULL"
            self.emit(f"NrBox *{tmp} = {self.em.box(frm, 0)}({c});", depth)
            release.append(f"nr_Object_release({tmp});")
        else:
            self.emit(f"{self.em.ctype(to, 0)} {tmp} = {self.em.unbox(to, 0)}({c}, {c_string(fmt)});", depth)
        return tmp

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
            if a.kind == "str" and m.name in ("append", "appendString"):
                out.append((a, "String literal"))
                continue
            if a.kind == "block":
                out.append((self.make_block(a, m, depth), "Block"))
                continue
            c, t = self.expr(a)
            # A literal is taken once too: each NR_LIT is a buffer of its own.
            constant = a.kind in ("int", "float") or (a.kind == "name" and (a.val in ("true", "false")
                                                                             or a.val[0].isupper()))
            if not constant and c != "NULL":
                # Taken now: the message may replace the variable it came from.
                tmp = self.temp()
                self.emit(f"{self.em.ctype(t, a.line)} {tmp} = {c};", depth)
                c = tmp
            out.append((c, t))
        return out

    def make_block(self, a, m, depth):
        """A block with parameters written as an argument: its C function, and
        copies of the values it uses, taken now. Returns (function, [C argument],
        [C lines releasing the copies], [(copy, class)])."""
        if a.val[0] is None or m.name not in BLOCK_MESSAGES + ("actor",):
            raise not_yet(a.line, f"a block as an argument of {m.name}")
        scope = self.em.checker.scope_for(a, self.scope)
        if scope is None:
            raise not_yet(a.line, "a block checked for more than one set of classes here")
        params, stmts = a.val
        child = Frame(self.em, self.em.new_name("nr_block"), scope, params[0], params[1:], stmts, block=True)
        child.generate()
        cargs, release, copies = [], [], []
        for name, t in child.captures.items():
            c, _ = self.var(name, a.line)
            tmp = self.temp()
            copies.append((tmp, t))
            self.emit(f"{self.em.ctype(t, a.line)} {tmp} = {c};", depth)
            fn = self.em.managed(t)
            if fn:
                self.emit(f"{fn}_retain({tmp});", depth)
                release.append(f"{fn}_release({tmp});")
            cargs.append(f"&{tmp}" if self.classes.is_record(t) else tmp)
        return child.fn, cargs, release, copies

    def gen_send(self, p, t, m, depth):
        args = self.args(m, depth)
        self.send(p, t, m, args, depth)

    def send(self, p, t, m, args, depth, rest=()):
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
        self.send_now(p, t, m, args, depth, rest)
        for fn, c in held:
            self.emit(f"{fn}_release({c});", depth)
        for c, at in args:
            if at == "Block":
                for line in c[2]:
                    self.emit(line, depth)

    def send_dynamic(self, p, rest, m, args, depth):
        """A message to an Object, after the path steps rest: a call to a
        dispatch function, given the arguments and the Ints rest indexes with."""
        params, call = [], [p]
        for c, at in args:
            if at == "Block":
                raise not_yet(m.line, f"a block as an argument of {m.name}, sent to an Object")
            if at == "String literal":
                c, at = literal(c.val), "String"
            if at == "Nil":
                at = "Object"
            params.append((f"a{len(params)}", at))
            call.append(f"&{c}" if self.classes.is_record(at) else c)
        indexes = []
        for g in rest:
            if isinstance(g, str) and self.int_var(g):
                indexes.append(g)
                call.append(self.var(g, m.line)[0])
        fn = self.em.site("send", m, rest, params, indexes)
        self.emit(f"{fn}({', '.join(call)});", depth)

    def send_now(self, p, t, m, args, depth, rest=()):
        name, line = m.name, m.line
        if t == "Object" and (rest or name != ":="):
            self.send_dynamic(p, rest, m, args, depth)
            return
        x = p[1:] if p.startswith("&") else f"(*{p})"
        a = [c for c, _ in args]
        ts = [k for _, k in args]
        release = []
        self.unbox_args(name, t, a, ts, line, depth, release)
        if name == ":=":
            heap = self.em.managed(t)
            if t == "Object":
                v = self.convert(a[0], ts[0], t, None, depth, release)
                self.emit(f"nr_Object_set({p}, {v});", depth)
            else:
                v = self.convert(a[0], ts[0], t, f":=: this is {self.em.display(t)}, cannot hold %s", depth, release)
                self.emit(f"{heap}_assign({p}, {v});" if heap else f"{x} = {v};", depth)
        elif name == "is":
            cls = a[1]
            if ts[0] != "Object":
                self.emit(f"{x} = {int(ts[0] == cls)};", depth)
            elif cls == "Object":  # no value is exactly an Object
                self.emit(f"{x} = 0;", depth)
            else:
                self.emit(f"{x} = nr_class_of({a[0]}) == {self.em.class_id(cls)};", depth)
        elif name in ("+", "-", "*", "/", "%") and t in ("Int", "Float"):
            if t == "Int" and name in ("/", "%"):
                self.emit(f"{x} = nr_{'div' if name == '/' else 'mod'}({x}, {a[0]});", depth)
            else:
                self.emit(f"{x} {name}= {a[0]};", depth)
        elif name in ("==", "!=") and not (ts[0] in SCALARS and ts[1] in SCALARS):
            l, r = ts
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
        elif name in OPS:
            if ts[0] not in SCALARS:
                raise not_yet(line, f"comparing {self.em.display(ts[0])} values")
            self.emit(f"{x} = {a[0]} {name} {a[1]};", depth)
        elif name == "!":
            self.emit(f"{x} = !{x};", depth)
        elif name in ("&&", "||"):
            self.emit(f"{x} = {x} {name} {a[0]};", depth)
        elif name in FLOAT_OPS:
            self.emit(f"{x} = {FLOAT_OPS[name]}({x});", depth)
        elif name == "readFloat":
            self.emit(f"nr_read_float({p}, {a[0]});", depth)
        elif name == "fromInt":
            self.emit(f"{x} = (double){a[0]};", depth)
        elif name == "fromFloat":
            self.emit(f"{x} = (int64_t){a[0]};", depth)
        elif name == "actor" and t == "Address":
            self.gen_actor(p, args, line, depth)
        elif name in RANGE_FIELDS and t == "Range":
            self.emit(f"{x}.{RANGE_FIELDS[name]} = {a[0]};", depth)
        elif name in ("push", "pop", "put", "swap") and self.classes.is_array(t):
            arr = self.em.array(t)
            if name in ("push", "put"):
                elem = self.classes.element(t)
                a[-1] = self.convert(a[-1], ts[-1], elem, f"{name}: {self.em.display(t)} holds "
                                     f"{self.em.display(elem)}, got %s", depth, release)
            if name == "pop":
                self.emit(f"{arr}_pop({p}, {c_string(self.em.display(t))});", depth)
            elif name in ("push", "put") and self.classes.holds_bytes(t):
                a[-1] = f"nr_byte({a[-1]}, {c_string(name)})"
                self.emit(f"{arr}_{name}({', '.join([p] + a)});", depth)
            else:
                self.emit(f"{arr}_{name}({', '.join([p] + a)});", depth)
        elif name == "append" and t == "String":
            self.gen_append(p, args[0], m, depth)
        elif name in PRIMITIVES and t == "String":
            if ts[0] == "String literal":
                self.append_literal(p, a[0].val, depth)
            else:
                self.emit(f"{DIRECT_APPEND[PRIMITIVES[name]]}({p}, {a[0]});", depth)
        elif name == "appendFields" and t == "String":
            self.gen_append_fields(p, args[0], m, depth)
        elif name in BLOCK_MESSAGES and ts[-1] == "Block":
            self.gen_block_loop(p, t, m, args, depth)
        elif name in BUILTINS:
            raise not_yet(line, f"the message {name}")
        else:
            self.gen_call(p, t, m, args, depth)
        for r in release:
            self.emit(r, depth)

    def unbox_args(self, name, t, a, ts, line, depth, release):
        """An Object passed where a built-in message takes a class: unboxed, its
        class checked, with the old runtime's messages. Changes a and ts."""
        want = []
        if name in ("+", "-", "*", "/", "%") and t in ("Int", "Float"):
            want = [t]
        elif name in ("&&", "||"):
            want = ["Bool"]
        elif name in ("fromInt", "from", "until", "by"):
            want = ["Int"]
        elif name == "fromFloat":
            want = ["Float"]
        elif name in ("<", ">", "<=", ">="):
            l, r = ts
            if l == r == "Object":
                raise not_yet(line, f"{name} on two Objects")
            for k, (mine, other) in enumerate(((l, r), (r, l))):
                if mine == "Object":
                    fmt = (f"'{name}': cannot compare %s with {self.em.display(other)}" if k == 0
                           else f"'{name}': cannot compare {self.em.display(other)} with %s")
                    a[k], ts[k] = self.convert(a[k], "Object", other, fmt, depth, release), other
            return
        for k, w in enumerate(want):
            if ts[k] == "Object":
                fmt = f"{name}: argument must be {self.em.display(w)}, got %s"
                a[k], ts[k] = self.convert(a[k], "Object", w, fmt, depth, release), w

    def gen_actor(self, p, args, line, depth):
        """address actor state [ state message sender | ... ]: an environment on
        the heap holding a copy of the state and of the values the handler
        uses, and a function the actor's task calls it with, once per message."""
        (state, st), ((fn, _, _, copies), _) = args
        env, run = self.em.new_name("nr_env"), self.em.new_name("nr_run")
        members = [f"{self.em.ctype(st, line)} state;"] + [f"{self.em.ctype(t, line)} {c};" for c, t in copies]
        self.em.types.append(f"typedef struct {{ {' '.join(members)} }} {env};")
        given = ["&e->state", "message", "sender"] + [f"&e->{c}" if self.classes.is_record(t) else f"e->{c}"
                                                       for c, t in copies]
        proto = f"static void {run}(void *env, NrBox *message, int64_t sender)"
        self.em.functions.append((proto, [proto + " {", f"    {env} *e = env;", f"    {fn}({', '.join(given)});", "}"]))
        e = self.temp()
        self.emit(f"{{ {env} *{e} = nr_alloc(sizeof *{e});", depth)
        for c, t in [(state, st)] + copies:
            member = "state" if c is state else c
            held = self.em.managed(t)
            self.emit(f"{e}->{member} = {c};" + (f" {held}_retain({c});" if held else ""), depth + 1)
        self.emit(f"nr_actor({p}, {e}, {run}); }}", depth)

    def gen_append(self, p, arg, m, depth):
        c, t = arg
        if t == "String literal":
            self.append_literal(p, c.val, depth)
            return
        if t in DIRECT_APPEND and t not in self.em.custom_formats:
            self.emit(f"{DIRECT_APPEND[t]}({p}, {c});", depth)
            return
        if t == "Nil":
            self.append_literal(p, "nil", depth)
            return
        if t == "Object":  # by the format of the class the box holds
            self.emit(f"{self.em.site('append')}({p}, {c});", depth)
            return
        self.em.ensure_format(t, m.line if m else 0)
        self.emit(f"{self.em.formats[t][2]}({p}, {'&' if self.classes.is_record(t) else ''}{c});", depth)

    def gen_append_fields(self, p, arg, m, depth):
        """{x: 3, y: 4}: each field by its own class's format."""
        c, t = arg
        if not self.classes.is_record(t):
            raise CompileError(m.line, f"appendFields: expected a record, got {self.em.display(t)}")
        self.append_literal(p, "{", depth)
        for k, (name, _) in enumerate(self.classes.fields[t]):
            self.append_literal(p, (", " if k else "") + name + ": ", depth)
            fc = self.classes.field(t, name)[1]
            self.gen_append(p, (f"{c}.{self.em.member(t, name)}", fc), m, depth)
        self.append_literal(p, "}", depth)

    def gen_call(self, p, t, m, args, depth):
        """A method of the receiver's class: its version for that class, called directly."""
        block = self.classes.find_method(t, m.name)
        if block is None:
            raise CompileError(m.line, f"{self.em.display(t)} does not understand '{m.name}'")
        fn = self.em.ensure_method(block, t, m.name, m.line)
        declared = [self.classes.resolve(t, c) or "Object" for c in block.param_classes[1:]]
        a, release = [], []
        for (c, at), want, param in zip(args, declared, block.val[0][1:]):
            if at != want and "Object" not in (at, want) and not self.em.checker.fits(want, at):
                raise CompileError(m.line, f"{m.name}: {param} is {self.em.display(want)}, got {self.em.display(at)}")
            c = self.convert(c, at, want, f"{m.name}: {param} is {self.em.display(want)}, got %s", depth, release)
            a.append(f"&{c}" if self.classes.is_record(want) else c)
        self.emit(f"{fn}({', '.join([p] + a)});", depth)
        for r in release:
            self.emit(r, depth)

    def gen_block_loop(self, p, t, m, args, depth):
        """A message with a block: a C loop over the source, calling the block's
        function directly. The source is held for the loop, so the block, or the
        message, changing the variable it came from leaves the loop's copy alone."""
        name = m.name
        x = p[1:] if p.startswith("&") else f"(*{p})"
        fn, caps = args[-1][0][:2]
        if name in ("collect", "fold", "find"):
            src, st = args[0]
        else:  # each, map, filter: the receiver is the source
            src, st = x, t
        elem = self.classes.source_element(st)
        if elem is None or elem == "Object":
            raise not_yet(m.line, f"{name} over {self.em.display(st)}")

        def call(recv, element=None):
            el = [] if element is None else [f"&{element}" if self.classes.is_record(elem) else element]
            return f"{fn}({', '.join([recv] + el + caps)});"

        if name == "map":
            arr, k = self.em.array(t), self.temp()
            self.emit(f"{arr}_unique({p});", depth)
            if self.classes.holds_bytes(t):  # each Byte as an Int, checked as it is stored back
                e = self.temp()
                self.emit(f"for (long {k} = 0; {k} < {arr}_len({x}); {k}++) {{ int64_t {e} = {x}->data[{k}]; "
                          f"{call(f'&{e}')} {x}->data[{k}] = nr_byte({e}, \"map\"); }}", depth)
                return
            self.emit(f"for (long {k} = 0; {k} < {arr}_len({x}); {k}++) {call(f'&{x}->data[{k}]')}", depth)
            return
        h, n, k, el, kept = self.temp(), self.temp(), self.temp(), self.temp(), self.temp()
        ec = self.em.ctype(elem, m.line)
        if st == "Range":
            self.emit(f"{{ NrRange {h} = {src}; long {n} = nr_range_len({h}); int64_t {el} = {h}.from;", depth)
            loop = f"for (long {k} = 0; {k} < {n}; {k}++, {el} += {h}.step) {{"
        elif self.classes.is_array(st):
            arr = self.em.array(st)
            self.emit(f"{{ {self.em.ctype(st, m.line)} {h} = {src}; {arr}_retain({h});", depth)
            loop = f"for (long {k} = 0; {k} < {arr}_len({h}); {k}++) {{"
        else:
            raise not_yet(m.line, f"{name} over {self.em.display(st)}")
        if name == "filter":  # the elements kept, in a new array
            self.emit(f"{self.em.ctype(t, m.line)} {kept} = NULL;", depth + 1)
        self.emit(loop, depth + 1)
        if st != "Range":
            self.emit(f"{ec} {el} = {h}->data[{k}];", depth + 2)
        managed = self.em.managed(elem)
        d = depth + 2
        if name == "each":  # on a copy of each element
            e = self.temp()
            self.emit(f"{ec} {e} = {el};" + (f" {managed}_retain({e});" if managed else ""), d)
            self.emit(call(f"&{e}"), d)
            if managed:
                self.emit(f"{managed}_release({e});", d)
        elif name == "fold":
            self.emit(call(p, el), d)
        elif name == "find":
            ans = self.temp()
            self.emit(f"uint8_t {ans} = 0; {call(f'&{ans}', el)}", d)
            self.emit(f"if ({ans}) {{ {f'{managed}_assign({p}, {el});' if managed else f'{x} = {el};'} break; }}", d)
        elif name == "collect":  # a fresh item per element, filled in by the block
            it, ic = self.classes.element(t), self.temp()
            item_managed = self.em.managed(it)
            self.emit(f"{self.em.ctype(it, m.line)} {ic} = {self.em.prototype(it, m.line)};", d)
            self.emit(call(f"&{ic}", el), d)
            pushed = f"nr_byte({ic}, \"collect\")" if self.classes.holds_bytes(t) else ic
            self.emit(f"{self.em.array(t)}_push({p}, {pushed});"
                      + (f" {item_managed}_release({ic});" if item_managed else ""), d)
        else:  # filter: the elements the block answers true for
            ans = self.temp()
            self.emit(f"uint8_t {ans} = 0; {call(f'&{ans}', el)}", d)
            self.emit(f"if ({ans}) {self.em.array(t)}_push(&{kept}, {el});", d)
        self.emit("}", depth + 1)
        if name == "filter":
            arr = self.em.array(t)
            self.emit(f"{arr}_assign({p}, {kept}); {arr}_release({kept});", depth + 1)
        if self.classes.is_array(st):
            self.emit(f"{self.em.array(st)}_release({h});", depth + 1)
        self.emit("}", depth)

    # -- control flow

    def cond(self, a):
        """A condition, as a C expression. What reading it boxed is released
        before the body runs: a stop in the body would skip a release after."""
        depth = self.depth
        c, t = self.expr(a)
        if t == "Object":
            c = f"{self.em.unbox('Bool', a.line)}({c}, \"condition: expected a Bool, got %s\")"
        elif t != "Bool":
            raise CompileError(a.line, f"expected a Bool, got {self.em.display(t)}")
        if self.pending:
            k = self.temp()
            self.emit(f"uint8_t {k} = {c};", depth)
            self.flush(depth)
            c = k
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
            self.emit("for (;;) {", depth)
            self.gen_stmts(a[0].val[1], depth + 1)
            self.emit("}", depth)
        elif m.name == "stop":
            self.emit("break;", depth)
        elif m.name == "for":
            self.gen_for(m, depth)
        elif m.name == "send" and a[0].kind == "name" and a[0].val == "console":
            # Written straight away, by the message's class's format.
            if a[1].kind == "str":
                text = a[1].val
                self.emit(f"nr_console_print_text({c_string(text)}, {len(text.encode('utf-8'))});", depth)
                return
            c, t = self.expr(a[1])
            if t == "String":
                self.emit(f"nr_console_print({c});", depth)
                return
            text = self.temp()
            self.emit(f"{{ NrString *{text} = NULL;", depth)
            self.gen_append(f"&{text}", (c, t), m, depth + 1)
            self.emit(f"nr_console_print({text}); NrString_release({text}); }}", depth + 1)
        elif m.name == "send":  # the message is an Object
            self.uses_mailbox = True
            to, tt = self.expr(a[0])
            release = []
            to = self.convert(to, tt, "Address", "send: address must be Address, got %s", depth, release)
            if tt not in ("Address", "Object"):
                raise CompileError(m.line, f"send: expected an Address, got {self.em.display(tt)}")
            c, t = self.expr(a[1])
            body = self.convert(c, t, "Object", None, depth, release)
            self.emit(f"nr_send(&my_addr, {to}, {body});", depth)
            for r in release:
                self.emit(r, depth)
        elif m.name == "receive":
            self.uses_mailbox = True
            target, t = self.var(a[0].val, m.line)
            got = self.temp()
            self.emit(f"{{ NrBox *{got} = nr_receive(&my_addr);", depth)
            if t == "Object":
                self.emit(f"nr_Object_assign(&{target}, {got});", depth + 1)
            else:
                release = []
                v = self.convert(got, "Object", t, f"receive {a[0].val}: it holds {self.em.display(t)}, "
                                 "cannot hold %s", depth + 1, release)
                heap = self.em.managed(t)
                self.emit(f"{heap}_assign(&{target}, {v});" if heap else f"{target} = {v};", depth + 1)
            self.emit(f"nr_Object_release({got}); }}", depth + 1)
        else:
            raise not_yet(m.line, m.name)

    def gen_for(self, m, depth):
        name, source, body = m.args
        var, vt = self.var(name.val, m.line)
        c, t = self.expr(source)
        if t == "Range":
            r, n, x = self.temp(), self.temp(), self.temp()
            self.emit(f"{{ NrRange {r} = {c}; long {n} = nr_range_len({r}); int64_t {x} = {r}.from;", depth)
            self.emit(f"for (long k{r} = 0; k{r} < {n}; k{r}++, {x} += {r}.step) {{", depth + 1)
            self.emit(f"{var} = {x};", depth + 2)
            self.gen_stmts(body.val[1], depth + 2)
            self.emit("} }", depth + 1)
        elif self.classes.is_array(t):
            arr, src = self.em.array(t), self.temp()
            # The loop holds the array as it was, so the body may change the variable.
            self.emit(f"{{ {arr} *{src} = {c}; {arr}_retain({src});", depth)
            self.emit(f"for (long k{src} = 0; k{src} < {arr}_len({src}); k{src}++) {{", depth + 1)
            fn = self.em.managed(vt)
            if fn:
                self.emit(f"{fn}_assign(&{var}, {src}->data[k{src}]);", depth + 2)
            else:
                self.emit(f"{var} = {src}->data[k{src}];", depth + 2)
            self.gen_stmts(body.val[1], depth + 2)
            self.emit("}", depth + 1)
            self.emit(f"{arr}_release({src}); }}", depth + 1)
        else:
            raise not_yet(m.line, f"for over {self.em.display(t)}")

    # -- the function

    def generate(self):
        self.gen_stmts(self.body, 1)
        if self.top:
            proto = f"static void {self.fn}(void)"
        else:
            rcls = self.cls or self.vtype(self.receiver, 0)
            ps = [f"{self.em.ctype(rcls, 0)} *self"]
            for p in self.params:
                t = self.vtype(p, 0)
                if p in self.record_params:
                    ps.append(f"const {self.em.ctype(t, 0)} *pv_{p}")
                else:
                    ps.append(f"{self.em.ctype(t, 0)} v_{p}")
            if self.block:  # the values it uses, copied where it was made
                for name, t in self.captures.items():
                    if self.classes.is_record(t):
                        ps.append(f"const {self.em.ctype(t, 0)} *pv_{name}")
                    else:
                        ps.append(f"{self.em.ctype(t, 0)} v_{name}")
            # Unused is no warning: the prelude's methods are in every program.
            proto = f"NR_FN void {self.fn}({', '.join(ps)})"
        out = [proto + " {"]
        for p in self.owned_params:
            t = self.vtype(p, 0)
            if p in self.record_params:
                out.append(f"    {self.em.ctype(t, 0)} v_{p} = *pv_{p};")
            if self.em.managed(t):
                out.append(f"    {self.em.managed(t)}_retain(v_{p});")
        for name in self.locals:
            t = self.vtype(name, 0)
            if not isinstance(t, str):
                raise not_yet(0, f"{name}, a block")
            out.append(f"    {self.em.ctype(t, 0)} v_{name} = {self.em.prototype(t, 0)}; (void)v_{name};")
        for name, t in self.captures.items():
            if not self.block:
                self.em.globals.append(f"static {self.em.ctype(t, 0)} nr_c_{self.fn}_{name};")
            if name in self.changed:  # it changes its own copy
                if not self.block:
                    out.append(f"    {self.em.ctype(t, 0)} v_{name} = nr_c_{self.fn}_{name};")
                elif self.classes.is_record(t):
                    out.append(f"    {self.em.ctype(t, 0)} v_{name} = *pv_{name};")
                if self.em.managed(t):
                    out.append(f"    {self.em.managed(t)}_retain(v_{name});")
        if not self.block:
            self.em.captures[self.fn] = list(self.captures.items())
        out.extend(self.lines)
        if self.module is not None:
            # What other modules can import: each top-level value, copied as the module ends.
            for name in self.locals:
                t = self.vtype(name, 0)
                self.em.globals.append(f"static {self.em.ctype(t, 0)} nr_x{self.module}_{name};")
                fn = self.em.managed(t)
                out.append(f"    {fn}_assign(&nr_x{self.module}_{name}, v_{name});" if fn
                           else f"    nr_x{self.module}_{name} = v_{name};")
        if self.fn == "nr_main":  # run what is left until nothing can happen
            out.append("    nr_finish();")
        if self.uses_mailbox:
            out.insert(1, "    int64_t my_addr = -1;")
            out.append("    nr_frame_exit(my_addr);")
        changed_captures = [n for n in self.captures if n in self.changed]
        for name in self.locals + self.owned_params + changed_captures:
            heap = self.em.managed(self.vtype(name, 0))
            if heap:
                out.append(f"    {heap}_release(v_{name});")
        out.append("}")
        self.em.functions.append((proto, out))


def generate(comp, runtime):
    return Emitter(comp).generate(runtime)
