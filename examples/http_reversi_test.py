#!/usr/bin/env python3
"""Checks the web reversi in build/examples/http_reversi: the page, the
answers to requests that make no sense, a game looked at while the computer
thinks, and a whole game as black and as white, the visitor always taking the
first square marked *."""
import socket
import threading
import subprocess
import sys
import time
import uuid

SERVER = sys.argv[1] if len(sys.argv) > 1 else "build/examples/http_reversi"
PORT = 8083


def port_free(port):
    """Something else listening there would answer the tests instead of our server."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        return
    raise SystemExit(f"port {port} is in use: stop whatever is listening there and run the tests again")


def request(raw):
    for _ in range(50):
        try:
            s = socket.create_connection(("127.0.0.1", PORT), timeout=30)
            break
        except ConnectionRefusedError:
            time.sleep(0.1)
    else:
        raise RuntimeError("server did not start")
    s.settimeout(30)
    s.sendall(raw)
    data = b""
    while chunk := s.recv(4096):
        data += chunk
    s.close()
    head, _, body = data.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), body.decode()


def post(path, text):
    return request(b"POST %s HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % (path.encode(), len(text)) + text.encode())


def lines_of(body):
    return dict(line.split(" ", 1) if " " in line else (line, "") for line in body.split("\n"))


def check(name, got, wanted):
    if got != wanted:
        raise AssertionError(f"{name}: expected {wanted!r}, got {got!r}")
    print(f"     {name}")


def game(side):
    """Plays a whole game; returns its last answer's lines, how many moves it
    took, and the slowest answer."""
    started = time.monotonic()
    status, body = post("/new", side)
    slowest = time.monotonic() - started
    while True:
        if status != 200:
            raise AssertionError(f"{side}: {status} {body}")
        lines = lines_of(body)
        if "result" in lines:
            return lines, len(lines["moves"].split()), slowest
        legal = lines["board"].find("*")
        if legal < 0:
            raise AssertionError(f"no move marked for the visitor: {body}")
        square = "abcdefgh"[legal % 8] + str(legal // 8 + 1)
        started = time.monotonic()
        status, body = post("/move", f"{lines['game']} {square}")
        slowest = max(slowest, time.monotonic() - started)


port_free(PORT)
server = subprocess.Popen([SERVER], stdout=subprocess.DEVNULL)
try:
    status, body = request(b"GET / HTTP/1.1\r\n\r\n")
    check("page", (status, "<script>" in body), (200, True))
    status, body = post("/new", "black")
    game_id = lines_of(body)["game"]
    check("a new game's id is a UUID of version 7", uuid.UUID(game_id).version, 7)
    opening = f"game {game_id}\nboard " + "." * 19 + "*" + "." * 6 + "*OX......XO*......*" + "." * 19 + "\nmoves\nscore 2 2"
    check("new game", (status, body), (200, opening))
    check("the game, looked at", request(b"GET /game?id=%s HTTP/1.1\r\n\r\n" % game_id.encode()), (200, opening))
    check("another game gets a later id", lines_of(post("/new", "black")[1])["game"] > game_id, True)
    check("a game that doesn't exist", request(b"GET /game?id=5 HTTP/1.1\r\n\r\n"), (404, "no game 5\n"))
    check("illegal move", post("/move", f"{game_id} d4"), (400, "d4 isn't a legal move\n"))
    check("not a square", post("/move", f"{game_id} z9"), (400, "the body is a game's id and a square\n"))
    check("no such game", post("/move", "99 d3"), (404, "no game 99\n"))
    check("no side", post("/new", "purple"), (400, "the body is black or white\n"))

    # A look at the game once the visitor has moved sees the computer's move
    # too: while the computer thinks, it waits for it.
    moves = []
    mover = threading.Thread(target=lambda: moves.append(post("/move", f"{game_id} d3")))
    mover.start()
    time.sleep(0.05)
    looked = request(b"GET /game?id=%s HTTP/1.1\r\n\r\n" % game_id.encode())
    mover.join()
    check("a move answers with the computer's", lines_of(moves[0][1])["moves"], "d3 c3")
    check("a look meanwhile sees it too", lines_of(looked[1])["moves"], "d3 c3")
    for side in ("black", "white"):
        lines, count, slowest = game(side)
        blacks, whites = map(int, lines["score"].split())
        check(f"a whole game as {side} ends with a result", lines["result"] in ("X wins", "O wins", "a draw"), True)
        check("its board shows the score", (lines["board"].count("X"), lines["board"].count("O")), (blacks, whites))
        print(f"     {count} moves, the slowest answer {slowest:.2f} s")
    check("404", request(b"GET /nope HTTP/1.1\r\n\r\n")[0], 404)
    print("ok   examples/http_reversi.noreturn")
finally:
    server.kill()
