#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal vsock proxy for ssh ProxyCommand: vsock_proxy.py <cid> <port>.

Forwards stdin/stdout to an AF_VSOCK connection. Used when no host socat
is available for the direct-ssh path in smokeenv.py; mkosi records a
`socat - VSOCK-CONNECT:<cid>:%p` proxy command by default.
"""

import os
import selectors
import socket
import sys


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} <cid> <port>", file=sys.stderr)
        return 2
    cid, port = int(argv[1]), int(argv[2])
    sock = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    sock.connect((cid, port))
    sock.setblocking(False)
    os.set_blocking(0, False)
    sel = selectors.DefaultSelector()
    sel.register(sock, selectors.EVENT_READ, "sock")
    sel.register(0, selectors.EVENT_READ, "stdin")
    while True:
        for key, _ in sel.select():
            if key.data == "stdin":
                try:
                    data = os.read(0, 65536)
                except BlockingIOError:
                    continue
                if not data:
                    try:
                        sock.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    sel.unregister(0)
                    continue
                sock.sendall(data)
            else:
                try:
                    data = sock.recv(65536)
                except BlockingIOError:
                    continue
                if not data:
                    return 0
                os.write(1, data)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
