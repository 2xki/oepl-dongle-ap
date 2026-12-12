import struct

from oepl_dongle_ap import protocol as P
from oepl_dongle_ap.radio_spinel import HdlcDecoder, crc16_x25, hdlc_encode, pack_uint, unpack_uint

TAG = "D4:FE:28:FF:FE:01:03:8F"


def test_crc16_x25_check_value():
    assert crc16_x25(b"123456789") == 0x906E


def test_hdlc_roundtrip_with_escapes():
    payload = bytes([0x81, 0x7E, 0x7D, 0x11, 0x13, 0xF8, 0x00, 0xFF])
    frames = list(HdlcDecoder().feed(hdlc_encode(payload)))
    assert frames == [payload]


def test_hdlc_rejects_bad_fcs():
    enc = bytearray(hdlc_encode(b"\x81\x02\x03"))
    enc[2] ^= 0x01
    assert list(HdlcDecoder().feed(bytes(enc))) == []


def test_spinel_packed_uint():
    for v in (0, 1, 0x7F, 0x80, 0x3FFF, 0x4000, 123456):
        assert unpack_uint(pack_uint(v)) == (v, len(pack_uint(v)))
    assert pack_uint(0x71) == b"\x71"
    assert pack_uint(0x80) == b"\x80\x01"


def test_oepl_checksum():
    body = P.add_crc(b"\x00\x01\x02\xFF")
    assert body[0] == (1 + 2 + 0xFF) & 0xFF
    assert P.check_crc(body)
    assert not P.check_crc(b"\x00\x01")


def test_mac_roundtrip():
    air = P.mac_from_str(TAG)
    assert air[0] == 0x8F and air[-1] == 0xD4
    assert P.mac_to_str(air) == TAG


def test_real_checkin_parses():
    # Captured from a Solum M3 2.9" BWRY tag (hwType 0x2B)
    body = bytes.fromhex("71d2de18700b2bfcc32b001900000000000000000000")
    info = P.parse_checkin(bytes([P.PKT_AVAIL_DATA_REQ]) + body)
    assert info["hw_type"] == 0x2B
    assert info["battery_mv"] == 2928
    assert info["temperature"] == 24
    assert info["channel"] == 25


def test_bad_checkin_rejected():
    assert P.parse_checkin(bytes([P.PKT_AVAIL_DATA_REQ]) + b"\x00" * 5 + b"\x01") is None


def test_parse_ping_frame():
    # Broadcast frame as sent by the tag: dst PAN + short broadcast, src PAN + long address
    src = P.mac_from_str(TAG)
    psdu = struct.pack("<HBHHH", 0xC801, 7, P.PAN_ID, 0xFFFF, P.PAN_ID) + src + bytes([P.PKT_PING]) + b"\0\0"
    d = P.parse_mac_frame(psdu)
    assert d["dpan"] == P.PAN_ID and d["span"] == P.PAN_ID
    assert d["src"] == src
    assert d["payload"] == bytes([P.PKT_PING])


def test_build_normal_frame_roundtrip():
    dst, src = P.mac_from_str(TAG), bytes(range(8))
    psdu = P.build_normal_frame(5, P.PAN_ID, dst, src, b"\xEE\x19") + b"\0\0"
    d = P.parse_mac_frame(psdu)
    assert (d["ftype"], d["seq"], d["dpan"], d["dst"], d["src"], d["payload"]) == (1, 5, P.PAN_ID, dst, src, b"\xEE\x19")
    assert not d["ack_req"]


def test_avail_data_info_layout():
    pkt = P.avail_data_info(ver=0x1122334455667788, size=16128, data_type=0x21)
    assert pkt[0] == P.PKT_AVAIL_DATA_INFO
    assert len(pkt) == 1 + 17
    assert P.check_crc(pkt[1:])
    _, ver, size, dtype, arg, nci = P.AVAIL_DATA_INFO.unpack(pkt[1:])
    assert (ver, size, dtype, arg, nci) == (0x1122334455667788, 16128, 0x21, 0, 0)


def test_block_parts_layout():
    data = bytes(range(256)) * 40  # 10240 bytes -> blocks of 4096, 4096, 2048
    parts = P.block_parts(data, 2)
    assert len(parts) == P.BLOCK_MAX_PARTS and all(len(p) == 99 for p in parts)
    buf = b"".join(parts)
    size, csum = struct.unpack_from("<HH", buf)
    assert size == 2048
    assert csum == sum(data[8192:]) & 0xFFFF
    assert buf[4:4 + size] == data[8192:]


def test_block_part_payload_fits_in_frame():
    payload = P.block_part_payload(1, 41, b"\xAA" * 99)
    frame = P.build_normal_frame(0, P.PAN_ID, bytes(8), bytes(8), payload)
    assert len(frame) + 2 <= 127  # 802.15.4 max PSDU incl. FCS
    assert P.check_crc(payload[1:])


def test_requested_parts():
    assert P.requested_parts(b"\x01\x00\x00\x00\x00\x02") == [0, 41]
