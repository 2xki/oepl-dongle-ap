"""Encode images in the OEPL raw bit-plane formats (DATATYPE_IMG_RAW_1BPP / _2BPP).

Format (from OpenEPaperLink ESP32_AP-Flasher/src/makeimage.cpp and include/colorquant.h):
  - The image is rotated into the panel's buffer orientation according to `rotatebuffer`.
  - Each pixel gets a palette index (0 white, 1 black, 2 red, 3 yellow).
  - plane0 has a bit set for index 1 or 3, plane1 for index 2 or 3. MSB first, rows padded to
    whole bytes.
  - Raw data = plane0 (+ plane1 for 2 bpp). No header.

CLI:
  oepl-image in.png out.bin [--hw 0x2B] [--preview preview.png] [--no-dither]
"""
import argparse
import hashlib

import numpy as np
from PIL import Image, ImageOps

from . import protocol, tagtypes
from .tagtypes import TagType


def _palette_image(palette) -> Image.Image:
    pal = Image.new("P", (1, 1))
    flat = [c for rgb in palette for c in rgb]
    pal.putpalette(flat + flat[:3] * (256 - len(palette)))
    return pal


def to_indices(img: Image.Image, tt: TagType, dither: bool = True) -> np.ndarray:
    """Fit an image to the panel (letterboxed on white) and map it to palette indices.

    Returns an array of shape (height, width) with values 0..len(palette)-1.
    """
    img = ImageOps.exif_transpose(img).convert("RGB")
    if img.size != (tt.width, tt.height):
        img = ImageOps.pad(img, (tt.width, tt.height), color=tt.palette[0], method=Image.Resampling.LANCZOS)
    palette = tt.palette if tt.bpp == 2 else tt.palette[:2]
    q = img.quantize(palette=_palette_image(palette),
                     dither=Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE)
    return np.asarray(q, dtype=np.uint8)


def _effective_rotation(rotatebuffer: int) -> int:
    """Same arithmetic as makeimage.cpp spr2color() with no user rotation."""
    if rotatebuffer % 2:
        return (3 + (rotatebuffer - 1)) % 4
    return rotatebuffer % 4


def _to_buffer(idx: np.ndarray, rotatebuffer: int) -> np.ndarray:
    r = _effective_rotation(rotatebuffer)
    if r == 0:
        return idx
    if r == 1:
        return idx[::-1, :].T      # B[y, x] = S[bufw-1-x, y]
    if r == 2:
        return idx[::-1, ::-1]     # B[y, x] = S[bufh-1-y, bufw-1-x]
    return idx[:, ::-1].T          # B[y, x] = S[x, bufh-1-y]


def _from_buffer(buf: np.ndarray, rotatebuffer: int) -> np.ndarray:
    r = _effective_rotation(rotatebuffer)
    if r == 0:
        return buf
    if r == 1:
        return buf.T[::-1, :]
    if r == 2:
        return buf[::-1, ::-1]
    return buf.T[:, ::-1]


def encode(idx: np.ndarray, tt: TagType) -> bytes:
    assert idx.shape == (tt.height, tt.width), f"expected {(tt.height, tt.width)}, got {idx.shape}"
    buf = _to_buffer(idx, tt.rotatebuffer)
    plane0 = np.packbits((buf == 1) | (buf == 3), axis=1).tobytes()
    if tt.bpp == 1:
        return plane0
    plane1 = np.packbits((buf == 2) | (buf == 3), axis=1).tobytes()
    return plane0 + plane1


def decode(data: bytes, tt: TagType) -> np.ndarray:
    """Inverse of encode(): raw data -> palette indices (height, width)."""
    r = _effective_rotation(tt.rotatebuffer)
    bufh, bufw = (tt.width, tt.height) if r in (1, 3) else (tt.height, tt.width)
    rowbytes = (bufw + 7) // 8
    n = bufh * rowbytes

    def plane(k):
        a = np.frombuffer(data[k * n:(k + 1) * n], np.uint8).reshape(bufh, rowbytes)
        return np.unpackbits(a, axis=1)[:, :bufw]

    p0 = plane(0)
    p1 = plane(1) if tt.bpp == 2 else np.zeros_like(p0)
    buf = np.where(p0 & p1, 3, np.where(p1, 2, np.where(p0, 1, 0))).astype(np.uint8)
    return _from_buffer(buf, tt.rotatebuffer)


def data_type(tt: TagType) -> int:
    return protocol.DATATYPE_IMG_RAW_2BPP if tt.bpp == 2 else protocol.DATATYPE_IMG_RAW_1BPP


def data_ver(data: bytes) -> int:
    """64-bit data version: the first 8 bytes of the MD5, like the ESP32 AP."""
    return int.from_bytes(hashlib.md5(data).digest()[:8], "little")


def indices_to_image(idx: np.ndarray, tt: TagType) -> Image.Image:
    return Image.fromarray(np.array(tt.palette, dtype=np.uint8)[idx])


def encode_image(img: Image.Image, tt: TagType, dither: bool = True) -> tuple[bytes, np.ndarray]:
    idx = to_indices(img, tt, dither)
    return encode(idx, tt), idx


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--hw", type=lambda s: int(s, 0), default=0x2B, help="OEPL hwType (default 0x2B)")
    ap.add_argument("--preview", help="also write a PNG of what the tag will show")
    ap.add_argument("--no-dither", action="store_true")
    a = ap.parse_args(argv)
    tt = tagtypes.get(a.hw)
    data, idx = encode_image(Image.open(a.input), tt, not a.no_dither)
    with open(a.output, "wb") as f:
        f.write(data)
    print(f"{tt.name}: {len(data)} bytes, dataVer {data_ver(data):016x}")
    if a.preview:
        indices_to_image(decode(data, tt), tt).save(a.preview)


if __name__ == "__main__":
    main()
