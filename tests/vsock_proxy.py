#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal vsock proxy for ssh ProxyCommand: vsock_proxy.py <cid> <port>.

Forwards stdin/stdout to an AF_VSOCK connection. Used when no host socat
is available for the direct-ssh path in smokeenv.py; mkosi records a
`socat - VSOCK-CONNECT:<cid>:%p` proxy command by default.
"""

import os
import socket
import sys
import threading


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} <cid> <port>", file=sys.stderr)
        return 2
    cid, port = int(argv[1]), int(argv[2])
    sock = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    sock.connect((cid, port))

    def pump_stdin() -> None:
        try:
            while True:
                data = os.read(0, 65536)
                if not data:
                    break
                sock.sendall(data)
        except OSError:
            pass
        finally:
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    threading.Thread(target=pump_stdin, daemon=True).start()
    try:
        while True:
            data = sock.recv(65536)
            if not data:
                return 0
            view = memoryview(data)
            while view:
                view = view[os.write(1, view):]
    except BrokenPipeError:
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
