#!/usr/bin/env python3
"""Generate placeholder MSIX tile images using only the standard library.

The images are deliberately simple solid-colour squares. Replace them with real
brand assets before a production release; MSIX only requires valid PNG files of
the documented sizes.
"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

SIZES = {
    "StoreLogo.png": 50,
    "Square44x44Logo.png": 44,
    "Square71x71Logo.png": 71,
    "Square150x150Logo.png": 150,
    "Square310x310Logo.png": 310,
    "Wide310x150Logo.png": 310,
}


def chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + kind + data +
            struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def png(width: int, height: int, rgb=(47, 111, 159)) -> bytes:
    rows = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(rows, 9)) +
            chunk(b"IEND", b""))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: make_assets.py <output-directory>", file=sys.stderr)
        return 2
    target = Path(argv[0])
    target.mkdir(parents=True, exist_ok=True)
    for name, size in SIZES.items():
        height = 150 if name.startswith("Wide") else size
        (target / name).write_bytes(png(size, height))
    print("Generated placeholder MSIX assets in", target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
