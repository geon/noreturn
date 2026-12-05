#!/usr/bin/env python3
"""Starts build/examples/chat, connects three clients, names them and checks the broadcasts."""
import socket
import subprocess
import sys
import time

SERVER = sys.argv[1] if len(sys.argv) > 1 else "build/examples/chat"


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
            s = socket.create_connection(("127.0.0.1", 8080), timeout=2)
            s.settimeout(2)
            return s, s.makefile("r")
        except ConnectionRefusedError:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def expect(name, reader, wanted):
    got = reader.readline().rstrip("\n")
    if got != wanted:
        raise AssertionError(f"{name}: expected {wanted!r}, got {got!r}")


port_free(8080)
server = subprocess.Popen([SERVER], stdout=subprocess.DEVNULL)
try:
    clients = {}
    for name in ("alice", "bob", "carol"):
        sock, reader = connect()
        expect(name, reader, "your name?")
        sock.sendall(name.encode() + b"\r\n")
        expect(name, reader, f"welcome to the room, {name}")
        clients[name] = (sock, reader)

    # Every session waits on its own client, so any of them can speak first.
    clients["carol"][0].sendall(b"hi from the last one\n")
    for name, (_, reader) in clients.items():
        expect(name, reader, "carol: hi from the last one")
    clients["alice"][0].sendall(b"hello everyone\r\n")
    for name, (_, reader) in clients.items():
        expect(name, reader, "alice: hello everyone")

    clients["bob"][0].close()
    del clients["bob"]
    for name, (_, reader) in clients.items():
        expect(name, reader, "bob left")
    clients["carol"][0].sendall(b"bye bob\n")
    for name, (_, reader) in clients.items():
        expect(name, reader, "carol: bye bob")
    print("ok   examples/chat.noreturn (3 sessions, names, broadcast, leave)")
finally:
    server.terminate()
    server.wait()
