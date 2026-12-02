"""Ports for tests, without fixed numbers.

``closed_port`` gives a port on 127.0.0.1 that nothing listens on and that
stays closed until the test ends: a connect to it is refused at once. A
fixed closed port such as 9 or 1 is not refused everywhere: in WSL's
mirrored mode a closed port outside WSL's own range is dropped, not
refused, so the connect hangs instead of failing. A port bound from WSL
itself is WSL's own, so it is refused in NAT mode and in mirrored mode.

``free_port`` gives a free port for a test that will listen on it.
"""
from __future__ import annotations

import socket


def closed_port(request) -> int:
    """A port on 127.0.0.1 that refuses connects until the test ends.

    Binds a TCP socket to port 0 and never listens on it; the socket
    stays open until the test ends so nothing else can take the port and
    every connect is refused at once. Call with pytest's ``request``
    fixture: ``port = closed_port(request)``.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    request.addfinalizer(sock.close)
    return port


def free_port() -> int:
    """A free port on 127.0.0.1, for a test that will listen on it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()
