#!/usr/bin/env python3
"""Starts examples/chat, connects three clients and checks the broadcasts."""
import socket
import subprocess
import sys
import time

SERVER = sys.argv[1] if len(sys.argv) > 1 else "examples/chat"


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


server = subprocess.Popen([SERVER], stdout=subprocess.DEVNULL)
try:
    clients = {}
    for name in ("alice", "bob", "carol"):
        sock, reader = connect()
        expect(name, reader, "welcome to the room")
        clients[name] = (sock, reader)
    clients["alice"][0].sendall(b"hello everyone\r\n")
    for name, (_, reader) in clients.items():
        line = reader.readline().rstrip("\n")
        if not line.endswith(": hello everyone"):
            raise AssertionError(f"{name}: got {line!r}")

    clients["bob"][0].close()
    del clients["bob"]
    time.sleep(0.2)
    clients["carol"][0].sendall(b"bob left\n")
    for name, (_, reader) in clients.items():
        line = reader.readline().rstrip("\n")
        if not line.endswith(": bob left"):
            raise AssertionError(f"{name}: got {line!r}")
    print("ok   examples/chat.noreturn (3 clients, broadcast, leave)")
finally:
    server.terminate()
    server.wait()
