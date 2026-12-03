#!/usr/bin/env python3
"""noreturnc: compiles noreturn source to C.

Usage:
    noreturnc.py program.noreturn [-o program.c] [--run]

See README.md and docs/spec.md for the language. In short:

    receiver message arg arg message arg      only the receiver is changed
    let name value message arg                 bind a local, then send it messages
    let Point Record field x Int field y Int   a class of records, with typed fields
    Point define move [ p dx Int | ... ]       a method: the receiver, then declared parameters
    Point format [ text p | text append p.x ]  how append writes a class's values
    let small Bool < n limit                   a comparison sets a Bool
    if small [ ... ]                           control flow is statements, with bodies [ ... ]:
                                               if ifElse unless loop stop for send receive
    let printer Address
    printer actor state [ state message sender | ... ]   now a new actor's address
    send printer "hello"                       queue a message (the sender goes along)
    receive reply                              wait for a message to this frame
    console network files                      the addresses of the terminal, network and files
    parts split line " "                       Strings: split indexOf slice toLowerCase trim parse
    import "./lib/geometry" Point as Vec       ./ and ../: relative to this file
    import "math"                              a library: from -I dirs, NORETURN_PATH, std/

prelude.noreturn is compiled ahead of every program: the format blocks of
the built-in classes.

Compilation: each block with parameters becomes a C function (a frame). A body
is compiled in place, and control flow becomes the matching C statement.

Modules: every file is loaded, checked and compiled into one C file. Each
file's top level is a C function of its own, run once, dependencies first; its
top-level values are copied into an exports array as it ends, and an import
copies them from there. A module's classes get program-wide names (Point_m1),
which error messages translate back.
"""
import os
import re
import subprocess
import sys

# noreturn_types imports this module; when run as a script, let it find this copy.
sys.modules.setdefault("noreturnc", sys.modules[__name__])

# Builtin messages and their arity. Implemented in noreturn_runtime.c as nr_b_<name>.
BUILTINS = {
    ":=": 1,  # replace the value, keeping its class
    "+": 1, "-": 1, "*": 1, "/": 1, "%": 1,  # + - * /: Ints or Floats; %: Ints
    "sqrt": 0, "floor": 0, "ceil": 0, "round": 0, "truncate": 0,  # Float
    "fromInt": 1,    # float fromInt n: the Float closest to n
    "fromFloat": 1,  # n fromFloat f: f without its fraction
    "<": 2, ">": 2, "<=": 2, ">=": 2, "==": 2, "!=": 2,  # set an unset Bool (an answer)
    "!": 0, "&&": 1, "||": 1,
    "push": 1, "pop": 0, "put": 2, "swap": 2, "filter": 1,  # pop: drop the last element
    # Stepping through a source, an array or a Range:
    "each": 1,     # source each [ element | ... ]: on a copy of each element
    "map": 1,      # items map [ element | ... ]: change every element in place
    "collect": 2,  # items collect source [ item element | ... ]: one new item per element
    "fold": 2,     # total fold source [ total element | ... ]: the receiver takes in each element
    "find": 2,     # found find source [ answer element | ... ]: the first element answering true
    # A Range: the Ints from `from` up to, but not including, `until`, `step` at a time.
    #   let r Range from 2 until 10 by 2     2, 4, 6, 8
    "from": 1, "until": 1, "by": 1,
    # Reading Strings. Positions count bytes.
    "split": 2,        # parts split text separator: push the pieces between separators
    "indexOf": 2,      # position indexOf text needle: where needle first is; unchanged if nowhere
    "slice": 3,        # part slice text from until: the bytes from up to, not including, until
    "toLowerCase": 0,  # text toLowerCase: ASCII letters
    "trim": 0,         # text trim: drop whitespace from both ends
    "parse": 1,        # n parse text: the Int (or Float) text spells; unchanged if none
    "is": 2,  # answer is value Class
    "append": 1,  # text append value: by the value's class's format block
    # Formatting primitives: they write, and never dispatch. The prelude's format blocks use them.
    "appendDecimal": 1, "appendFloat": 1, "appendString": 1, "appendAddress": 1, "appendFields": 1,
    "actor": 2,  # address actor state [ state message sender | ... ]
}
# Control flow: statements, with the number of arguments each takes.
#   if found [ ... ]   ifElse ok [ ... ] [ ... ]   unless done [ ... ]   loop [ ... ]   stop
#   for n numbers [ ... ]   send address message   receive reply
FRAME_MESSAGES = {"if": 2, "ifElse": 3, "unless": 2, "loop": 1, "stop": 0, "for": 3,
                  "send": 2, "receive": 1}
# The arguments of each that are bodies: [ ... ], statements of this scope.
BODIES = {"if": (1,), "ifElse": (1, 2), "unless": (1,), "loop": (0,), "for": (2,)}
# The standard library: where an import is looked for last.
STD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "std")

# Built-in classes. Programs add their own with a capitalized let at the top level:
#   let IntArray Array of Int
#   let Point Object field x Int field y Int
BUILTIN_CLASSES = ["Object", "Nil", "Int", "Float", "Bool", "Byte", "Array", "Record", "String", "Address", "Range",
                   "Listen", "FileWrite", "Block"]
LITERALS = {"true": "nr_bool(1)", "false": "nr_bool(0)", "nil": "nr_nil()"}
# Comparisons: messages to an answer, and the C names of their builtins.
OPS = {"<": "lt", ">": "gt", "<=": "le", ">=": "ge", "==": "eq", "!=": "ne"}
# Arithmetic and logic: the C operator each message is.
ARITH = {"+": "add", "-": "sub", "*": "mul", "/": "div", "%": "mod"}
LOGIC = {"!": "not", "&&": "and", "||": "or"}
C_NAMES = dict(OPS, **ARITH, **LOGIC, **{":=": "assign"})
# Messages only a class statement understands (besides define).
CLASS_MESSAGES = ("of", "field", "format", "param")
# The addresses every top level starts with.
WELL_KNOWN = ("console", "network", "files")
RESERVED = {"let", "frame", "define", "length", "import", "as", *WELL_KNOWN, *FRAME_MESSAGES} | set(LITERALS)


class Loc(int):
    """A line number that knows its file, for errors in imported modules."""
    def __new__(cls, n, file=None):
        loc = int.__new__(cls, n)
        loc.file = file
        return loc


class CompileError(Exception):
    def __init__(self, line, msg):
        self.file = getattr(line, "file", None)  # None: the file being compiled
        super().__init__(f"line {line}: {msg}")


# ---------------------------------------------------------------- lexer

class Tok:
    def __init__(self, kind, val, line, col, first, indent):
        self.kind, self.val = kind, val
        self.line, self.col = line, col
        self.first = first    # first token on its line
        self.indent = indent  # column of the first token on its line


ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.(?:[A-Za-z_][A-Za-z0-9_]*|\d+))*")


def lex(src, file=None):
    toks = []
    lines = src.split("\n")
    for ln, line in enumerate(lines, 1):
        ln = Loc(ln, file)
        i, n = 0, len(line)
        indent = None
        while i < n:
            c = line[i]
            if c == "\t":
                raise CompileError(ln, "tabs are not allowed; indent with spaces")
            if c == " ":
                i += 1
                continue
            if c == "#":
                break
            col = i
            first = indent is None
            if first:
                indent = col
            two = line[i:i + 2]
            if two in OPS or two in (":=", "&&", "||"):
                kind, val = "op", two
                i += 2
            elif c in OPS:
                kind, val = "op", c
                i += 1
            elif c in "[];|":
                kind, val = c, c
                i += 1
            elif c == '"':
                j, buf = i + 1, []
                while j < n and line[j] != '"':
                    if line[j] == "\\":
                        if j + 1 >= n or line[j + 1] not in ESCAPES:
                            raise CompileError(ln, "bad escape in string")
                        buf.append(ESCAPES[line[j + 1]])
                        j += 2
                    else:
                        buf.append(line[j])
                        j += 1
                if j >= n:
                    raise CompileError(ln, "unterminated string")
                kind, val = "str", "".join(buf)
                i = j + 1
            elif c.isdigit() or (c == "-" and i + 1 < n and line[i + 1].isdigit()):
                m = re.match(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", line[i:])
                text = m.group()
                if m.group(1) or m.group(2):
                    kind, val = "float", float(text)
                    if val in (float("inf"), float("-inf")):
                        raise CompileError(ln, f"{text} is too large for a Float")
                else:
                    kind, val = "int", int(text)
                i += len(text)
            elif c in "+-*/%!":  # after numbers: -1 is a number, - 1 is a message
                kind, val = "op", c
                i += 1
            elif c.isalpha() or c == "_":
                m = NAME_RE.match(line, i)
                text = m.group()
                i = m.end()
                if "." in text:
                    root, *segs = text.split(".")
                    kind, val = "path", (root, [int(g) if g.isdigit() else g for g in segs])
                else:
                    kind, val = "name", text
            else:
                raise CompileError(ln, f"unexpected character {c!r}")
            toks.append(Tok(kind, val, ln, col, first, indent))
    toks.append(Tok("eof", None, Loc(len(lines) + 1, file), 0, True, 0))
    return toks


# ---------------------------------------------------------------- AST

class Stmt:
    def __init__(self, target, let, msgs, line):
        self.target = target  # ("var", name) | ("path", root, segs) | ("frame",) | ("class", name)
        self.let = let        # (name, Arg) or None
        self.msgs = msgs
        self.line = line


class Msg:
    def __init__(self, name, args, line):
        self.name, self.args, self.line = name, args, line


class Arg:
    # kind: int str name path block symbol
    #   path:  val = (root, [segment, ...]); a segment is an int or a name
    #   block: val = (params or None, [Stmt]); param_classes: a class name or
    #          None per parameter, as declared: [ p dx Int dy Int | ... ]
    def __init__(self, kind, val, line):
        self.kind, self.val, self.line = kind, val, line
        self.param_classes = None


# ---------------------------------------------------------------- parser

def read_import(toks, k):
    """import "path" Name other as alias ...: at toks[k]. Returns the path, the
    (name, alias) pairs, the line, and where the next statement starts."""
    t = toks[k]
    if not t.first or t.col != 0:
        raise CompileError(t.line, "import goes at the top level, at the start of a line")
    p = toks[k + 1]
    if p.kind != "str" or not Parser.continues(p, 0):
        raise CompileError(t.line, 'expected: import "path" Name other as alias ...')
    j, pairs = k + 2, []
    while Parser.continues(toks[j], 0):
        n = toks[j]
        if n.kind != "name" or n.val in RESERVED:
            raise CompileError(n.line, f"expected a name to import, got {n.val!r}")
        alias, j = n.val, j + 1
        if toks[j].kind == "name" and toks[j].val == "as" and Parser.continues(toks[j], 0):
            a = toks[j + 1]
            if not Parser.continues(a, 0) or a.kind != "name" or a.val in RESERVED:
                raise CompileError(n.line, f"expected: {n.val} as name")
            if a.val[0].isupper() != n.val[0].isupper():
                raise CompileError(n.line, f"{n.val} as {a.val}: a class is renamed to a capitalized name, "
                                           "a value to a lowercase one")
            alias, j = a.val, j + 2
        if alias in BUILTIN_CLASSES:
            raise CompileError(n.line, f"{alias} is a built-in class; import it as another name")
        if alias in (b for _, b in pairs):
            raise CompileError(n.line, f"{alias} is imported twice")
        pairs.append((n.val, alias))
    return p.val, pairs, t.line, j


def scan_imports(toks):
    """Every import statement in a file: [(path, pairs, line)]."""
    found, k = [], 0
    while k < len(toks):
        if toks[k].kind == "name" and toks[k].val == "import":
            path, pairs, line, k = read_import(toks, k)
            found.append((path, pairs, line))
        else:
            k += 1
    return found


def rename_classes(stmts, names):
    """Replace class names in statements, nested blocks included: a module's own
    classes get program-wide names, and imported ones their module's names."""
    def arg(a):
        if a.kind == "name" and a.val[0].isupper():
            a.val = names.get(a.val, a.val)
        elif a.kind == "block":
            if a.param_classes:
                a.param_classes = [names.get(c, c) if c else c for c in a.param_classes]
            rename_classes(a.val[1], names)
    for s in stmts:
        if s.target[0] == "class":
            s.target = ("class", names.get(s.target[1], s.target[1]))
            if s.let:
                arg(s.let[1])
                s.let = (s.target[1], s.let[1])
        elif s.let:
            arg(s.let[1])
        for m in s.msgs:
            for a in m.args:
                arg(a)


class Parser:
    def __init__(self, toks, arity=None, imported_classes=(), params=()):
        self.toks = toks
        self.pos = 0
        self.arity = dict(arity or BUILTINS)  # every method's arity so far, all modules
        self.depth = 0  # how many blocks deep the parser is
        # Classes: the built-in ones, the imported ones, and every capitalized let at the top level.
        self.classes = list(BUILTIN_CLASSES) + list(imported_classes)
        for k, t in enumerate(toks):
            if t.kind == "name" and t.val == "let" and toks[k + 1].kind == "name" and toks[k + 1].val[0].isupper():
                if t.col != 0:
                    raise CompileError(t.line, "classes are created only at the top level")
                if toks[k + 1].val in imported_classes:
                    raise CompileError(t.line, f"{toks[k + 1].val} is imported, so it cannot also be created here")
                if toks[k + 1].val in self.classes:
                    raise CompileError(t.line, f"class {toks[k + 1].val} already exists")
                self.classes.append(toks[k + 1].val)
        # Class parameters (`param Item`): names a field or method parameter may use
        # as a class. Program-wide, like arities: the prelude's Item is known everywhere.
        self.params = set(params)
        for k, t in enumerate(toks):
            if t.kind == "name" and t.val == "param" and toks[k + 1].kind == "name":
                self.params.add(toks[k + 1].val)
        self.collect_method_arities()

    def peek(self):
        return self.toks[self.pos]

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def collect_method_arities(self):
        """First pass: user method arities are needed to parse implicit chains."""
        toks = self.toks
        for k, t in enumerate(toks):
            if not (t.kind == "name" and t.val == "define"):
                continue
            name, bracket = toks[k + 1], toks[k + 2]
            if name.kind != "name" or bracket.kind != "[":
                raise CompileError(t.line, "expected: Class define name [ receiver params | ... ]")
            params, j = [], k + 3
            while toks[j].kind == "name":
                if not toks[j].val[0].isupper():  # a capitalized name is the class of the one before
                    params.append(toks[j].val)
                j += 1
            if toks[j].kind != "|" or not params:
                raise CompileError(t.line, "a method block needs parameters, starting with the receiver: [ items a b | ... ]")
            if name.val in RESERVED or name.val in FRAME_MESSAGES or name.val in CLASS_MESSAGES:
                raise CompileError(t.line, f"'{name.val}' is reserved")
            if name.val in BUILTINS:
                raise CompileError(t.line, f"'{name.val}' is a builtin message")
            n = len(params) - 1
            if self.arity.get(name.val, n) != n:
                raise CompileError(t.line, f"method '{name.val}' defined with different arities")
            self.arity[name.val] = n

    @staticmethod
    def continues(t, base):
        """A statement continues on the same line, or on lines indented deeper than its own."""
        return t.kind not in ("]", ";", "|", "eof") and (not t.first or t.col > base)

    def parse_program(self):
        stmts = []
        while self.peek().kind != "eof":
            t = self.peek()
            if t.kind == ";":
                self.next()
                continue
            if t.col != 0:
                raise CompileError(t.line, "unexpected indentation")
            if t.kind == "name" and t.val == "import":
                path, pairs, line, self.pos = read_import(self.toks, self.pos)
                stmts.append(Stmt(("import", path, pairs), None, [], line))
                continue
            stmts.append(self.parse_stmt())
        return stmts

    def class_arg(self, a, line, param=False):
        """A class name. Where a class's own parameters can be used (fields, method
        parameters), param allows a parameter's name too."""
        if a.kind != "name" or (a.val not in self.classes and not (param and a.val in self.params)):
            raise CompileError(line, f"expected a class, got {a.val!r}")
        return a

    def local_name(self, t):
        if t.kind != "name" or t.val in RESERVED or t.val[0].isupper():
            raise CompileError(t.line, f"{t.val!r} cannot be a local name")
        return t.val

    def parse_stmt(self):
        start = self.next()
        base = start.indent
        let = None
        if start.kind == "path":
            target = ("path",) + start.val
            if "length" in start.val[1]:
                raise CompileError(start.line, "a length cannot be a receiver")
        elif start.kind != "name":
            raise CompileError(start.line, f"a statement must start with a name, got {start.val!r}")
        elif start.val == "let":
            if not self.continues(self.peek(), base):
                raise CompileError(start.line, "expected: let name value")
            nt = self.peek()
            if nt.kind == "name" and nt.val[0].isupper():  # a new class
                self.next()
                let = (nt.val, self.class_arg(self.parse_arg(base, "let"), start.line))
                target = ("class", nt.val)
            else:
                name = self.local_name(self.next())
                let = (name, self.parse_arg(base, "let"))
                target = ("var", name)
        elif start.val in FRAME_MESSAGES:
            return self.parse_control(start, base)
        elif start.val == "frame":
            raise CompileError(start.line, "control flow is statements: write `if found [ ... ]`, "
                                           "`send address message`, not `frame if` or `frame send`")
        elif start.val[0].isupper():
            if start.val not in self.classes:
                raise CompileError(start.line, f"unknown class {start.val}")
            target = ("class", start.val)
        elif start.val == "import":
            raise CompileError(start.line, "import goes at the top level, at the start of a line")
        elif start.val in RESERVED and start.val not in WELL_KNOWN:
            raise CompileError(start.line, f"'{start.val}' cannot be a receiver")
        else:
            target = ("var", start.val)

        if target[0] == "class" and self.depth:
            raise CompileError(start.line, "classes are created and changed only at the top level")
        msgs = []
        while self.continues(self.peek(), base):
            t = self.next()
            if t.kind in ("int", "float") and t.val < 0:
                raise CompileError(t.line, f"expected a message, got the number {t.val}; "
                                           f"to subtract, write - {-t.val}")
            if t.kind not in ("name", "op"):
                raise CompileError(t.line, f"expected a message, got {t.val!r}")
            if target[0] == "frame":
                if t.val not in FRAME_MESSAGES:
                    raise CompileError(t.line, f"frame understands {', '.join(FRAME_MESSAGES)}; not '{t.val}'")
                n = FRAME_MESSAGES[t.val]
                args = [self.parse_arg(base, t.val) for _ in range(n)]
                if t.val in ("receive", "for"):
                    if args[0].kind != "name":
                        raise CompileError(t.line, f"expected: frame {t.val} name ...")
                    self.local_name(Tok("name", args[0].val, t.line, 0, False, 0))
                msgs.append(Msg(t.val, args, t.line))
            elif target[0] == "class":
                if t.val == "of":  # of Int, of String Int: as many classes as follow
                    args = [self.class_arg(self.parse_arg(base, "of"), t.line)]
                    while (self.continues(self.peek(), base) and self.peek().kind == "name"
                           and self.peek().val[0].isupper()):
                        args.append(self.class_arg(self.parse_arg(base, "of"), t.line))
                    msgs.append(Msg("of", args, t.line))
                    continue
                if t.val == "param":
                    name = self.next()
                    if not self.continues(name, base) or name.kind != "name" or not name.val[0].isupper():
                        raise CompileError(t.line, "expected: param Name, a capitalized name")
                    msgs.append(Msg("param", [Arg("symbol", name.val, name.line)], t.line))
                    continue
                if t.val == "field":
                    name = self.next()
                    if not self.continues(name, base) or name.kind != "name":
                        raise CompileError(t.line, "expected: field name Class")
                    self.local_name(name)
                    msgs.append(Msg("field", [Arg("symbol", name.val, name.line),
                                              self.class_arg(self.parse_arg(base, "field"), t.line, param=True)],
                                    t.line))
                    continue
                if t.val == "format":
                    msgs.append(Msg("format", [self.parse_arg(base, "format")], t.line))
                    continue
                if t.val != "define":
                    raise CompileError(t.line, f"a class only understands define, of, field, param and format, "
                                               f"not '{t.val}'")
                sym = self.next()
                if sym.kind != "name":
                    raise CompileError(t.line, "expected: define name [ ... ]")
                msgs.append(Msg("define", [Arg("symbol", sym.val, sym.line), self.parse_arg(base, "define")], t.line))
            else:
                if t.val in FRAME_MESSAGES or t.val == "define" or t.val in CLASS_MESSAGES:
                    raise CompileError(t.line, f"'{t.val}' is not a message for values")
                if t.val not in self.arity:
                    raise CompileError(t.line, f"unknown message '{t.val}'")
                args = [self.parse_arg(base, t.val) for _ in range(self.arity[t.val])]
                if t.val == "is":
                    self.class_arg(args[1], t.line)
                msgs.append(Msg(t.val, args, t.line))
        if not msgs and not let:
            raise CompileError(start.line, f"'{start.val}' is sent no message")
        return Stmt(target, let, msgs, start.line)

    def parse_control(self, start, base):
        """A control flow statement: if, ifElse, unless, loop, stop, for, send, receive."""
        name = start.val
        args = [self.parse_arg(base, name) for _ in range(FRAME_MESSAGES[name])]
        if name in ("for", "receive") and args[0].kind != "name":
            raise CompileError(start.line, f"expected: {name} name ...")
        if name in ("for", "receive"):
            self.local_name(Tok("name", args[0].val, start.line, 0, False, 0))
        for k in BODIES.get(name, ()):
            if args[k].kind != "block" or args[k].val[0] is not None:
                raise CompileError(start.line, f"{name}: expected a body [ ... ]")
        if self.continues(self.peek(), base):
            raise CompileError(start.line, f"{name}: one statement at a time; start the next on a new line or after ;")
        return Stmt(("frame",), None, [Msg(name, args, start.line)], start.line)

    def parse_arg(self, base, msg_name):
        t = self.peek()
        if not self.continues(t, base):
            raise CompileError(self.toks[self.pos - 1].line, f"missing argument for '{msg_name}'")
        self.next()
        if t.kind in ("int", "float", "str", "name", "path"):
            return Arg(t.kind, t.val, t.line)
        if t.kind == "[":
            # Parameters, each optionally followed by its class: [ p dx Int dy Int | ... ]
            save, params, classes = self.pos, [], []
            while self.peek().kind == "name":
                p = self.next()
                if not p.val[0].isupper():
                    params.append(p)
                    classes.append(None)
                elif params and classes[-1] is None:
                    classes[-1] = self.class_arg(Arg("name", p.val, p.line), p.line, param=True).val
                else:
                    break  # not a parameter list
            if self.peek().kind == "|" and params:
                self.next()
                params = [self.local_name(p) for p in params]
                if len(set(params)) != len(params):
                    raise CompileError(t.line, "duplicate parameter name")
            else:
                self.pos, params, classes = save, None, None
            stmts = []
            self.depth += 1
            while True:
                p = self.peek()
                if p.kind == ";":
                    self.next()
                elif p.kind == "]":
                    self.next()
                    self.depth -= 1
                    block = Arg("block", (params, stmts), t.line)
                    block.param_classes = classes
                    return block
                elif p.kind == "eof":
                    raise CompileError(t.line, "unclosed [")
                else:
                    stmts.append(self.parse_stmt())
        raise CompileError(t.line, f"expected an argument for '{msg_name}', got {t.val!r}")


# ---------------------------------------------------------------- code generation

def c_string(s):
    out = []
    for ch in s:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif 32 <= ord(ch) < 127:
            out.append(ch)
        else:
            out.extend(f"\\{b:03o}" for b in ch.encode("utf-8"))
    return '"' + "".join(out) + '"'


# Range's messages and the slots of the fields they set.
RANGE_FIELDS = {"from": 0, "until": 1, "by": 2}

# Classes whose values are a plain number inside the Value: no reference counting.
SCALARS = ("Int", "Float", "Bool", "Address")
# The prototypes of the scalar classes, as C: `let test Bool` is a plain assignment.
SCALAR_PROTOTYPES = {"Int": "nr_int(0)", "Float": "nr_float(0.0)", "Bool": "nr_bool(0)"}
# The union member holding each scalar class's number.
MEMBER = {"Int": "i", "Float": "d", "Bool": "i", "Address": "i"}


def lvalue(ptr):
    """The C lvalue behind a receiver pointer expression: &v_x -> v_x, recv -> (*recv)."""
    return ptr[1:] if ptr.startswith("&") else f"(*{ptr})"


def let_targets(stmts, acc):
    """Locals of a frame: let targets in its body and in its parameterless blocks."""
    for s in stmts:
        if s.target[0] == "import":  # an imported value is a local, a copy
            acc.extend(alias for name, alias in s.target[2] if not name[0].isupper())
            continue
        args = []
        if s.let:
            acc.append(s.let[0])
            args.append(s.let[1])
        for m in s.msgs:
            args.extend(m.args)
            if s.target == ("frame",) and m.name in ("receive", "for"):
                acc.append(m.args[0].val)
        for a in args:
            if a.kind == "block" and a.val[0] is None:
                let_targets(a.val[1], acc)
    return acc


def name_uses(stmts, acc):
    """Every mention of a variable name in statements, nested blocks included
    (but not a block's own parameters and lets): as an argument, a path's root
    or index, or a statement's receiver. A let's own target is not a use.
    Returns acc: name -> count."""
    def arg(a):
        if a.kind == "name":
            acc[a.val] = acc.get(a.val, 0) + 1
        elif a.kind == "path":
            root, segs = a.val
            for g in [root] + [g for g in segs if isinstance(g, str)]:
                acc[g] = acc.get(g, 0) + 1
        elif a.kind == "block":
            params, body = a.val
            if params is None:
                name_uses(body, acc)  # runs on this frame
            else:
                # its own frame: its parameters and lets are its own names, not ours
                own = set(params) | set(let_targets(body, []))
                for n, count in name_uses(body, {}).items():
                    if n not in own:
                        acc[n] = acc.get(n, 0) + count
    for s in stmts:
        if s.target[0] == "var" and not s.let:
            acc[s.target[1]] = acc.get(s.target[1], 0) + 1
        elif s.target[0] == "path":
            arg(Arg("path", s.target[1:], s.line))
        if s.let:
            arg(s.let[1])
        for m in s.msgs:
            for a in m.args:
                arg(a)
    return acc


def range_locals(stmts, candidates):
    """The candidates that can live as three C integers instead of a Range record:
    made only by `let r Range` with from, until and by, and used only as the
    source of a frame for. Anything else that mentions them keeps the record."""
    lets, sources = {}, {}
    def scan(stmts):
        for s in stmts:
            if s.let and s.let[0] in candidates:
                ok = (s.let[1].kind == "name" and s.let[1].val == "Range"
                      and all(m.name in RANGE_FIELDS for m in s.msgs))
                lets[s.let[0]] = lets.get(s.let[0], True) and ok
            for m in s.msgs:
                if s.target == ("frame",) and m.name == "for" and m.args[1].kind == "name":
                    sources[m.args[1].val] = sources.get(m.args[1].val, 0) + 1
                for a in m.args:
                    if a.kind == "block" and a.val[0] is None:
                        scan(a.val[1])  # runs on this frame
    scan(stmts)
    uses = name_uses(stmts, {})
    return {n for n in candidates if lets.get(n) and uses.get(n, 0) == sources.get(n, 0)}


class Frame:
    """One C function: the program's main frame, or a block with parameters."""

    def __init__(self, comp, params, body, parent, scope, module=None):
        self.comp = comp
        self.parent = parent
        self.scope = scope  # the checker's types for this frame, or None: everything dynamic
        # A module's top level is a frame of its own, run once before the main file's.
        self.top = parent is None
        self.is_main = self.top and module == comp.entry
        self.module = module
        self.receiver = params[0] if params else None
        self.params = params[1:] if params else []
        self.body = body
        self.captures = []
        self.locals = []
        for name in let_targets(body, []):
            if name not in self.locals and name not in (params or []) and name not in WELL_KNOWN:
                self.locals.append(name)
        # Range locals kept as C integers r_<name>_from, _until, _step: no record at all.
        self.ranges = set()
        if not self.top or self.is_main:  # a module's top-level values may be imported: keep them Values
            self.ranges = range_locals(body, {n for n in self.locals if self.stype(n) == "Range"})
        if self.top and not self.is_main:
            # What other modules can import: every top-level local, copied out when the module ends.
            comp.exports[module] = list(self.locals)
            if self.locals:
                comp.globals.append(f"static Value nr_exports{module}[{len(self.locals)}];")
        self.lines = []
        if self.is_main:
            self.fn = "nr_main"
        elif self.top:
            self.fn = f"nr_module{module}"
        else:
            self.fn = comp.new_name("fn")

    # -- names

    def owns(self, name):
        return (name == self.receiver or name in self.params or name in self.locals
                or name in self.captures or (self.top and name in WELL_KNOWN))

    def resolve(self, name, line, soft=False):
        """Find a variable; names from enclosing frames are captured by value."""
        if self.owns(name):
            return True
        if self.parent and self.parent.resolve(name, line, soft=True):
            self.captures.append(name)
            return True
        if soft:
            return False
        raise CompileError(line, f"unknown variable '{name}'")

    def val(self, name, line):
        self.resolve(name, line)
        return "(*recv)" if name == self.receiver else f"v_{name}"

    def ptr(self, name, line):
        self.resolve(name, line)
        return "recv" if name == self.receiver else f"&v_{name}"

    # -- expressions (each yields a Value the caller owns)

    def segs(self, segs, line):
        """A static array describing the path steps after the root."""
        parts = []
        for g in segs:
            if isinstance(g, int):
                parts.append(f"{{1, {g}LL}}")
            else:
                if g != "length":
                    self.resolve(g, line, soft=True)  # an index may live in an outer frame
                parts.append(f"{{0, {self.comp.intern(g)}}}")
        name = self.comp.new_name("path")
        self.comp.globals.append(f"static const NrSeg {name}[] = {{{', '.join(parts)}}};")
        return name

    def index_now(self, g, line):
        """The index of a one-step path, resolved at compile time when possible.
        The runtime falls back to the general lookup if the root is a frame."""
        if isinstance(g, int):
            return f"nr_int({g}LL)"
        if g != "length" and self.resolve(g, line, soft=True):
            return self.val(g, line)
        return "nr_nil()"

    def path_expr(self, root, segs, line):
        if len(segs) == 1:
            idx = self.index_now(segs[0], line)
            return f"nr_path1(slots, nslots, {self.val(root, line)}, {self.segs(segs, line)}, {idx})"
        return f"nr_path_get(slots, nslots, {self.val(root, line)}, {self.segs(segs, line)}, {len(segs)})"

    # -- static types (step 3: use what the checker proved)

    def stype(self, name):
        """The class the checker proved for a variable, or None if unknown or dynamic."""
        t = self.scope.lookup(name) if self.scope else None
        return t if isinstance(t, str) and t != "Object" else None

    def scalar_array(self, t):
        """An array class whose elements are plain integers inside the Value."""
        classes = self.comp.checker.classes
        return (t is not None and classes.is_array(t) and t != "String" and classes.element(t) in SCALARS
                and not classes.holds_bytes(t))  # a Byte is checked when stored

    def static_index(self, g):
        """A path index as a C int64 expression, if it is statically an Int."""
        if isinstance(g, int):
            return f"{g}LL"
        if g != "length" and self.stype(g) == "Int" and self.resolve(g, 0, soft=True):
            return f"{self.val(g, 0)}.as.i"
        return None

    def fast(self, a):
        """(class, C Value expression) for a scalar argument the checker proved, else None.
        The expression needs no reference counting."""
        if a.kind == "int":
            return "Int", f"nr_int({a.val}LL)"
        if a.kind == "float":
            return "Float", f"nr_float({a.val!r})"
        if a.kind == "name" and a.val in SCALAR_PROTOTYPES:  # a scalar class used as a value
            return a.val, SCALAR_PROTOTYPES[a.val]
        if a.kind == "name" and a.val in ("true", "false"):
            return "Bool", f"nr_bool({int(a.val == 'true')})"
        if a.kind == "name" and not a.val[0].isupper() and a.val not in LITERALS:
            t = self.stype(a.val)
            if t in SCALARS and self.resolve(a.val, a.line, soft=True):
                return t, self.val(a.val, a.line)
            return None
        if a.kind == "path":
            p = self.static_path(a.val[0], a.val[1], a.line)
            if p and p[0] in SCALARS:
                return p
        return None

    def static_path(self, root, segs, line):
        """(class, C expression) reading a path whose every step the checker proved:
        an array element at an Int index, an array's length, or a record field.
        The Value is borrowed: retain it to keep it. None if any step is dynamic."""
        classes = self.comp.checker.classes
        t = self.stype(root)
        if t is None or not self.resolve(root, line, soft=True):
            return None
        expr = self.val(root, line)
        for k, g in enumerate(segs):
            if k and t == "Object":
                return None
            if t == "String":  # its own representation, not an Arr
                return ("Int", f"nr_int({expr}.as.t->len)") if g == "length" and k == len(segs) - 1 else None
            if classes.is_array(t):
                if g == "length":
                    return ("Int", f"nr_int({expr}.as.a->len)") if k == len(segs) - 1 else None
                idx = self.static_index(g)
                if not idx:
                    return None
                expr, t = f"nr_get_fast({expr}, {idx})", classes.element(t)
            elif classes.is_record(t):
                slot, t = classes.field(t, g)
                expr = f"{expr}.as.r->f[{slot}]"
            else:
                return None
        return t, expr

    def static_ref(self, root, segs, line):
        """(class or None, C statements) setting `Value *pe` to the place a path names,
        made unique all the way down: the receiver of a path statement. Uses the
        steps the checker proved, or the general walk if one is dynamic."""
        classes = self.comp.checker.classes
        t = self.stype(root)
        code = [f"Value *pe = {self.ptr(root, line)};"]
        for k, g in enumerate(segs):
            if t is None or (k and t == "Object"):
                break
            if classes.is_array(t) and t != "String":
                idx = self.static_index(g)
                if not idx:
                    break
                code.append(f"pe = nr_elem_ref(pe, {idx});")
                t = classes.element(t)
            elif classes.is_record(t):
                slot, t = classes.field(t, g)
                code.append(f"pe = nr_field_ref(pe, {slot});")
            else:
                break
        else:
            return (t if t != "Object" else None), " ".join(code)
        return None, (f"Value *pe = nr_path_ref(slots, nslots, {self.ptr(root, line)},"
                      f" {self.segs(segs, line)}, {len(segs)});")

    def arg_expr(self, a):
        if a.kind == "int":
            return f"nr_int({a.val}LL)"
        if a.kind == "float":
            return f"nr_float({a.val!r})"
        if a.kind == "str":
            return f"nr_lit(&{self.comp.literal(a.val)})"
        if a.kind == "path":
            p = self.static_path(a.val[0], a.val[1], a.line)
            if p:
                return p[1] if p[0] in SCALARS else f"nr_retain({p[1]})"
            return self.path_expr(a.val[0], a.val[1], a.line)
        if a.kind == "block":
            params, stmts = a.val
            return self.closure(a)[0]  # a body never gets here: the checker allows it only in control flow
        name = a.val
        if name in LITERALS:
            return LITERALS[name]
        if name[0].isupper():  # a class used as a value: a new, empty instance
            if name not in self.comp.classes:
                raise CompileError(a.line, f"unknown class {name}")
            return f"nr_new_instance(nrc_{name})"
        return f"nr_retain({self.val(name, a.line)})"

    def closure(self, a):
        """A block with parameters: (C expression creating it, its Frame)."""
        params, stmts = a.val
        scope = self.comp.checker.scope_for(a, self.scope) if self.scope else None
        child = Frame(self.comp, params, stmts, self, scope)
        child.generate()
        caps = "".join(f", {self.val(c, a.line)}" for c in child.captures)
        return f"nr_closure({child.fn}, {len(params)}, {len(child.captures)}{caps})", child

    # -- statements

    def emit(self, line, depth=1):
        self.lines.append("    " * depth + line)

    def gen_stmts(self, stmts):
        for s in stmts:
            self.gen_stmt(s)

    def gen_stmt(self, s):
        self.emit(f"/* line {s.line} */")
        kind = s.target[0]
        if kind == "import":  # a copy of each imported value
            _, exporter, pairs = s.target
            for name, alias in pairs:
                if not name[0].isupper():
                    k = self.comp.exports[exporter].index(name)
                    self.emit(f"nr_assign({self.ptr(alias, s.line)}, nr_exports{exporter}[{k}]);")
            return
        if s.let and s.let[0] in self.ranges:
            r = f"r_{s.let[0]}"
            self.emit(f"{r}_from = 0; {r}_until = 0; {r}_step = 1;")
            for m in s.msgs:
                f = self.fast(m.args[0])
                value = f"{f[1]}.as.i" if f and f[0] == "Int" else f"nr_as_int({self.arg_expr(m.args[0])}, {c_string(m.name)})"
                self.emit(f"{r}_{ {'from': 'from', 'until': 'until', 'by': 'step'}[m.name] } = {value};")
            return
        if s.let and kind == "class":
            name, parent = s.let
            self.emit(f"nrc_{name} = nr_subclass({c_string(self.comp.display.get(name, name))}, nrc_{parent.val});")
            # Methods defined before this class was: their versions for it.
            self.comp.created.add(name)
            for ident, closure in self.comp.pending.pop(name, []):
                self.emit(f"nr_define(nrc_{name}, {ident}, {closure});")
        elif s.let:
            name, value = s.let
            f = self.fast(value)
            if f and f[0] == self.stype(name):  # proven: same scalar class
                self.emit(f"{lvalue(self.ptr(name, s.line))} = {f[1]};")
            elif (value.kind == "name" and value.val[0].isupper() and value.val == self.stype(name)
                  and self.comp.checker.classes.is_record(value.val)):
                # a new record of the local's own class: reuse its record if nobody shares it
                self.emit(f"nr_let_new({self.ptr(name, s.line)}, nrc_{value.val}, {c_string(name)});")
            else:
                self.emit(f"{{ Value a0 = {self.arg_expr(value)}; nr_let({self.ptr(name, s.line)}, a0, {c_string(name)});"
                          " nr_release(a0); }")
        if kind == "frame":
            for m in s.msgs:
                self.gen_frame_msg(m)
        elif kind == "class":
            cls = f"nrc_{s.target[1]}"
            classes = self.comp.checker.classes
            for m in s.msgs:
                if m.name == "param":
                    continue  # parameters exist only while compiling
                if m.name == "of":
                    name = s.target[1]
                    item = classes.params.get("Array", [None])[0]
                    if classes.is_array(name) and item in classes.bindings.get(name, {}):
                        self.emit(f"nr_class_of_elements({cls}, nrc_{classes.bindings[name][item]});")
                    if classes.is_record(name):
                        # Fields declared with a parameter get the bound class.
                        for k, (_, declared) in enumerate(classes.fields[name]):
                            bound = classes.resolve(name, declared)
                            if classes.is_param(name, declared) and bound:
                                self.emit(f"nr_bind_field({cls}, {k}, nrc_{bound});")
                    continue
                if m.name == "format":
                    self.emit(f"{{ Value a0 = {self.arg_expr(m.args[0])}; nr_set_format({cls}, a0); nr_release(a0); }}")
                    continue
                if m.name == "field":
                    ident = self.comp.intern(m.args[0].val)
                    fcls = m.args[1].val
                    # A field of a parameter's class has no class until a copy binds it.
                    fexpr = "NULL" if classes.is_param(s.target[1], fcls) else f"nrc_{fcls}"
                    self.emit(f"nr_add_field({cls}, {ident}, {fexpr});")
                    continue
                self.gen_define(m)
        elif kind == "var":
            target = self.ptr(s.target[1], s.line)
            for m in s.msgs:
                self.gen_send(target, m, self.stype(s.target[1]))
        else:
            # A path receiver, like ps.0.x: change it in place, inside the local. Per message,
            # the arguments are taken first, then every container on the way is made unique
            # (copied only if shared), so the change reaches no other copy.
            _, root, segs = s.target
            ttype, ref = self.static_ref(root, segs, s.line)
            for m in s.msgs:
                self.gen_send("pe", m, ttype, ref)

    def static_type(self, a):
        """The class the checker proved for an argument, or None."""
        if a.kind == "int":
            return "Int"
        if a.kind == "float":
            return "Float"
        if a.kind == "str":
            return "String"
        if a.kind == "name" and not a.val[0].isupper() and a.val not in LITERALS:
            return self.stype(a.val) if self.resolve(a.val, a.line, soft=True) else None
        if a.kind == "path":
            p = self.static_path(a.val[0], a.val[1], a.line)
            return p[0] if p and p[0] != "Object" else None
        return None

    def append_primitive(self, m, ttype):
        """`text append x`, where x's class still has the prelude's format: the
        primitive that format block calls, without the dispatch."""
        if m.name != "append" or ttype != "String":
            return None
        t = self.static_type(m.args[0])
        if t in self.comp.custom_formats:
            return None
        return {"Int": "appendDecimal", "Float": "appendFloat", "String": "appendString"}.get(t)

    def method_version(self, name, cls):
        """The static closure holding a method's version for cls, if cls is known and
        the method is defined only once, so the version can't change."""
        classes = self.comp.checker.classes
        if not cls or cls == "Object" or not isinstance(cls, str):
            return None
        block = classes.find_method(cls, name)
        if block is None or name in self.comp.redefined:
            return None
        return self.comp.method_globals.get((id(block), cls))

    def gen_define(self, m):
        """Class define name [ ... ]: the method compiled once per class it was checked
        for, each version registered on its class. A class created later gets its
        version when it is created."""
        block = m.args[1]
        ident = self.comp.intern(m.args[0].val)
        params, stmts = block.val
        for cls, scope in self.comp.checker.method_instances[id(block)]:
            child = Frame(self.comp, params, stmts, self, scope)
            child.generate()
            caps = "".join(f", {self.val(c, block.line)}" for c in child.captures)
            closure = self.comp.method_globals[(id(block), cls)]
            self.emit(f"{{ Value a0 = nr_closure({child.fn}, {len(params)}, {len(child.captures)}{caps});"
                      f" nr_assign(&{closure}, a0); nr_release(a0); }}")
            if cls in self.comp.created:
                self.emit(f"nr_define(nrc_{cls}, {ident}, {closure});")
            else:
                self.comp.pending.setdefault(cls, []).append((ident, closure))

    def gen_send(self, target, m, ttype=None, ref=None):
        """Send m to the Value *target. ref, if given, declares target: it runs
        after the arguments are evaluated, just before the call."""
        mark = len(self.lines)
        if ref:
            self.emit("{ " + ref)
        if self.gen_fast_send(target, m, ttype):  # scalar arguments: their order does not matter
            if ref:
                self.emit("}")
            return
        del self.lines[mark:]
        ref = ref or ""
        if m.name == "is":
            self.emit(f"{{ Value a0 = {self.arg_expr(m.args[0])}; {ref} nr_b_is({target}, a0, nrc_{m.args[1].val});"
                      " nr_release(a0); }")
            return
        temps = [f"a{k}" for k in range(len(m.args))]
        decls = " ".join(f"Value {t} = {self.arg_expr(a)};" for t, a in zip(temps, m.args))
        if m.name in BUILTINS:
            cname = self.append_primitive(m, ttype) or C_NAMES.get(m.name, m.name)
            call = f"nr_b_{cname}({', '.join([target] + temps)});"
        else:
            arr = f"Value args[] = {{{', '.join(temps)}}}; " if temps else ""
            args = "args" if temps else "NULL"
            call = f"{arr}nr_send({target}, {self.comp.intern(m.name)}, {len(temps)}, {args});"
            direct = self.method_version(m.name, ttype)
            if direct:
                # The receiver's class is known, so is the method's version for it: call it,
                # unless its define hasn't run yet.
                call = (f"{arr}if ({direct}.tag == T_BLOCK) {direct}.as.f.fn({target}, {args}, {direct}.as.f.env);"
                        f" else nr_send({target}, {self.comp.intern(m.name)}, {len(temps)}, {args});")
        rel = " ".join(f"nr_release({t});" for t in temps)
        self.emit(" ".join(p for p in ["{", decls, ref, call, rel, "}"] if p))

    def gen_loop(self, target, m, ttype):
        """each, map, collect and fold with a block written in place, whose classes the
        checker proved, over a source of a proven class: a C loop that calls the block's
        function directly, with no dispatch. Returns False otherwise."""
        classes = self.comp.checker.classes
        block = m.args[-1]
        if target == "pe" or block.kind != "block" or block.val[0] is None:
            return False  # a path receiver: its pointer must not outlive the source's copy
        if not self.scope or self.comp.checker.scope_for(block, self.scope) is None:
            return False
        source = m.args[0] if m.name in ("collect", "fold") else None
        stype = self.static_type(source) if source else ttype
        if stype is None or classes.source_element(stype) in (None, "Object"):
            return False
        if m.name in ("map", "collect") and (not classes.is_array(ttype) or classes.holds_bytes(ttype)):
            return False  # the runtime checks each Byte it stores
        if m.name == "find" and ttype != classes.source_element(stype):
            return False
        make, child = self.closure(block)
        fn = child.fn
        x = lvalue(target)
        src = self.arg_expr(source) if source else f"nr_retain({x})"
        self.emit(f"{{ Value blk = {make}; Env *env = blk.as.f.env; Value src = {src};")
        if m.name == "map":
            # the receiver is the source: change its elements where they are
            self.emit(f"  nr_release(src); nr_arr_unique({target});")
            self.emit(f"  for (long k = 0; k < {x}.as.a->len; k++) {fn}(&{x}.as.a->data[k], NULL, env);")
            self.emit("  nr_release(blk); }")
            return True
        self.emit(f"  long n = nr_source_len(src, {c_string(m.name)});")
        if classes.is_array(stype) and stype != "String":
            self.emit("  for (long k = 0; k < n; k++) { Value el = src.as.a->data[k];")
        elif classes.inherits(stype, "Range"):
            self.emit("  int64_t x = src.as.r->f[0].as.i, step = src.as.r->f[2].as.i;")
            self.emit("  for (long k = 0; k < n; k++, x += step) { Value el = nr_int(x);")
        else:  # a String: its bytes
            self.emit("  for (long k = 0; k < n; k++) { Value el = nr_source_at(src, k);")
        if m.name == "find":
            self.emit(f"    Value answer = nr_bool(0); {fn}(&answer, &el, env);")
            self.emit(f"    if (answer.as.i) {{ nr_assign({target}, el); break; }}")
        elif m.name == "each":
            self.emit(f"    Value e = nr_retain(el); {fn}(&e, NULL, env); nr_release(e);")
        elif m.name == "fold":
            self.emit(f"    {fn}({target}, &el, env);")
        else:  # collect: a fresh item, filled in by the block, moved into the array
            item = classes.element(ttype)
            proto = {"Int": "nr_int(0)", "Float": "nr_float(0.0)", "Bool": "nr_bool(0)"}.get(
                item, f"nr_new_instance(nrc_{item})")
            self.emit(f"    Value item = {proto}; {fn}(&item, &el, env); nr_push_fast({target}, item);")
        self.emit("  }")
        self.emit("  nr_release(src); nr_release(blk); }")
        return True

    def gen_fast_send(self, target, m, ttype):
        """Plain C for messages whose classes the checker proved. Returns False otherwise."""
        if m.name in ("each", "map", "collect", "fold", "find") and self.gen_loop(target, m, ttype):
            return True
        x = lvalue(target)
        if ttype == "Int" and m.name in ("+", "-", "*"):
            f = self.fast(m.args[0])
            if f and f[0] == "Int":
                self.emit(f"{x}.as.i {m.name}= {f[1]}.as.i;")
                return True
        if ttype == "Float" and m.name in ("+", "-", "*", "/"):
            f = self.fast(m.args[0])
            if f and f[0] == "Float":
                self.emit(f"{x}.as.d {m.name}= {f[1]}.as.d;")
                return True
        if m.name in OPS and ttype == "Bool":
            fa, fb = (self.fast(a) for a in m.args)
            if fa and fb and fa[0] == fb[0] and (m.name in ("==", "!=") or fa[0] in ("Int", "Float")):
                x2 = MEMBER[fa[0]]
                self.emit(f"{x} = nr_bool({fa[1]}.as.{x2} {m.name} {fb[1]}.as.{x2});")
                return True
        if m.name in RANGE_FIELDS and ttype and self.comp.checker.classes.inherits(ttype, "Range"):
            f = self.fast(m.args[0])
            if f and f[0] == "Int":
                self.emit(f"nr_rec_unique({target}); {x}.as.r->f[{RANGE_FIELDS[m.name]}] = {f[1]};")
                return True
        if ttype in SCALARS and m.name == ":=":
            f = self.fast(m.args[0])
            if f and f[0] == ttype:
                self.emit(f"{x} = {f[1]};")
                return True
        if self.scalar_array(ttype) and m.name == "push":
            f = self.fast(m.args[0])
            if f and f[0] == self.comp.checker.classes.element(ttype):
                self.emit(f"nr_push_fast({target}, {f[1]});")
                return True
        if self.scalar_array(ttype) and m.name == "swap":
            i, j = (self.fast(a) for a in m.args)
            if i and j and i[0] == j[0] == "Int":
                self.emit(f"nr_swap_fast({target}, {i[1]}.as.i, {j[1]}.as.i);")
                return True
        return False

    def gen_body(self, a, depth=1):
        """A body: statements of this scope, compiled in place."""
        self.gen_stmts(a.val[1])

    def gen_cond(self, a):
        """A condition: a Bool, as a C int expression."""
        f = self.fast(a)
        if f and f[0] == "Bool":
            return f"{f[1]}.as.i"
        return f"nr_truth({self.arg_expr(a)})"

    def gen_for(self, m):
        """frame for name source [ ... ]: a C loop over a copy of the source. The block
        runs on this frame, like a while loop's, so it can change any local."""
        name, source, body = m.args
        classes = self.comp.checker.classes
        var = lvalue(self.ptr(name.val, m.line))
        if source.kind == "name" and source.val in self.ranges:
            r = f"r_{source.val}"
            self.emit(f"{{ int64_t x = {r}_from, step = {r}_step; long n = nr_range_len(x, {r}_until, step);")
            self.emit("  for (long k = 0; k < n; k++, x += step) {")
            self.emit(f"    {var} = nr_int(x);" if self.stype(name.val) == "Int" else f"    nr_assign(&{var}, nr_int(x));")
            self.gen_body(body, 2)
            self.emit("  } }")
            return
        stype = self.static_type(source)
        elem = classes.source_element(stype) if stype else None
        self.emit(f"{{ Value src = {self.arg_expr(source)}; long n = nr_source_len(src, \"for\");")
        step = ""
        if stype and classes.is_array(stype) and stype != "String":
            el = "src.as.a->data[k]"
        elif stype and classes.inherits(stype, "Range"):  # count in C
            self.emit("  int64_t x = src.as.r->f[0].as.i, step = src.as.r->f[2].as.i;")
            el, step = "nr_int(x)", ", x += step"
        else:
            el = "nr_source_at(src, k)"
        self.emit(f"  for (long k = 0; k < n; k++{step}) {{")
        if elem in SCALARS and self.stype(name.val) == elem:
            self.emit(f"    {var} = {el};")
        else:
            self.emit(f"    nr_assign(&{var}, {el});")
        self.gen_body(body, 2)
        self.emit("  }")
        self.emit("  nr_release(src); }")

    def gen_frame_msg(self, m):
        if m.name == "send":
            self.emit(f"{{ Value a0 = {self.arg_expr(m.args[0])}; Value a1 = {self.arg_expr(m.args[1])};"
                      " nr_send_msg(&my_addr, a0, a1); nr_release(a0); nr_release(a1); }")
        elif m.name == "receive":
            self.emit(f"nr_receive(&my_addr, {self.ptr(m.args[0].val, m.line)});")
        elif m.name == "for":
            self.gen_for(m)
        elif m.name == "stop":
            self.emit("break; /* stop */")
        elif m.name in ("if", "unless"):
            neg = "!" if m.name == "unless" else ""
            self.emit(f"if ({neg}({self.gen_cond(m.args[0])})) {{")
            self.gen_body(m.args[1], 2)
            self.emit("}")
        elif m.name == "ifElse":
            self.emit(f"if ({self.gen_cond(m.args[0])}) {{")
            self.gen_body(m.args[1], 2)
            self.emit("} else {")
            self.gen_body(m.args[2], 2)
            self.emit("}")
        else:  # loop
            self.emit("for (;;) {")
            self.gen_body(m.args[0], 2)
            self.emit("}")

    # -- the function

    def generate(self):
        self.gen_stmts(self.body)
        self.emit("goto nr_exit;")

        if self.top:
            out = [f"static void {self.fn}(void) {{"]
        else:
            out = [f"static void {self.fn}(Value *recv, Value *args, Env *env) {{",
                   "    (void)args; (void)env;"]
        out.append("    int64_t my_addr = -1; /* this frame's mailbox, created on first send or receive */")
        owned = []
        for k, p in enumerate(self.params):
            out.append(f"    Value v_{p} = nr_retain(args[{k}]);")
            owned.append(p)
        for k, c in enumerate(self.captures):
            out.append(f"    Value v_{c} = nr_retain(env->v[{k}]);")
            owned.append(c)
        if self.top:
            out.append("    Value v_console = nr_address(NR_CONSOLE_ADDR);")
            out.append("    Value v_network = nr_address(NR_NETWORK_ADDR);")
            out.append("    Value v_files = nr_address(NR_FILES_ADDR);")
            out.append("    (void)v_console; (void)v_network; (void)v_files;")
            owned += list(WELL_KNOWN)
        for name in self.locals:
            if name in self.ranges:
                out.append(f"    int64_t r_{name}_from = 0, r_{name}_until = 0, r_{name}_step = 1;")
                continue
            init = {"Int": "nr_int(0)", "Float": "nr_float(0.0)", "Bool": "nr_bool(0)"}.get(self.stype(name), "nr_nil()")
            out.append(f"    Value v_{name} = {init}; (void)v_{name};")
            owned.append(name)
        if self.is_main:
            for k in range(self.comp.entry):  # the modules, dependencies first
                out.append(f"    nr_module{k}();")
        if self.scope and not self.top:
            # This frame was compiled for the classes the checker proved; make sure it gets them.
            for p in ([self.receiver] if self.receiver else []) + self.params + self.captures:
                t = self.stype(p)
                if t:
                    out.append(f"    nr_guard({'(*recv)' if p == self.receiver else 'v_' + p}, nrc_{t}, {c_string(p)});")
        slots = [f"{{{self.comp.intern(n)}, &v_{n}}}" for n in owned]
        if self.receiver:
            slots.insert(0, f"{{{self.comp.intern(self.receiver)}, recv}}")
        if any("slots" in line for line in self.lines):
            out.append(f"    NrSlot slots[] = {{{', '.join(slots) or '{-1, NULL}'}}}; int nslots = {len(slots)};")
        # Otherwise no variable has its address taken, so the C compiler can keep them in registers.
        out.extend(self.lines)
        out.append("nr_exit: ;")
        if self.is_main:
            out.append("    nr_finish();")
        elif self.top:
            for k, name in enumerate(self.locals):
                out.append(f"    nr_assign(&nr_exports{self.module}[{k}], v_{name});")
        out.append("    nr_frame_exit(my_addr);")
        for name in owned:
            if self.stype(name) not in SCALARS:  # a proven number or Bool holds nothing to free
                out.append(f"    nr_release(v_{name});")
        out.append("}")
        self.comp.functions.append((self.fn, self.top, out))


class Module:
    """One file: its statements, and what other files can import from it."""
    def __init__(self, index, label, stmts, classes, values):
        self.index = index
        self.label = label      # its path, for error messages
        self.stmts = stmts
        self.classes = classes  # class name in this file -> program-wide name
        self.values = values    # top-level locals


class Compiler:
    def __init__(self):
        self.counter = 0
        # The runtime expects these first, as NR_ID_*: length, then the fields of Range, Listen and FileWrite.
        self.names = ["length", "from", "until", "step", "port", "listener", "path", "text"]
        self.globals = []
        self.literals = {}  # text -> the name of its static Str
        self.functions = []

    def literal(self, text):
        """The static Str holding a string literal, one per distinct text."""
        if text not in self.literals:
            name = f"nr_lit{len(self.literals)}"
            n = len(text.encode("utf-8"))
            self.globals.append(f"static Str {name} = {{1, {n}, {n}, (char *){c_string(text)}}};")
            self.literals[text] = name
        return self.literals[text]

    def new_name(self, prefix):
        self.counter += 1
        return f"{prefix}{self.counter}"

    def intern(self, name):
        if name not in self.names:
            self.names.append(name)
        return self.names.index(name)

    # -- modules

    def find(self, ipath, here, line):
        """Where an import's file is. "./x" and "../x" are relative to the importing
        file; anything else is a library: the first of the -I directories,
        NORETURN_PATH and std/ that has it."""
        target = ipath if ipath.endswith(".noreturn") else ipath + ".noreturn"
        relative = ipath.startswith("./") or ipath.startswith("../")
        places = [here] if relative else self.path
        for d in places:
            candidate = os.path.join(d, target)
            if os.path.isfile(candidate):
                return candidate
        if relative:
            raise CompileError(line, f"cannot import {ipath}: no such file next to this one")
        def shown(d):  # inside the program's directory: relative; elsewhere: absolute
            rel = os.path.relpath(d, self.base)
            return d if rel.startswith("..") else rel
        raise CompileError(line, f"cannot import {ipath}: no {target} in {', '.join(map(shown, places))}")

    def load(self, path, chain, line, src=None):
        """Load a file and, first, everything it imports. chain: the files importing it."""
        real = os.path.realpath(path)
        if real in self.by_path:
            return self.by_path[real]
        label = os.path.relpath(real, self.base)
        if real in chain:
            cycle = [os.path.relpath(p, self.base) for p in chain[chain.index(real):]] + [label]
            raise CompileError(line, f"import cycle: {' -> '.join(cycle)}")
        if src is None:
            try:
                with open(real) as f:
                    src = f.read()
            except OSError:
                raise CompileError(line, f"cannot import {label}: no such file")
        toks = lex(src, label if chain else None)
        deps = []
        for ipath, pairs, iline in scan_imports(toks):
            deps.append((self.load(self.find(ipath, os.path.dirname(real), iline), chain + [real], iline), pairs, iline))
        module = self.add_module(toks, deps, chain, main=not chain)
        self.by_path[real] = module
        return module

    def add_module(self, toks, deps, chain, main):
        index = len(self.modules)
        names, imported = {}, []  # class name here -> program-wide name
        for dep, pairs, iline in deps:
            for name, alias in pairs:
                if name[0].isupper():
                    if name not in dep.classes:
                        raise CompileError(iline, f"{dep.label} has no class {name}")
                    names[alias] = dep.classes[name]
                    imported.append(alias)
                elif name not in dep.values:
                    raise CompileError(iline, f"{dep.label} has no top-level value {name}")
        parser = Parser(toks, self.arity, imported, self.param_names)
        stmts = parser.parse_program()
        self.arity = parser.arity  # method arities are program-wide
        self.param_names = parser.params
        own = [c for c in parser.classes if c not in BUILTIN_CLASSES and c not in imported]
        for c in own:  # the main file's classes keep their names; a module's get its index
            names[c] = c if main else f"{c}_m{index}"
            self.display[names[c]] = c
            self.classes.append(names[c])
        rename_classes(stmts, names)
        imports = [s for s in stmts if s.target[0] == "import"]
        for s, (dep, pairs, iline) in zip(imports, deps):
            s.target = ("import", dep.index, pairs)
        lets = let_targets([s for s in stmts if s.target[0] != "import"], [])
        for dep, pairs, iline in deps:
            for name, alias in pairs:
                if not name[0].isupper() and alias in lets:
                    raise CompileError(iline, f"{alias} is imported, so it cannot also be a let here")
        module = Module(index, toks[0].line.file if toks else None, stmts, names, set(let_targets(stmts, [])))
        self.modules.append(module)
        return module

    def compile(self, src, runtime, prelude="", path=None, lib_dirs=(), typed=False):
        self.base = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        # Where imports are looked for after the importing file's own directory.
        env = [d for d in os.environ.get("NORETURN_PATH", "").split(os.pathsep) if d]
        self.path = [os.path.abspath(d) for d in list(lib_dirs) + env] + [STD_DIR]
        self.modules = []   # in the order they run: the prelude, dependencies, the main file last
        self.by_path = {}
        self.display = {}   # program-wide class name -> the name it was written with
        self.exports = {}   # module index -> its top-level locals, as nr_exports<index>
        self.classes = list(BUILTIN_CLASSES)
        self.arity = dict(BUILTINS)
        self.param_names = set()
        self.entry = None
        self.created = set(BUILTIN_CLASSES)  # classes whose creation has been generated
        self.pending = {}  # class -> [(method name id, closure)] to register when it is created
        self.add_module(lex(prelude, "prelude.noreturn"), [], [], main=False)
        self.load(path or "main.noreturn", [], None, src)
        self.entry = len(self.modules) - 1
        import noreturn_types
        self.checker = noreturn_types.check(self.modules)
        if typed:
            import noreturn_typed
            return noreturn_typed.generate(self, runtime)
        # A static closure for each version of each method, named before any code is
        # generated, so a call can name the version it runs.
        self.method_globals = {}
        defined = {}
        for module in self.modules:
            for s in module.stmts:
                for msg in s.msgs if s.target[0] == "class" else []:
                    if msg.name == "define":
                        key = (s.target[1], msg.args[0].val)
                        defined[key] = defined.get(key, 0) + 1
                        for cls, _ in self.checker.method_instances.get(id(msg.args[1]), []):
                            name = self.new_name("nr_method")
                            self.method_globals[(id(msg.args[1]), cls)] = name
                            self.globals.append(f"static Value {name};")
        self.redefined = {name for (_, name), count in defined.items() if count > 1}
        # Classes whose format block the program replaced: append dispatches for them.
        ours = {id(m.args[0]) for s in self.modules[0].stmts for m in s.msgs if m.name == "format"}
        self.custom_formats = {c for c, block in self.checker.classes.formats if id(block) not in ours}
        for k, module in enumerate(self.modules):
            Frame(self, None, module.stmts, None, self.checker.scopes[k], module=k).generate()
        out = ["/* Generated by noreturnc. Requires GCC or Clang. */", runtime, ""]
        for name in self.classes:
            if name not in BUILTIN_CLASSES:
                out.append(f"static NrClass *nrc_{name};")
        names = ", ".join(c_string(n) for n in self.names) or '""'
        out.append(f"static const char *const nr_name_list[] = {{{names}}};")
        out.extend(self.globals)
        for fn, top, _ in self.functions:
            if not top:
                out.append(f"static void {fn}(Value *recv, Value *args, Env *env);")
        out.append("")
        for _, _, lines in self.functions:
            out.extend(lines)
            out.append("")
        out.append("int main(void) { nr_names = nr_name_list; nr_start(); nr_main(); return 0; }")
        return "\n".join(out) + "\n"


def main(argv):
    args, lib_dirs, out_path, run, typed = [], [], None, False, False
    rest = iter(argv[1:])
    for a in rest:
        if a == "-o":
            out_path = next(rest, None)
        elif a == "-I":
            lib_dirs.append(next(rest, ""))
        elif a.startswith("-I"):
            lib_dirs.append(a[2:])
        elif a == "--run":
            run = True
        elif a == "--typed":
            typed = True
        else:
            args.append(a)
    if len(args) != 1 or "" in lib_dirs:
        print("usage: noreturnc.py program.noreturn [-o program.c] [-I library-dir]... [--run] [--typed]",
              file=sys.stderr)
        return 2
    src_path = args[0]
    out_path = out_path or os.path.splitext(src_path)[0] + ".c"
    here = os.path.dirname(os.path.abspath(__file__))
    if typed:  # the new back end has a runtime of its own, without actors yet
        with open(os.path.join(here, "noreturn_typed_runtime.c")) as f:
            runtime = f.read()
    else:
        with open(os.path.join(here, "noreturn_runtime.c")) as f:
            runtime = f.read()
        # Actors are coroutines: minicoro is inlined ahead of the runtime, like the runtime itself.
        with open(os.path.join(here, "minicoro.h")) as f:
            runtime = ("#define MINICORO_IMPL\n"
                       + f.read() + "\n" + runtime)
    with open(os.path.join(here, "prelude.noreturn")) as f:
        prelude = f.read()
    with open(src_path) as f:
        src = f.read()
    comp = Compiler()
    try:
        c = comp.compile(src, runtime, prelude, src_path, lib_dirs, typed)
    except CompileError as e:
        where = (os.path.normpath(os.path.join(os.path.dirname(src_path), e.file))
                 if e.file and e.file != "prelude.noreturn" else (e.file or src_path))
        msg = str(e)
        for mangled, name in getattr(comp, "display", {}).items():
            if mangled != name:
                msg = re.sub(rf"\b{mangled}\b", name, msg)
        print(f"{where}: {msg}", file=sys.stderr)
        return 1
    with open(out_path, "w") as f:
        f.write(c)
    if run:
        exe = os.path.abspath(os.path.splitext(out_path)[0])  # a bare name would be looked up on PATH
        subprocess.run(["cc", "-O2", "-std=gnu11", "-Wall", "-o", exe, out_path, "-lm"], check=True)
        return subprocess.run([exe]).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
