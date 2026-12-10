#!/usr/bin/env python3
"""noreturn_lsp: a language server for noreturn, over stdin and stdout.

Usage:
    noreturn_lsp.py [-I library-dir]...

Go to definition, find references and hover for values (locals, parameters,
top-level values and imports), classes, class parameters, fields and methods,
and the first compile error as a diagnostic.

Each open file is loaded as the main file of a program, with the prelude and
everything it imports, as noreturnc.py loads it, and checked by a checker that
also records each name it resolves: where it is written and what it means.
What it means is a symbol:

    ("value", file, line, col)    a local, parameter or top-level value: where it is first bound
    ("class", name)               a class, by its program-wide name
    ("param", class, name)        a class parameter, and the class that declares it
    ("field", class, name)        a record field, and the class that declares it
    ("method", class, name)       a method, and the class that defines it
    ("builtin", class, name)      a built-in message, and the class it is sent to

A method is checked once per class it is used on, so one name in it may mean
a value of several classes, or the methods of several. A method no call
reaches, whose parameters' classes are decided by its calls, is not checked:
its names are resolved by scope alone, without classes.
"""
import json
import os
import re
import sys
import traceback
from urllib.parse import unquote, urlparse
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import noreturnc  # noqa: E402
from noreturnc import BUILTIN_CLASSES, BUILTINS, is_hidden, LITERALS, OPERATORS, PRIMITIVE_BASES, \
    CompileError, Compiler, Index  # noqa: E402
from noreturn_types import OBJECT, Checker, is_block, name_of  # noqa: E402
import noreturn_copies  # noqa: E402

PRELUDE_PATH = os.path.join(os.path.dirname(os.path.abspath(noreturnc.__file__)), "prelude.noreturn")
WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")


# ---------------------------------------------------------------- recording

class RecordingChecker(Checker):
    """The checker, recording every name it resolves. An occurrence is
    (line, col, length or None, symbol, is_definition). A value is recorded
    with the scope it was found in, and becomes its symbol once the whole
    program is checked: a parameter is bound only after its block's scope is
    made."""

    def __init__(self, modules, closed):
        super().__init__(modules, closed)
        self.occurrences = []
        self.value_symbols = {}  # (id of a scope, name) -> its value symbol
        self.value_scopes = {}   # value symbol -> [(scope, name)]: where its class is
        self.declared = {}       # value symbol -> its declared class, where no check gave it one
        self.kept = []           # every scope recorded, so that no id is reused
        self.stmt_scopes = {}    # id of a statement -> the scope it was first checked in

    def note(self, line, col, symbol, is_definition=False, length=None):
        if line is not None and col is not None and symbol is not None:
            self.occurrences.append((line, col, length, symbol, is_definition))

    # -- values

    def bind(self, scope, name, line, col):
        """name is bound in scope, at line and col; a second let of it is a use."""
        known = self.value_symbols.get((id(scope), name))
        if known:
            self.note(line, col, known)
            return
        symbol = ("value", getattr(line, "file", None), int(line), col)
        self.kept.append(scope)
        self.value_symbols[(id(scope), name)] = symbol
        self.value_scopes.setdefault(symbol, []).append((scope, name))
        self.note(line, col, symbol, True)

    def use(self, scope, name, line, col):
        """A use of name: in the nearest scope that has it now."""
        while scope is not None and name not in scope.vars:
            scope = scope.parent
        if scope is not None:
            self.kept.append(scope)
            self.note(line, col, ("unresolved", scope, name))

    def bind_params(self, scope, block):
        for name, (line, col) in zip(block.val[0], block.param_positions or ()):
            self.bind(scope, name, line, col)
        for name, position in zip(block.param_classes or (), block.class_positions or ()):
            if position:
                self.use_class(name, *position, scope.receiver_class())

    # -- classes, fields, methods

    def class_symbol(self, name, context):
        """What a class name means: a class, or a parameter of context's class."""
        if name in self.classes.parent:
            return ("class", name)
        owner = context
        while owner and name not in self.classes.params.get(owner, ()):
            owner = self.classes.parent.get(owner)
        if owner is None:  # outside a class that has it: the first that declares it
            owner = next((c for c, ps in self.classes.params.items() if name in ps), None)
        return ("param", owner, name) if owner else None

    def use_class(self, name, line, col, context=None):
        self.note(line, col, self.class_symbol(name, context))

    def owner(self, cls, name, table):
        """The class cls or the nearest ancestor that has (class, name) in table."""
        while cls and (cls, name) not in table:
            cls = self.classes.parent.get(cls)
        return cls

    def field_symbol(self, cls, name):
        return ("field", self.owner(cls, name, self.field_declarations) or cls, name)

    def use_path(self, scope, root, segments, line, col):
        """root.segment...: the root, the index variables, the fields."""
        if col is None:
            return
        if root == "frame":
            cls = self.frame_class(scope)
        elif is_hidden(root):  # a destructured name: noted at its last hidden step
            cls = scope.vars.get(root)
            col -= len(root) + 1
        else:
            self.use(scope, root, line, col)
            found = scope
            while found is not None and root not in found.vars:
                found = found.parent
            cls = found.vars[root] if found else None
        col += len(root)  # where the next step starts: a . or a [
        found = self.narrowed.get(id(segments))
        narrow = found[1] if found is not None and found[0] is segments else {}
        cls = narrow.get(-1, cls)
        for k, segment in enumerate(segments):
            if cls in self.classes.frames and is_hidden(segment):  # not in the text
                cls = self.classes.frames[cls].vars.get(segment)
                cls = narrow.get(k, cls)
                continue
            if isinstance(segment, Index):  # what it reads is noted where the checker reads it
                if not self.classes.is_array(cls):
                    return
                cls = narrow.get(k, self.classes.element(cls))
                col += len(segment.text)
                continue
            col += 1
            if cls in self.classes.frames:  # a variable of that frame
                variables = self.classes.frames[cls]
                if segment not in variables.vars:
                    return
                self.use(variables, segment, line, col)
                cls = variables.vars[segment]
            elif self.classes.is_record(cls):
                field = self.classes.field(cls, segment)
                if field is None:
                    return
                self.note(line, col, self.field_symbol(cls, segment))
                cls = field[1]
            else:
                return
            cls = narrow.get(k, cls)  # a match case's: the class in the box
            col += len(segment)

    def note_class_statement(self, s):
        """A class statement: the class, its parent, bindings, fields, parameters and methods."""
        cls = s.target[1]
        if s.let:
            self.note(s.line, s.let_col, ("class", cls), True)
            parent = s.let[1]
            self.use_class(parent.val, parent.line, parent.col)
        else:
            self.use_class(cls, s.line, s.col)
        for m in s.msgs:
            if m.name == "of":
                for a in m.args:
                    self.use_class(a.val, a.line, a.col, cls)
            elif m.name == "param":
                a = m.args[0]
                self.note(a.line, a.col, ("param", cls, a.val), True)
            elif m.name == "field":
                name, field_class = m.args[:2]
                self.note(name.line, name.col, ("field", cls, name.val), True)
                self.use_class(field_class.val, field_class.line, field_class.col, cls)
            elif m.name in ("define", "format"):
                block = m.args[-1]
                if m.name == "define":
                    name = m.args[0]
                    self.note(name.line, name.col, ("method", cls, name.val), True, len(name.val))
                for name, position in zip(block.param_classes or (), block.class_positions or ()):
                    if position:
                        self.use_class(name, *position, cls)

    def note_import(self, s, scope):
        """An imported value is the exporter's value; an imported class is its class."""
        _, exporter, pairs = s.target
        module = self.modules[exporter]
        for (name, alias), (name_at, alias_at) in zip(pairs, s.import_positions):
            if name[0].isupper():
                symbol = self.class_symbol(module.classes.get(name, name), None)
            else:
                symbol = self.value_symbols.get((id(self.scopes[exporter]), name))
                if symbol:
                    self.value_symbols[(id(scope), alias)] = symbol
            self.note(*name_at, symbol)
            if alias_at != name_at:
                self.note(*alias_at, symbol)

    # -- the checker's steps, recorded

    def check(self):
        self.field_declarations = {}
        for s in self.program:
            if s.target[0] == "class":
                for m in s.msgs:
                    if m.name == "field":
                        self.field_declarations[(s.target[1], m.args[0].val)] = m.args[0]
        try:
            super().check()
        finally:
            for (cls, name), block in self.classes.methods.items():
                if id(block) not in self.method_instances:
                    self.walk_unchecked(block, cls)

    def check_stmt(self, s, scope):
        kind = s.target[0]
        if kind == "class":
            self.note_class_statement(s)
        elif kind == "import":
            super().check_stmt(s, scope)
            self.note_import(s, scope)
            return
        elif s.let:
            self.bind(scope, s.let[0], s.line, s.let_col)
        if id(s) not in self.stmt_scopes:
            self.kept.append(scope)
            self.stmt_scopes[id(s)] = (scope, s)
        try:
            super().check_stmt(s, scope)
        finally:  # after the checker has made a destructured name a path
            if not s.let and s.target[0] == "var":
                self.use(scope, s.target[1], s.line, s.col)
            elif not s.let and s.target[0] == "path":
                self.use_path(scope, s.target[1], s.target[2], s.line, s.col)

    def type_of(self, a, scope):
        try:
            return super().type_of(a, scope)
        finally:  # after the checker has made a destructured name a path
            if a.kind == "name" and a.val not in LITERALS:
                if a.val[0].isupper():
                    self.use_class(a.val, a.line, a.col, scope.receiver_class())
                else:
                    self.use(scope, a.val, a.line, a.col)
            elif a.kind == "path":
                self.use_path(scope, a.val[0], a.val[1], a.line, a.col)

    def check_control(self, m, scope):
        a = m.args
        if m.name == "for":
            self.bind(scope, a[0].val, a[0].line, a[0].col)
        elif m.name == "receive":
            for variable in a:
                self.bind(scope, variable.val, variable.line, variable.col)
        elif m.name == "call":
            self.bind(scope, a[2].val, a[2].line, a[2].col)
        elif m.name == "yield" and len(a) > 1:
            self.bind(scope, a[1].val, a[1].line, a[1].col)
        elif m.name == "match":
            for case, variable in zip(a[1::3], a[2::3]):
                if case.kind == "name":
                    self.use_class(case.val, case.line, case.col, scope.receiver_class())
                if variable.val:
                    self.bind(scope, variable.val, variable.line, variable.col)
        super().check_control(m, scope)

    def check_msg(self, t, m, scope):
        defined = False
        if isinstance(t, str) and t in self.classes.closed:
            if (t, m.name) in self.classes.methods:  # the union's own
                self.note(m.line, m.col, ("method", t, m.name), length=len(m.name))
                defined = True
            elif self.classes.shared_method(t, m.name):  # each class's, whichever the box holds
                for member in self.classes.closed[t]:
                    owner = self.owner(member, m.name, self.classes.methods)
                    if owner:
                        self.note(m.line, m.col, ("method", owner, m.name), length=len(m.name))
                        defined = True
        elif isinstance(t, str) and not self.classes.dynamic(t):
            owner = self.owner(t, m.name, self.classes.methods)
            if owner:
                self.note(m.line, m.col, ("method", owner, m.name), length=len(m.name))
                defined = True
        if not defined and (m.name in BUILTINS or m.name in OPERATORS):
            self.note(m.line, m.col, ("builtin", name_of(t), m.name), length=len(m.name))
        if m.name == "is" and len(m.args) > 1:
            self.use_class(m.args[1].val, m.args[1].line, m.args[1].col, scope.receiver_class())
        super().check_msg(t, m, scope)

    def check_match_message(self, t, m, scope):
        for case in m.args[1::2]:
            if case.kind == "name" and case.val != "else":
                self.use_class(case.val, case.line, case.col, scope.receiver_class())
        super().check_match_message(t, m, scope)

    def check_function(self, fn, param_types, line, what, accepts=None, generator=False):
        if not is_block(fn):
            return super().check_function(fn, param_types, line, what, accepts, generator)
        key = (id(fn[1]), id(fn[2]))
        before = len(self.block_scopes.get(key, ()))
        try:
            super().check_function(fn, param_types, line, what, accepts, generator)
        finally:
            for scope in self.block_scopes.get(key, [])[before:]:
                self.bind_params(scope, fn[1])
                # { a b }: each name is a parameter's variable or field
                for name, (at_line, at_col) in fn[1].destructure_names:
                    found = self.alias(scope, name)
                    if found:
                        self.use_path(scope, found[0], found[1:], at_line, at_col)

    def check_method(self, name, cls, arg_types, line, arg_nodes=(), generator=None):
        block = self.classes.find_method(cls, name)
        before = len(self.method_instances.get(id(block), ()))
        try:
            return super().check_method(name, cls, arg_types, line, arg_nodes, generator)
        finally:
            if block is not None:
                for _, _, scope in self.method_instances.get(id(block), [])[before:]:
                    self.bind_params(scope, block)

    def check_format(self, block, cls):
        scope = super().check_format(block, cls)
        self.bind_params(scope, block)
        return scope

    # -- methods no call reached

    def walk_unchecked(self, block, cls):
        """Resolve the names of a method that was never checked, by scope alone."""
        home = self.home(block)
        frames = []

        def bind(name, line, col, declared=None):
            if col is None:
                return
            if name in frames[-1]:
                self.note(line, col, frames[-1][name])
                return
            symbol = ("value", getattr(line, "file", None), int(line), col)
            frames[-1][name] = symbol
            if declared:
                self.declared[symbol] = declared
            self.note(line, col, symbol, True)

        def use(name, line, col):
            for frame in reversed(frames):
                if name in frame:
                    self.note(line, col, frame[name])
                    return
            if name in home.vars:
                self.use(home, name, line, col)

        def arg(a):
            if a.kind == "name" and a.val not in LITERALS:
                if a.val[0].isupper():
                    self.use_class(a.val, a.line, a.col, cls)
                else:
                    use(a.val, a.line, a.col)
            elif a.kind == "path" and a.col is not None:
                root, segments = a.val
                use(root, a.line, a.col)
                for segment in segments:
                    if isinstance(segment, Index):  # a field needs the record's class
                        arg(segment.arg)
            elif a.kind == "block":
                body(a)

        def body(a, receiver=None):
            params = a.val[0]
            if params is not None:
                frames.append({})
                for k, (name, (line, col)) in enumerate(zip(params, a.param_positions or ())):
                    declared = receiver if k == 0 and receiver else a.param_classes[k]
                    bind(name, line, col, declared)
                for name, position in zip(a.param_classes or (), a.class_positions or ()):
                    if position:
                        self.use_class(name, *position, cls)
            statements(a.val[1])
            if params is not None:
                frames.pop()

        def statements(stmts):
            for s in stmts:
                if s.target[0] == "control":
                    for m in s.msgs:
                        a = m.args
                        if m.name == "for":
                            arg(a[1])
                            bind(a[0].val, a[0].line, a[0].col)
                            arg(a[2])
                        elif m.name == "match":
                            arg(a[0])
                            for case, variable, case_body in zip(a[1::3], a[2::3], a[3::3]):
                                if case.kind == "name":
                                    self.use_class(case.val, case.line, case.col, cls)
                                if variable.val:
                                    bind(variable.val, variable.line, variable.col, case.val)
                                arg(case_body)
                        elif m.name in ("receive", "call"):
                            values = a[:2] if m.name == "call" else ()
                            for value in values:
                                arg(value)
                            for variable in (a if m.name == "receive" else a[2:]):
                                bind(variable.val, variable.line, variable.col)
                        elif m.name != "c":
                            for value in a:
                                arg(value)
                    continue
                if s.let:
                    value = s.let[1]
                    arg(value)
                    literal = {"int": "Int", "float": "Float", "str": "String"}.get(value.kind)
                    cls_given = value.val if value.kind == "name" and value.val in self.classes.parent else literal
                    bind(s.let[0], s.line, s.let_col, cls_given)
                    messages(cls_given, s.words or ())
                elif s.target[0] == "var":
                    use(s.target[1], s.line, s.col)
                    messages(declared(s.target[1]), s.words or ())
                elif s.target[0] == "path":
                    arg(noreturnc.Arg("path", (s.target[1], s.target[2]), s.line, s.col))
                for m in s.msgs:
                    for value in m.args:
                        if value.kind != "op":
                            arg(value)

        def declared(name):
            for frame in reversed(frames):
                if name in frame:
                    return self.declared.get(frame[name])
            return None

        def messages(receiver, words):
            """The methods a chain sends, while its receiver's class is known: the
            method's receiver, or a parameter that declares its class."""
            k = 0
            while receiver in self.classes.parent and k < len(words) and words[k].kind in ("name", "op"):
                word = words[k]
                owner = self.owner(receiver, word.val, self.classes.methods)
                if owner:
                    self.note(word.line, word.col, ("method", owner, word.val), length=len(word.val))
                    k += len(self.classes.methods[(owner, word.val)].val[0])
                elif word.val in BUILTINS and word.val != "do":
                    self.note(word.line, word.col, ("builtin", receiver, word.val), length=len(word.val))
                    k += 1 + BUILTINS[word.val]
                else:
                    return

        body(block, receiver=cls)


# ---------------------------------------------------------------- the index

# ---------------------------------------------------------------- symbols

# LSP SymbolKind numbers.
CLASS_KIND, METHOD_KIND, FIELD_KIND, VARIABLE_KIND = 5, 6, 8, 13


def symbols_of(text):
    """What a file declares at its top level, from its tokens alone, so a file
    that doesn't compile still has them: (name, kind, row, col, container).
    Its classes and their fields, the methods and formats it defines on any
    class, and its top-level values."""
    try:
        toks = noreturnc.lex(text)
    except CompileError:
        return []
    found, k = [], 0
    while k < len(toks) and toks[k].kind != "eof":
        start = k
        k += 1
        while toks[k].kind != "eof" and not (toks[k].first and toks[k].col == 0):
            k += 1
        stmt = toks[start:k]
        head = stmt[0]
        if head.kind == "name" and head.val == "let" and len(stmt) > 1 and stmt[1].kind == "name":
            name = stmt[1]
            if not name.val[0].isupper():
                found.append((name.val, VARIABLE_KIND, name.line - 1, name.col, None))
                continue
            found.append((name.val, CLASS_KIND, name.line - 1, name.col, None))
            for j in range(2, len(stmt) - 1):
                if stmt[j].kind == "name" and stmt[j].val == "field" and stmt[j + 1].kind == "name":
                    field = stmt[j + 1]
                    found.append((field.val, FIELD_KIND, field.line - 1, field.col, name.val))
        elif head.kind == "name" and head.val[0].isupper() and len(stmt) > 1 and stmt[1].kind == "name":
            if stmt[1].val == "define" and len(stmt) > 2 and stmt[2].kind in ("name", "op"):
                method = stmt[2]
                found.append((method.val, METHOD_KIND, method.line - 1, method.col, head.val))
            elif stmt[1].val == "format":
                found.append(("format", METHOD_KIND, stmt[1].line - 1, stmt[1].col, head.val))
    return found


def word_length(text, col):
    m = WORD_RE.match(text, col)
    return m.end() - col if m else None


def comment_of(text):
    """A trailing comment on a line of source, outside strings and C text."""
    quote = None
    for k, c in enumerate(text):
        if quote:
            if c == "\\" and quote == '"':
                continue
            if c == quote:
                quote = None
        elif c in '"`':
            quote = c
        elif c == "#":
            return text[k + 1:].strip()
    return None


class Analysis:
    """One program, checked: where each symbol is, and what it is."""

    def __init__(self, main_path, compiler, checker, read_lines):
        self.main_path = main_path
        self.compiler = compiler
        self.checker = checker
        self.read_lines = read_lines  # path -> its lines
        self.by_file = {}             # path -> {(line, col): Occurrence}
        self.hints = None             # path -> its copy hints, once asked for
        self.definitions = {}         # symbol -> [(path, line, col, length)]
        for line, col, length, symbol, is_definition in checker.occurrences:
            if symbol[0] == "unresolved":
                _, scope, name = symbol
                symbol = checker.value_symbols.get((id(scope), name))
                if symbol is None:
                    continue
            path = self.path_of(getattr(line, "file", None))
            row = int(line) - 1
            lines = read_lines(path)
            if row >= len(lines):
                continue
            length = length or word_length(lines[row], col)
            if not length:
                continue
            spot = self.by_file.setdefault(path, {}).setdefault((row, col), Occurrence(row, col, length))
            spot.symbols.add(symbol)
            if is_definition:
                spot.definition = True
                place = (path, row, col, length)
                if place not in self.definitions.setdefault(symbol, []):
                    self.definitions[symbol].append(place)

    def copy_hints(self):
        """{path: [(row, col, length, message)]}: each change that may copy."""
        if self.hints is None:
            self.hints = {}
            try:
                found = noreturn_copies.copy_hints(self.checker)
            except Exception:  # a hint is never worth losing the rest of the server over
                traceback.print_exc(file=sys.stderr)
                found = []
            for line, col, message in found:
                path = self.path_of(getattr(line, "file", None))
                row = int(line) - 1
                lines = self.read_lines(path)
                if row < len(lines):
                    length = word_length(lines[row], col) or 1
                    self.hints.setdefault(path, []).append((row, col, length, message))
        return self.hints

    def path_of(self, label):
        """The file a Loc's label names."""
        if label is None:
            return self.main_path
        if label == "prelude.noreturn":
            return PRELUDE_PATH
        return os.path.normpath(os.path.join(self.compiler.base, label))

    def at(self, path, row, col):
        """The occurrence at a position, or just before it."""
        spots = self.by_file.get(path, {}).values()
        inside = [o for o in spots if o.row == row and o.col <= col < o.col + o.length]
        if inside:
            return inside[0]
        after = [o for o in spots if o.row == row and o.col + o.length == col]
        return after[0] if after else None

    def defined_at(self, symbols):
        """Where symbols are defined: what tells a symbol apart across programs,
        which each name their classes and values their own way."""
        return {(path, o.row, o.col) for path, spots in self.by_file.items()
                for o in spots.values() if o.definition and o.symbols & symbols}

    def defined_symbols(self, places):
        """The symbols of this program defined at any of places."""
        return {symbol for path, spots in self.by_file.items() for o in spots.values()
                if o.definition and (path, o.row, o.col) in places for symbol in o.symbols}

    def references(self, symbols, include_definitions=True):
        found = []
        for path, spots in self.by_file.items():
            for o in spots.values():
                if o.symbols & symbols and (include_definitions or not o.definition):
                    found.append((path, o.row, o.col, o.length))
        return sorted(found)

    # -- hover

    def shown(self, text):
        """Program-wide class names as they were written."""
        for mangled, name in self.compiler.display.items():
            if mangled != name:
                text = re.sub(rf"\b{re.escape(mangled)}\b", name, text)
        return text

    def describe(self, symbol):
        kind = symbol[0]
        if kind == "value":
            return self.describe_value(symbol)
        if kind == "class":
            return self.describe_class(symbol[1])
        if kind == "param":
            _, owner, name = symbol
            return self.code(f"{owner} param {name}"), None
        if kind == "field":
            _, owner, name = symbol
            declared = dict(self.checker.classes.fields.get(owner, ()))
            return self.code(f"{owner}.{name} {declared.get(name, '?')}"), None
        if kind == "builtin":
            return self.describe_builtin(symbol[1], symbol[2])
        if kind == "method":
            _, owner, name = symbol
            block = self.checker.classes.methods.get((owner, name))
            if owner in self.checker.classes.closed:
                owner = self.written_name(symbol) or owner  # State, not Object of Over Playing
            if block is None:
                return self.code(f"{owner} define {name}"), None
            params = [p + (f" {c}" if c else "") for p, c in zip(block.val[0], block.param_classes)]
            return self.code(f"{owner} define {name} [ {' '.join(params)} | ... ]"), None
        return None, None

    COMPARISONS = {"<": "is less than", ">": "is greater than", "<=": "is at most", ">=": "is at least",
                   "==": "equals", "!=": "differs from"}

    def describe_builtin(self, cls, name):
        """A built-in message's signature, sent to cls, and what it does."""
        classes = self.checker.classes
        base = cls
        while base in classes.parent and base not in PRIMITIVE_BASES:
            base = classes.parent[base]
        element = name_of(classes.element(cls)) if classes.is_array(cls) else "Object"
        signatures = {
            ":=": (f"{cls} := value {cls}", "replaces the value, keeping its class"),
            "+": (f"{cls} + other {base}", "adds other"),
            "-": (f"{cls} - other {base}", "subtracts other"),
            "*": (f"{cls} * other {base}", "multiplies by other"),
            "/": (f"{cls} / other {base}", "divides by other"),
            "%": (f"{cls} % other {base}", "becomes the remainder of dividing by other"),
            "!": ("Bool !", "negates it"),
            "&&": ("Bool && other Bool", "stays true only if other is true"),
            "||": ("Bool || other Bool", "becomes true if other is"),
            "push": (f"{cls} push element {element}", "adds element at the end"),
            "pop": (f"{cls} pop", "drops the last element"),
            "put": (f"{cls} put index Int element {element}", "replaces the element at index"),
            "swap": (f"{cls} swap i Int j Int", "swaps the elements at i and j"),
            "concat": (f"{cls} concat other {cls}", "pushes every element of other, in order"),
            "clear": (f"{cls} clear", "drops every element"),
            "is": ("Bool is value Class", "sets the answer to whether value is of Class"),
            "append": ("String append value", "appends value, as its class's format writes it"),
            "appendFields": ("String appendFields record", "appends each field of record, as its class's "
                                                            "format writes it"),
            "run": (f"{cls} run value block", "starts an actor that runs block once, on a copy of value"),
            "do": (f"{cls} do block arguments", "runs block on the receiver, with the rest of the statement "
                                                "as its arguments"),
        }
        for op, phrase in self.COMPARISONS.items():
            signatures[op] = (f"Bool {op} left right", f"sets the answer to whether left {phrase} right")
        if name not in signatures:
            return None, None
        signature, does = signatures[name]
        return self.code(signature), f"Built in: {does}."

    def written_name(self, symbol):
        """The class name a method's define is written with: a closed Object
        is known by its classes, but defined on the name it was given."""
        for path, row, _, _ in self.definitions.get(symbol, ()):
            try:
                with open(path) as source:
                    line = source.read().split("\n")[row]
            except OSError:
                return None
            words = line.split()
            return words[0] if words else None
        return None

    def describe_value(self, symbol):
        _, _, row, col = symbol
        path = self.path_of(symbol[1])
        lines = self.read_lines(path)
        name = lines[row - 1][col:col + (word_length(lines[row - 1], col) or 0)] if row <= len(lines) else "?"
        classes = []
        for scope, variable in self.checker.value_scopes.get(symbol, ()):
            cls = scope.vars.get(variable)
            if cls is not None and name_of(cls) not in classes:
                classes.append(name_of(cls))
        if not classes:
            declared = self.checker.declared.get(symbol)
            text = self.code(f"{name} {declared}" if declared else name)
            note = None if declared else "Its class is decided by each call; no call reaches this method."
            return text, note
        text = self.code("\n".join(f"{name} {cls}" for cls in classes))
        return text, ("One per version of the method: it is checked once per class it is used on."
                      if len(classes) > 1 else None)

    def describe_class(self, cls):
        classes = self.checker.classes
        if cls in classes.closed:
            return self.code(f"let {cls} " + " ".join(["Object of"] + list(classes.closed[cls]))), None
        parent = classes.parent.get(cls)
        if cls in BUILTIN_CLASSES:
            head = f"{cls}" + (f", a copy of {parent}" if parent and parent != OBJECT else "")
            lines = [head]
            note = "Built in."
        else:
            lines = [f"let {cls} {parent}"]
            note = None
        bindings = classes.bindings.get(cls, {})
        if bindings:
            lines[0] += " of " + " ".join(bindings[p] for p in classes.params_of(cls) if p in bindings)
        if cls in classes.messages:
            lines[0] += f" of {classes.messages[cls]}"
        for p in classes.params.get(cls, ()):
            lines.append(f"\tparam {p}")
        inherited = len(classes.fields.get(parent, ())) if parent else 0
        for name, field_class in classes.fields.get(cls, [])[inherited:]:
            lines.append(f"\tfield {name} {field_class}")
        return self.code("\n".join(lines)), note

    def code(self, text):
        return self.shown(text)

    def hover(self, occurrence):
        parts = []
        for symbol in sorted(occurrence.symbols, key=repr):
            text, note = self.describe(symbol)
            if text is None:
                continue
            block = f"```noreturn\n{text}\n```"
            docs = self.documentation(symbol)
            parts.append("\n\n".join(p for p in (block, docs, note) if p))
        return "\n\n---\n\n".join(parts) if parts else None

    def documentation(self, symbol):
        """The comment lines just above a definition that starts its line, and a
        comment after it on its line."""
        found = self.definitions.get(symbol)
        if not found or symbol[0] in ("param",):
            return None
        path, row, col, _ = found[0]
        lines = self.read_lines(path)
        own = lines[row]
        if not re.fullmatch(r"\t*(let |field |[A-Za-z_]\w* define )?", own[:col]):
            return None
        comment = []
        above = row - 1
        while above >= 0 and lines[above].lstrip("\t").startswith("#"):
            comment.insert(0, lines[above].lstrip("\t")[1:].strip())
            above -= 1
        trailing = comment_of(own)
        if trailing:
            comment.append(trailing)
        return "\n".join(comment).strip() or None


class Occurrence:
    def __init__(self, row, col, length):
        self.row, self.col, self.length = row, col, length
        self.symbols = set()
        self.definition = False


# ---------------------------------------------------------------- loading

class OpenFilesCompiler(Compiler):
    """Loads a file from its editor's buffer where it is open."""

    def __init__(self, open_files):
        self.open_files = open_files

    def load(self, path, chain, line, src=None):
        if src is None:
            src = self.open_files.get(os.path.realpath(path))
        return super().load(path, chain, line, src)


def analyze(path, open_files, lib_dirs=()):
    """Load and check the program whose main file is path. Returns the analysis,
    or None if it couldn't be loaded, and the first error."""
    path = os.path.realpath(path)

    def text_of(p):
        p = os.path.realpath(p)
        if p in open_files:
            return open_files[p]
        try:
            with open(p) as f:
                return f.read()
        except OSError:
            return ""

    cache = {}

    def read_lines(p):
        if p not in cache:
            cache[p] = text_of(p).split("\n")
        return cache[p]

    compiler = OpenFilesCompiler(open_files)
    prelude = text_of(PRELUDE_PATH)
    # The prelude opened as a program of its own: it is compiled ahead of an empty one.
    src = "" if path == os.path.realpath(PRELUDE_PATH) else text_of(path)
    try:
        compiler.load_program(src, prelude, path, lib_dirs)
    except CompileError as error:
        return None, located(error, compiler, path)
    checker = RecordingChecker(compiler.modules, compiler.closed)
    error = None
    try:
        checker.check()
    except CompileError as e:
        error = located(e, compiler, path)
    return Analysis(path, compiler, checker, read_lines), error


def located(error, compiler, main_path):
    """(path, row, message, calls) of a compile error; calls are the
    (path, row, what) of each call that gave a class that failed."""
    def path_of(file):
        if file is None:
            return main_path
        if file == "prelude.noreturn":
            return PRELUDE_PATH
        return os.path.normpath(os.path.join(compiler.base, file))

    def shown(text):
        for mangled, name in getattr(compiler, "display", {}).items():
            if mangled != name:
                text = re.sub(rf"\b{re.escape(mangled)}\b", name, text)
        return text
    calls = [(path_of(getattr(line, "file", None)), max(int(line) - 1, 0), shown(what))
             for what, line in error.chain]
    return path_of(error.file), max(int(error.line) - 1, 0), shown(error.full()), calls


# ---------------------------------------------------------------- the protocol

def uri_to_path(uri):
    return os.path.realpath(unquote(urlparse(uri).path))


def path_to_uri(path):
    return Path(path).as_uri()


def utf16_col(text, col):
    """A column in code points as LSP counts it, in UTF-16 code units."""
    return len(text[:col].encode("utf-16-le")) // 2


def occurrence_position(analysis, path, position):
    """A request's (row, column in code points)."""
    row = position["line"]
    lines = analysis.read_lines(path)
    return row, code_point_col(lines[row] if row < len(lines) else "", position["character"])


def code_point_col(text, units):
    count = 0
    for k, c in enumerate(text):
        if count >= units:
            return k
        count += 2 if ord(c) > 0xFFFF else 1
    return len(text)


class Server:
    def __init__(self, lib_dirs=()):
        self.lib_dirs = list(lib_dirs)
        self.open_files = {}   # path -> text
        self.roots = []        # the workspace's folders, searched for symbols
        self.analyses = {}     # path -> Analysis, for open files
        self.stale = set()     # open files whose analysis predates a change
        # path -> (Analysis, the newest modification time of its files), for
        # other files' references; emptied when an open file changes
        self.background = {}
        # path analyzed -> {file: its diagnostics there}. A file open in several
        # programs shows what each reports in it.
        self.diagnostics = {}
        self.running = True

    # -- transport

    def read_message(self):
        length = None
        while True:
            line = sys.stdin.buffer.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                break
            name, _, value = line.decode("ascii").partition(":")
            if name.lower() == "content-length":
                length = int(value)
        return json.loads(sys.stdin.buffer.read(length)) if length is not None else {}

    def send(self, message):
        body = json.dumps({"jsonrpc": "2.0", **message}).encode("utf-8")
        sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        sys.stdout.buffer.flush()

    def serve(self):
        while self.running:
            message = self.read_message()
            if message is None:
                break
            method, ident = message.get("method"), message.get("id")
            handler = getattr(self, "on_" + (method or "").replace("/", "_").replace("$", "dollar"), None)
            try:
                result = handler(message.get("params") or {}) if handler else None
            except Exception as e:  # a bug here mustn't end the session
                traceback.print_exc(file=sys.stderr)
                if ident is not None:
                    self.send({"id": ident, "error": {"code": -32603, "message": str(e)}})
                continue
            if ident is not None and method is not None:
                if handler is None:
                    self.send({"id": ident, "error": {"code": -32601, "message": f"no method {method}"}})
                else:
                    self.send({"id": ident, "result": result})

    # -- lifecycle

    def on_initialize(self, params):
        folders = [uri_to_path(f["uri"]) for f in params.get("workspaceFolders") or ()]
        if not folders and params.get("rootUri"):
            folders = [uri_to_path(params["rootUri"])]
        self.roots = folders
        return {
            "capabilities": {
                "textDocumentSync": {"openClose": True, "change": 1},
                "definitionProvider": True,
                "referencesProvider": True,
                "hoverProvider": True,
                "documentSymbolProvider": True,
                "workspaceSymbolProvider": True,
            },
            "serverInfo": {"name": "noreturn"},
        }

    def on_shutdown(self, params):
        return None

    def on_exit(self, params):
        self.running = False

    # -- documents

    def on_textDocument_didOpen(self, params):
        document = params["textDocument"]
        self.changed(uri_to_path(document["uri"]), document["text"])

    def on_textDocument_didChange(self, params):
        changes = params["contentChanges"]
        if changes:
            self.changed(uri_to_path(params["textDocument"]["uri"]), changes[-1]["text"])

    def on_textDocument_didClose(self, params):
        path = uri_to_path(params["textDocument"]["uri"])
        self.open_files.pop(path, None)
        self.analyses.pop(path, None)
        self.stale.discard(path)
        self.stale |= set(self.analyses)
        for where in self.diagnostics.pop(path, {}):
            self.send_diagnostics(where)

    def changed(self, path, text):
        self.open_files[path] = text
        self.background.clear()
        self.stale |= set(self.analyses)  # what imports it may read it differently now
        self.analysis(path, force=True)
        # The other open programs that read it: their diagnostics in it moved.
        for other, analysis in list(self.analyses.items()):
            if other != path and path in analysis.by_file:
                self.analysis(other, force=True)

    def analysis(self, path, force=False):
        """The analysis of the program whose main file is path, made again if
        a file changed since; and its diagnostic published."""
        if not force and path in self.analyses and path not in self.stale:
            return self.analyses[path]
        result, error = analyze(path, self.open_files, self.lib_dirs)
        self.stale.discard(path)
        if result is not None:
            self.analyses[path] = result
        self.publish(path, error, result.copy_hints() if result is not None and not error else {})
        return self.analyses.get(path)

    def publish(self, path, error, hints=None):
        """The error, in the file it is in, and where a change may copy, in the
        files that are open; earlier ones of this program replaced."""
        by_file = {path: []}
        for where, found in (hints or {}).items():
            if where != path and where not in self.open_files:
                continue
            lines = self.text_of(where).split("\n")
            for row, col, length, message in found:
                text = lines[row] if row < len(lines) else ""
                by_file.setdefault(where, []).append({
                    "range": {"start": {"line": row, "character": utf16_col(text, col)},
                              "end": {"line": row, "character": utf16_col(text, col + length)}},
                    "severity": 3,
                    "source": "noreturn copies",
                    "message": message,
                })
        if error:
            where, row, message, calls = error
            lines = self.open_files.get(where)
            if lines is None:
                try:
                    with open(where) as f:
                        lines = f.read()
                except OSError:
                    lines = ""
            text = lines.split("\n")[row] if row < len(lines.split("\n")) else ""
            start = len(text) - len(text.lstrip("\t"))
            by_file.setdefault(where, []).append({
                "range": {"start": {"line": row, "character": start},
                          "end": {"line": row, "character": utf16_col(text, len(text))}},
                "severity": 1,
                "source": "noreturn",
                "message": message,
                # The calls that gave the class that failed: each one a click away.
                "relatedInformation": [
                    {"location": {"uri": path_to_uri(call_path),
                                  "range": {"start": {"line": call_row, "character": 0},
                                            "end": {"line": call_row, "character": 0}}},
                     "message": what}
                    for call_path, call_row, what in calls],
            })
        before = self.diagnostics.get(path, {})
        self.diagnostics[path] = {where: found for where, found in by_file.items() if found}
        for where in {**before, **by_file}:
            self.send_diagnostics(where)

    def send_diagnostics(self, where):
        """A file's diagnostics: what every open program reports in it, each once."""
        merged, seen = [], set()
        for files in self.diagnostics.values():
            for diagnostic in files.get(where, ()):
                key = json.dumps(diagnostic, sort_keys=True)
                if key not in seen:
                    seen.add(key)
                    merged.append(diagnostic)
        self.send({"method": "textDocument/publishDiagnostics",
                   "params": {"uri": path_to_uri(where), "diagnostics": merged}})

    # -- queries

    def lookup(self, params):
        """The analysis and the occurrence a request's position is on."""
        path = uri_to_path(params["textDocument"]["uri"])
        if path not in self.open_files:
            return None, None
        analysis = self.analysis(path)
        if analysis is None:
            return None, None
        row = params["position"]["line"]
        lines = analysis.read_lines(path)
        text = lines[row] if row < len(lines) else ""
        col = code_point_col(text, params["position"]["character"])
        return analysis, analysis.at(path, row, col)

    def location(self, analysis, path, row, col, length):
        text = analysis.read_lines(path)[row]
        return {"uri": path_to_uri(path),
                "range": {"start": {"line": row, "character": utf16_col(text, col)},
                          "end": {"line": row, "character": utf16_col(text, col + length)}}}

    def on_textDocument_definition(self, params):
        analysis, occurrence = self.lookup(params)
        if analysis is None:
            return None
        found = []  # (the analysis it is in, place)
        if occurrence is not None:
            found = [(analysis, place) for place in self.definitions_of(analysis, occurrence)]
        if not found:
            # Code its own program never reaches, such as a library method only
            # the files importing it call: what it means there.
            path = uri_to_path(params["textDocument"]["uri"])
            row, col = occurrence_position(analysis, path, params["position"]) if occurrence is None \
                else (occurrence.row, occurrence.col)
            for other in self.importing_programs(path):
                spot = other.at(path, row, col)
                if spot is not None:
                    found += [(other, place) for place in self.definitions_of(other, spot)
                              if place not in [p for _, p in found]]
        return [self.location(owner, *place) for owner, place in found] or None

    @staticmethod
    def definitions_of(analysis, occurrence):
        places = []
        for symbol in sorted(occurrence.symbols, key=repr):
            for place in analysis.definitions.get(symbol, ()):
                if place not in places:
                    places.append(place)
        return places

    def importing_programs(self, path):
        """The programs of the other workspace files that import path, directly
        or through a file that names it: each one's analysis."""
        stem = os.path.splitext(os.path.basename(path))[0]
        names_it = re.compile(rf'"(?:[^"]*/)?{re.escape(stem)}"')
        for other_path in self.workspace_files():
            if other_path == path:
                continue
            if path != os.path.realpath(PRELUDE_PATH) and not names_it.search(self.text_of(other_path)):
                continue
            other = self.background_analysis(other_path)
            if other is not None and path in other.by_file:
                yield other

    def elsewhere(self, analysis, params):
        """What is at a request's position in the programs of the files that
        import its file, for code its own program never reaches: each
        (analysis, occurrence)."""
        path = uri_to_path(params["textDocument"]["uri"])
        row, col = occurrence_position(analysis, path, params["position"])
        for other in self.importing_programs(path):
            spot = other.at(path, row, col)
            if spot is not None:
                yield other, spot

    def on_textDocument_references(self, params):
        analysis, occurrence = self.lookup(params)
        if analysis is None:
            return None
        main = uri_to_path(params["textDocument"]["uri"])
        pairs = [(analysis, occurrence)] if occurrence is not None else list(self.elsewhere(analysis, params))
        if not pairs:
            return None
        include = params.get("context", {}).get("includeDeclaration", True)
        found, places = set(), set()
        for owner, spot in pairs:
            found |= {(owner, place) for place in owner.references(spot.symbols, include)}
            places |= owner.defined_at(spot.symbols)
        # Files that import this one are programs of their own: each that names
        # the symbol is analyzed, and its uses of what is defined at the same
        # place are its references.
        analysis, occurrence = pairs[0]
        path, = {p for p, spots in analysis.by_file.items() if occurrence in spots.values()} or {main}
        word = analysis.read_lines(path)[occurrence.row][occurrence.col:occurrence.col + occurrence.length]
        pattern = re.compile(rf"(?<![\w]){re.escape(word)}(?![\w])")
        seen = {place for _, place in found}
        for other_path in self.workspace_files() if places else ():
            if other_path == main or not pattern.search(self.text_of(other_path)):
                continue
            other = self.background_analysis(other_path)
            if other is None:
                continue
            for place in other.references(other.defined_symbols(places), include):
                if place not in seen:
                    seen.add(place)
                    found.add((other, place))
        places_found = {}
        for owner, place in found:
            places_found.setdefault(place, owner)
        return [self.location(owner, *place) for place, owner in sorted(places_found.items())]

    def background_analysis(self, path):
        """The analysis of the program whose main file is path, for references
        only: no diagnostics. None if it doesn't compile."""
        def newest(analysis):
            times = [os.path.getmtime(p) for p in analysis.by_file if os.path.exists(p)]
            return max(times, default=0)
        kept = self.background.get(path)
        if kept is not None and newest(kept[0]) <= kept[1]:
            return kept[0]
        if path in self.analyses and path not in self.stale:
            return self.analyses[path]
        try:
            result, _ = analyze(path, self.open_files, self.lib_dirs)
        except Exception:  # a file that isn't a program: nothing to find in it
            return None
        if result is not None:
            self.background[path] = (result, newest(result))
        return result

    def on_textDocument_hover(self, params):
        analysis, occurrence = self.lookup(params)
        if analysis is None:
            return None
        if occurrence is None:
            analysis, occurrence = next(self.elsewhere(analysis, params), (None, None))
            if occurrence is None:
                return None
        text = analysis.hover(occurrence)
        if text is None:
            return None
        path = uri_to_path(params["textDocument"]["uri"])
        return {"contents": {"kind": "markdown", "value": text},
                "range": self.location(analysis, path, occurrence.row, occurrence.col, occurrence.length)["range"]}


    # -- symbols

    def text_of(self, path):
        if path in self.open_files:
            return self.open_files[path]
        with open(path, encoding="utf-8") as f:
            return f.read()

    def symbol_information(self, path, text, symbol):
        name, kind, row, col, container = symbol
        line = text.split("\n")[row]
        start = utf16_col(line, col)
        information = {"name": name, "kind": kind, "location": {
            "uri": path_to_uri(path),
            "range": {"start": {"line": row, "character": start},
                      "end": {"line": row, "character": utf16_col(line, col + len(name))}}}}
        if container:
            information["containerName"] = container
        return information

    def on_textDocument_documentSymbol(self, params):
        path = uri_to_path(params["textDocument"]["uri"])
        text = self.text_of(path)
        return [self.symbol_information(path, text, symbol) for symbol in symbols_of(text)]

    def workspace_files(self):
        """Every .noreturn file in the workspace, and the prelude."""
        files = {PRELUDE_PATH}
        for root in self.roots:
            for folder, subfolders, names in os.walk(root):
                subfolders[:] = [d for d in subfolders if not d.startswith(".")
                                 and d not in ("build", "node_modules")]
                files.update(os.path.abspath(os.path.join(folder, n)) for n in names if n.endswith(".noreturn"))
        files.update(self.open_files)
        return sorted(files)

    def on_workspace_symbol(self, params):
        """Symbols whose name contains the query, ignoring case; a class's own
        name or a method's Class.name both match."""
        query = (params.get("query") or "").lower()
        found = []
        for path in self.workspace_files():
            try:
                text = self.text_of(path)
            except OSError:
                continue
            for symbol in symbols_of(text):
                name, container = symbol[0], symbol[4]
                full = f"{container}.{name}" if container else name
                if query in full.lower():
                    found.append(self.symbol_information(path, text, symbol))
        return found


def main(argv):
    lib_dirs, rest = [], iter(argv[1:])
    for a in rest:
        if a == "-I":
            lib_dirs.append(next(rest, ""))
        elif a.startswith("-I"):
            lib_dirs.append(a[2:])
        elif a == "--stdio":  # what editors pass; stdio is the only transport
            pass
        else:
            print("usage: noreturn_lsp.py [-I library-dir]...", file=sys.stderr)
            return 2
    Server(lib_dirs).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
