#!/usr/bin/env python3
"""noreturnc: compiles noreturn source to C.

Usage:
    noreturnc.py program.noreturn [-o program.c] [-I library-dir]... [--run [argument...]]

Without -o, the C goes to build/, at the source's path from the working
directory: examples/sieve.noreturn becomes build/examples/sieve.c. --run
compiles the C and runs the program, with everything after --run as its
arguments.

See README.md and docs/spec.md for the language. In short:

    receiver message arg arg message arg      only the receiver is changed
    let name value message arg                 bind a local, then send it messages
    let Point Record field x Int field y Int   a class of records, with typed fields
    Point define move [ p dx Int | ... ]       a method: the receiver, then declared parameters
    Point format [ text p | text append p.x ]  how append writes a class's values
    let small Bool < n limit                   a comparison sets a Bool
    if small [ ... ]                           control flow is statements, with bodies [ ... ]:
                                               if ifElse unless loop stop for send receive
    let printer Address run 0 [ n |            a new actor, running the block once
        loop [ receive text sender; ... ]      it takes messages as it goes
    ]
    send printer "hello"                       queue a message (the sender goes along)
    receive reply                              wait for a message to this actor
    call prices item price                     send, and wait for the answer to this message only
    import "stdio" stdout                      the address of standard output
    parts split line " "                       Strings: split indexOf slice toLowerCase trim parse,
                                               methods in the prelude
    import "./lib/geometry" Point as Vec       ./ and ../: relative to this file
    import "math"                              a library: from -I dirs, NORETURN_PATH, std/

prelude.noreturn is compiled ahead of every program: the format blocks of
the built-in classes, and the String methods.

This file loads the program: lexing, parsing and modules. noreturn_types.py
checks it, and noreturn_emit.py compiles it to C, ahead of which goes
noreturn_runtime.c.

Modules: every file is loaded, checked and compiled into one C file. Each
file's top level is a C function of its own, run once, dependencies first; its
top-level values are copied into globals as it ends, and an import copies them
from there. A module's classes get program-wide names (Point_m1),
which error messages translate back.
"""
import os
import re
import subprocess
import sys

# noreturn_types imports this module; when run as a script, let it find this copy.
sys.modules.setdefault("noreturnc", sys.modules[__name__])

# Builtin messages and their arity.
BUILTINS = {
    ":=": 1,  # replace the value, keeping its class
    "+": 1, "-": 1, "*": 1, "/": 1, "%": 1,  # + - * /: Ints or Floats; %: Ints
    "<": 2, ">": 2, "<=": 2, ">=": 2, "==": 2, "!=": 2,  # set an unset Bool (an answer)
    "!": 0, "&&": 1, "||": 1,
    "push": 1, "pop": 0, "put": 2, "swap": 2,  # pop: drop the last element
    "concat": 1, "clear": 0,  # concat: push every element of an array of the same class
    "is": 2,  # answer is value Class
    "append": 1,  # text append value: by the value's class's format block
    # Formatting primitives: they write, and never dispatch. The prelude's format blocks use them.
    "appendFields": 1,
    "run": 2,  # address run value [ v | ... ]: a new actor running the block once, on a copy of value
    "do": 1,  # x do f a b: run the block f on x, with a and b; it takes the rest of the statement
}
# The primitives a class can be copied from, and the conversion between copies
# of each: cell fromInt player. Not built-in names: the prelude defines Byte's
# and Float's own fromInt, and Int's fromFloat, as methods, which come first.
PRIMITIVE_BASES = ("Int", "Float", "Byte", "Bool")
CONVERSIONS = {"fromInt": "Int", "fromFloat": "Float", "fromByte": "Byte", "fromBool": "Bool"}
# Control flow: statements, with the number of arguments each takes.
#   if found [ ... ]   ifElse ok [ ... ] [ ... ]   unless done [ ... ]   loop [ ... ]   stop
#   for n numbers [ ... ]   send address message   receive message   receive message sender
#   call address message answer: send, from an address of its own, and wait for its answer
#   match shape  Circle [ c | ... ]  Square [ s | ... ]  else [ ... ]
#   yield message   yield message answer: hand message to whoever steps the generator, and wait
CONTROL = {"if": 2, "ifElse": 3, "unless": 2, "loop": 1, "stop": 0, "for": 3,
                  "send": 2, "receive": 1, "call": 3, "match": 1, "yield": 1}
# Control flow names that are also messages, defined in the prelude: frame if ok [ pass | ... ]
CONTROL_MESSAGES = ("if", "ifElse", "unless", "for", "loop", "match")
# The statements the prelude writes those messages with: only it can use them.
PRIMITIVES = ("if", "ifElse", "unless", "loop", "stop", "for", "match")
# The arguments of each that are bodies: [ ... ], statements of this scope.
BODIES = {"if": (1,), "ifElse": (1, 2), "unless": (1,), "loop": (0,), "for": (2,)}
# The standard library: where an import is looked for last.
STD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "std")

# Built-in classes. Programs add their own with a capitalized let at the top level:
#   let IntArray Array of Int
#   let Point Object field x Int field y Int
BUILTIN_CLASSES = ["Object", "Nil", "Int", "Float", "Bool", "Byte", "Array", "Record", "String", "Address", "Block",
                   "Generator"]
LITERALS = ("true", "false", "nil")
# Comparisons: messages to an answer.
OPS = ("<", ">", "<=", ">=", "==", "!=")
# Operators: messages spelled with symbols, and the classes that have each built
# in. Any other class may define one as a method, with the operator's arity.
# := is not among them: it replaces a value of any class the same way.
NUMBERS = ("Int", "Float", "Byte")
OPERATOR_OWNERS = {"+": NUMBERS, "-": NUMBERS, "*": NUMBERS, "/": NUMBERS, "%": ("Int", "Byte"),
                   "!": ("Bool",), "&&": ("Bool",), "||": ("Bool",),
                   **{op: ("Bool",) for op in OPS}}
OPERATORS = tuple(OPERATOR_OWNERS)
# Messages only a class statement understands (besides define).
CLASS_MESSAGES = ("of", "field", "format", "param")
# The hidden parameter of a block that destructures its receiver; another
# destructured parameter's is argument1__, argument2__ and so on. No program
# may give a local a name ending in __.
DESTRUCTURED = "receiver__"


def is_hidden(name):
    """Whether name is a destructured parameter's hidden name."""
    return isinstance(name, str) and name.endswith("__")

RESERVED = {"let", "define", "length", "import", "as", "declare", "frame", *CONTROL} | set(LITERALS)


class Loc(int):
    """A line number that knows its file, for errors in imported modules."""
    def __new__(cls, n, file=None):
        loc = int.__new__(cls, n)
        loc.file = file
        return loc


class CompileError(Exception):
    def __init__(self, line, msg):
        self.file = getattr(line, "file", None)  # None: the file being compiled
        self.line = line
        self.msg = msg
        # Where the classes that failed came from: a method checked for what its
        # call gave it says so, innermost first: (what it says, the call's line).
        self.chain = []
        super().__init__(f"line {line}: {msg}")

    def __str__(self):
        return f"line {self.line}: {self.full()}"

    def full(self):
        """The message, with the calls that led to it."""
        return self.msg + "".join(f"\n  {step}" for step, _ in self.chain)


# ---------------------------------------------------------------- lexer

class Tok:
    def __init__(self, kind, val, line, col, first, indent):
        self.kind, self.val = kind, val
        self.line, self.col = line, col
        self.first = first    # first token on its line
        self.indent = indent  # column of the first token on its line


ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class Index:
    """A path's [index]: arg is an Arg, an Int literal, a name or a path; text
    is how it was written, brackets included."""
    def __init__(self, arg, text):
        self.arg, self.text = arg, text

    def __str__(self):
        return self.text


def lex_path(line, i, ln):
    """A name, or a path: a name followed by .field and [index] steps, at
    line[i]. Returns (kind, val, the end)."""
    m = NAME_RE.match(line, i)
    root, j, segs = m.group(), m.end(), []
    while j < len(line):
        if line[j] == "." and j + 1 < len(line) and line[j + 1].isdigit():
            digits = re.match(r"\d+", line[j + 1:]).group()
            raise CompileError(ln, f"an index goes in brackets: {line[i:j]}[{digits}], not {line[i:j]}.{digits}")
        if line[j] == "." and NAME_RE.match(line, j + 1):
            m = NAME_RE.match(line, j + 1)
            segs.append(m.group())
            j = m.end()
        elif line[j] == "[":
            k = j + 1
            while k < len(line) and line[k] == " ":
                k += 1
            if k < len(line) and line[k].isdigit():
                digits = re.match(r"\d+", line[k:]).group()
                arg, k = Arg("int", int(digits), ln, k), k + len(digits)
            elif k < len(line) and (line[k].isalpha() or line[k] == "_"):
                kind, val, end = lex_path(line, k, ln)
                arg, k = Arg(kind, val, ln, k), end
            else:
                raise CompileError(ln, "an index is a number, a name or a path: cells[3], cells[index]")
            while k < len(line) and line[k] == " ":
                k += 1
            if k >= len(line) or line[k] != "]":
                raise CompileError(ln, f"expected ] after the index in {line[i:k]}")
            segs.append(Index(arg, line[j:k + 1]))
            j = k + 1
        else:
            break
    return ("path", (root, segs), j) if segs else ("name", root, j)


def lex(src, file=None):
    toks = []
    lines = src.split("\n")
    li = 0
    while li < len(lines):
        line = lines[li]
        li += 1
        ln = Loc(li, file)
        n = len(line)
        # A line is indented with tabs only; its first token's column is the
        # number of tabs. Spaces after the first token only align things.
        tabs = len(line) - len(line.lstrip("\t"))
        i = tabs
        indent = None
        while i < n:
            c = line[i]
            if c in " \t":
                i += 1
                continue
            if c == "#":
                break
            first = indent is None
            if first:
                if i > tabs:
                    raise CompileError(ln, "indent with tabs, not spaces")
                indent = tabs
            col = indent if first else i
            two = line[i:i + 2]
            if two in OPS or two in (":=", "&&", "||"):
                kind, val = "op", two
                i += 2
            elif c in OPS:
                kind, val = "op", c
                i += 1
            elif c in "[]{};|,:":  # , and : only in array and record literals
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
            elif c == "`":
                # C text, a statement of its own: raw, and it may run over several
                # lines. Tokens may follow the closing ` on its line.
                parts, j = [], i + 1
                while line.find("`", j) < 0:
                    parts.append(line[j:])
                    if li >= len(lines):
                        raise CompileError(ln, "unterminated C text: no closing `")
                    line, j = lines[li], 0
                    li += 1
                end = line.find("`", j)
                parts.append(line[j:end])
                kind, val = "ctext", "\n".join(parts)
                i, n = end + 1, len(line)
            elif c.isdigit() or (c == "-" and i + 1 < n and line[i + 1].isdigit()):
                hexa = re.match(r"-?0[xX]([0-9a-fA-F]+)?(\w*)", line[i:])
                if hexa:  # 0xFF, -0x10
                    text = hexa.group()
                    if not hexa.group(1) or hexa.group(2):
                        raise CompileError(ln, f"{text} is not a hexadecimal number: 0x, then the digits 0-9 and a-f")
                    kind, val = "int", int(text, 16)
                else:
                    m = re.match(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", line[i:])
                    text = m.group()
                    if m.group(1) or m.group(2):
                        kind, val = "float", float(text)
                        if val in (float("inf"), float("-inf")):
                            raise CompileError(ln, f"{text} is too large for a Float")
                    else:
                        kind, val = "int", int(text)
                if kind == "int" and not -2 ** 63 <= val < 2 ** 63:
                    raise CompileError(ln, f"{text} does not fit an Int, -2^63 to 2^63 - 1")
                i += len(text)
            elif c in "+-*/%!":  # after numbers: -1 is a number, - 1 is a message
                kind, val = "op", c
                i += 1
            elif c.isalpha() or c == "_":
                kind, val, i = lex_path(line, i, ln)
            else:
                raise CompileError(ln, f"unexpected character {c!r}")
            toks.append(Tok(kind, val, ln, col, first, indent))
    toks.append(Tok("eof", None, Loc(len(lines) + 1, file), 0, True, 0))
    return toks


# ---------------------------------------------------------------- AST

class Stmt:
    def __init__(self, target, let, msgs, line, words=None, col=None):
        self.target = target  # ("var", name) | ("path", root, segs) | ("control",) | ("class", name)
        self.let = let        # (name, Arg) or None
        self.msgs = msgs
        self.line = line
        self.col = col        # where its first token starts, for the language server
        self.let_col = None   # where a let's name starts
        self.import_positions = []  # per imported pair: the (line, col) of its name and of its alias
        # A value's chain, before it is split into messages: how many arguments
        # each message takes depends on the receiver's class, which the checker
        # knows. Until then msgs is one Msg named None holding the words.
        self.words = words


class Msg:
    def __init__(self, name, args, line, col=None):
        self.name, self.args, self.line, self.col = name, args, line, col


class Arg:
    # kind: int str name path block symbol array record
    #   array: val = [Arg, ...], the elements: [1, x, {y: 2}]
    #   record: val = [(field name, Arg, (line, col) of the name), ...]: {x: 1, y: z}
    #   path:  val = (root, [segment, ...]); a segment is a name, or an Index
    #   block: val = (params or None, [Stmt]); param_classes: a class name or
    #          None per parameter, as declared: [ p dx Int dy Int | ... ]
    #          param_positions: the (line, col) of each parameter's name, and
    #          class_positions of its class, or None
    def __init__(self, kind, val, line, col=None):
        self.kind, self.val, self.line, self.col = kind, val, line, col
        self.param_classes = None
        self.destructures = {}  # a block's: each destructured parameter's hidden name, and its names or "*"
        self.destructure_names = []  # (name, (line, col)) of each name destructured by name
        self.param_positions = self.class_positions = None


# ---------------------------------------------------------------- parser

def read_import(toks, k):
    """import "path" Name other as alias ...: at toks[k]. Returns the path, the
    (name, alias) pairs, the line, where the next statement starts, and per
    pair where its name and its alias are."""
    t = toks[k]
    if not t.first or t.col != 0:
        raise CompileError(t.line, "import goes at the top level, at the start of a line")
    p = toks[k + 1]
    if p.kind != "str" or not Parser.continues(p, 0):
        raise CompileError(t.line, 'expected: import "path" Name other as alias ...')
    j, pairs, positions = k + 2, [], []
    while Parser.continues(toks[j], 0):
        n = toks[j]
        if n.kind != "name" or n.val in RESERVED:
            raise CompileError(n.line, f"expected a name to import, got {n.val!r}")
        alias, alias_tok, j = n.val, n, j + 1
        if toks[j].kind == "name" and toks[j].val == "as" and Parser.continues(toks[j], 0):
            a = toks[j + 1]
            if not Parser.continues(a, 0) or a.kind != "name" or a.val in RESERVED:
                raise CompileError(n.line, f"expected: {n.val} as name")
            if a.val[0].isupper() != n.val[0].isupper():
                raise CompileError(n.line, f"{n.val} as {a.val}: a class is renamed to a capitalized name, "
                                           "a value to a lowercase one")
            alias, alias_tok, j = a.val, a, j + 2
        if alias in BUILTIN_CLASSES:
            raise CompileError(n.line, f"{alias} is a built-in class; import it as another name")
        if alias in (b for _, b in pairs):
            raise CompileError(n.line, f"{alias} is imported twice")
        pairs.append((n.val, alias))
        positions.append(((n.line, n.col), (alias_tok.line, alias_tok.col)))
    return p.val, pairs, t.line, j, positions


def scan_imports(toks):
    """Every import statement in a file: [(path, pairs, line)]."""
    found, k = [], 0
    while k < len(toks):
        if toks[k].kind == "name" and toks[k].val == "import":
            path, pairs, line, k, _ = read_import(toks, k)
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
    def __init__(self, toks, imported_classes=(), params=(), trusted=False, primitive=False):
        self.toks = toks
        self.pos = 0
        self.trusted = trusted  # the prelude or std/: C text allowed
        self.primitive = primitive  # the prelude: the control flow statements allowed
        self.declarations = []  # `declare` C text, for file scope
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
        # as a class. Program-wide: the prelude's Item is known everywhere.
        self.params = set(params)
        for k, t in enumerate(toks):
            if t.kind == "name" and t.val == "param" and toks[k + 1].kind == "name":
                self.params.add(toks[k + 1].val)
        self.check_defines()

    def peek(self):
        return self.toks[self.pos]

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def check_defines(self):
        """First pass: check each define's name and parameters."""
        toks = self.toks
        for k, t in enumerate(toks):
            if not (t.kind == "name" and t.val == "define"):
                continue
            name, bracket = toks[k + 1], toks[k + 2]
            operator = name.kind == "op" and name.val in OPERATORS
            if name.kind == "op" and name.val == ":=":
                raise CompileError(t.line, "':=' is reserved: it replaces a value of any class")
            if not (name.kind == "name" or operator) or bracket.kind != "[":
                raise CompileError(t.line, "expected: Class define name [ receiver params | ... ]")
            params, j = [], k + 3
            while toks[j].kind == "name":
                if not toks[j].val[0].isupper():  # a capitalized name is the class of the one before
                    params.append(toks[j].val)
                j += 1
            if toks[j].kind != "|" or not params:
                raise CompileError(t.line, "a method block needs parameters, starting with the receiver: [ items a b | ... ]")
            if (name.val in RESERVED and name.val not in CONTROL_MESSAGES) or name.val in CLASS_MESSAGES:
                raise CompileError(t.line, f"'{name.val}' is reserved")
            n = len(params) - 1
            if operator:
                want = BUILTINS[name.val]
                if n != want:
                    raise CompileError(t.line, f"'{name.val}' takes {want} argument{'' if want == 1 else 's'}")
                continue
            if name.val in BUILTINS:
                raise CompileError(t.line, f"'{name.val}' is a builtin message")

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
                path, pairs, line, self.pos, positions = read_import(self.toks, self.pos)
                stmts.append(Stmt(("import", path, pairs), None, [], line, col=t.col))
                stmts[-1].import_positions = positions
                continue
            if t.kind == "name" and t.val == "declare":
                self.parse_declare()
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
        if t.kind != "name" or t.val in RESERVED or t.val[0].isupper() or is_hidden(t.val):
            raise CompileError(t.line, f"{t.val!r} cannot be a local name")
        return t.val

    def parse_stmt(self):
        start = self.next()
        base = start.indent
        let = let_col = None
        if start.kind == "ctext":
            return self.parse_c(start, base)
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
                let_col = nt.col
                let = (nt.val, self.class_arg(self.parse_arg(base, "let"), start.line))
                target = ("class", nt.val)
            else:
                let_col = nt.col
                name = self.local_name(self.next())
                let = (name, self.parse_arg(base, "let"))
                target = ("var", name)
        elif start.val in CONTROL:
            return self.parse_control(start, base)
        elif start.val[0].isupper():
            if start.val not in self.classes:
                raise CompileError(start.line, f"unknown class {start.val}")
            target = ("class", start.val)
        elif start.val in ("import", "declare"):
            raise CompileError(start.line, f"{start.val} goes at the top level, at the start of a line")
        elif start.val in RESERVED and start.val != "frame":
            raise CompileError(start.line, f"'{start.val}' cannot be a receiver")
        else:
            target = ("var", start.val)

        if target[0] == "class" and self.depth:
            raise CompileError(start.line, "classes are created and changed only at the top level")
        msgs = []
        while target[0] == "class" and self.continues(self.peek(), base):
            t = self.next()
            if t.kind in ("int", "float") and t.val < 0:
                raise CompileError(t.line, f"expected a message, got the number {t.val}; "
                                           f"to subtract, write - {-t.val}")
            if t.kind not in ("name", "op"):
                raise CompileError(t.line, f"expected a message, got {t.val!r}")
            if target[0] == "class":
                if t.val == "of":  # of Int, of String Int: as many classes as follow
                    args = [self.class_arg(self.parse_arg(base, "of"), t.line)]
                    while (self.continues(self.peek(), base) and self.peek().kind == "name"
                           and self.peek().val[0].isupper()):
                        args.append(self.class_arg(self.parse_arg(base, "of"), t.line))
                    msgs.append(Msg("of", args, t.line, t.col))
                    continue
                if t.val == "param":
                    name = self.next()
                    if not self.continues(name, base) or name.kind != "name" or not name.val[0].isupper():
                        raise CompileError(t.line, "expected: param Name, a capitalized name")
                    msgs.append(Msg("param", [Arg("symbol", name.val, name.line, name.col)], t.line, t.col))
                    continue
                if t.val == "field":
                    name = self.next()
                    if not self.continues(name, base) or name.kind != "name":
                        raise CompileError(t.line, "expected: field name Class")
                    self.local_name(name)
                    args = [Arg("symbol", name.val, name.line, name.col),
                            self.class_arg(self.parse_arg(base, "field"), t.line, param=True)]
                    # A number, a Bool or nil after the class: the prototype's value. A
                    # class, for a closed Object: the prototype holds that class's.
                    d = self.peek()
                    if self.continues(d, base) and (d.kind in ("int", "float") or d.val in LITERALS):
                        args.append(self.parse_arg(base, "field"))
                    elif self.continues(d, base) and d.kind == "name" and d.val[0].isupper():
                        args.append(self.class_arg(self.parse_arg(base, "field"), t.line))
                    msgs.append(Msg("field", args, t.line, t.col))
                    continue
                if t.val == "format":
                    msgs.append(Msg("format", [self.parse_arg(base, "format")], t.line, t.col))
                    continue
                if t.val != "define":
                    raise CompileError(t.line, f"a class only understands define, of, field, param and format, "
                                               f"not '{t.val}'")
                sym = self.next()
                if sym.kind == "op" and sym.val in OPERATORS:
                    if target[1] in OPERATOR_OWNERS[sym.val]:
                        raise CompileError(t.line, f"{target[1]} define {sym.val}: {target[1]} has its own {sym.val}")
                elif sym.kind != "name":
                    raise CompileError(t.line, "expected: define name [ ... ]")
                msgs.append(Msg("define", [Arg("symbol", sym.val, sym.line, sym.col), self.parse_arg(base, "define")],
                                t.line, t.col))
        if target[0] != "class":
            # Messages and their arguments, as words: the checker splits them.
            words = []
            while self.continues(self.peek(), base):
                t = self.peek()
                if t.kind == "op":
                    self.next()
                    words.append(Arg("op", t.val, t.line, t.col))
                else:
                    words.append(self.parse_arg(base, "a message"))
            if words:
                msgs = [Msg(None, words, words[0].line)]
            if not words and not let:
                raise CompileError(start.line, f"'{start.val}' is sent no message")
            stmt = Stmt(target, let, msgs, start.line, words, start.col)
        else:
            if not msgs and not let:
                raise CompileError(start.line, f"'{start.val}' is sent no message")
            stmt = Stmt(target, let, msgs, start.line, col=start.col)
        stmt.let_col = let_col
        return stmt

    def parse_control(self, start, base):
        """A control flow statement: if, ifElse, unless, loop, stop, for, send, receive."""
        name = start.val
        if name in PRIMITIVES and not self.primitive:
            form = {"stop": "frame while [ more pass | ... ] [ pass | ... ], whose first block decides",
                    "match": "frame match value  Int [ pass number | ... ]",
                    "for": "frame forRange range [ pass index | ... ], or frame fold items [ pass element | ... ]"
                    }.get(name, f"frame {name} ... [ pass | ... ]")
            raise CompileError(start.line, f"{name}: a message, as in: {form}")
        if name == "match":
            return self.parse_match(start, base)
        args = [self.parse_arg(base, name) for _ in range(CONTROL[name])]
        if name in ("receive", "yield") and self.continues(self.peek(), base):  # receive message sender
            args.append(self.parse_arg(base, name))
        if name in ("for", "receive") and any(a.kind != "name" for a in args[:2 if name == "receive" else 1]):
            raise CompileError(start.line, f"expected: {name} name ..." if name == "for"
                               else "expected: receive message, or receive message sender")
        if name in ("for", "receive"):
            for a in args[:2 if name == "receive" else 1]:
                self.local_name(Tok("name", a.val, start.line, 0, False, 0))
        if name == "call":
            if args[2].kind != "name":
                raise CompileError(start.line, "expected: call address message answer")
            self.local_name(Tok("name", args[2].val, start.line, 0, False, 0))
        if name == "yield" and len(args) > 1:
            if args[1].kind != "name":
                raise CompileError(start.line, "expected: yield message, or yield message answer")
            self.local_name(Tok("name", args[1].val, start.line, 0, False, 0))
        for k in BODIES.get(name, ()):
            if args[k].kind != "block" or args[k].val[0] is not None:
                raise CompileError(start.line, f"{name}: expected a body [ ... ]")
        if self.continues(self.peek(), base):
            raise CompileError(start.line, f"{name}: one statement at a time; start the next on a new line or after ;")
        return Stmt(("control",), None, [Msg(name, args, start.line, start.col)], start.line, col=start.col)

    def parse_match(self, start, base):
        """match value, then cases: a class and a body taking the value as that
        class, or else and a body. Its args: the value, then per case the class
        (a name, or the symbol else), the variable (a symbol, None without one)
        and the body, a block without parameters."""
        args = [self.parse_arg(base, "match")]
        while self.continues(self.peek(), base):
            t = self.next()
            if t.kind == "name" and t.val == "else":
                case = Arg("symbol", "else", t.line, t.col)
            elif t.kind == "name" and t.val[0].isupper():
                case = self.class_arg(Arg("name", t.val, t.line, t.col), t.line)
            else:
                raise CompileError(t.line, f"match: expected a class or else, got {t.val!r}")
            body = self.parse_arg(base, "match")
            if body.kind != "block":
                raise CompileError(t.line, f"match: expected a body [ ... ] after {t.val}")
            params, stmts = body.val
            if params and (len(params) > 1 or body.param_classes[0]):
                raise CompileError(t.line, f"match: a case takes one parameter, without a class: "
                                           f"{t.val} [ x | ... ]")
            if params and case.kind == "symbol":
                raise CompileError(t.line, "match: else takes no parameter")
            var = Arg("symbol", params[0] if params else None, t.line)
            if params:
                var.line, var.col = body.param_positions[0]
            args += [case, var, Arg("block", (None, stmts), body.line, body.col)]
        if len(args) == 1:
            raise CompileError(start.line, "match: expected cases, as in: match v  Int [ n | ... ]  else [ ... ]")
        return Stmt(("control",), None, [Msg("match", args, start.line, start.col)], start.line, col=start.col)

    def parse_c(self, text, base):
        """`C text`: C, written in place. $name stands for a variable."""
        if not self.trusted:
            raise CompileError(text.line, "C text is only allowed in the prelude and std/")
        if self.continues(self.peek(), base):
            raise CompileError(text.line, "C text: one statement at a time; start the next on a new line or after ;")
        return Stmt(("control",), None, [Msg("c", [Arg("ctext", text.val, text.line, text.col)], text.line, text.col)],
                    text.line, col=text.col)

    def parse_declare(self):
        """declare `C text`: C at file scope, ahead of every function the program
        compiles to: includes, types and functions for the library's C text."""
        start = self.next()
        text = self.next()
        if text.kind != "ctext" or not self.continues(text, 0):
            raise CompileError(start.line, "expected: declare `C text`")
        if not self.trusted:
            raise CompileError(start.line, "C text is only allowed in the prelude and std/")
        if self.continues(self.peek(), 0):
            raise CompileError(start.line, "declare takes one C text; start the next statement on a new line")
        self.declarations.append(text.val)

    def parse_destructure(self):
        """{ a b } or { * }, in a block's parameter slot: that parameter's
        variables or fields the block uses by name. Returns the names, or "*"
        for all."""
        start = self.next()
        names, self.destructure_positions = [], []
        while self.peek().kind == "name":
            name = self.next()
            names.append(self.local_name(name))
            self.destructure_positions.append((name.line, name.col))
        if not names and self.peek().kind == "op" and self.peek().val == "*":
            self.next()
            names = "*"
        if self.peek().kind != "}":
            raise CompileError(start.line, "expected { names } or { * } for a block's parameter")
        self.next()
        if not names:
            raise CompileError(start.line, "{ } names nothing; name the variables, or { * } for all")
        if names != "*" and len(set(names)) != len(names):
            raise CompileError(start.line, "a name destructured twice")
        return names

    def starts_record(self, k):
        """Whether the token at k, a {, opens a record literal: a name and a :
        follow it. A block's { a b } has no :."""
        return (self.toks[k].kind == "{" and self.toks[k + 1].kind == "name"
                and self.toks[k + 2].kind == ":")

    def starts_array(self):
        """Whether the tokens after a [ are an array literal's: a value, then
        a comma or the closing ]. A block's first statement can't be a lone value."""
        first, after = self.toks[self.pos], self.toks[self.pos + 1]
        if first.kind in ("int", "float", "str", "["):
            return True
        if first.kind == "{":
            return self.starts_record(self.pos)
        if first.kind in ("name", "path") and after.kind in (",", "]"):
            return not (first.kind == "name" and first.val in CONTROL)
        return False

    def parse_literal_value(self):
        """An element of an array literal or a field's value in a record
        literal: a number, a String, a name, a path, or a literal. Literals
        run over as many lines as they need."""
        t = self.next()
        if t.kind in ("int", "float", "str", "name", "path"):
            if t.kind == "name" and t.val[0].isupper():
                raise CompileError(t.line, f"{t.val}: a class is not a value in a literal")
            return Arg(t.kind, t.val, t.line, t.col)
        if t.kind == "[" and self.starts_array():
            return self.parse_array(t)
        if t.kind == "{" and self.starts_record(self.pos - 1):
            return self.parse_record(t)
        raise CompileError(t.line, f"expected a value in the literal: a number, a String, a name, a path, "
                                   f"[ ... ] or {{ ... }}, got {t.val!r}")

    def parse_array(self, start):
        """[a, b, c], after its [. A comma may follow the last element."""
        elements = []
        while True:
            if self.peek().kind == "]":
                self.next()
                break
            elements.append(self.parse_literal_value())
            if self.peek().kind == ",":
                self.next()
            elif self.peek().kind != "]":
                raise CompileError(self.peek().line, "expected , or ] in the array literal")
        return Arg("array", elements, start.line, start.col)

    def parse_record(self, start):
        """{x: 1, y: 2}, after its {. A comma may follow the last field."""
        fields = []
        while True:
            if self.peek().kind == "}":
                self.next()
                break
            name = self.next()
            if name.kind != "name" or self.peek().kind != ":":
                raise CompileError(name.line, "expected field: value in the record literal")
            self.next()
            if any(field == name.val for field, _, _ in fields):
                raise CompileError(name.line, f"{{{name.val}: ...}}: the field is given twice")
            fields.append((name.val, self.parse_literal_value(), (name.line, name.col)))
            if self.peek().kind == ",":
                self.next()
            elif self.peek().kind != "}":
                raise CompileError(self.peek().line, "expected , or } in the record literal")
        return Arg("record", fields, start.line, start.col)

    def parse_arg(self, base, msg_name):
        t = self.peek()
        if not self.continues(t, base):
            raise CompileError(self.toks[self.pos - 1].line, f"missing argument for '{msg_name}'")
        self.next()
        if t.kind in ("int", "float", "str", "name", "path"):
            return Arg(t.kind, t.val, t.line, t.col)
        if t.kind == "{" and self.starts_record(self.pos - 1):
            return self.parse_record(t)
        if t.kind == "[" and self.starts_array():
            return self.parse_array(t)
        if t.kind == "{" and self.peek().kind == "}":
            raise CompileError(t.line, "{}: an empty value is its class's prototype: write the class, as in "
                                       "point := Point")
        if t.kind == "[":
            # Parameters, each optionally followed by its class: [ p dx Int dy Int | ... ]
            save, params, classes, class_positions = self.pos, [], [], []
            destructures, destructure_names = {}, []
            while self.peek().kind in ("name", "{"):
                if self.peek().kind == "{":
                    # { a b }: the parameter in this slot, its names used directly.
                    hidden = DESTRUCTURED if not params else f"argument{len(params)}__"
                    destructures[hidden] = self.parse_destructure()
                    if destructures[hidden] != "*":
                        destructure_names += zip(destructures[hidden], self.destructure_positions)
                    params.append(Tok("name", hidden, t.line, t.col, False, None))
                    classes.append(None)
                    class_positions.append(None)
                    continue
                p = self.next()
                if not p.val[0].isupper():
                    params.append(p)
                    classes.append(None)
                    class_positions.append(None)
                elif params and classes[-1] is None:
                    classes[-1] = self.class_arg(Arg("name", p.val, p.line), p.line, param=True).val
                    class_positions[-1] = (p.line, p.col)
                else:
                    break  # not a parameter list
            # A hidden parameter is nowhere in the text.
            param_positions = [(p.line, None if is_hidden(p.val) else p.col) for p in params]
            if destructures and self.peek().kind != "|":
                raise CompileError(t.line, "expected | after the block's parameters: [ { a b } x | ... ]")
            if self.peek().kind == "|" and params:
                self.next()
                params = [p.val if is_hidden(p.val) else self.local_name(p) for p in params]
                named = [name for name, _ in destructure_names]
                for name in named:
                    if name in params:
                        raise CompileError(t.line, f"'{name}' is both destructured and a parameter")
                if len(set(named)) != len(named):
                    raise CompileError(t.line, "a name destructured from two parameters")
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
                    block = Arg("block", (params, stmts), t.line, t.col)
                    block.param_classes = classes
                    block.destructures = destructures          # hidden name: its names, or "*"
                    block.destructure_names = destructure_names  # (name, (line, col)) of each named one
                    if params is not None:
                        block.param_positions, block.class_positions = param_positions, class_positions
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
            if s.target == ("control",) and m.name in ("receive", "for"):
                acc.extend(a.val for a in m.args[:2 if m.name == "receive" else 1])
            if s.target == ("control",) and m.name == "call":
                acc.append(m.args[2].val)
            if s.target == ("control",) and m.name == "yield" and len(m.args) > 1:
                acc.append(m.args[1].val)
            if s.target == ("control",) and m.name == "match":
                acc.extend(a.val for a in m.args[2::3] if a.val)
        for a in args:
            if a.kind == "block" and a.val[0] is None:
                let_targets(a.val[1], acc)
    return acc


class Module:
    """One file: its statements, and what other files can import from it."""
    def __init__(self, index, label, stmts, classes, values, declarations=()):
        self.index = index
        self.declarations = list(declarations)  # C text for file scope
        self.label = label      # its path, for error messages
        self.stmts = stmts
        self.classes = classes  # class name in this file -> program-wide name
        self.values = values    # top-level locals


class Compiler:
    """Loads the program and its modules, checks it, and hands it to the back end."""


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
        trusted = os.path.dirname(real) == os.path.realpath(STD_DIR)
        module = self.add_module(toks, deps, chain, main=not chain, trusted=trusted)
        self.by_path[real] = module
        return module

    def add_module(self, toks, deps, chain, main, trusted=False):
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
        parser = Parser(toks, imported + self.everywhere, self.param_names, trusted, primitive=not self.modules)
        stmts = parser.parse_program()
        self.param_names = parser.params
        own = [c for c in parser.classes if c not in BUILTIN_CLASSES and c not in imported
               and c not in self.everywhere]
        for c in own:  # the main file's and the prelude's classes keep their names; a module's get its index
            names[c] = c if main or index == 0 else f"{c}_m{index}"
            self.display[names[c]] = c
            self.classes.append(names[c])
        if index == 0:
            self.everywhere = own
        rename_classes(stmts, names)
        imports = [s for s in stmts if s.target[0] == "import"]
        for s, (dep, pairs, iline) in zip(imports, deps):
            s.target = ("import", dep.index, pairs)
        lets = let_targets([s for s in stmts if s.target[0] != "import"], [])
        for dep, pairs, iline in deps:
            for name, alias in pairs:
                if not name[0].isupper() and alias in lets:
                    raise CompileError(iline, f"{alias} is imported, so it cannot also be a let here")
        module = Module(index, toks[0].line.file if toks else None, stmts, names, set(let_targets(stmts, [])),
                        parser.declarations)
        self.modules.append(module)
        return module

    def close_objects(self):
        """`let X Object of A B C`: X names the class of Objects that hold only
        an A, a B or a C. Two lists with the same classes are one class,
        whatever their order or names: each becomes a canonical class, its
        members sorted by program-wide name, with nested lists flattened and
        repeats dropped; a list holding Object is Object. Every name for it is
        replaced by the canonical one."""
        canon = {}  # program-wide name -> canonical class
        self.closed = {}  # canonical class -> its members, sorted
        for module in self.modules:
            for s in module.stmts:
                if not (s.target[0] == "class" and s.let and s.let[1].val == "Object"):
                    continue
                of = [m for m in s.msgs if m.name == "of"]
                if not of:
                    raise CompileError(s.line, f"Object can only be copied with of: let {self.display.get(s.target[1], s.target[1])} Object of A B ...")
                if len(s.msgs) != 1:
                    raise CompileError(s.line, "a closed Object takes only of: no fields, methods or format")
                members = set()
                for a in of[0].args:
                    c = canon.get(a.val, a.val)
                    members |= set(self.closed.get(c, (c,)))
                name = "Object" if "Object" in members else "Object_of__" + "__".join(sorted(members))
                if name != "Object":
                    self.closed[name] = tuple(sorted(members))
                    self.display[name] = "Object of " + " ".join(self.display.get(c, c) for c in self.closed[name])
                canon[s.target[1]] = name
        if canon:
            for module in self.modules:
                rename_classes(module.stmts, canon)

    def compile(self, src, runtime, prelude="", path=None, lib_dirs=()):
        self.load_program(src, prelude, path, lib_dirs)
        import noreturn_types
        import noreturn_emit
        self.checker = noreturn_types.check(self.modules, self.closed)
        return noreturn_emit.generate(self, runtime)

    def load_program(self, src, prelude="", path=None, lib_dirs=()):
        """Lex, parse and load the program and every module it imports, unchecked."""
        self.base = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        # Where imports are looked for after the importing file's own directory.
        env = [d for d in os.environ.get("NORETURN_PATH", "").split(os.pathsep) if d]
        self.path = [os.path.abspath(d) for d in list(lib_dirs) + env] + [STD_DIR]
        self.modules = []   # in the order they run: the prelude, dependencies, the main file last
        self.by_path = {}
        self.display = {}   # program-wide class name -> the name it was written with
        self.classes = list(BUILTIN_CLASSES)
        self.everywhere = []  # the prelude's classes: known in every file by their own names
        self.param_names = set()
        self.add_module(lex(prelude, "prelude.noreturn"), [], [], main=False, trusted=True)
        self.load(path or "main.noreturn", [], None, src)
        self.close_objects()


def main(argv):
    args, lib_dirs, out_path, run, program_args = [], [], None, False, []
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
            program_args = list(rest)  # the program's own arguments
        else:
            args.append(a)
    if len(args) != 1 or "" in lib_dirs:
        print("usage: noreturnc.py program.noreturn [-o program.c] [-I library-dir]... [--run [argument...]]",
              file=sys.stderr)
        return 2
    src_path = args[0]
    if not out_path:
        rel = os.path.relpath(src_path)
        if rel.startswith(os.pardir + os.sep):  # outside the working directory: keep only the name
            rel = os.path.basename(src_path)
        out_path = os.path.join("build", os.path.splitext(rel)[0] + ".c")
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "noreturn_runtime.c")) as f:
        runtime = f.read()
    with open(os.path.join(here, "prelude.noreturn")) as f:
        prelude = f.read()
    with open(src_path) as f:
        src = f.read()
    comp = Compiler()
    try:
        c = comp.compile(src, runtime, prelude, src_path, lib_dirs)
    except CompileError as e:
        where = (os.path.normpath(os.path.join(os.path.dirname(src_path), e.file))
                 if e.file and e.file != "prelude.noreturn" else (e.file or src_path))
        msg = str(e)
        for mangled, name in getattr(comp, "display", {}).items():
            if mangled != name:
                msg = re.sub(rf"\b{mangled}\b", name, msg)
        print(f"{where}: {msg}", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w") as f:
        f.write(c)
    if run:
        exe = os.path.abspath(os.path.splitext(out_path)[0])  # a bare name would be looked up on PATH
        subprocess.run(["cc", "-O2", "-std=gnu11", "-Wall", "-fwrapv", "-pthread", "-o", exe, out_path, "-lm"], check=True)
        return subprocess.run([exe] + program_args).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
