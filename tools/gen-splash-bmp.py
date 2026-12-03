#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Convert the Operator wordmark PNG to a BMP for the UKI boot splash.

systemd-stub only renders BMP splash images, so the wordmark must be
converted from its source PNG before the image is built.
"""

import sys
from pathlib import Path

from PIL import Image


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    pixmaps = root / "components/operator-core/mkosi.extra/usr/share/pixmaps"
    src = pixmaps / "operator-wordmark.png"
    dst = pixmaps / "operator-wordmark.bmp"

    if not src.exists():
        # The build needs the BMP, so a missing source is an error, not a
        # silent no-op.
        print(f"error: {src} not found", file=sys.stderr)
        return 1

    with Image.open(src) as opened:
        img = opened.convert("RGBA")
    bg = Image.new("RGBA", img.size, (0, 0, 0, 255))
    bg.alpha_composite(img)
    bg.convert("RGB").save(dst, "BMP")
    print(f"Wrote {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
