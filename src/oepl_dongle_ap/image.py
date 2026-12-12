"""Encode images in the OEPL raw bit-plane formats (DATATYPE_IMG_RAW_1BPP / _2BPP).

Format (from OpenEPaperLink ESP32_AP-Flasher/src/makeimage.cpp and include/colorquant.h):
  - The image is rotated into the panel's buffer orientation according to `rotatebuffer`.
  - Each pixel gets a palette index (0 white, 1 black, 2 red, 3 yellow).
  - plane0 has a bit set for index 1 or 3, plane1 for index 2 or 3. MSB first, rows padded to
    whole bytes.
  - Raw data = plane0 (+ plane1 for 2 bpp). No header.

Only Pillow is needed (no numpy), so it installs easily on small boards. Palette indices are
handled as mode "L" images whose pixel values are the indices.

CLI:
  oepl-image in.png out.bin [--hw 0x2B] [--preview preview.png] [--no-dither]
"""
import argparse
import hashlib

from PIL import Image, ImageChops, ImageOps

from . import protocol, tagtypes
from .tagtypes import TagType

T = Image.Transpose
_PLANE_LUTS = (
    [255 if v in (1, 3) else 0 for v in range(256)],  # plane 0: black or yellow
    [255 if v in (2, 3) else 0 for v in range(256)],  # plane 1: red or yellow
)


def _palette_image(palette) -> Image.Image:
    pal = Image.new("P", (1, 1))
    flat = [c for rgb in palette for c in rgb]
    pal.putpalette(flat + flat[:3] * (256 - len(palette)))
    return pal


def to_indices(img: Image.Image, tt: TagType, dither: bool = True) -> Image.Image:
    """Fit an image to the panel (letterboxed on white) and map it to palette indices.

    Returns a mode "L" image of the panel size whose pixel values are palette indices.
    """
    img = ImageOps.exif_transpose(img).convert("RGB")
    if img.size != (tt.width, tt.height):
        img = ImageOps.pad(img, (tt.width, tt.height), color=tt.palette[0], method=Image.Resampling.LANCZOS)
    palette = tt.palette if tt.bpp == 2 else tt.palette[:2]
    q = img.quantize(palette=_palette_image(palette),
                     dither=Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE)
    return Image.frombytes("L", q.size, q.tobytes())  # reinterpret palette indices as values


def _effective_rotation(rotatebuffer: int) -> int:
    """Same arithmetic as makeimage.cpp spr2color() with no user rotation."""
    if rotatebuffer % 2:
        return (3 + (rotatebuffer - 1)) % 4
    return rotatebuffer % 4


def _to_buffer(idx: Image.Image, rotatebuffer: int) -> Image.Image:
    """Rotate into buffer orientation, matching colorquant.h quantizeImage()."""
    r = _effective_rotation(rotatebuffer)
    if r == 0:
        return idx
    if r == 1:   # B(x, y) = S(y, bufw-1-x)
        return idx.transpose(T.TRANSPOSE).transpose(T.FLIP_LEFT_RIGHT)
    if r == 2:   # B(x, y) = S(bufw-1-x, bufh-1-y)
        return idx.transpose(T.ROTATE_180)
    return idx.transpose(T.TRANSPOSE).transpose(T.FLIP_TOP_BOTTOM)  # B(x, y) = S(bufh-1-y, x)


def _from_buffer(buf: Image.Image, rotatebuffer: int) -> Image.Image:
    r = _effective_rotation(rotatebuffer)
    if r == 0:
        return buf
    if r == 1:
        return buf.transpose(T.FLIP_LEFT_RIGHT).transpose(T.TRANSPOSE)
    if r == 2:
        return buf.transpose(T.ROTATE_180)
    return buf.transpose(T.FLIP_TOP_BOTTOM).transpose(T.TRANSPOSE)


def _plane(buf: Image.Image, k: int) -> bytes:
    # Mode "1" packs 8 pixels per byte, MSB first, rows padded to whole bytes: exactly the tag format
    return buf.point(_PLANE_LUTS[k]).convert("1", dither=Image.Dither.NONE).tobytes()


def encode(idx: Image.Image, tt: TagType) -> bytes:
    assert idx.size == (tt.width, tt.height), f"expected {(tt.width, tt.height)}, got {idx.size}"
    buf = _to_buffer(idx, tt.rotatebuffer)
    data = _plane(buf, 0)
    if tt.bpp == 2:
        data += _plane(buf, 1)
    return data


def decode(data: bytes, tt: TagType) -> Image.Image:
    """Inverse of encode(): raw data -> palette index image (mode "L", panel size)."""
    r = _effective_rotation(tt.rotatebuffer)
    size = (tt.height, tt.width) if r in (1, 3) else (tt.width, tt.height)
    n = (size[0] + 7) // 8 * size[1]
    buf = Image.frombytes("1", size, data[:n]).convert("L").point(lambda v: 1 if v else 0)
    if tt.bpp == 2:  # index = plane0 + 2 * plane1
        p1 = Image.frombytes("1", size, data[n:2 * n]).convert("L").point(lambda v: 2 if v else 0)
        buf = ImageChops.add(buf, p1)
    return _from_buffer(buf, tt.rotatebuffer)


def data_type(tt: TagType) -> int:
    return protocol.DATATYPE_IMG_RAW_2BPP if tt.bpp == 2 else protocol.DATATYPE_IMG_RAW_1BPP


def data_ver(data: bytes) -> int:
    """64-bit data version: the first 8 bytes of the MD5, like the ESP32 AP."""
    return int.from_bytes(hashlib.md5(data).digest()[:8], "little")


def indices_to_image(idx: Image.Image, tt: TagType) -> Image.Image:
    p = Image.frombytes("P", idx.size, idx.tobytes())
    flat = [c for rgb in tt.palette for c in rgb]
    p.putpalette(flat + [0] * (768 - len(flat)))
    return p.convert("RGB")


def encode_image(img: Image.Image, tt: TagType, dither: bool = True) -> tuple:
    """Returns (raw data, palette index image)."""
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
