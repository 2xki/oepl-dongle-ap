"""OpenEPaperLink access point running on a PC / Raspberry Pi with an OpenThread RCP dongle.

Answers tag PINGs and check-ins, and delivers queued images with the OEPL block transfer.

CLI:
  oepl-ap listen [--channel 25]                         # keep tags connected, log check-ins
  oepl-ap send 00:00:00:00:00:00:00:00 picture.png      # deliver one image, exit when confirmed
"""
import argparse
import logging
import queue
import threading
import time
from dataclasses import dataclass, field

from . import protocol as P
from .radio_spinel import SpinelRadio, RxFrame

log = logging.getLogger(__name__)


@dataclass
class Pending:
    data: bytes
    data_type: int
    ver: int
    arg: int = 0
    queued_at: float = field(default_factory=time.time)
    t_start: float | None = None
    rerequests: int = 0


@dataclass
class TagStatus:
    mac: str
    last_seen: float = 0.0
    rssi: int | None = None
    battery_mv: int | None = None
    temperature: int | None = None
    hw_type: int | None = None
    fw_version: int | None = None
    channel: int | None = None
    checkins: int = 0


class AccessPoint:
    """The OEPL AP state machine. Call run() in a thread; queue() is thread-safe.

    Timing constraints of the EFR32 tag firmware (Tag_FW_EFR32xG22 oepl_radio.c):
      - after BLOCK_REQUEST_ACK the tag idles its radio for pleaseWaitMs, then listens for one
        350 ms window (not extended by received parts) and then sends a partial request;
      - after XFER_COMPLETE it waits only 10 ms for the ACK (16 retries).

    Hooks (called from the AP thread, keep them quick):
      on_checkin(status: TagStatus)
      on_complete(mac: str, ver: int, seconds: float | None)
    """

    TAG_RX_WINDOW_MS = 350      # tag listens this long for block parts
    WINDOW_SAFETY_MS = 25       # stop sending this long before the window closes
    STALE_REQUEST_MS = 200      # ignore block requests older than this

    def __init__(self, radio: SpinelRadio, channel: int = 25, *,
                 please_wait_ms: int = 50, send_margin_ms: int = 15, part_gap_ms: float = 0.0,
                 tx_power_dbm: int | None = None, on_checkin=None, on_complete=None):
        self.r = radio
        self.channel = channel
        self.please_wait_ms = please_wait_ms
        self.send_margin_ms = send_margin_ms
        self.part_gap_ms = part_gap_ms
        self.on_checkin = on_checkin
        self.on_complete = on_complete
        self.seq = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.pending: dict[bytes, Pending] = {}
        self.tags: dict[str, TagStatus] = {}
        self.completed: list[str] = []

        self.mac_be = radio.hwaddr()                 # MSB first, as Spinel takes it
        self.mac_air = bytes(reversed(self.mac_be))  # little-endian, as it appears on air
        radio.setup(channel, pan_id=P.PAN_ID, ext_addr=self.mac_be, promiscuous=False)
        if tx_power_dbm is not None:
            radio.set_tx_power(tx_power_dbm)
        log.info("AP up: channel %d, PAN %04X, MAC %s", channel, P.PAN_ID, P.mac_to_str(self.mac_air))

    # ------------------------------------------------------------ public API
    @property
    def mac(self) -> str:
        return P.mac_to_str(self.mac_air)

    def queue(self, mac: str, data: bytes, data_type: int, ver: int, arg: int = 0, picture=None):
        """Offer `data` to tag `mac` at its next check-in. Replaces anything already pending for it.

        `picture` (the image itself) is only used by other backends such as httpap.HttpAP."""
        mac_air = P.mac_from_str(mac)
        with self._lock:
            self.pending[mac_air] = Pending(data, data_type, ver, arg)
        log.info("queued %d bytes type 0x%02X ver %016x for %s", len(data), data_type, ver, P.mac_to_str(mac_air))

    def cancel(self, mac: str):
        with self._lock:
            self.pending.pop(P.mac_from_str(mac), None)

    def pending_for(self, mac: str) -> Pending | None:
        with self._lock:
            return self.pending.get(P.mac_from_str(mac))

    def stop(self):
        self._stop.set()

    def run(self, until_done: bool = False, linger_s: float = 2.0):
        """Process frames until stop() (or, with until_done, until all queued data is delivered)."""
        done_at = None
        while not self._stop.is_set():
            if not self.r.alive:
                raise ConnectionError("radio connection lost")
            if until_done:
                with self._lock:
                    idle = not self.pending
                if idle and self.completed:
                    done_at = done_at or time.monotonic()
                    if time.monotonic() - done_at >= linger_s:
                        return
            try:
                f = self.r.rx_frames.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.handle(f)
            except Exception:  # keep the AP alive
                log.exception("error handling frame %s", f.psdu.hex())

    # ------------------------------------------------------------ internals
    def _send(self, dst_air: bytes, pan: int, payload: bytes) -> int:
        # No CSMA, like the reference C6 AP: the tags' reply windows are only a few ms long
        self.seq = (self.seq + 1) & 0xFF
        return self.r.transmit(P.build_normal_frame(self.seq, pan, dst_air, self.mac_air, payload), csma=False)

    def handle(self, f: RxFrame):
        d = P.parse_mac_frame(f.psdu)
        if d.get("ftype") != 1 or not d.get("payload"):
            return
        if P.PAN_ID not in (d.get("dpan"), d.get("span")):
            return
        src = d.get("src")
        if src is None or len(src) != 8:
            return
        kind = d["payload"][0]
        pan = d.get("dpan", d.get("span", P.PAN_ID))
        age_ms = (time.monotonic() - f.t_host) * 1000
        if kind == P.PKT_XFER_COMPLETE:
            self._on_xfer_complete(src, pan, f)
        elif kind == P.PKT_PING:
            self._on_ping(src, d, f)
        elif kind in (P.PKT_AVAIL_DATA_REQ, P.PKT_AVAIL_DATA_SHORTREQ):
            self._on_checkin(src, pan, d, f)
        elif kind in (P.PKT_BLOCK_REQUEST, P.PKT_BLOCK_PARTIAL_REQUEST):
            if age_ms > self.STALE_REQUEST_MS:
                # We were busy sending; the tag has given up on this request and will send a new one
                log.debug("dropping stale block request (%.0f ms old)", age_ms)
                return
            self._on_block_request(src, pan, d, kind == P.PKT_BLOCK_PARTIAL_REQUEST)
        else:
            log.info("%s from %s: %s", P.PKT_NAMES.get(kind, hex(kind)), P.mac_to_str(src), d["payload"][1:].hex())

    def _on_ping(self, src, d, f):
        # The C6 AP answers on the PING's source PAN
        pan = d.get("span", d.get("dpan", P.PAN_ID))
        st = self._send(src, pan, bytes([P.PKT_PONG, self.channel]))
        log.info("PING from %s (rssi %s) -> PONG%s", P.mac_to_str(src), f.rssi, "" if st == 0 else f" status {st}")

    def _on_checkin(self, src, pan, d, f):
        mac = P.mac_to_str(src)
        info = P.parse_checkin(d["payload"])
        if info is None:
            log.warning("check-in with bad checksum from %s: %s", mac, d["payload"].hex())
            return
        with self._lock:
            p = self.pending.get(src)
            ts = self.tags.setdefault(mac, TagStatus(mac))
        ts.last_seen, ts.rssi = time.time(), f.rssi
        ts.checkins += 1
        if not info["short"]:
            for k in ("battery_mv", "temperature", "hw_type", "fw_version", "channel"):
                if info.get(k) is not None:
                    setattr(ts, k, info[k])
        if p:
            payload = P.avail_data_info(p.ver, len(p.data), p.data_type, p.arg)
            what = f"data type 0x{p.data_type:02X}, {len(p.data)} bytes, ver {p.ver:016x}"
        else:
            payload = P.avail_data_info()
            what = "no update"
        st = self._send(src, pan, payload)
        extra = "" if info["short"] else (f" batt {ts.battery_mv} mV, {ts.temperature} C, hw 0x{ts.hw_type:02X}, "
                                          f"fw 0x{ts.fw_version or 0:04X}")
        log.info("check-in from %s (rssi %s%s) -> %s (%.0f ms)%s", mac, f.rssi, extra, what,
                 (time.monotonic() - f.t_host) * 1000, "" if st == 0 else f" status {st}")
        if self.on_checkin:
            try:
                self.on_checkin(ts)
            except Exception:
                log.exception("on_checkin hook failed")

    def _on_block_request(self, src, pan, d, partial: bool):
        body = d["payload"][1:]
        if len(body) < P.BLOCK_REQUEST.size or not P.check_crc(body[:P.BLOCK_REQUEST.size]):
            log.warning("block request with bad checksum from %s", P.mac_to_str(src))
            return
        _, ver, block_id, rtype, mask = P.BLOCK_REQUEST.unpack_from(body)
        wanted = P.requested_parts(mask) or [0]
        with self._lock:
            p = self.pending.get(src)
        if not p or p.ver != ver or block_id * P.BLOCK_DATA_SIZE >= len(p.data):
            self._send(src, pan, bytes([P.PKT_CANCEL_XFER]))
            log.info("block request %d from %s for unknown data -> CANCEL", block_id, P.mac_to_str(src))
            return
        if p.t_start is None:
            p.t_start = time.monotonic()
        if partial:
            p.rerequests += 1

        ack = bytes([P.PKT_BLOCK_REQUEST_ACK]) + P.add_crc(P.BLOCK_REQUEST_ACK.pack(0, self.please_wait_ms))
        self._send(src, pan, ack)
        t_ack = time.monotonic()
        parts = P.block_parts(p.data, block_id)
        # The tag switches its receiver off for please_wait_ms after the ACK
        delay = (self.please_wait_ms + self.send_margin_ms) / 1000 - (time.monotonic() - t_ack)
        if delay > 0:
            time.sleep(delay)
        t0 = time.monotonic()
        # Only send what fits in the tag's listening window; it re-requests the rest
        deadline = t_ack + (self.please_wait_ms + self.TAG_RX_WINDOW_MS - self.WINDOW_SAFETY_MS) / 1000
        errors = sent = 0
        for c in wanted:
            if time.monotonic() >= deadline:
                break
            if self._send(src, pan, P.block_part_payload(block_id, c, parts[c])) != 0:
                errors += 1
            sent += 1
            if self.part_gap_ms:
                time.sleep(self.part_gap_ms / 1000)
        dt = (time.monotonic() - t0) * 1000
        log.info("%sblock %d: sent %d/%d parts in %.0f ms (%.1f ms/part)%s", "re-requested " if partial else "",
                 block_id, sent, len(wanted), dt, dt / max(sent, 1), f" ({errors} tx errors)" if errors else "")

    def _on_xfer_complete(self, src, pan, f):
        # The tag waits only 10 ms for this ACK: send it before anything else
        st = self._send(src, pan, bytes([P.PKT_XFER_COMPLETE_ACK]))
        log.debug("XFER_COMPLETE_ACK status %d, %.1f ms after rx", st, (time.monotonic() - f.t_host) * 1000)
        mac = P.mac_to_str(src)
        if mac in self.completed and src not in self.pending:
            return  # a retry of a transfer we already confirmed
        with self._lock:
            p = self.pending.pop(src, None)
        secs = time.monotonic() - p.t_start if p and p.t_start else None
        log.info("transfer complete from %s%s%s", mac, f" in {secs:.1f} s" if secs else "",
                 f", {p.rerequests} re-requests" if p else "")
        if mac not in self.completed:
            self.completed.append(mac)
        if p and self.on_complete:
            try:
                self.on_complete(mac, p.ver, secs)
            except Exception:
                log.exception("on_complete hook failed")


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/ttyUSB0", help="serial port of the RCP dongle")
    ap.add_argument("--baud", type=int, default=460800)
    ap.add_argument("--channel", type=int, default=25, choices=P.CHANNELS)
    ap.add_argument("--part-gap-ms", type=float, default=0.0, help="pause between block parts")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("listen", help="answer tags, log check-ins")
    s = sub.add_parser("send", help="send an image to a tag, exit when the tag confirms")
    s.add_argument("mac", help="tag MAC, e.g. 00:00:00:00:00:00:00:00")
    s.add_argument("image", help="PNG/JPG to send, or a pre-encoded .bin")
    s.add_argument("--hw", type=lambda v: int(v, 0), default=0x2B, help="tag hwType (default 0x2B)")
    s.add_argument("--no-dither", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("PIL").setLevel(logging.INFO)

    r = SpinelRadio(args.port, args.baud)
    try:
        r.reset()
        apn = AccessPoint(r, args.channel, part_gap_ms=args.part_gap_ms)
        if args.cmd == "send":
            from PIL import Image
            from . import image, tagtypes
            tt = tagtypes.get(args.hw)
            if args.image.endswith(".bin"):
                data = open(args.image, "rb").read()
            else:
                data, _ = image.encode_image(Image.open(args.image), tt, not args.no_dither)
            apn.queue(args.mac, data, image.data_type(tt), image.data_ver(data))
            log.info("waiting for the tag's next check-in (up to ~40 s)...")
            apn.run(until_done=True)
        else:
            apn.run()
    except KeyboardInterrupt:
        pass
    finally:
        r.close()


if __name__ == "__main__":
    main()
