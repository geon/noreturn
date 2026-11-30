#!/usr/bin/env python3
"""noreturnc: compiles noreturn source to C.

Usage:
    noreturnc.py program.noreturn [-o program.c] [--run]

The language
------------
    receiver message arg1 arg2 ...  sends messages; each one mutates the receiver
    receiver                        indented lines continue the chain to the
        message arg                 same receiver
        message arg

  * Nothing returns a value. Results are produced by mutating a receiver.
  * Arguments are immutable: they are literals, names or [ blocks ]. A callee
    gets a copy (copy-on-write, so copying is cheap).
  * Messages chain implicitly. The parser knows every message's arity.
  * `let` and `run` are messages to the current frame:
        let name value   binds (or rebinds) a local to a copy of value
        run block        runs a block in this frame, then continues
  * Control flow has no syntax. `Bool select a b` makes the Bool become a or b;
    `run` then executes the chosen block. A `run` as the last statement of a
    block is a jump (tail call), so self-running blocks are loops.
  * `method Type name params...` defines a method; its indented body may
    mutate only `self` and its own locals.

Compilation
-----------
Each method becomes one C function. Blocks become labels inside it, and
`run` is a computed goto (a GCC/Clang extension) with a small per-frame
stack of return addresses: the frame is literally a machine whose state
includes "where to continue".
"""
import os
import re
import subprocess
import sys

TYPES = ["Nil", "Int", "Bool", "String", "Array", "Console", "Block"]

# Builtin messages and their arity. Implemented in noreturn_runtime.c as nr_b_<name>.
BUILTINS = {
    "become": 1,
    "add": 1, "sub": 1, "mul": 1, "div": 1, "mod": 1,
    "lessThan": 1, "greaterThan": 1, "lessOrEqual": 1, "greaterOrEqual": 1, "equals": 1,
    "not": 0, "and": 1, "or": 1, "select": 2,
    "push": 1, "put": 2, "swap": 2, "at": 2, "lengthOf": 1,
    "print": 1, "newline": 0,
}
FRAME_MESSAGES = ("let", "run")
# Names that construct a fresh value when used as an argument.
CONSTANTS = {
    "Array": "nr_new_array()",
    "Console": "nr_new_console()",
    "true": "nr_bool(1)",
    "false": "nr_bool(0)",
    "nil": "nr_nil()",
}
RESERVED = set(FRAME_MESSAGES) | set(CONSTANTS) | {"method", "self", "console"}


class CompileError(Exception):
    def __init__(self, line, msg):
        super().__init__(f"line {line}: {msg}")


# ---------------------------------------------------------------- lexer

class Tok:
    def __init__(self, kind, val, line, col, first, indent):
        self.kind, self.val = kind, val
        self.line, self.col = line, col
        self.first = first    # first token on its line
        self.indent = indent  # column of the first token on its line

    def __repr__(self):
        return f"{self.kind}:{self.val!r}@{self.line}:{self.col}"


ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}


def lex(src):
    toks = []
    lines = src.split("\n")
    for ln, line in enumerate(lines, 1):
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
            if c in "[];":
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
                m = re.match(r"-?\d+", line[i:])
                kind, val = "int", int(m.group())
                i += len(m.group())
            elif c.isalpha() or c == "_":
                m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", line[i:])
                kind, val = "name", m.group()
                i += len(m.group())
            else:
                raise CompileError(ln, f"unexpected character {c!r}")
            toks.append(Tok(kind, val, ln, col, first, indent))
    toks.append(Tok("eof", None, len(lines) + 1, 0, True, 0))
    return toks


# ---------------------------------------------------------------- AST

class Stmt:
    def __init__(self, target, msgs, line):
        self.target = target  # variable name, or None for the frame
        self.msgs = msgs      # list of Msg
        self.line = line


class Msg:
    def __init__(self, name, args, line):
        self.name, self.args, self.line = name, args, line


class Arg:
    def __init__(self, kind, val, line):
        self.kind, self.val, self.line = kind, val, line  # kind: int str name block


class Method:
    def __init__(self, type_, name, params, body, line):
        self.type, self.name, self.params, self.body, self.line = type_, name, params, body, line


# ---------------------------------------------------------------- parser

class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0
        self.arity = dict(BUILTINS)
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
            if t.kind == "name" and t.val == "method" and t.first and t.col == 0:
                header = [h for h in toks[k + 1:] if h.line == t.line]
                if len(header) < 2 or any(h.kind != "name" for h in header):
                    raise CompileError(t.line, "expected: method Type name param...")
                name, nparams = header[1].val, len(header) - 2
                if name in RESERVED:
                    raise CompileError(t.line, f"'{name}' is reserved")
                if name in BUILTINS:
                    raise CompileError(t.line, f"'{name}' is a builtin message")
                if self.arity.get(name, nparams) != nparams:
                    raise CompileError(t.line, f"method '{name}' defined with different arities")
                self.arity[name] = nparams

    @staticmethod
    def continues(t, base):
        """A statement continues on the same line, or on lines indented deeper than its own."""
        return t.kind not in ("]", ";", "eof") and (not t.first or t.col > base)

    def parse_program(self):
        methods, main = [], []
        while self.peek().kind != "eof":
            t = self.peek()
            if t.kind == ";":
                self.next()
                continue
            if t.kind == "name" and t.val == "method" and t.col == 0:
                methods.append(self.parse_method())
                continue
            if t.col != 0:
                raise CompileError(t.line, "unexpected indentation")
            main.append(self.parse_stmt())
        return methods, main

    def parse_method(self):
        kw = self.next()
        header = []
        while self.peek().line == kw.line and self.peek().kind != "eof":
            header.append(self.next())
        type_, name = header[0].val, header[1].val
        params = [h.val for h in header[2:]]
        if type_ not in TYPES:
            raise CompileError(kw.line, f"unknown type '{type_}' (types: {', '.join(TYPES)})")
        for p in params:
            if p in RESERVED or p[0].isupper():
                raise CompileError(kw.line, f"'{p}' cannot be a parameter name")
        if len(set(params)) != len(params):
            raise CompileError(kw.line, "duplicate parameter name")
        body = []
        while True:
            t = self.peek()
            if t.kind == "eof" or (t.first and t.col == 0):
                break
            if t.kind == ";":
                self.next()
                continue
            body.append(self.parse_stmt())
        return Method(type_, name, params, body, kw.line)

    def parse_stmt(self):
        start = self.next()
        base = start.indent
        if start.kind != "name":
            raise CompileError(start.line, f"a statement must start with a name, got {start.val!r}")
        msgs = []
        if start.val in FRAME_MESSAGES:
            target = None
            msgs.append(self.parse_frame_msg(start, base))
        else:
            if start.val in CONSTANTS or start.val == "method":
                raise CompileError(start.line, f"'{start.val}' cannot be a receiver")
            target = start.val
        while self.continues(self.peek(), base):
            t = self.next()
            if t.kind != "name":
                raise CompileError(t.line, f"expected a message, got {t.val!r}")
            if target is None:
                if t.val not in FRAME_MESSAGES:
                    raise CompileError(t.line, f"the frame only understands let and run, not '{t.val}'")
                msgs.append(self.parse_frame_msg(t, base))
            else:
                if t.val in FRAME_MESSAGES:
                    raise CompileError(t.line, f"'{t.val}' is a frame message; start a new statement")
                if t.val not in self.arity:
                    raise CompileError(t.line, f"unknown message '{t.val}'")
                args = [self.parse_arg(base, t.val) for _ in range(self.arity[t.val])]
                msgs.append(Msg(t.val, args, t.line))
        if not msgs:
            raise CompileError(start.line, f"'{start.val}' is sent no message")
        return Stmt(target, msgs, start.line)

    def parse_frame_msg(self, t, base):
        if t.val == "let":
            nt = self.peek()
            if not self.continues(nt, base) or nt.kind != "name":
                raise CompileError(t.line, "expected: let name value")
            self.next()
            if nt.val in RESERVED or nt.val[0].isupper():
                raise CompileError(nt.line, f"'{nt.val}' cannot be a local name")
            return Msg("let", [Arg("name", nt.val, nt.line), self.parse_arg(base, "let")], t.line)
        return Msg("run", [self.parse_arg(base, "run")], t.line)

    def parse_arg(self, base, msg_name):
        t = self.peek()
        if not self.continues(t, base):
            raise CompileError(self.toks[self.pos - 1].line, f"missing argument for '{msg_name}'")
        self.next()
        if t.kind in ("int", "str", "name"):
            return Arg(t.kind, t.val, t.line)
        if t.kind == "[":
            stmts = []
            while True:
                p = self.peek()
                if p.kind == ";":
                    self.next()
                elif p.kind == "]":
                    self.next()
                    return Arg("block", stmts, t.line)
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
    for s in stmts:
        for m in s.msgs:
            if m.name == "let":
                acc.append(m.args[0].val)
            for a in m.args:
                if a.kind == "block":
                    let_targets(a.val, acc)
    return acc


class FunctionGen:
    """Generates one C function: a method, or the program's main frame."""

    def __init__(self, compiler, params, body, is_main):
        self.compiler = compiler
        self.params = params
        self.body = body
        self.is_main = is_main
        self.lines = []
        self.pending_blocks = []
        locals_ = []
        for name in let_targets(body, []):
            if name not in locals_ and name not in params:
                locals_.append(name)
        self.locals = locals_
        self.vars = set(params) | set(locals_) | ({"console"} if is_main else {"self"})

    def emit(self, line, depth=1):
        self.lines.append("    " * depth + line)

    def var_ptr(self, name, line):
        if name == "self":
            if self.is_main:
                raise CompileError(line, "'self' does not exist outside a method")
            return "self"
        if name not in self.vars:
            raise CompileError(line, f"unknown variable '{name}'")
        return f"&v_{name}"

    def arg_expr(self, a):
        if a.kind == "int":
            return f"nr_int({a.val}LL)"
        if a.kind == "str":
            return f"nr_str({c_string(a.val)})"
        if a.kind == "block":
            label = self.compiler.new_label("B")
            self.pending_blocks.append((label, a.val))
            return f"nr_block(&&{label}, (void *)ks)"
        name = a.val
        if name in CONSTANTS:
            return CONSTANTS[name]
        if name == "self":
            if self.is_main:
                raise CompileError(a.line, "'self' does not exist outside a method")
            return "nr_retain(*self)"
        if name not in self.vars:
            raise CompileError(a.line, f"unknown variable '{name}'")
        return f"nr_retain(v_{name})"

    def gen_stmts(self, stmts, in_block):
        for k, s in enumerate(stmts):
            self.gen_stmt(s, tail=in_block and k == len(stmts) - 1)

    def gen_stmt(self, s, tail):
        self.emit(f"/* line {s.line} */")
        for k, m in enumerate(s.msgs):
            self.gen_msg(s, m, tail=tail and k == len(s.msgs) - 1)
        if self.is_main:
            self.emit("nr_flush(&v_console);")

    def gen_msg(self, s, m, tail):
        if m.name == "let":
            name = m.args[0].val
            self.emit(f"{{ Value a0 = {self.arg_expr(m.args[1])}; nr_assign(&v_{name}, a0); nr_release(a0); }}")
            return
        if m.name == "run":
            a = self.arg_expr(m.args[0])
            if tail:
                # Last thing a block does: jump, keeping the caller's return address.
                self.emit(f"{{ Value a0 = {a}; void *L = nr_block_label(a0, ks); nr_release(a0); goto *L; }}")
            else:
                ret = self.compiler.new_label("R")
                self.emit(f"{{ Value a0 = {a}; void *L = nr_block_label(a0, ks); nr_release(a0);")
                self.emit(f"  if (kp == NR_KMAX) nr_fail(\"run: blocks nested too deeply\");")
                self.emit(f"  ks[kp++] = &&{ret}; goto *L; }}")
                self.emit(f"{ret}: ;", 0)
            return
        target = self.var_ptr(s.target, s.line)
        temps = [f"a{k}" for k in range(len(m.args))]
        decls = " ".join(f"Value {t} = {self.arg_expr(a)};" for t, a in zip(temps, m.args))
        fn = f"nr_b_{m.name}" if m.name in BUILTINS else f"m_{m.name}"
        call = f"{fn}({', '.join([target] + temps)});"
        rel = " ".join(f"nr_release({t});" for t in temps)
        self.emit(" ".join(p for p in ["{", decls, call, rel, "}"] if p))

    def generate(self, signature):
        self.emit(signature + " {", 0)
        self.emit("void *ks[NR_KMAX]; int kp = 0; /* continuation stack used by run */")
        self.emit("(void)ks; (void)kp;")
        for p in self.params:
            self.emit(f"Value v_{p} = nr_retain(p_{p});")
        if self.is_main:
            self.emit("Value v_console = nr_new_console();")
        for name in self.locals:
            self.emit(f"Value v_{name} = nr_nil();")
        self.gen_stmts(self.body, in_block=False)
        self.emit("goto nr_exit;")
        while self.pending_blocks:
            label, stmts = self.pending_blocks.pop(0)
            self.emit(f"{label}: ;", 0)
            self.gen_stmts(stmts, in_block=True)
            self.emit("goto *ks[--kp];")
        self.emit("nr_exit: ;", 0)
        if self.is_main:
            self.emit("nr_flush(&v_console);")
            self.emit("nr_release(v_console);")
        for name in self.params + self.locals:
            self.emit(f"nr_release(v_{name});")
        self.emit("}", 0)
        return self.lines


class Compiler:
    def __init__(self):
        self.label_count = 0

    def new_label(self, prefix):
        self.label_count += 1
        return f"{prefix}{self.label_count}"

    def compile(self, src, runtime):
        methods, main = Parser(lex(src)).parse_program()

        by_name = {}
        for m in methods:
            group = by_name.setdefault(m.name, {})
            if m.type in group:
                raise CompileError(m.line, f"method {m.type} {m.name} defined twice")
            group[m.type] = m

        out = ["/* Generated by noreturnc. Requires GCC or Clang (computed goto). */", runtime, ""]

        # Prototypes for dispatchers and implementations.
        for name, group in by_name.items():
            arity = len(next(iter(group.values())).params)
            ps = "".join(f", Value a{k}" for k in range(arity))
            out.append(f"static void m_{name}(Value *self{ps});")
            for m in group.values():
                pps = "".join(f", Value p_{p}" for p in m.params)
                out.append(f"static void m_{name}__{m.type}(Value *self{pps});")
        out.append("")

        # Dispatchers: pick the implementation by the receiver's current type.
        for name, group in by_name.items():
            arity = len(next(iter(group.values())).params)
            ps = "".join(f", Value a{k}" for k in range(arity))
            args = "".join(f", a{k}" for k in range(arity))
            out.append(f"static void m_{name}(Value *self{ps}) {{")
            out.append("    switch (self->tag) {")
            for t in group:
                out.append(f"    case T_{t.upper()}: m_{name}__{t}(self{args}); return;")
            out.append(f'    default: nr_fail("%s does not understand \'{name}\'", nr_tag_names[self->tag]);')
            out.append("    }")
            out.append("}")
            out.append("")

        for m in methods:
            pps = "".join(f", Value p_{p}" for p in m.params)
            sig = f"static void m_{m.name}__{m.type}(Value *self{pps})"
            out.extend(FunctionGen(self, m.params, m.body, is_main=False).generate(sig))
            out.append("")

        out.extend(FunctionGen(self, [], main, is_main=True).generate("static void nr_main(void)"))
        out.append("")
        out.append("int main(void) { nr_main(); return 0; }")
        return "\n".join(out) + "\n"


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("-")]
    run = "--run" in argv
    out_path = None
    if "-o" in argv:
        out_path = argv[argv.index("-o") + 1]
        args.remove(out_path)
    if len(args) != 1:
        print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
        return 2
    src_path = args[0]
    out_path = out_path or os.path.splitext(src_path)[0] + ".c"
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "noreturn_runtime.c")) as f:
        runtime = f.read()
    with open(src_path) as f:
        src = f.read()
    try:
        c = Compiler().compile(src, runtime)
    except CompileError as e:
        print(f"{src_path}: {e}", file=sys.stderr)
        return 1
    with open(out_path, "w") as f:
        f.write(c)
    if run:
        exe = os.path.splitext(out_path)[0]
        subprocess.run(["cc", "-O2", "-std=gnu11", "-Wall", "-Wno-unused-label", "-o", exe, out_path], check=True)
        return subprocess.run([exe]).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
