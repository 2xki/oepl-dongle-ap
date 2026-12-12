import numpy as np
import pytest
from PIL import Image

from oepl_dongle_ap import image, tagtypes
from oepl_dongle_ap.tagtypes import TagType, WHITE, BLACK, RED, YELLOW

TT = tagtypes.get(0x2B)


def random_indices(tt, seed=0):
    return np.random.default_rng(seed).integers(0, len(tt.palette), (tt.height, tt.width), dtype=np.uint8)


def test_2b_size():
    idx = random_indices(TT)
    assert len(image.encode(idx, TT)) == 384 * 168 * 2 // 8 == 16128


@pytest.mark.parametrize("rb", [0, 1, 2, 3])
@pytest.mark.parametrize("w,h,bpp", [(384, 168, 2), (296, 128, 1), (250, 122, 2)])
def test_roundtrip_all_rotations(rb, w, h, bpp):
    tt = TagType(0, "test", w, h, rb, bpp, (WHITE, BLACK, RED, YELLOW)[: 4 if bpp == 2 else 2])
    idx = random_indices(tt, rb)
    assert np.array_equal(image.decode(image.encode(idx, tt), tt), idx)


def test_2b_buffer_orientation():
    # Reference mapping derived from colorquant.h for rotatebuffer 3: B[y, x] = S[167 - x, y]
    idx = np.zeros((168, 384), np.uint8)
    idx[0, 0] = 1  # black pixel at the top-left of the image
    data = image.encode(idx, TT)
    # -> buffer row y=0, column x=167 -> byte 167 // 8 = 20, bit 7 - (167 % 8) = 0
    assert data[20] == 0x01
    assert sum(data) == 1


def test_palette_mapping_and_planes():
    img = Image.new("RGB", (384, 168), "white")
    for i, c in enumerate([WHITE, BLACK, RED, YELLOW]):
        img.paste(c, (i * 96, 0, i * 96 + 96, 168))
    data, idx = image.encode_image(img, TT, dither=False)
    assert set(np.unique(idx)) == {0, 1, 2, 3}
    assert idx[0, 0] == 0 and idx[0, 100] == 1 and idx[0, 200] == 2 and idx[0, 300] == 3


def test_any_size_is_letterboxed():
    data, idx = image.encode_image(Image.new("RGB", (100, 100), "black"), TT)
    assert idx.shape == (168, 384)
    assert idx[84, 0] == 0  # white border
    assert idx[84, 192] == 1


def test_data_ver_stable():
    assert image.data_ver(b"abc") == image.data_ver(b"abc") != image.data_ver(b"abd")
