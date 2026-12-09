#!/usr/bin/env python3
"""Draw The Rust Room's app icon: a rusty-orange rounded square with the room's speech-square glyph, 1024×1024.

    python3 frame-rs/make-icon.py out.png

Pure stdlib (zlib + struct): no Pillow, because a build machine should not need an image library to make one icon.
The glyph matches the menu-bar template (frame-rs/src/main.rs, menu_bar_icon): a rounded square with a tail.
"""
import struct
import sys
import zlib

SIZE = 1024
BG = (0xD2, 0x69, 0x1E)            # the room's accent, rusty orange
INK = (0x2B, 0x14, 0x08)           # deep rust, the glyph
EDGE = 0.06                        # background corner radius, as a fraction of the size


def inside_round_rect(x, y, left, top, right, bottom, radius):
    cx = min(max(x, left + radius), right - radius)
    cy = min(max(y, top + radius), bottom - radius)
    return (x - cx) ** 2 + (y - cy) ** 2 <= radius ** 2 and left <= x <= right and top <= y <= bottom


def pixel(x, y):
    s = SIZE
    margin = s * 0.09
    if not inside_round_rect(x, y, margin, margin, s - margin, s - margin, s * EDGE):
        return (0, 0, 0, 0)                                    # transparent outside the rounded square
    # the glyph: a square with a tail, centred, the same shape the menu bar draws
    gx0, gx1 = s * 0.27, s * 0.73
    gy0, gy1 = s * 0.27, s * 0.63
    tail = s * 0.16
    if inside_round_rect(x, y, gx0, gy0, gx1, gy1, s * 0.05):
        return (*INK, 255)
    if gx0 + s * 0.10 <= x <= gx0 + s * 0.10 + tail and gy1 <= y <= gy1 + tail:
        # a triangle pointing down-left: the speech tail
        t = (y - gy1) / tail
        if x - (gx0 + s * 0.10) <= tail * (1 - t):
            return (*INK, 255)
    return (*BG, 255)


def png(path):
    raw = bytearray()
    for y in range(SIZE):
        raw.append(0)                                          # filter: none
        for x in range(SIZE):
            raw.extend(pixel(x, y))
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0)   # 8-bit RGBA
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n")
        fh.write(chunk(b"IHDR", ihdr))
        fh.write(chunk(b"IDAT", zlib.compress(bytes(raw), 9)))
        fh.write(chunk(b"IEND", b""))


if __name__ == "__main__":
    png(sys.argv[1] if len(sys.argv) > 1 else "AppIcon-1024.png")
