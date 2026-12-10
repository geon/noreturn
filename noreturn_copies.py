"""noreturn_copies.py: where a change may copy what it changes.

Storing a value shares it: let, :=, push, put, a field store, send, yield,
and an element or field read into a local all keep a second reference to the
same buffer. A change to a buffer held twice copies it first. Nothing is moved
on its last use, so after `let b a`, a change to either copies, for as long as
both live. A method or block changes its own copy of a parameter (arguments
are borrowed), and its own copy of a value it names from outside.

copy_hints walks each method body and each file's top level in order, keeping
which variables may hold a buffer another variable holds too, and returns each
change that may copy, with where the buffer was shared: so the code can be
reordered to avoid the copy. A block given to a method that may run it more
than once is walked twice; any block is joined with its not running.

A method sent to a value changes what its bodies change in their receiver,
and no more: each method name has a summary of the receiver's paths its
bodies change in place or replace, found before the walk. A path a body has
replaced is its own from there on, so changing it after copies nothing of the
caller's: a method that starts with `items := Ints` and then pushes replaces
the caller's array, and leaves it untouched."""

from noreturnc import BUILTINS, Index, is_hidden, OPERATORS, let_targets
from noreturn_emit import c_names, changed_names

# What a message stores of its arguments: their positions.
# concat shares the source's elements, not the source: counted as push, cautiously.
STORES = {":=": (0,), "push": (0,), "put": (1,), "concat": (0,)}
LITERAL_NAMES = ("true", "false", "nil")
ANY_INDEX = "[]"
BOXED = "<box>"  # the step from a box to the value a match case narrowed it to
# How long a summarized path may grow: a method that recurses into a deeper
# path each time is summarized as changing anything below this.
SUMMARY_DEPTH = 4
# Control statements that change a variable they name, and which arguments name it.
CONTROL_CHANGES = {"for": (0,), "receive": (0, 1), "call": (2,), "yield": (1,), "match": None}


class Share:
    """Why a variable may share a buffer: level "own" (its own buffer) or
    "inner" (one inside it, at path: field names, and ANY_INDEX for an
    element); held by the variable holder (a key), at held (a path in it), or
    for good (None); said in why, from line."""

    def __init__(self, level, holder, why, line, path=(), held=()):
        self.level, self.holder, self.why, self.line, self.path = level, holder, why, line, path
        self.held = held

    def key(self):
        return (self.level, self.holder, self.path)


class Place:
    """Where a path ends: the variable it starts in (key and name, and the
    scope it lives in), and the steps from that variable, each a field name or
    ANY_INDEX, with the classes along it: classes[0] is the variable's."""

    def __init__(self, key, name, scope, classes, steps, captured=False):
        self.key, self.name, self.scope = key, name, scope
        self.classes, self.steps = classes, steps
        self.captured = captured  # a variable of an enclosing scope, named directly: its own copy

    def whole(self):
        return not self.steps

    def inside(self, cls):
        """The Place of an element of this one, holding a value of cls."""
        return Place(self.key, self.name, self.scope, self.classes + [cls], self.steps + [ANY_INDEX],
                     self.captured)


def under(path, steps):
    """Whether the buffer at steps is the one at path, or inside it."""
    return len(path) <= len(steps) and all(p == s or ANY_INDEX in (p, s) for p, s in zip(path, steps))


class Walk:
    def __init__(self, checker):
        self.checker = checker
        self.classes = checker.classes
        self.hints = {}  # (file, line, col) -> (line, col, message)
        self.block_scopes = {}
        for (arg_id, _), scopes in checker.block_scopes.items():
            self.block_scopes.setdefault(arg_id, []).extend(scopes)
        self.bodies = []  # every method: (name, params, statements)
        for module in checker.modules:
            for s in module.stmts:
                for m in s.msgs if s.target[0] == "class" else []:
                    if m.name == "define" and m.args and m.args[-1].kind == "block":
                        self.bodies.append((m.args[0].val, *m.args[-1].val))
        self.names = {name for name, _, _ in self.bodies}
        self.may_store = self.fixpoint(self.keeps)
        self.repeats = self.fixpoint(lambda p, stmts, found: self.runs(p, stmts, False, found))
        self.iterates = self.fixpoint(self.walks_through)
        self.replaces, self.receiver_changes = self.summarize()

    # -- classes

    def buffer(self, cls):
        """Whether a value of cls is a counted buffer: copied on a change while shared."""
        return isinstance(cls, str) and (self.classes.is_array(cls) or self.classes.is_generator(cls)
                                         or self.classes.dynamic(cls))

    def managed(self, cls, seen=()):
        """Whether a value of cls holds a buffer: is one, or a record with one in a field."""
        if self.buffer(cls):
            return True
        if isinstance(cls, str) and self.classes.is_record(cls) and cls not in seen:
            return any(self.managed(f, seen + (cls,)) for _, f in self.classes.fields.get(cls, []))
        return False

    def inner_paths(self, cls):
        """Where a value of cls holds buffers inside it: each field that does, or
        any element."""
        if isinstance(cls, str) and self.classes.is_array(cls):
            return [(ANY_INDEX,)] if self.managed(self.classes.element(cls)) else []
        if isinstance(cls, str) and self.classes.is_record(cls):
            return [(name,) for name, f in self.classes.fields.get(cls, []) if self.managed(f)]
        return []

    def holds_inside(self, cls):
        """Whether a value of cls holds buffers inside it: an array of them, a record with one."""
        if isinstance(cls, str) and self.classes.is_array(cls):
            return self.managed(self.classes.element(cls))
        return isinstance(cls, str) and self.classes.is_record(cls) and self.managed(cls)

    # -- names

    def key_of(self, scope, name):
        """The variable name means in scope, as the language server's symbol for
        it (or its scope and name); and the scope it lives in."""
        found = scope
        while found is not None and name not in found.vars:
            found = found.parent
        if found is None:
            return None, None
        return self.checker.value_symbols.get((id(found), name), ("scope", id(found), name)), found

    def place(self, scope, root, segs, node=None):
        """The Place a path names, or None; node is what its narrowing is
        recorded under, if not segs."""
        if root == "frame":
            cls, key, name, home = self.checker.frame_class(scope), None, "frame", scope
        else:
            key, home = self.key_of(scope, root)
            if key is None:
                return None
            cls, name = home.vars[root], root
        node = segs if node is None else node
        found = self.checker.narrowed.get(id(node))
        narrow = found[1] if found is not None and found[0] is node else {}
        classes, steps, framed = [cls], [], False
        if -1 in narrow:  # the variable itself: its box, then the value in it
            cls = narrow[-1]
            steps.append(BOXED)
            classes.append(cls)
        for k, g in enumerate(segs):
            if cls in self.classes.frames:  # through a frame: the variable itself, changed in place
                home, framed = self.classes.frames[cls], True
                if g not in home.vars:
                    return None
                key, _ = self.key_of(home, g)
                cls = home.vars[g]
                name = g if not is_hidden(g) else name
                classes, steps = [cls], []
                if k in narrow:  # a match case's: the value in the box, a level inside it
                    cls = narrow[k]
                    steps.append(BOXED)
                    classes.append(cls)
                continue
            if self.classes.is_array(cls) and g != "length":
                cls = self.classes.element(cls)
                steps.append(ANY_INDEX)
            elif self.classes.is_record(cls) and self.classes.field(cls, g):
                cls = self.classes.field(cls, g)[1]
                steps.append(g)
            elif cls in self.classes.closed and self.classes.shared_field(cls, g):
                # A field every class of the union has: in the box, a level inside it.
                steps.append(BOXED)
                classes.append(self.classes.closed[cls][0])
                cls = self.classes.shared_field(cls, g)
                steps.append(g)
            else:
                return None  # .length, .yielded, .done: read, never changed
            classes.append(cls)
            if k in narrow:
                cls = narrow[k]
                steps.append(BOXED)
                classes.append(cls)
        if key is None:
            return None
        return Place(key, name, home, classes, steps, captured=not framed and home is not scope)

    def arg_place(self, scope, a):
        if a.kind == "path":
            return self.place(scope, a.val[0], a.val[1])
        if a.kind == "name" and a.val not in LITERAL_NAMES and not a.val[0].isupper():
            return self.place(scope, a.val, [], a)
        return None

    # -- what methods do with their parameters, by name

    def fixpoint(self, test):
        """{(method name, argument position)} for which test(parameter,
        statements, found so far) holds in some method of that name. The
        receiver is position -1."""
        found = set()
        while True:
            before = len(found)
            for name, params, stmts in self.bodies:
                for k, p in enumerate(params):
                    if (name, k - 1) not in found and test(p, stmts, found):
                        found.add((name, k - 1))
            if len(found) == before:
                return found

    def keeps(self, p, stmts, stores):
        """Whether the parameter p may be stored: kept after the method ends."""
        for s in stmts:
            if s.let and s.let[1].kind == "name" and s.let[1].val == p:
                return True
            for m in s.msgs:
                for k, a in enumerate(m.args):
                    if a.kind == "block":
                        if self.keeps(p, a.val[1], stores):
                            return True
                    elif a.kind == "name" and a.val == p:
                        if m.name is None or k in STORES.get(m.name, ()) or (m.name, k) in stores:
                            return True
                        if s.target == ("control",) and m.name in ("send", "call", "yield"):
                            return True
        return False

    def runs(self, p, stmts, looping, repeats):
        """Whether the block parameter p may run more than once: in a loop, or
        given to a method that may."""
        for s in stmts:
            for m in s.msgs:
                control = s.target == ("control",)
                for k, a in enumerate(m.args):
                    if a.kind == "block":
                        again = looping or (control and m.name in ("loop", "for")) or (m.name, k) in repeats
                        if self.runs(p, a.val[1], again, repeats):
                            return True
                    elif a.kind == "name" and a.val == p and (looping or (m.name, k) in repeats):
                        return True
        return False

    def walks_through(self, p, stmts, iterates):
        """Whether a for steps through the parameter p, holding it till it ends."""
        for s in stmts:
            for m in s.msgs:
                if s.target == ("control",) and m.name == "for" and m.args[1].kind == "name" \
                        and m.args[1].val == p:
                    return True
                for k, a in enumerate(m.args):
                    if a.kind == "block" and self.walks_through(p, a.val[1], iterates):
                        return True
                    if a.kind == "name" and a.val == p and (m.name, k) in iterates:
                        return True
                if s.target[0] == "var" and s.target[1] == p and (m.name, -1) in iterates:
                    return True
        return False

    # -- what methods change in their receiver, by name

    def summarize(self):
        """The names whose every body replaces its whole receiver before
        changing it; and for each name, {(kind, steps)}: the receiver's paths
        its bodies may change, kind "replace" (:= at that path), "change" (in
        place, at that path) or "deep" (anything at or below it)."""
        replaces = set()
        while True:
            found = {name for name in self.names
                     if all(params and self.replaced_first(params[0], stmts, replaces)
                            for n, params, stmts in self.bodies if n == name)}
            if found == replaces:
                break
            replaces = found
        changes = {}
        while True:
            before = {name: set(items) for name, items in changes.items()}
            for name, params, stmts in self.bodies:
                items = changes.setdefault(name, set())
                if params:
                    items |= self.changes_in(params[0], stmts, changes, replaces, set(), True)
            if changes == before:
                return replaces, changes

    def replaced_first(self, receiver, stmts, replaces):
        """Whether the statements replace the whole receiver, unconditionally,
        before anything else changes it."""
        for s in stmts:
            if s.target[0] == "var" and s.target[1] == receiver:
                first = s.msgs[0].name if s.msgs else None
                return first == ":=" or first in replaces
            if s.target == ("control",) or (s.target[0] == "path" and s.target[1] == receiver):
                return False
            if any(a.kind == "block" and self.aliases(a, receiver, ()) for m in s.msgs for a in m.args):
                return False
        return False

    @staticmethod
    def steps_of(segs):
        return tuple(ANY_INDEX if isinstance(g, Index) else g for g in segs)

    def aliases(self, block, receiver, prefix):
        """How a block writes the method's receiver, written as the path
        receiver.prefix outside it: (root, prefix) inside it, or None if the
        block can't reach it. A destructured name is a path through the
        block's hidden parameter to the name outside it: `search.depth` is
        receiver__.search.depth, and in a block nested in that one,
        receiver__.receiver__.search.depth."""
        params = block.val[0]
        if params is None:
            return receiver, prefix
        named = prefix[-1] if prefix else receiver
        for hidden, names in getattr(block, "destructures", {}).items():
            if names == "*" or named in names:
                return hidden, (receiver,) + tuple(prefix)
        if params[0] == receiver and not prefix:
            return receiver, prefix  # the block's own receiver: may be it
        return None

    def changes_in(self, receiver, stmts, changes, replaces, replaced, top, prefix=()):
        """{(kind, steps)}: what stmts change of receiver, past what is in
        replaced, the paths already replaced (added to, at the top level).
        In a block, the receiver is written receiver.prefix."""
        items = set()

        def steps_from(segs):
            """The steps from the method's receiver a path written from root
            takes, or None if it doesn't start at it."""
            steps = self.steps_of(segs)
            return steps[len(prefix):] if steps[:len(prefix)] == tuple(prefix) else None

        def add(kind, steps):
            if any(steps[:len(r)] == r for r in replaced):
                return  # its own by now
            if len(steps) > SUMMARY_DEPTH:
                kind, steps = "deep", steps[:SUMMARY_DEPTH]
            items.add((kind, steps))

        for s in stmts:
            if s.target == ("control",):
                for m in s.msgs:
                    named = CONTROL_CHANGES.get(m.name, ())
                    args = m.args[2::3] if named is None else [m.args[k] for k in named if k < len(m.args)]
                    if not prefix and any(a.kind == "name" and a.val == receiver for a in args):
                        add("deep", ())
                    if m.name == "c" and (prefix[-1] if prefix else receiver) in c_names(m.args[0].val):
                        add("deep", ())  # C text: anything it names
            elif s.target[0] in ("var", "path") and s.target[1] == receiver and \
                    steps_from(s.target[2] if s.target[0] == "path" else []) is not None:
                steps = steps_from(s.target[2] if s.target[0] == "path" else [])
                for m in s.msgs:
                    if m.name is None:
                        add("deep", steps)
                        break
                    if m.name == ":=":
                        add("replace", steps)
                    elif m.name in self.names:
                        for kind, inner in changes.get(m.name, ()):
                            add(kind, steps + inner)
                    else:
                        add("change", steps)
                    if top and (m.name == ":=" or m.name in replaces):
                        replaced.add(steps)
            for m in s.msgs:
                for a in m.args:
                    inside = self.aliases(a, receiver, prefix) if a.kind == "block" else None
                    if inside is not None:
                        items |= self.changes_in(inside[0], a.val[1], changes, replaces, set(replaced), False,
                                                 inside[1])
        return items

    def extend(self, place, steps):
        """The Place steps further into place, or None if they can't be followed."""
        cls, classes, path = place.classes[-1], list(place.classes), list(place.steps)
        for g in steps:
            if not isinstance(cls, str):
                return None
            if cls in self.classes.closed:  # the box, then the member with that field
                member = next((c for c in self.classes.closed[cls]
                               if self.classes.is_record(c) and self.classes.field(c, g)), None)
                if member is None:
                    return None
                path.append(BOXED)
                classes.append(member)
                cls = member
            if self.classes.is_array(cls) and g == ANY_INDEX:
                cls = self.classes.element(cls)
            elif self.classes.is_record(cls) and self.classes.field(cls, g):
                cls = self.classes.field(cls, g)[1]
            else:
                return None
            path.append(g)
            classes.append(cls)
        return Place(place.key, place.name, place.scope, classes, path, place.captured)

    def send_method(self, state, place, message, line, col, frame):
        """place is sent message, a method: it changes what the method's bodies change."""
        items = self.receiver_changes.get(message, set())
        resolved = [(kind, self.extend(place, steps)) for kind, steps in items]
        if any(sub is None for _, sub in resolved):
            self.change(state, place, message, line, col, frame)  # can't tell where: anywhere
            return
        # A replacement may not happen: only one every body makes first lets
        # go of what place held.
        for kind, sub in resolved:
            if kind == "replace":
                self.change(state, sub, ":=", line, col, frame, certain=False)
            else:
                self.change(state, sub, message, line, col, frame, deep=kind == "deep")
        if message in self.replaces:
            self.forget(state, [place.key] if place.whole() else [])
            if not place.whole():
                self.change(state, place, ":=", line, col, frame)

    def given(self, state, key, cls, why, line):
        """key, a parameter, holds what its caller holds too: changing it copies."""
        if self.buffer(cls):
            self.add(state, key, Share("own", None, why, line))
        for path in self.inner_paths(cls):
            self.add(state, key, Share("inner", None, why, line, path))

    def steps_generator(self, source, line, col):
        """A for steps its own copy of a generator, so the variable stays as it was."""
        if source.whole() and isinstance(source.classes[0], str) and self.classes.is_generator(source.classes[0]):
            self.hint(line, col, f"copies {source.name}: a for steps its own copy of a generator, "
                                 f"so {source.name} stays as it was; step it instead to use it up")

    def hold_while(self, state, source, loop, line):
        """source is held by a loop stepping through it, until loop ends."""
        why = "the loop stepping through it holds it until it ends"
        if source.whole() and self.buffer(source.classes[0]):
            self.add(state, source.key, Share("own", loop, why, line))
        elif not source.whole():
            self.add(state, source.key, Share("inner", loop, why, line, tuple(source.steps)))

    # -- state: key -> [Share]

    @staticmethod
    def join(*states):
        out = {}
        for state in states:
            for key, shares in state.items():
                for share in shares:
                    Walk.add(out, key, share)
        return out

    @staticmethod
    def add(state, key, share):
        mine = state.setdefault(key, [])
        if all(share.key() != other.key() for other in mine):
            mine.append(share)

    @staticmethod
    def forget(state, keys):
        """The variables keys end, or are replaced: what they held is let go."""
        for key in keys:
            state.pop(key, None)
        for key in list(state):
            state[key] = [s for s in state[key] if s.holder not in keys]

    @staticmethod
    def written(place):
        """A Place as a path, as far as it names fields: search.gameState."""
        fields = [g for g in place.steps if g not in (BOXED, ANY_INDEX)]
        return ".".join([place.name] + fields) if ANY_INDEX not in place.steps else place.name

    def share(self, state, target, source, line, why=None):
        """The value source names goes into target too: both hold it now. With
        no source, target holds it with something that never lets go: why says what."""
        cls = (source or target).classes[-1]
        if not self.managed(cls):
            return
        for here, there in ((target, source), (source, target)):
            if here is None:
                continue
            holder = there.key if there is not None else None
            held = tuple(there.steps) if there is not None else ()
            said = why if there is None else f"{self.written(there)} holds it too"
            if not here.whole():
                self.add(state, here.key, Share("inner", holder, said, line, tuple(here.steps), held))
                continue
            mine = here.classes[-1]
            if mine != cls and isinstance(mine, str) and mine in self.classes.closed:
                # Boxed as it went in: the box is new, what is inside the value is shared.
                for path in self.inner_paths(cls):
                    self.add(state, here.key, Share("inner", holder, said, line, (BOXED,) + path, held))
                continue
            if self.buffer(cls):
                self.add(state, here.key, Share("own", holder, said, line, (), held))
            for path in self.inner_paths(cls):
                self.add(state, here.key, Share("inner", holder, said, line, path, held))

    # -- changes

    def understands(self, cls, message):
        """Whether message to a value of cls is a method: its class's, or, to a
        closed Object, one every class it may hold has."""
        return isinstance(cls, str) and bool(self.classes.find_method(cls, message)
                                             or self.classes.shared_method(cls, message))

    def change(self, state, place, message, line, col, frame, deep=None, certain=True):
        """place is changed by message: hint where that may copy. deep: whether
        anything inside it may change too; by default, if message is a method.
        certain: whether a := does replace it, letting go of what it held."""
        last = len(place.classes) - 1
        touched = [k for k, cls in enumerate(place.classes)
                   if self.buffer(cls) and (k < last or message != ":=")]
        if deep is None:
            deep = self.understands(place.classes[-1], message)
        if deep and self.holds_inside(place.classes[-1]):
            touched.append(last + 1)  # a method may change anything inside what it is sent to
        if message == ":=" and certain and place.steps and ANY_INDEX not in place.steps:
            # A field replaced: what it held, and what was inside that, is let go,
            # here and by whoever it shared it with.
            state[place.key] = [s for s in state.get(place.key, [])
                                if not (s.level == "inner" and s.path and under(place.steps, s.path))]
            for other in list(state):
                state[other] = [s for s in state[other]
                                if not (s.holder == place.key and s.held and under(place.steps, s.held))]
        if not touched and not (self.managed(place.classes[0]) and message != ":="):
            return
        if place.captured:
            self.hint(line, col, f"copies {place.name}: {frame} changes its own copy of a value it names "
                                 "from outside; reach it through the frame, or make it the receiver")
            return
        shares = state.get(place.key, [])
        if 0 in touched:
            own = [s for s in shares if s.level == "own"]
            if own:
                self.hint(line, col, self.said(place.name, own[0]))
                # Copied: the buffer it shared is the others' alone now. What is
                # inside it, the copy shares still.
                state[place.key] = [s for s in shares if s.level != "own"]
                alone = ("own",) if self.holds_inside(place.classes[0]) else ("own", "inner")
                for other in list(state):
                    state[other] = [s for s in state[other] if not (s.holder == place.key and s.level in alone)]
                return
        # A buffer changed along the path holds what is shared inside it; one
        # changed anywhere below the place holds only what is shared below it.
        inner = [s for s in shares if s.level == "inner"
                 and any(k > 0 and (under(place.steps, s.path) if k > last else under(s.path, place.steps[:k]))
                         for k in touched)]
        if inner:
            self.hint(line, col, self.said(place.name, inner[0], inside=True))

    @staticmethod
    def said(name, share, inside=False):
        what = f"a value inside {name}" if inside else name
        verb = "copies" if share.holder is None else "may copy"
        return f"{verb} {what}: {share.why} (line {int(share.line)})"

    def hint(self, line, col, message):
        if line is not None and col is not None:
            self.hints.setdefault((getattr(line, "file", None), int(line), col), (line, col, message))

    # -- walking

    def walk_method(self, block, scope):
        params, stmts = block.val
        changed = changed_names(stmts, set())
        state = {}
        for p in params[1:]:
            key, _ = self.key_of(scope, p)
            owned = p in changed or scope.frame_class is not None  # a frame given on may change any
            if key is not None and owned:
                self.given(state, key, scope.vars.get(p), f"{p} is a parameter: arguments are borrowed, "
                                                          "so the method changes its own copy", block.line)
        name = getattr(scope, "method_name", None)
        self.walk(stmts, state, f"the method {name}" if name else "the format")

    def walk(self, stmts, state, frame):
        for s in stmts:
            scope = self.checker.stmt_scopes.get(id(s), (None,))[0]
            if scope is not None:  # else never checked: nothing calls it
                self.statement(s, scope, state, frame)
        return state

    def run_block(self, block, state, frame, repeated):
        """state after a block that may not run, may run once, or, repeated, more."""
        scopes = self.block_scopes.get(id(block), [])
        scope = scopes[0] if scopes else None
        once = self.block_once(block, scope, dict_copy(state), frame)
        if not repeated:
            return self.join(state, once)
        return self.join(state, once, self.block_once(block, scope, dict_copy(once), frame))

    def block_once(self, block, scope, state, frame):
        params, stmts = block.val
        mine = []
        if scope is not None:
            changed = changed_names(stmts, set())
            for p in params[1:]:
                key, _ = self.key_of(scope, p)
                mine.append(key)
                owned = p in changed or scope.frame_class is not None
                if owned and key is not None:
                    self.given(state, key, scope.vars.get(p), f"{p} is a parameter: the block changes its own "
                                                              "copy of what it is given", block.line)
            for name in let_targets(stmts, []):
                key, home = self.key_of(scope, name)
                if home is scope:
                    mine.append(key)
        self.walk(stmts, state, "a block" if frame == "top" else frame)
        self.forget(state, [k for k in mine if k is not None])
        return state

    def statement(self, s, scope, state, frame):
        kind = s.target[0]
        if kind in ("class", "import"):
            return
        if kind == "control":
            for m in s.msgs:
                self.control(m, scope, state, frame)
            return
        col = s.col
        if s.let:
            name, value = s.let
            target = self.place(scope, name, [])
            if target is not None:
                self.forget(state, [target.key])
                self.assign(state, scope, target, value, s.line)
            col = s.let_col
        place = self.place(scope, s.target[1], s.target[2] if kind == "path" else [],
                           None if kind == "path" else s.target)
        for m in s.msgs:
            if m.name is None:  # never split into messages: never checked
                return
            loop = ("loop", id(m))
            if place is not None:
                if m.name == ":=" and place.whole():
                    self.forget(state, [place.key])
                    self.assign(state, scope, place, m.args[0], s.line)
                    continue
                if m.name in self.names and self.understands(place.classes[-1], m.name):
                    self.send_method(state, place, m.name, s.line, col, frame)
                else:
                    self.change(state, place, m.name, s.line, col, frame)
            if any(a.kind == "block" for a in m.args):  # held from here: the blocks run inside the loop
                if place is not None and (m.name, -1) in self.iterates:
                    self.hold_while(state, place, loop, s.line)
                    self.steps_generator(place, s.line, col)
                for k, a in enumerate(m.args):
                    source = self.arg_place(scope, a) if (m.name, k) in self.iterates else None
                    if source is not None:
                        self.hold_while(state, source, loop, s.line)
                        self.steps_generator(source, s.line, a.col)
            for k, a in enumerate(m.args):
                if a.kind == "block":
                    if a.val[0] is not None:
                        self.run_block(a, state, frame, (m.name, k) in self.repeats or m.name not in self.names)
                    continue
                stored = k in STORES.get(m.name, ()) or (
                    m.name not in BUILTINS and m.name not in OPERATORS and (m.name, k) in self.may_store)
                if stored and place is not None:
                    source = self.arg_place(scope, a)
                    if source is not None:
                        self.share(state, place if m.name == ":=" else place.inside(source.classes[-1]),
                                   source, s.line)
            self.forget(state, [loop])

    def assign(self, state, scope, target, value, line):
        """target, a whole variable, becomes value."""
        if value.kind == "str":
            return  # a literal's bytes go into a buffer of its own either way: nothing to avoid
        source = self.arg_place(scope, value)
        if source is not None:
            self.share(state, target, source, line)

    def control(self, m, scope, state, frame):
        a = m.args
        if m.name in ("if", "unless", "ifElse"):
            for body in a[1:]:
                state.update(self.join(state, self.walk(body.val[1], dict_copy(state), frame)))
        elif m.name in ("loop", "for"):
            body = a[0] if m.name == "loop" else a[2]
            if m.name == "for":
                variable, source = self.place(scope, a[0].val, []), self.arg_place(scope, a[1])
                if variable is not None and source is not None and self.classes.is_array(source.classes[-1]):
                    self.forget(state, [variable.key])
                    self.share(state, variable, source.inside(variable.classes[0]), m.line)
                if source is not None:
                    self.hold_while(state, source, ("loop", id(m)), m.line)
                    self.steps_generator(source, m.line, a[1].col)
            once = self.walk(body.val[1], dict_copy(state), frame)
            twice = self.walk(body.val[1], dict_copy(once), frame)
            state.update(self.join(state, once, twice))
            self.forget(state, [("loop", id(m))])
        elif m.name in ("send", "call", "yield"):
            for value in a[:1] if m.name == "yield" else a[1:2]:
                source = self.arg_place(scope, value)
                if source is not None:
                    self.share(state, source, None, m.line, "it was yielded" if m.name == "yield" else "it was sent")
        elif m.name == "receive":  # what comes in, its sender may hold still
            for variable in a[:1]:
                target = self.place(scope, variable.val, [])
                if target is not None:
                    self.forget(state, [target.key])
                    self.share(state, target, None, m.line, "it was received: its sender may hold it too")
        elif m.name == "match":
            for variable, body in zip(a[2::3], a[3::3]):
                if variable.val:
                    target = self.place(scope, variable.val, [])
                    if target is not None:
                        self.forget(state, [target.key])
                        self.share(state, target, None, m.line, "a match case gets a copy of what the box holds")
                if body.kind == "block":
                    state.update(self.join(state, self.walk(body.val[1], dict_copy(state), frame)))


def dict_copy(state):
    return {key: list(shares) for key, shares in state.items()}


def copy_hints(checker):
    """[(line, col, message)]: each change that may copy, in every file checked."""
    walk = Walk(checker)
    for module in checker.modules:
        walk.walk(module.stmts, {}, "top")
        for s in module.stmts:
            for m in s.msgs if s.target[0] == "class" else []:
                block = m.args[-1] if m.name == "define" and m.args else None
                instances = checker.method_instances.get(id(block)) if block is not None else None
                if instances:
                    walk.walk_method(block, instances[0][2])
    walked = set()
    for block, scope in checker.format_scopes.values():
        if scope is not None and id(block) not in walked:
            walked.add(id(block))
            walk.walk_method(block, scope)
    return sorted(walk.hints.values(), key=lambda h: (str(getattr(h[0], "file", "")), int(h[0]), h[1]))
