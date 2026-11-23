#!/usr/bin/env python3
"""Draw the app icon as a PNG with nothing but the standard library.

A shield outline, a down arrow, and a green check: "guard + download".
Rendered at 256x256 with 4x supersampling so edges are smooth.
"""
from __future__ import annotations

import math
import os
import struct
import sys
import zlib

W = H = 256
SS = 3  # supersample factor


def _rounded_rect_cover(px: float, py: float, x0: float, y0: float,
                        x1: float, y1: float, r: float) -> bool:
    if not (x0 <= px <= x1 and y0 <= py <= y1):
        return False
    for cx, cy in ((x0 + r, y0 + r), (x1 - r, y0 + r),
                   (x0 + r, y1 - r), (x1 - r, y1 - r)):
        inside_x = (px < x0 + r) if cx == x0 + r else (px > x1 - r)
        inside_y = (py < y0 + r) if cy == y0 + r else (py > y1 - r)
        if inside_x and inside_y:
            return (px - cx) ** 2 + (py - cy) ** 2 <= r * r
    return True


def _shield_cover(px: float, py: float) -> bool:
    """Shield: rounded top, sides curving to a point at the bottom."""
    cx = W / 2
    top, bottom = 28.0, 228.0
    half_w = 88.0
    if py < top or py > bottom:
        return False
    t = (py - top) / (bottom - top)
    width = half_w * (1.0 - 0.92 * max(0.0, t - 0.55) ** 1.4)
    if abs(px - cx) > width:
        return False
    if py < top + 26:  # round the shoulders
        r = 26.0
        dx = max(0.0, abs(px - cx) - (width - r))
        dy = max(0.0, (top + 26) - py)
        return dx * dx + dy * dy <= r * r
    return True


def _arrow_cover(px: float, py: float) -> bool:
    cx = W / 2
    if abs(px - cx) <= 13 and 92 <= py <= 150:
        return True
    # triangle head
    if 150 <= py <= 196:
        t = (py - 150) / 46
        half = 40 * (1 - t)
        return abs(px - cx) <= half
    return False


def _check_cover(px: float, py: float) -> bool:
    # two thick segments forming a tick
    def seg(ax, ay, bx, by, th) -> bool:
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
        qx, qy = ax + t * dx - px, ay + t * dy - py
        return qx * qx + qy * qy <= th * th
    return seg(96, 138, 120, 162, 9) or seg(120, 162, 168, 108, 9)


def render() -> bytes:
    bg = (20, 22, 26)
    shield = (76, 141, 255)
    arrow = (255, 255, 255)
    ok = (62, 196, 107)
    rows = []
    for y in range(H):
        row = bytearray()
        for x in range(W):
            acc_r = acc_g = acc_b = acc_a = 0.0
            for sy in range(SS):
                for sx in range(SS):
                    px = x + (sx + 0.5) / SS
                    py = y + (sy + 0.5) / SS
                    inside_bg = _rounded_rect_cover(px, py, 6, 6, W - 6, H - 6, 52)
                    color = bg if inside_bg else None
                    if _shield_cover(px, py):
                        color = shield
                    if _arrow_cover(px, py):
                        color = arrow
                    if _check_cover(px, py):
                        color = ok
                    if color is not None:
                        acc_r += color[0]
                        acc_g += color[1]
                        acc_b += color[2]
                        acc_a += 255
            n = SS * SS
            if acc_a == 0:
                row += b"\x00\x00\x00\x00"
            else:
                samples = acc_a / 255
                row += bytes((int(acc_r / samples), int(acc_g / samples),
                              int(acc_b / samples), int(acc_a / n)))
        rows.append(bytes(row))
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    return png


def main() -> int:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = os.path.join(here, "assets", "torrentguard.png")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as fh:
        fh.write(render())
    print(f"wrote {out} ({os.path.getsize(out)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
