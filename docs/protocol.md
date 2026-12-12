# The OEPL 2.4 GHz protocol, as implemented here

These are notes from reimplementing the access point side in Python. The authoritative source is
the OpenEPaperLink firmware:
- the ESP32-C6 AP radio firmware: `ARM_Tag_FW/Arduino_OpenEPaperLink_C6_AP` in
  [OpenEPaperLink](https://github.com/OpenEPaperLink/OpenEPaperLink)
- the EFR32 tag firmware: [Tag_FW_EFR32xG22](https://github.com/OpenEPaperLink/Tag_FW_EFR32xG22),
  `firmware/oepl_radio.c`
- [Shared_OEPL_Definitions](https://github.com/OpenEPaperLink/Shared_OEPL_Definitions)

## Radio

- IEEE 802.15.4, 2.4 GHz, unencrypted.
- **PAN ID `0x4447`**. Channels **11, 15, 20, 25, 26**. The reference AP defaults to 25.
- The AP has a long (EUI-64) address and short address `0xFFFE`. It uses hardware address
  filtering and **auto-ACK** (not promiscuous mode).
- The AP sends its frames **without CSMA/CCA**: some of the tag's reply windows are only a few ms.
- Long addresses are little-endian on air. OEPL prints them MSB first
  (`AA:BB:CC:DD:EE:FF:00:11` is sent as `11 00 FF EE DD CC BB AA`).

## Frame formats

All payloads start with a packet-type byte. Every struct has a 1-byte "checksum": the sum of the
struct's remaining bytes, mod 256.

| Direction | Header | Frame control |
|-----------|--------|---------------|
| tag → AP broadcast (PING, check-in) | dst PAN, dst short `0xFFFF`, src PAN, src long | `0xC801` (no PAN-ID compression) |
| tag → AP unicast (block requests, XFER_COMPLETE) | PAN, dst long, src long | PAN-ID compression |
| AP → tag | PAN, dst long, src long | `0xCC41` (data, PAN-ID compression, no ACK request) |

| Type | Name | Direction | Payload after the type byte |
|------|------|-----------|-----------------------------|
| `0xED` | PING | tag → AP | none |
| `0xEE` | PONG | AP → tag | u8 channel |
| `0xE5` | AVAIL_DATA_REQ (check-in) | tag → AP | `AvailDataReq`, 21 bytes: crc, lastLQI, lastRSSI, temperature, u16 battery mV, hwType, wakeupReason, capabilities, u16 fwVersion, channel, customMode, 8 reserved |
| `0xE3` | AVAIL_DATA_SHORTREQ | tag → AP | none (a short check-in) |
| `0xE6` | AVAIL_DATA_INFO | AP → tag | `AvailDataInfo`, 17 bytes: crc, u64 dataVer, u32 dataSize, dataType, dataTypeArgument, u16 nextCheckIn (minutes) |
| `0xE4` / `0xE7` | BLOCK_REQUEST / PARTIAL | tag → AP | `blockRequest`, 17 bytes: crc, u64 ver, blockId, type, 6-byte bitmask of the wanted parts |
| `0xE9` | BLOCK_REQUEST_ACK | AP → tag | crc, u16 pleaseWaitMs |
| `0xE8` | BLOCK_PART | AP → tag | crc, blockId, partNo, 99 data bytes |
| `0xEA` / `0xEB` | XFER_COMPLETE / ACK | both | none |
| `0xEC` | CANCEL_XFER | AP → tag | none |

## Sequence

```
tag (no AP)  PING ×N on each channel ──►      AP: PONG(channel)       (tag locks onto this channel)
tag          check-in every ~40 s     ──►      AP: AVAIL_DATA_INFO     (dataType 0 = nothing new)
                                               ... or an image: type 0x21, size, dataVer = md5[:8]
tag          BLOCK_REQUEST(block 0, all 42 parts)
AP           BLOCK_REQUEST_ACK(pleaseWaitMs=50)
             (tag radio off for pleaseWaitMs, then listens for 350 ms)
AP           BLOCK_PART × as many as fit in the window
tag          BLOCK_PARTIAL_REQUEST(missing parts)  → ACK → parts ...
             ... repeat for every 4096-byte block ...
tag          XFER_COMPLETE            ──►      AP: XFER_COMPLETE_ACK   (within 10 ms!)
```

A block on air is `{u16 size, u16 sum(data bytes)} + data`, zero-padded to 42 × 99 bytes.

### Timing traps (EFR32 tag firmware)

- **The receive window does not stretch.** After the ACK wait the tag listens for **350 ms**,
  and receiving parts doesn't extend it. Through the USB RCP each part takes ~12 ms, so about 26
  of 42 parts fit. Sending the rest into the void makes us miss the tag's next request. `ap.py`
  stops at the window edge, and the tag asks for the rest in a partial request.
- **XFER_COMPLETE_ACK must arrive within 10 ms** (16 retries). `ap.py` sends it before doing
  anything else. We measured 6–7 ms via the dongle.
- Block requests that waited in our queue while we were sending are stale. The tag has already
  retried, so they are dropped.

## Image format (raw 2 bpp, type `0x21`)

From `resources/tagtypes/2B.json`, `ESP32_AP-Flasher/src/makeimage.cpp` and `include/colorquant.h`:

- `2B.json`: 384 × 168, `rotatebuffer: 3`, 2 bpp, palette white, black, red, yellow.
- The image is rotated into buffer orientation. For `rotatebuffer` 3 the buffer is 168 wide ×
  384 high, and `B[y][x] = image[167 - x][y]`.
- Two bit planes, MSB first, rows padded to whole bytes. Plane 0 has a bit set for black or
  yellow, plane 1 for red or yellow.
- Data = plane 0 + plane 1, with no header: 2 × 21 × 384 = **16128 bytes**.
- `dataVer` is any 64-bit value. Like the ESP32 AP, we use the first 8 bytes of the MD5. A tag
  that already stores an image with that version won't download it again.
- Compressed formats (zlib, G5) also exist and aren't implemented here yet.

## Using the RCP as a raw radio (Spinel)

- **Framing:** HDLC-lite, flag `0x7E`, escape `0x7D`. FCS is CRC-16/X.25.
- **Setup:** `PHY_ENABLED=1`, `PHY_CHAN`, `MAC_15_4_PANID`, `MAC_15_4_LADDR` (EUI-64, MSB first),
  `MAC_15_4_SADDR`, `MAC_PROMISCUOUS_MODE=0`, `MAC_RAW_STREAM_ENABLED=1`.
- **RX:** unsolicited `VALUE_IS STREAM_RAW`: `u16 len, psdu (incl. FCS), i8 rssi, i8 noise,
  u16 flags, struct{channel, lqi, u64 timestamp}, …`
- **TX:** `SET STREAM_RAW`: `u16 len, psdu (+2 dummy FCS bytes), channel, max backoffs,
  retries, csma, …`. The reply (`LAST_STATUS`) arrives when the frame is on air.
