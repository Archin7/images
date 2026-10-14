#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Dev OTA update server: serves the built update artifacts over HTTP so a VM
# can pull them. The guest (devel profile) reaches this host at
# http://10.0.2.2:8081/ (mkosi vm uses qemu user-mode networking; 10.0.2.2
# maps to the host's loopback, so binding 127.0.0.1 is enough).

import argparse
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--dir",
        type=Path,
        default=ROOT / "mkosi.output",
        help="directory of artifacts to serve (default: mkosi.output)",
    )
    ap.add_argument("--port", type=int, default=8081)
    ap.add_argument(
        "--bind",
        default="127.0.0.1",
        help="address to bind (default: 127.0.0.1; only the host/VM needs it)",
    )
    ap.add_argument(
        "--no-sign",
        action="store_true",
        help="do not (re)sign the manifest before serving",
    )
    args = ap.parse_args(argv)

    d = args.dir.resolve()
    if not d.is_dir():
        sys.exit(f"error: {d} is not a directory (build the image first with `scripts/build`)")

    if not args.no_sign:
        import sign

        if sign.main(["--dir", str(d)]) != 0:
            sys.exit("error: failed to sign the manifest")

    handler = partial(SimpleHTTPRequestHandler, directory=str(d))
    httpd = ThreadingHTTPServer((args.bind, args.port), handler)
    httpd.daemon_threads = True
    print(f"Serving {d} on http://{args.bind}:{args.port}/")
    print(f"From the VM: http://10.0.2.2:{args.port}/SHA256SUMS")
    print("Press Ctrl-C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
