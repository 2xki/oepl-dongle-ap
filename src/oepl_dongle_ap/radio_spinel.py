"""Minimal Spinel / HDLC-lite client for an OpenThread RCP, used as a raw IEEE 802.15.4 radio.

Tested with OpenThread RCP 2.5.3 on a Sonoff ZBDongle-E (EFR32MG21).

CLI:
  oepl-radio info
  oepl-radio sniff --channel 25        # promiscuous, decodes OEPL frames
  oepl-radio sniff --hop               # cycle the OEPL channels
"""
import argparse
import logging
import queue
import struct
import sys
import threading
import time

import serial

from . import protocol

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- HDLC-lite
HDLC_FLAG, HDLC_ESC = 0x7E, 0x7D
_ESCAPED = {0x7E, 0x7D, 0x11, 0x13, 0xF8}


def crc16_x25(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def hdlc_encode(payload: bytes) -> bytes:
    body = payload + struct.pack("<H", crc16_x25(payload))
    out = bytearray([HDLC_FLAG])
    for b in body:
        if b in _ESCAPED:
            out += bytes([HDLC_ESC, b ^ 0x20])
        else:
            out.append(b)
    out.append(HDLC_FLAG)
    return bytes(out)


class HdlcDecoder:
    def __init__(self):
        self.buf = bytearray()
        self.esc = False

    def feed(self, data: bytes):
        """Yield every complete frame with a valid FCS."""
        for b in data:
            if b == HDLC_FLAG:
                if len(self.buf) >= 3:
                    frame, fcs = bytes(self.buf[:-2]), struct.unpack("<H", self.buf[-2:])[0]
                    if crc16_x25(frame) == fcs:
                        yield frame
                self.buf.clear()
                self.esc = False
            elif b == HDLC_ESC:
                self.esc = True
            else:
                self.buf.append(b ^ 0x20 if self.esc else b)
                self.esc = False


# ---------------------------------------------------------------- Spinel
CMD_RESET, CMD_GET, CMD_SET = 0x01, 0x02, 0x03
CMD_VALUE_IS = 0x06

PROP_LAST_STATUS = 0x00
PROP_PROTOCOL_VERSION = 0x01
PROP_NCP_VERSION = 0x02
PROP_HWADDR = 0x08
PROP_PHY_ENABLED = 0x20
PROP_PHY_CHAN = 0x21
PROP_PHY_TX_POWER = 0x25
PROP_MAC_15_4_LADDR = 0x34
PROP_MAC_15_4_SADDR = 0x35
PROP_MAC_15_4_PANID = 0x36
PROP_MAC_RAW_STREAM_ENABLED = 0x37
PROP_MAC_PROMISCUOUS_MODE = 0x38
PROP_STREAM_DEBUG = 0x70
PROP_STREAM_RAW = 0x71

STATUS_OK = 0
STATUS_RESET_POWER_ON = 112


def pack_uint(v: int) -> bytes:
    """Spinel packed unsigned integer (7 bits per byte, little-endian, MSB = continue)."""
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def unpack_uint(data: bytes, i: int = 0):
    v = shift = 0
    while True:
        b = data[i]
        i += 1
        v |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return v, i


class RxFrame:
    """A received 802.15.4 frame. `psdu` includes the 2-byte FCS."""
    __slots__ = ("psdu", "rssi", "lqi", "channel", "timestamp", "t_host")

    def __repr__(self):
        return f"<RxFrame ch={self.channel} rssi={self.rssi} lqi={self.lqi} {self.psdu.hex()}>"


def parse_stream_raw(v: bytes) -> RxFrame:
    """Decode a PROP_STREAM_RAW value: d(psdu) c(rssi) c(noise) S(flags) d(C channel, C lqi, X ts) ..."""
    (n,) = struct.unpack_from("<H", v, 0)
    f = RxFrame()
    f.t_host = time.monotonic()
    f.psdu = bytes(v[2:2 + n])
    i = 2 + n
    f.rssi = struct.unpack_from("<b", v, i)[0] if len(v) > i else None
    f.channel = f.lqi = f.timestamp = None
    try:
        j = i + 1 + 1 + 2 + 2  # rssi, noise floor, flags, struct length
        f.channel, f.lqi, f.timestamp = struct.unpack_from("<BBQ", v, j)
    except struct.error:
        pass
    return f


class SpinelRadio:
    """Talks Spinel to an OpenThread RCP over a serial port.

    Received frames are put on `rx_frames` (a queue.Queue of RxFrame) by a reader thread.
    """

    def __init__(self, port: str, baud: int = 460800):
        self.ser = serial.Serial(port, baud, timeout=0.2)
        self.dec = HdlcDecoder()
        self.rx_frames: "queue.Queue[RxFrame]" = queue.Queue()
        self._replies: dict = {}
        self._cv = threading.Condition()
        self._tx_lock = threading.Lock()
        self._tid = 0
        self._running = True
        self.channel = None
        self._thread = threading.Thread(target=self._reader, name="spinel-rx", daemon=True)
        self._thread.start()

    # -- transport
    def _reader(self):
        while self._running:
            try:
                data = self.ser.read(max(1, self.ser.in_waiting))  # return as soon as bytes arrive
            except (serial.SerialException, OSError) as e:
                log.error("serial read failed: %s", e)
                self._running = False
                with self._cv:
                    self._cv.notify_all()
                return
            if not data:
                continue
            for frame in self.dec.feed(data):
                try:
                    self._handle(frame)
                except Exception:  # never let a bad frame kill the reader
                    log.exception("bad spinel frame %s", frame.hex())

    @property
    def alive(self) -> bool:
        return self._running and self._thread.is_alive()

    def _handle(self, frame: bytes):
        tid = frame[0] & 0x0F
        cmd, i = unpack_uint(frame, 1)
        prop, i = unpack_uint(frame, i)
        value = frame[i:]
        if cmd == CMD_VALUE_IS and prop == PROP_STREAM_RAW and tid == 0:
            self.rx_frames.put(parse_stream_raw(value))
            return
        if cmd == CMD_VALUE_IS and prop == PROP_STREAM_DEBUG:
            log.debug("rcp debug: %r", value)
            return
        if tid:
            with self._cv:
                self._replies[tid] = (cmd, prop, value)
                self._cv.notify_all()
        elif prop == PROP_LAST_STATUS:
            st, _ = unpack_uint(value)
            if st == STATUS_RESET_POWER_ON:
                log.debug("rcp reset")
            else:
                log.info("rcp unsolicited status %d", st)

    def _next_tid(self):
        self._tid = self._tid % 15 + 1
        return self._tid

    def request(self, cmd: int, prop: int | None = None, value: bytes = b"", timeout: float = 1.0):
        with self._tx_lock:
            tid = self._next_tid()
            pkt = bytes([0x80 | tid]) + pack_uint(cmd)
            if prop is not None:
                pkt += pack_uint(prop) + value
            with self._cv:
                self._replies.pop(tid, None)
                self.ser.write(hdlc_encode(pkt))
                if not self._cv.wait_for(lambda: tid in self._replies or not self._running, timeout):
                    raise TimeoutError(f"no reply to cmd={cmd} prop={prop}")
                if tid not in self._replies:
                    raise ConnectionError("radio disconnected")
                return self._replies.pop(tid)

    def get(self, prop):
        _, rprop, value = self.request(CMD_GET, prop)
        if rprop == PROP_LAST_STATUS and prop != PROP_LAST_STATUS:
            raise RuntimeError(f"get {prop:#x} failed, status {unpack_uint(value)[0]}")
        return value

    def set(self, prop, value: bytes):
        _, rprop, rvalue = self.request(CMD_SET, prop, value)
        if rprop == PROP_LAST_STATUS:
            st = unpack_uint(rvalue)[0]
            if st != STATUS_OK:
                raise RuntimeError(f"set {prop:#x} failed, status {st}")
        return rvalue

    # -- high level
    def reset(self):
        self.ser.reset_input_buffer()
        self.ser.write(hdlc_encode(bytes([0x80]) + pack_uint(CMD_RESET)))
        time.sleep(0.5)
        self.ser.reset_input_buffer()

    def version(self) -> str:
        return self.get(PROP_NCP_VERSION).rstrip(b"\0").decode(errors="replace")

    def hwaddr(self) -> bytes:
        """The dongle's EUI-64, MSB first."""
        return bytes(self.get(PROP_HWADDR)[:8])

    def set_channel(self, ch: int):
        self.set(PROP_PHY_CHAN, bytes([ch]))
        self.channel = ch

    def set_tx_power(self, dbm: int):
        self.set(PROP_PHY_TX_POWER, struct.pack("<b", dbm))

    def setup(self, channel: int, pan_id: int | None = None, ext_addr: bytes | None = None,
              short_addr: int = 0xFFFE, promiscuous: bool = False):
        """Enable the radio. With promiscuous=False the RCP filters on PAN/address and auto-ACKs."""
        self.set(PROP_PHY_ENABLED, b"\x01")
        self.set_channel(channel)
        if pan_id is not None:
            self.set(PROP_MAC_15_4_PANID, struct.pack("<H", pan_id))
        if ext_addr is not None:
            self.set(PROP_MAC_15_4_LADDR, ext_addr)
        self.set(PROP_MAC_15_4_SADDR, struct.pack("<H", short_addr))
        self.set(PROP_MAC_PROMISCUOUS_MODE, b"\x02" if promiscuous else b"\x00")
        self.set(PROP_MAC_RAW_STREAM_ENABLED, b"\x01")

    def transmit(self, psdu_no_fcs: bytes, csma: bool = True, retries: int = 0, timeout: float = 0.5) -> int:
        """Send one frame and wait until it is on air. The radio adds the FCS. Returns the status (0 = ok)."""
        psdu = psdu_no_fcs + b"\0\0"
        # metadata: channel, max CSMA backoffs, max frame retries, CSMA enabled, header updated, is retx, skip AES
        meta = bytes([self.channel, 4, retries, 1 if csma else 0, 0, 0, 0])
        _, prop, value = self.request(CMD_SET, PROP_STREAM_RAW,
                                      struct.pack("<H", len(psdu)) + psdu + meta, timeout)
        return unpack_uint(value)[0] if prop == PROP_LAST_STATUS else -1

    def close(self):
        self._running = False
        self._thread.join(timeout=1)
        self.ser.close()


# ---------------------------------------------------------------- CLI
def _cmd_info(r: SpinelRadio, _args):
    print("version :", r.version())
    print("protocol:", r.get(PROP_PROTOCOL_VERSION).hex())
    print("hwaddr  :", r.hwaddr().hex(":"))


def _cmd_sniff(r: SpinelRadio, args):
    chans = list(protocol.CHANNELS) if args.hop else [args.channel]
    r.setup(chans[0], promiscuous=True)
    print(f"sniffing on {chans} (Ctrl-C to stop)", file=sys.stderr)
    idx, switch_at = 0, time.monotonic() + args.dwell
    while True:
        try:
            f = r.rx_frames.get(timeout=0.1)
            d = protocol.parse_mac_frame(f.psdu)
            if args.oepl_only and protocol.PAN_ID not in (d.get("dpan"), d.get("span")):
                continue
            print(time.strftime("%H:%M:%S"),
                  protocol.describe_frame(f.psdu, f.rssi, f.lqi, f.channel or r.channel), flush=True)
        except queue.Empty:
            pass
        if len(chans) > 1 and time.monotonic() >= switch_at:
            idx = (idx + 1) % len(chans)
            r.set_channel(chans[idx])
            switch_at = time.monotonic() + args.dwell


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=460800)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info", help="show RCP firmware version and address")
    s = sub.add_parser("sniff", help="print every frame on a channel")
    s.add_argument("--channel", type=int, default=25)
    s.add_argument("--hop", action="store_true", help="cycle through the OEPL channels")
    s.add_argument("--dwell", type=float, default=3.0, help="seconds per channel when hopping")
    s.add_argument("--oepl-only", action="store_true", help="hide non-OEPL traffic (Zigbee etc.)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    r = SpinelRadio(args.port, args.baud)
    try:
        r.reset()
        {"info": _cmd_info, "sniff": _cmd_sniff}[args.cmd](r, args)
    except KeyboardInterrupt:
        pass
    finally:
        r.close()


if __name__ == "__main__":
    main()
