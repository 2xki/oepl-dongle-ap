"""OpenEPaperLink 2.4 GHz protocol: constants, frame building and parsing.

Reimplemented from the reference firmware in github.com/OpenEPaperLink/OpenEPaperLink
(ARM_Tag_FW/Arduino_OpenEPaperLink_C6_AP) and github.com/OpenEPaperLink/Shared_OEPL_Definitions.
See docs/protocol.md.
"""
import struct

PAN_ID = 0x4447
CHANNELS = (11, 15, 20, 25, 26)

# Packet types (first payload byte)
PKT_TAG_RETURN_DATA = 0xE1
PKT_TAG_RETURN_DATA_ACK = 0xE2
PKT_AVAIL_DATA_SHORTREQ = 0xE3
PKT_BLOCK_REQUEST = 0xE4
PKT_AVAIL_DATA_REQ = 0xE5
PKT_AVAIL_DATA_INFO = 0xE6
PKT_BLOCK_PARTIAL_REQUEST = 0xE7
PKT_BLOCK_PART = 0xE8
PKT_BLOCK_REQUEST_ACK = 0xE9
PKT_XFER_COMPLETE = 0xEA
PKT_XFER_COMPLETE_ACK = 0xEB
PKT_CANCEL_XFER = 0xEC
PKT_PING = 0xED
PKT_PONG = 0xEE

PKT_NAMES = {v: k[4:] for k, v in globals().items() if k.startswith("PKT_") and isinstance(v, int)}

# Data types (AvailDataInfo.dataType)
DATATYPE_NOUPDATE = 0x00
DATATYPE_IMG_RAW_1BPP = 0x20
DATATYPE_IMG_RAW_2BPP = 0x21

# Block transfer
BLOCK_DATA_SIZE = 4096
BLOCK_PART_DATA_SIZE = 99
BLOCK_MAX_PARTS = 42

# Struct layouts (little-endian, packed)
AVAIL_DATA_REQ = struct.Struct("<BBbbHBBBHBB8s")   # 21 bytes
OLD_AVAIL_DATA_REQ = struct.Struct("<BBbbHBBB")     # 9 bytes
AVAIL_DATA_INFO = struct.Struct("<BQIBBH")          # 17 bytes
BLOCK_REQUEST = struct.Struct("<BQBB6s")            # 17 bytes
BLOCK_REQUEST_ACK = struct.Struct("<BH")            # 3 bytes
BLOCK_PART_HDR = struct.Struct("<BBB")              # checksum, blockId, partNo (+ 99 data bytes)
BLOCK_DATA_HDR = struct.Struct("<HH")               # size, sum of data bytes

FC_NORMAL = b"\x41\xCC"  # data frame, PAN-ID compression, dst+src long addresses, no ACK request


def add_crc(body: bytes) -> bytes:
    """OEPL 'checksum': byte 0 = sum of the remaining bytes, mod 256."""
    b = bytearray(body)
    b[0] = sum(b[1:]) & 0xFF
    return bytes(b)


def check_crc(body: bytes) -> bool:
    return len(body) > 0 and body[0] == (sum(body[1:]) & 0xFF)


# ---------------------------------------------------------------- addresses
def mac_to_str(mac_air: bytes) -> str:
    """802.15.4 long addresses are little-endian on air; print MSB first like OEPL does."""
    return ":".join(f"{b:02X}" for b in reversed(mac_air))


def mac_from_str(s: str) -> bytes:
    """'D4:FE:28:...' (MSB first) -> on-air byte order."""
    raw = bytes.fromhex(s.replace(":", "").replace("-", ""))
    if len(raw) != 8:
        raise ValueError(f"expected an 8-byte MAC, got {s!r}")
    return bytes(reversed(raw))


# ---------------------------------------------------------------- 802.15.4 parsing
def parse_mac_frame(psdu: bytes) -> dict:
    """Parse an 802.15.4 MAC header. `psdu` includes the 2-byte FCS at the end.

    Returns a dict with ftype, seq, ack_req, dpan, dst, span, src, payload (where present).
    """
    d = {"raw": psdu}
    if len(psdu) < 5:
        return d
    fc = struct.unpack_from("<H", psdu, 0)[0]
    panc = (fc >> 6) & 1
    dmode = (fc >> 10) & 3
    smode = (fc >> 14) & 3
    d.update(ftype=fc & 7, seq=psdu[2], ack_req=bool(fc & 0x20))
    i = 3
    try:
        if dmode:
            d["dpan"] = struct.unpack_from("<H", psdu, i)[0]
            i += 2
            n = 2 if dmode == 2 else 8
            d["dst"] = psdu[i:i + n]
            i += n
        if smode:
            if not panc:
                d["span"] = struct.unpack_from("<H", psdu, i)[0]
                i += 2
            n = 2 if smode == 2 else 8
            d["src"] = psdu[i:i + n]
            i += n
    except struct.error:
        return d
    if i > len(psdu) - 2:
        return d
    d["payload"] = psdu[i:-2]
    return d


def build_normal_frame(seq: int, pan: int, dst_air: bytes, src_air: bytes, payload: bytes) -> bytes:
    """AP -> tag frame (MacFrameNormal), without FCS."""
    return FC_NORMAL + bytes([seq & 0xFF]) + struct.pack("<H", pan) + dst_air + src_air + payload


def describe_frame(psdu: bytes, rssi=None, lqi=None, channel=None) -> str:
    """One-line human readable summary, used by the sniffer."""
    d = parse_mac_frame(psdu)
    head = f"ch{channel or '?':>2} rssi{rssi if rssi is not None else '?':>4} lqi{lqi if lqi is not None else '?':>4}"
    if "ftype" not in d:
        return f"{head}  short {psdu.hex()}"
    if d["ftype"] == 2:
        return f"{head}  ACK seq={d['seq']}"

    def addr(a):
        if a is None:
            return "-"
        return mac_to_str(a) if len(a) == 8 else f"{struct.unpack('<H', a)[0]:04X}"

    pan = d.get("dpan", d.get("span"))
    pl = d.get("payload", b"")
    kind = PKT_NAMES.get(pl[0], f"0x{pl[0]:02X}") if pl else "(empty)"
    pan_s = "-" if pan is None else f"{pan:04X}"
    return (f"{head}  type={d['ftype']} seq={d['seq']:3} pan={pan_s} "
            f"src={addr(d.get('src'))} dst={addr(d.get('dst'))}  {kind}  {pl[1:].hex()}")


def parse_checkin(payload: bytes) -> dict | None:
    """Parse an AVAIL_DATA_REQ / AVAIL_DATA_SHORTREQ payload (including the type byte).

    Returns None if the checksum is wrong.
    """
    kind, body = payload[0], payload[1:]
    if kind == PKT_AVAIL_DATA_SHORTREQ:
        return {"short": True}
    if len(body) >= AVAIL_DATA_REQ.size and check_crc(body[:AVAIL_DATA_REQ.size]):
        (_, lqi, rssi, temp, batt, hw, wake, caps, swver, chan, custom, _r) = AVAIL_DATA_REQ.unpack_from(body)
        return dict(short=False, last_lqi=lqi, last_rssi=rssi, temperature=temp, battery_mv=batt,
                    hw_type=hw, wakeup_reason=wake, capabilities=caps, fw_version=swver,
                    channel=chan, custom_mode=custom)
    if len(body) >= OLD_AVAIL_DATA_REQ.size and check_crc(body[:OLD_AVAIL_DATA_REQ.size]):
        (_, lqi, rssi, temp, batt, hw, wake, caps) = OLD_AVAIL_DATA_REQ.unpack_from(body)
        return dict(short=False, last_lqi=lqi, last_rssi=rssi, temperature=temp, battery_mv=batt,
                    hw_type=hw, wakeup_reason=wake, capabilities=caps)
    return None


def avail_data_info(ver: int = 0, size: int = 0, data_type: int = DATATYPE_NOUPDATE,
                    arg: int = 0, next_checkin_min: int = 0) -> bytes:
    return bytes([PKT_AVAIL_DATA_INFO]) + add_crc(
        AVAIL_DATA_INFO.pack(0, ver, size, data_type, arg, next_checkin_min))


def block_parts(data: bytes, block_id: int) -> list[bytes]:
    """Split block `block_id` of `data` into the 42 x 99-byte parts the tag expects.

    A block on air is {u16 size, u16 sum(data)} + data, zero padded to 42 * 99 bytes.
    """
    blk = data[block_id * BLOCK_DATA_SIZE:(block_id + 1) * BLOCK_DATA_SIZE]
    buf = BLOCK_DATA_HDR.pack(len(blk), sum(blk) & 0xFFFF) + blk
    buf = buf.ljust(BLOCK_MAX_PARTS * BLOCK_PART_DATA_SIZE, b"\0")
    return [buf[c * BLOCK_PART_DATA_SIZE:(c + 1) * BLOCK_PART_DATA_SIZE] for c in range(BLOCK_MAX_PARTS)]


def block_part_payload(block_id: int, part_no: int, chunk: bytes) -> bytes:
    return bytes([PKT_BLOCK_PART]) + add_crc(BLOCK_PART_HDR.pack(0, block_id, part_no) + chunk)


def requested_parts(mask: bytes) -> list[int]:
    return [c for c in range(BLOCK_MAX_PARTS) if mask[c // 8] & (1 << (c % 8))]
