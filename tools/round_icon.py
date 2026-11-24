#!/usr/bin/env python3
"""Give the app icon a real transparent rounded-square silhouette.

Pure stdlib PNG decode/encode, so it also works on a machine without Pillow.
Inner artwork (shield, rim light) is untouched; only the outer corners get a
transparent, anti-aliased radius.
"""
import os
import struct
import sys
import zlib


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def _decode(path):
    data = open(path, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, w, h, ctype = 8, b"", 0, 0, 0
    while pos < len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            w, h, bit, ctype = struct.unpack(">IIBB", body[:10])
            assert bit == 8 and ctype in (2, 6), (bit, ctype)
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
        pos += 12 + n
    channels = 4 if ctype == 6 else 3
    raw = zlib.decompress(idat)
    stride = w * channels
    rows, prev = [], bytearray(stride)
    p = 0
    for _y in range(h):
        f = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        for i in range(stride):
            a = line[i - channels] if i >= channels else 0
            b = prev[i]
            c = prev[i - channels] if i >= channels else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + ((a + b) // 2)) & 255
            elif f == 4:
                line[i] = (line[i] + _paeth(a, b, c)) & 255
        rows.append(bytes(line))
        prev = line
    return w, h, channels, rows


def _encode(path, w, h, rgba_rows):
    raw = b"".join(b"\x00" + row for row in rgba_rows)
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body +
                struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    out = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
           chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(out)


def _rounded_rows(w, h, channels, rows, radius_ratio=0.22):
    cx, cy = (w - 1) / 2, (h - 1) / 2
    r = min(w, h) * radius_ratio
    half = min(w, h) / 2
    out = []
    for y, row in enumerate(rows):
        line = bytearray(w * 4)
        for x in range(w):
            i = x * channels
            qx = abs(x - cx) - (half - r)
            qy = abs(y - cy) - (half - r)
            outside = (max(qx, 0) ** 2 + max(qy, 0) ** 2) ** 0.5
            outside += min(max(qx, qy), 0) - r
            alpha = 0 if outside >= 0.5 else 255 if outside <= -0.5 else int(
                255 * (0.5 - outside))
            line[x * 4:x * 4 + 3] = row[i:i + 3]
            line[x * 4 + 3] = alpha
        out.append(bytes(line))
    return out


def _downsample(w, h, rows, size):
    factor = w / size
    out = []
    for y in range(size):
        y0, y1 = int(y * factor), min(h, int((y + 1) * factor))
        line = bytearray(size * 4)
        for x in range(size):
            x0, x1 = int(x * factor), min(w, int((x + 1) * factor))
            totals = [0, 0, 0, 0]
            count = 0
            for sy in range(y0, max(y0 + 1, y1)):
                row = rows[sy]
                for sx in range(x0, max(x0 + 1, x1)):
                    j = sx * 4
                    for c in range(4):
                        totals[c] += row[j + c]
                    count += 1
            j = x * 4
            for c in range(4):
                line[j + c] = totals[c] // count
        out.append(bytes(line))
    return out


def main(path: str) -> None:
    w, h, channels, rows = _decode(path)
    rounded = _rounded_rows(w, h, channels, rows)
    backup = os.path.join(os.path.dirname(path), "icon-square.png")
    if not os.path.exists(backup):
        import shutil
        shutil.copy2(path, backup)
    _encode(path, w, h, rounded)
    for size in (256, 64, 32):
        small = _downsample(w, h, rounded, size)
        _encode(os.path.join(os.path.dirname(path), f"icon-{size}.png"),
                size, size, small)
    print(f"rounded {path} and wrote 256/64/32")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "assets/icon.png")
