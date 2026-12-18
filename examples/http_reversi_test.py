#!/usr/bin/env python3
"""Checks the web reversi in build/examples/http_reversi: the page, the
answers to moves that make no sense, and a whole game as black and as white,
the visitor always taking the first square marked *."""
import socket
import subprocess
import sys
import time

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


def move(text):
    status, body = request(b"POST /move HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % len(text) + text.encode())
    return status, body


def check(name, got, wanted):
    if got != wanted:
        raise AssertionError(f"{name}: expected {wanted!r}, got {got!r}")
    print(f"     {name}")


def game(side):
    """Plays a whole game; returns its answers' lines, and the slowest answer."""
    moves, slowest = [], 0.0
    while True:
        started = time.monotonic()
        status, body = move(" ".join([side] + moves))
        slowest = max(slowest, time.monotonic() - started)
        if status != 200:
            raise AssertionError(f"{side} after {moves}: {status} {body}")
        lines = dict(line.split(" ", 1) if " " in line else (line, "") for line in body.split("\n"))
        given = lines["moves"].split()
        if given[:len(moves)] != moves:
            raise AssertionError(f"the moves changed: sent {moves}, got {given}")
        moves = given
        if "result" in lines:
            return lines, len(moves), slowest
        legal = lines["board"].find("*")
        if legal < 0:
            raise AssertionError(f"no move marked for the visitor: {body}")
        moves.append("abcdefgh"[legal % 8] + str(legal // 8 + 1))


port_free(PORT)
server = subprocess.Popen([SERVER], stdout=subprocess.DEVNULL)
try:
    status, body = request(b"GET / HTTP/1.1\r\n\r\n")
    check("page", (status, "<script>" in body), (200, True))
    check("opening", move("black"),
          (200, "board " + "." * 19 + "*" + "." * 6 + "*OX......XO*......*" + "." * 19 + "\nmoves\nscore 2 2"))
    check("illegal move", move("black d4"), (400, "d4 isn't a legal move\n"))
    check("not a square", move("black z9"), (400, "z9 isn't a square\n"))
    check("no side", move("purple"), (400, "the first word is black or white\n"))
    for side in ("black", "white"):
        lines, count, slowest = game(side)
        blacks, whites = map(int, lines["score"].split())
        check(f"a whole game as {side} ends with a result", lines["result"] in ("X wins", "O wins", "a draw"), True)
        check(f"its board shows the score", (lines["board"].count("X"), lines["board"].count("O")), (blacks, whites))
        print(f"     {count} moves, the slowest answer {slowest:.2f} s")
    check("404", request(b"GET /nope HTTP/1.1\r\n\r\n")[0], 404)
    print("ok   examples/http_reversi.noreturn")
finally:
    server.kill()
