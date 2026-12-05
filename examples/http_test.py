#!/usr/bin/env python3
"""Checks std/http, over raw sockets so the tests control exactly how the bytes
arrive: first against build/examples/http_test (a server made for this), then the
web chat in build/examples/http."""
import socket
import subprocess
import sys
import time

TEST_SERVER = sys.argv[1] if len(sys.argv) > 1 else "build/examples/http_test"
CHAT_SERVER = sys.argv[2] if len(sys.argv) > 2 else "build/examples/http"
PORT = 8082


def port_free(port):
    """Something else listening there would answer the tests instead of our server."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        return True
    raise SystemExit(f"port {port} is in use: stop whatever is listening there and run the tests again")


def connect():
    for _ in range(50):
        try:
            s = socket.create_connection(("127.0.0.1", PORT), timeout=3)
            s.settimeout(3)
            return s
        except ConnectionRefusedError:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def response(s):
    """Read until the server closes the connection: (status, headers, body)."""
    data = b""
    while chunk := s.recv(4096):
        data += chunk
    s.close()
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    headers = dict(line.split(": ", 1) for line in lines[1:])
    return int(lines[0].split(" ")[1]), headers, body


def request(raw):
    s = connect()
    s.sendall(raw)
    return response(s)


def check(name, got, wanted):
    if got != wanted:
        raise AssertionError(f"{name}: expected {wanted!r}, got {got!r}")
    print(f"     {name}")


port_free(PORT)
server = subprocess.Popen([TEST_SERVER], stdout=subprocess.DEVNULL)
try:
    status, headers, body = request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
    check("GET /", (status, body), (200, b"hello from noreturn\n"))
    check("Content-Length", headers["Content-Length"], str(len(body)))

    # Header names are case-insensitive, and the value is trimmed.
    status, _, body = request(b"GET /agent HTTP/1.1\r\nUSER-agent:    tester  \r\n\r\n")
    check("header by any case", body, b"you are tester\n")

    # A body with newlines and no newline at the end, in the same packet as the headers.
    payload = b"first line\nsecond line\r\nno newline at the end"
    status, _, body = request(b"POST /echo HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % len(payload) + payload)
    check("body in one packet", (status, body), (200, payload))

    # The same, with the body arriving later, in pieces.
    s = connect()
    s.sendall(b"POST /echo HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % len(payload))
    time.sleep(0.1)
    s.sendall(payload[:10])
    time.sleep(0.1)
    s.sendall(payload[10:])
    check("body in pieces", response(s)[2], payload)

    check("GET /echo", request(b"GET /echo HTTP/1.1\r\n\r\n")[0], 405)
    check("404", request(b"GET /nope HTTP/1.1\r\n\r\n")[:3:2], (404, b"nothing at /nope\n"))
    check("malformed request line", request(b"HELLO\r\n\r\n")[0], 400)

    # A slow client doesn't hold up a fast one: each connection has its own session.
    slow = connect()
    slow.sendall(b"GET / HTTP/1.1\r\n")
    check("fast while slow waits", request(b"GET / HTTP/1.1\r\n\r\n")[0], 200)
    slow.sendall(b"\r\n")
    check("slow finishes", response(slow)[0], 200)

    # A client that leaves mid-request doesn't take the server down.
    s = connect()
    s.sendall(b"POST /echo HTTP/1.1\r\nContent-Length: 100\r\n\r\nonly part")
    s.close()
    time.sleep(0.1)
    check("still serving", request(b"GET / HTTP/1.1\r\n\r\n")[0], 200)
finally:
    server.kill()


def say(text):
    return request(b"POST /say HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % len(text) + text)[0]


def messages_after(n):
    return request(b"GET /messages?after=%d HTTP/1.1\r\n\r\n" % n)[2]


PORT = 8081
port_free(PORT)
server = subprocess.Popen([CHAT_SERVER], stdout=subprocess.DEVNULL)
try:
    status, headers, body = request(b"GET / HTTP/1.1\r\n\r\n")
    check("chat page", (status, headers["Content-Type"], b"<script>" in body), (200, "text/html; charset=utf-8", True))
    check("say", say(b"alice: hi <b>there</b>"), 204)
    check("messages so far", messages_after(0), b"1\nalice: hi <b>there</b>")

    # A reader with every message waits, and is answered when the next one comes.
    waiting = connect()
    waiting.sendall(b"GET /messages?after=1 HTTP/1.1\r\n\r\n")
    time.sleep(0.2)
    say(b"bob: hello")
    check("woken by the next message", response(waiting)[2], b"2\nbob: hello")

    check("empty message ignored", (say(b"   "), messages_after(1)), (204, b"2\nbob: hello"))
    check("reader ahead starts over", messages_after(9), b"2\nalice: hi <b>there</b>\nbob: hello")
    check("404", request(b"GET /nope HTTP/1.1\r\n\r\n")[0], 404)
    print("ok   examples/http.noreturn")
finally:
    server.kill()
