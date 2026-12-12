import random

import pytest
from PIL import Image

from oepl_dongle_ap import image, tagtypes
from oepl_dongle_ap.tagtypes import TagType, WHITE, BLACK, RED, YELLOW

TT = tagtypes.get(0x2B)


def random_indices(tt, seed=0) -> Image.Image:
    rnd = random.Random(seed)
    n = len(tt.palette)
    return Image.frombytes("L", (tt.width, tt.height), bytes(rnd.randrange(n) for _ in range(tt.width * tt.height)))


def reference_encode(idx: Image.Image, tt: TagType) -> bytes:
    """Straight transcription of colorquant.h quantizeImage() + makeimage.cpp, pixel by pixel."""
    w, h = idx.size
    r = image._effective_rotation(tt.rotatebuffer)
    bufw, bufh = (h, w) if r in (1, 3) else (w, h)
    px = idx.load()
    row = (bufw + 7) // 8
    planes = [bytearray(row * bufh), bytearray(row * bufh)]
    for y in range(bufh):
        for x in range(bufw):
            v = {0: lambda: px[x, y],
                 1: lambda: px[y, bufw - 1 - x],
                 2: lambda: px[bufw - 1 - x, bufh - 1 - y],
                 3: lambda: px[bufh - 1 - y, x]}[r]()
            mask, i = 1 << (7 - x % 8), y * row + x // 8
            if v in (1, 3):
                planes[0][i] |= mask
            if v in (2, 3):
                planes[1][i] |= mask
    return bytes(planes[0]) + (bytes(planes[1]) if tt.bpp == 2 else b"")


def test_2b_size():
    assert len(image.encode(random_indices(TT), TT)) == 384 * 168 * 2 // 8 == 16128


@pytest.mark.parametrize("rb", [0, 1, 2, 3])
@pytest.mark.parametrize("w,h,bpp", [(384, 168, 2), (100, 37, 1), (61, 30, 2)])
def test_matches_reference_and_roundtrips(rb, w, h, bpp):
    tt = TagType(0, "test", w, h, rb, bpp, (WHITE, BLACK, RED, YELLOW)[: 4 if bpp == 2 else 2])
    idx = random_indices(tt, rb)
    data = image.encode(idx, tt)
    assert data == reference_encode(idx, tt)
    assert image.decode(data, tt).tobytes() == idx.tobytes()


def test_2b_buffer_orientation():
    # rotatebuffer 3: B[y, x] = S[167 - x, y], so the image's top-left pixel ends up in
    # buffer row 0, column 167 -> byte 20, bit 0
    idx = Image.new("L", (384, 168), 0)
    idx.putpixel((0, 0), 1)
    data = image.encode(idx, TT)
    assert data[20] == 0x01
    assert sum(data) == 1


def test_palette_mapping():
    img = Image.new("RGB", (384, 168), "white")
    for i, c in enumerate([WHITE, BLACK, RED, YELLOW]):
        img.paste(c, (i * 96, 0, i * 96 + 96, 168))
    _, idx = image.encode_image(img, TT, dither=False)
    assert [idx.getpixel((x, 0)) for x in (0, 100, 200, 300)] == [0, 1, 2, 3]


def test_any_size_is_letterboxed():
    _, idx = image.encode_image(Image.new("RGB", (100, 100), "black"), TT)
    assert idx.size == (384, 168)
    assert idx.getpixel((0, 84)) == 0      # white border
    assert idx.getpixel((192, 84)) == 1


def test_preview_colors():
    idx = Image.frombytes("L", (4, 1), bytes([0, 1, 2, 3]))
    tt = TagType(0, "t", 4, 1, 0, 2, (WHITE, BLACK, RED, YELLOW))
    rgb = image.indices_to_image(idx, tt)
    assert [rgb.getpixel((x, 0)) for x in range(4)] == [WHITE, BLACK, RED, YELLOW]


def test_data_ver_stable():
    assert image.data_ver(b"abc") == image.data_ver(b"abc") != image.data_ver(b"abd")
