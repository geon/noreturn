"""lsp_test.py: drives noreturn_lsp.py over stdio, on examples/modules.noreturn
and an edited copy of it: definitions, references, hover, diagnostics and
symbols."""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MAIN = os.path.join(ROOT, "examples", "modules.noreturn")
GEOMETRY = os.path.join(ROOT, "examples", "lib", "geometry.noreturn")
URI = Path(MAIN).as_uri()

server = subprocess.Popen([sys.executable, os.path.join(ROOT, "noreturn_lsp.py")],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE)
ids = iter(range(1, 1000))


def send(message):
    body = json.dumps({"jsonrpc": "2.0", **message}).encode()
    server.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    server.stdin.flush()


def receive():
    length = None
    while True:
        line = server.stdout.readline().strip()
        if not line:
            break
        name, _, value = line.decode().partition(":")
        if name.lower() == "content-length":
            length = int(value)
    return json.loads(server.stdout.read(length))


def request(method, params):
    ident = next(ids)
    send({"id": ident, "method": method, "params": params})
    while True:
        message = receive()
        if message.get("id") == ident:
            return message.get("result")


def notification(method):
    while True:
        message = receive()
        if message.get("method") == method:
            return message["params"]


def at(text, line, word, nth=0):
    """The position of the nth whole word on a line (1-based), in the open text."""
    row = line - 1
    source = text.split("\n")[row]
    col, seen = -1, -1
    while seen < nth:
        col = source.index(word, col + 1)
        before = source[col - 1] if col else " "
        after = source[col + len(word)] if col + len(word) < len(source) else " "
        if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
            seen += 1
    return {"textDocument": {"uri": URI}, "position": {"line": row, "character": col}}


failures = 0


def check(what, got, want):
    global failures
    if got == want:
        print(f"ok   lsp: {what}")
    else:
        failures += 1
        print(f"FAIL lsp: {what}\n  want {want!r}\n  got  {got!r}")


def places(locations):
    return sorted((os.path.relpath(Path(location["uri"][len("file://"):]).as_posix(), ROOT),
                   location["range"]["start"]["line"] + 1) for location in locations)


text = open(MAIN).read()
request("initialize", {"processId": None, "rootUri": Path(ROOT).as_uri(), "capabilities": {}})
send({"method": "initialized", "params": {}})
send({"method": "textDocument/didOpen",
      "params": {"textDocument": {"uri": URI, "languageId": "noreturn", "version": 1, "text": text}}})
check("no diagnostics", notification("textDocument/publishDiagnostics")["diagnostics"], [])

check("a method's definition, in another file",
      places(request("textDocument/definition", at(text, 15, "translate"))), [("examples/lib/geometry.noreturn", 8)])
check("an imported class renamed with as",
      places(request("textDocument/definition", at(text, 14, "Vec"))), [("examples/lib/geometry.noreturn", 3)])
check("a field", places(request("textDocument/definition", at(text, 29, "cells"))), [("examples/modules.noreturn", 12)])
check("a value's uses", places(request("textDocument/references",
                                       {**at(text, 14, "corner"), "context": {"includeDeclaration": True}})),
      [("examples/modules.noreturn", 14), ("examples/modules.noreturn", 15),
       ("examples/modules.noreturn", 17), ("examples/modules.noreturn", 34)])
check("an imported value's uses and its let, in both files",
      places(request("textDocument/references", {**at(text, 23, "unit"), "context": {"includeDeclaration": True}})),
      sorted([("examples/lib/geometry.noreturn", 17)] + [("examples/modules.noreturn", line) for line in (9, 17, 23, 25, 35)]))
hover = request("textDocument/hover", at(text, 17, "path"))
check("hover on a value", hover["contents"]["value"], "```noreturn\npath Points\n```")
hover = request("textDocument/hover", at(text, 12, "Board"))
check("hover on a class", hover["contents"]["value"].split("\n")[1], "let Board Record")
hover = request("textDocument/hover", at(text, 17, "push"))
check("hover on a built-in message: its signature for the receiver, and that it is built in",
      hover["contents"]["value"], "```noreturn\nPoints push element Point\n```\n\nBuilt in: adds element at the end.")

broken = text.replace("corner translate 3 4", "corner translate 3 true")
send({"method": "textDocument/didChange",
      "params": {"textDocument": {"uri": URI, "version": 2}, "contentChanges": [{"text": broken}]}})
diagnostics = notification("textDocument/publishDiagnostics")["diagnostics"]
check("a compile error", [(d["range"]["start"]["line"] + 1, d["message"]) for d in diagnostics],
      [(15, "translate: dy: expected Int, got Bool")])
check("what was checked before the error still resolves",
      places(request("textDocument/definition", at(broken, 14, "corner"))), [("examples/modules.noreturn", 14)])

DESTRUCTURING = os.path.join(ROOT, "tests", "destructuring.noreturn")
destructuring = open(DESTRUCTURING).read()
send({"method": "textDocument/didOpen",
      "params": {"textDocument": {"uri": Path(DESTRUCTURING).as_uri(), "languageId": "noreturn", "version": 1,
                                  "text": destructuring}}})
notification("textDocument/publishDiagnostics")


def in_destructuring(line, word, nth=0):
    position = at(destructuring, line, word, nth)
    position["textDocument"]["uri"] = Path(DESTRUCTURING).as_uri()
    return position


def definition_line(line, word, nth=0):
    return places(request("textDocument/definition", in_destructuring(line, word, nth)))


check("a destructured name, three blocks deep", definition_line(28, "found", 1),
      [("tests/destructuring.noreturn", 22)])
check("a name between { }", definition_line(26, "row"), [("tests/destructuring.noreturn", 24)])
check("a name { * } gives", definition_line(38, "count"), [("tests/destructuring.noreturn", 33)])
check("a destructured field", definition_line(45, "y", 1), [("tests/destructuring.noreturn", 11)])
hover = request("textDocument/hover", in_destructuring(28, "found", 1))
check("hover on a destructured name", hover["contents"]["value"].split("\n")[1], "found Bool")

geometry_symbols = request("textDocument/documentSymbol", {"textDocument": {"uri": Path(GEOMETRY).as_uri()}})
check("a module's top level: classes, fields, methods, formats, values",
      [(x["name"], x["kind"], x.get("containerName"), x["location"]["range"]["start"]["line"] + 1)
       for x in geometry_symbols][:8],
      [("Point", 5, None, 3), ("x", 8, "Point", 4), ("y", 8, "Point", 5), ("Points", 5, None, 6),
       ("translate", 6, "Point", 8), ("format", 6, "Point", 14), ("origin", 13, None, 16), ("unit", 13, None, 17)])
check("a symbol across the workspace, by Class.name",
      places(x["location"] for x in request("workspace/symbol", {"query": "point.translate"})),
      [("examples/lib/geometry.noreturn", 8), ("examples/records.noreturn", 18)])
check("an operator method, and the prelude",
      [(x["containerName"], x["name"]) for x in request("workspace/symbol", {"query": "fromInt"})
       if x["location"]["uri"].endswith("prelude.noreturn")],
      [("Float", "fromInt"), ("Byte", "fromInt")])

COPIES = os.path.join(ROOT, "tests", "copy_hints.noreturn")
copies = open(COPIES).read()
send({"method": "textDocument/didOpen",
      "params": {"textDocument": {"uri": Path(COPIES).as_uri(), "languageId": "noreturn", "version": 1,
                                  "text": copies}}})
hints = notification("textDocument/publishDiagnostics")["diagnostics"]
check("a hint on each change that copies, and nowhere else",
      sorted(d["range"]["start"]["line"] + 1 for d in hints if d["source"] == "noreturn copies"),
      [n for n, text in enumerate(copies.split("\n"), 1) if "# copies" in text])
check("a hint says where the value was shared",
      next(d["message"] for d in hints if d["range"]["start"]["line"] + 1 == 22),
      "may copy b: a holds it too (line 21)")

def opened(name):
    """Open a test file; its text, and where a word on a line of it is."""
    path = os.path.join(ROOT, "tests", name)
    source = open(path).read()
    send({"method": "textDocument/didOpen",
          "params": {"textDocument": {"uri": Path(path).as_uri(), "languageId": "noreturn", "version": 1,
                                      "text": source}}})
    notification("textDocument/publishDiagnostics")

    def where(line, word, nth=0):
        position = at(source, line, word, nth)
        position["textDocument"]["uri"] = Path(path).as_uri()
        return position
    return where


shared = opened("union_shared.noreturn")
check("a message every class of a union has: each class's method",
      places(request("textDocument/definition", shared(22, "switchPlayer"))),
      [("tests/union_shared.noreturn", 14), ("tests/union_shared.noreturn", 15)])
union = opened("union_methods.noreturn")
check("a union's own method", places(request("textDocument/definition", union(44, "move"))),
      [("tests/union_methods.noreturn", 23)])
check("hover on a union's method: the union by its name, the receiver's class",
      request("textDocument/hover", union(44, "move"))["contents"]["value"].split("\n")[1],
      "State define move [ state Playing | ... ]")

CHAIN = os.path.join(ROOT, "tests", "errors", "typed_by_use_chain.noreturn")
send({"method": "textDocument/didOpen",
      "params": {"textDocument": {"uri": Path(CHAIN).as_uri(), "languageId": "noreturn", "version": 1,
                                  "text": open(CHAIN).read()}}})
failed = notification("textDocument/publishDiagnostics")["diagnostics"][0]
check("a class given by a call: each call that gave it, a related location",
      [(info["location"]["range"]["start"]["line"] + 1, info["message"]) for info in failed["relatedInformation"]],
      [(15, "in Mover getMove, given evaluator Plain, called at line 15"),
       (22, "in Int play, given evaluator Plain, called at line 22")])

RANDOM = os.path.join(ROOT, "std", "random.noreturn")
random_text = open(RANDOM).read()
send({"method": "textDocument/didOpen",
      "params": {"textDocument": {"uri": Path(RANDOM).as_uri(), "languageId": "noreturn", "version": 1,
                                  "text": random_text}}})
notification("textDocument/publishDiagnostics")
row = next(n for n, line in enumerate(random_text.split("\n"), 1) if line.startswith("let Random Record"))
position = at(random_text, row, "Random")
position["textDocument"]["uri"] = Path(RANDOM).as_uri()
uses = places(request("textDocument/references", {**position, "context": {"includeDeclaration": True}}))
check("an exported class's uses in the files that import it",
      [place for place in uses if place[0] == "tests/random.noreturn"],
      [("tests/random.noreturn", line) for line in (6, 9, 20, 22)])
check("and in a library that imports it", ("examples/lib/reversi.noreturn", 2) in uses, True)

# A library method only the files importing it call: its sends mean what they
# mean in those files' programs.
LIBRARY = os.path.join(ROOT, "examples", "lib", "reversi.noreturn")
library_text = open(LIBRARY).read()
send({"method": "textDocument/didOpen",
      "params": {"textDocument": {"uri": Path(LIBRARY).as_uri(), "languageId": "noreturn", "version": 1,
                                  "text": library_text}}})
notification("textDocument/publishDiagnostics")
row = next(n for n, line in enumerate(library_text.split("\n"), 1) if line.strip() == "black getMove gameState")
position = at(library_text, row, "getMove")
position["textDocument"]["uri"] = Path(LIBRARY).as_uri()
defined = places(request("textDocument/definition", position))
check("a definition only the importing files' programs reach",
      {place[0] for place in defined}, {"examples/reversi.noreturn", "examples/lib/reversi.noreturn"})

# A file open in two programs shows what each finds in it: the example's call
# of play makes copies in the library that the library alone doesn't, and
# they stay when the library is analyzed again.
EXAMPLE = os.path.join(ROOT, "examples", "reversi.noreturn")
send({"method": "textDocument/didOpen",
      "params": {"textDocument": {"uri": Path(EXAMPLE).as_uri(), "languageId": "noreturn", "version": 1,
                                  "text": open(EXAMPLE).read()}}})
send({"method": "textDocument/didChange",
      "params": {"textDocument": {"uri": Path(LIBRARY).as_uri(), "version": 2},
                 "contentChanges": [{"text": library_text}]}})
ident = next(ids)
send({"id": ident, "method": "shutdown", "params": None})
library_hints = None
while True:
    message = receive()
    if message.get("id") == ident:
        break
    if message.get("method") == "textDocument/publishDiagnostics" and \
            message["params"]["uri"] == Path(LIBRARY).as_uri():
        library_hints = message["params"]["diagnostics"]
play_row = next(n for n, line in enumerate(library_text.split("\n"), 1) if line.strip() == "black getMove gameState")
check("a file's hints from every open program that reads it",
      play_row in {d["range"]["start"]["line"] + 1 for d in library_hints or ()}, True)

send({"method": "exit"})
server.wait(timeout=5)
sys.exit(1 if failures else 0)
