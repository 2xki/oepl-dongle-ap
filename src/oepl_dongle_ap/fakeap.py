"""A simulated access point, for developing the web app without a dongle or tag (`oepl-station --demo`)."""
import logging
import threading
import time

from . import protocol as P
from .ap import Pending, TagStatus

log = logging.getLogger(__name__)


class FakeAP:
    """Pretends a tag checks in every `interval` seconds and downloads in `transfer_s` seconds."""

    def __init__(self, tag_mac: str, interval: float = 10.0, transfer_s: float = 3.0, on_checkin=None, on_complete=None):
        self.tag_mac = tag_mac or "00:00:00:00:00:00:00:01"
        self.interval, self.transfer_s = interval, transfer_s
        self.on_checkin, self.on_complete = on_checkin, on_complete
        self.mac = "DE:AD:00:00:00:00:00:00"
        self.pending: dict[bytes, Pending] = {}
        self.tags: dict[str, TagStatus] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def queue(self, mac, data, data_type, ver, arg=0, picture=None):
        with self._lock:
            self.pending[P.mac_from_str(mac)] = Pending(data, data_type, ver, arg)

    def cancel(self, mac):
        with self._lock:
            self.pending.pop(P.mac_from_str(mac), None)

    def pending_for(self, mac):
        with self._lock:
            return self.pending.get(P.mac_from_str(mac)) if mac else None

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.wait(self.interval):
            ts = self.tags.setdefault(self.tag_mac, TagStatus(self.tag_mac, hw_type=0x2B, battery_mv=2950,
                                                               temperature=21, fw_version=0x2B, channel=25))
            ts.last_seen, ts.rssi = time.time(), -40
            ts.checkins += 1
            if self.on_checkin:
                self.on_checkin(ts)
            with self._lock:
                p = self.pending.get(P.mac_from_str(self.tag_mac))
                if p:
                    p.t_start = time.monotonic()
            if p:
                time.sleep(self.transfer_s)
                with self._lock:
                    self.pending.pop(P.mac_from_str(self.tag_mac), None)
                log.info("demo tag downloaded %d bytes", len(p.data))
                if self.on_complete:
                    self.on_complete(self.tag_mac, p.ver, self.transfer_s)
