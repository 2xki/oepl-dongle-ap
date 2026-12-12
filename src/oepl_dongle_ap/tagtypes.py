"""Display parameters per OEPL hardware type.

Values come from OpenEPaperLink's resources/tagtypes/<hwType>.json. Only types with bit-plane
image formats (bpp 1 or 2) are supported by image.py. To add a tag, copy width, height,
rotatebuffer, bpp and the colortable (in order) from its JSON file.

Tested: 0x2B. The others are untested: please report back if you try one.
"""
from dataclasses import dataclass

WHITE, BLACK, RED, YELLOW = (255, 255, 255), (0, 0, 0), (255, 0, 0), (255, 255, 0)


@dataclass(frozen=True)
class TagType:
    hw_type: int
    name: str
    width: int
    height: int
    rotatebuffer: int
    bpp: int
    palette: tuple  # index order matters: 0 white, 1 black, 2 red, 3 yellow
    tested: bool = False


TAG_TYPES = {
    0x2B: TagType(0x2B, 'Solum M3 2.9" BWRY', 384, 168, 3, 2, (WHITE, BLACK, RED, YELLOW), tested=True),
}


def get(hw_type: int) -> TagType:
    try:
        return TAG_TYPES[hw_type]
    except KeyError:
        raise KeyError(f"unknown hwType 0x{hw_type:02X}; add it to tagtypes.py "
                       f"(see OpenEPaperLink resources/tagtypes/{hw_type:02X}.json)") from None
