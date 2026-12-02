"""The port helper's own tests: a closed port refuses at once, and a free
port can then be listened on."""
from __future__ import annotations

import socket
import time

import pytest

from tests.support.ports import closed_port, free_port


def test_closed_port_refuses_at_once(request):
    port = closed_port(request)
    started = time.monotonic()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=5)
    assert time.monotonic() - started < 1


def test_free_port_can_be_listened_on():
    port = free_port()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        sock.listen(1)
    finally:
        sock.close()
