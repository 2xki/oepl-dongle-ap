"""Use an existing OpenEPaperLink access point (ESP32) over HTTP instead of a dongle.

The station hands each picture to the AP's web API, and the AP does the radio work and the
image encoding itself. Endpoints used (OpenEPaperLink ESP32_AP-Flasher/src/web.cpp):

  POST /imgupload   multipart form: mac (16 hex digits, MSB first), dither, file (a JPEG)
  GET  /get_db?mac= JSON {"tags": [{mac, lastseen, pending, updatecount, RSSI, batteryMv, ...}]}

The AP decodes uploads with TJpg_Decoder, so pictures are sent as baseline JPEGs. The tag must
already be paired with that AP (it shows up in the AP's web interface).

How a delivery is detected: the AP increments `updatecount` when the tag confirms a transfer.
If the AP finds that the new picture is identical to what the tag already shows, it skips the
update and `pending` never goes up. After `settle_s` without any pending update we treat the
picture as delivered. If the AP drops a pending update without the tag getting it (its
pending data expired, it rebooted, or someone cleared it), the picture is uploaded again.

Unlike the dongle AP, an upload can't be taken back: once a picture is with the AP it counts as
"transferring" (Pending.t_start is set) until the tag has it.
"""
import http.client
import io
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import protocol as P
from .ap import Pending, TagStatus

log = logging.getLogger(__name__)


def mac_to_hex(mac: str) -> str:
    """'AA:BB:CC:DD:EE:FF:00:11' -> 'AABBCCDDEEFF0011' (the AP's format, MSB first)."""
    return P.mac_to_str(P.mac_from_str(mac)).replace(":", "").upper()


def jpeg_bytes(picture) -> bytes:
    """Encode a picture as a baseline JPEG with full colour resolution (no chroma subsampling),
    so thin red/yellow strokes survive. The AP maps the colours back onto the panel palette."""
    buf = io.BytesIO()
    picture.convert("RGB").save(buf, "JPEG", quality=95, subsampling=0, progressive=False)
    return buf.getvalue()


def _multipart(fields: dict, file_field: str, filename: str, data: bytes, ctype: str):
    boundary = uuid.uuid4().hex
    out = io.BytesIO()
    for k, v in fields.items():
        out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
              f"Content-Type: {ctype}\r\n\r\n".encode())
    out.write(data)
    out.write(f"\r\n--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


class HttpError(Exception):
    def __init__(self, status: int, body: str = "", retry_after: float | None = None):
        super().__init__(f"HTTP {status}: {body.strip()[:200]}")
        self.status, self.body, self.retry_after = status, body, retry_after


class HttpAP:
    """Same interface as ap.AccessPoint (queue/cancel/pending_for/run/stop and the two hooks)."""

    def __init__(self, base_url: str, *, poll_s: float = 5.0, settle_s: float = 60.0, timeout_s: float = 10.0,
                 dither: bool = False, watch: list[str] | tuple = (), on_checkin=None, on_complete=None):
        if not base_url.startswith(("http://", "https://")):
            base_url = "http://" + base_url
        self.base_url = base_url.rstrip("/")
        self.poll_s, self.settle_s, self.timeout_s = poll_s, settle_s, timeout_s
        self.dither = dither
        self.on_checkin, self.on_complete = on_checkin, on_complete
        self.mac = self.base_url        # shown on the admin page as "access point"
        self.pending: dict[str, Pending] = {}
        self.tags: dict[str, TagStatus] = {}
        self._uploads: dict[str, dict] = {}   # hex mac -> {picture, uploaded_at, baseline, seen_pending, retry_at}
        self._last_seen: dict[str, int] = {}
        self._watch = {mac_to_hex(m) for m in watch if m}   # tags whose check-ins we report
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # ------------------------------------------------------------ public API (thread-safe)
    def queue(self, mac: str, data: bytes, data_type: int, ver: int, arg: int = 0, picture=None):
        if picture is None:
            raise ValueError("HttpAP needs the picture itself (picture=...), not only the encoded data")
        key = mac_to_hex(mac)
        with self._lock:
            p = self.pending.get(key)
            if p and p.t_start is not None:
                log.warning("%s: a picture is already with the AP; replacing it", key)
            self.pending[key] = Pending(data, data_type, ver, arg)
            self._uploads[key] = {"picture": picture, "uploaded_at": None, "baseline": None,
                                  "seen_pending": False, "retry_at": 0.0}
        log.info("queued picture ver %016x for %s (upload on the next poll)", ver, key)

    def cancel(self, mac: str):
        key = mac_to_hex(mac)
        with self._lock:
            p = self.pending.get(key)
            if p and p.t_start is not None:
                log.info("%s: can't cancel, the picture is already with the AP", key)
                return
            self.pending.pop(key, None)
            self._uploads.pop(key, None)

    def pending_for(self, mac: str) -> Pending | None:
        if not mac:
            return None
        with self._lock:
            return self.pending.get(mac_to_hex(mac))

    def stop(self):
        self._stop.set()

    def run(self):
        """Poll the AP until stop(). Network errors are logged and retried, never fatal."""
        log.info("using the OpenEPaperLink AP at %s", self.base_url)
        backoff = self.poll_s
        while not self._stop.is_set():
            try:
                self.step()
                backoff = self.poll_s
            except (urllib.error.URLError, OSError, http.client.HTTPException, HttpError, ValueError) as e:
                log.warning("AP %s: %s", self.base_url, e)
                backoff = min(backoff * 2, 60.0)
            except Exception:
                log.exception("AP %s: unexpected error", self.base_url)
                backoff = min(backoff * 2, 60.0)
            self._stop.wait(backoff)

    # ------------------------------------------------------------ internals
    def step(self, now: float | None = None):
        """One poll: upload what's waiting, then read the tag database."""
        now = time.time() if now is None else now
        with self._lock:
            keys = list(self._uploads)
        for key in keys:
            self._step_tag(key, now)
        # Tags without a pending picture: still report their check-ins
        for key in sorted(self._watch | set(self._last_seen)):
            if key not in keys:
                self._read_tag(key)

    def _step_tag(self, key: str, now: float):
        with self._lock:
            up = self._uploads.get(key)
            p = self.pending.get(key)
        if not up or not p:
            return
        if up["uploaded_at"] is None:
            if now < up["retry_at"]:
                return
            tag = self._read_tag(key)
            if tag is None:
                up["retry_at"] = now + 30
                log.warning("%s is not known to the AP at %s: pair the tag with it first", key, self.base_url)
                return
            baseline = int(tag.get("updatecount", 0) or 0)
            # Count as transferring before the POST, so cancel() can't drop a picture that is
            # about to reach the AP anyway.
            with self._lock:
                if self._uploads.get(key) is not up:
                    return                        # cancelled or replaced meanwhile
                p.t_start = time.monotonic()
            try:
                self._upload(key, up["picture"])
            except BaseException as e:
                with self._lock:
                    if self._uploads.get(key) is up:
                        p.t_start = None
                if isinstance(e, HttpError):
                    up["retry_at"] = now + (e.retry_after or 15)
                raise
            with self._lock:
                if self._uploads.get(key) is up:
                    up["uploaded_at"], up["baseline"] = now, baseline
            log.info("uploaded picture ver %016x for %s", p.ver, key)
            return

        tag = self._read_tag(key)
        if tag is None:
            return
        pending = int(tag.get("pending", 0) or 0)
        if pending > 0:
            up["seen_pending"] = True
        delivered = int(tag.get("updatecount", 0) or 0) > up["baseline"]
        if not delivered and up["seen_pending"] and pending == 0:
            # The AP dropped the update before the tag got it: upload the picture again
            log.warning("%s: the AP dropped picture ver %016x before the tag got it; uploading again", key, p.ver)
            with self._lock:
                if self._uploads.get(key) is up:
                    up.update(uploaded_at=None, baseline=None, seen_pending=False, retry_at=now)
                    p.t_start = None
            return
        unchanged = not up["seen_pending"] and pending == 0 and now - up["uploaded_at"] >= self.settle_s
        if delivered or unchanged:
            with self._lock:
                if self._uploads.get(key) is up:
                    self._uploads.pop(key, None)
                    self.pending.pop(key, None)
            secs = now - up["uploaded_at"]
            log.info("%s %s after %.0f s", key, "has the picture" if delivered else
                     "already showed this picture (the AP skipped it)", secs)
            if self.on_complete:
                try:
                    self.on_complete(P.mac_to_str(P.mac_from_str(key)), p.ver, secs if delivered else None)
                except Exception:
                    log.exception("on_complete hook failed")

    def _read_tag(self, key: str) -> dict | None:
        raw = self._get(f"/get_db?mac={key}")
        db = json.loads(raw)
        tags = (db.get("tags") or []) if isinstance(db, dict) else None
        if not isinstance(tags, list):
            raise ValueError(f"unexpected /get_db response: {raw[:200]!r}")
        tag = next((t for t in tags if isinstance(t, dict) and str(t.get("mac", "")).upper() == key), None)
        if tag is not None:
            self._note_checkin(key, tag)
        return tag

    def _note_checkin(self, key: str, tag: dict):
        lastseen = int(tag.get("lastseen", 0) or 0)
        first = key not in self._last_seen
        if not first and lastseen == self._last_seen[key]:
            return
        self._last_seen[key] = lastseen
        mac = P.mac_to_str(P.mac_from_str(key))
        ts = self.tags.setdefault(mac, TagStatus(mac))
        ts.last_seen = lastseen if lastseen > 1_000_000_000 else time.time()  # the AP's clock may not be set
        ts.rssi = tag.get("RSSI")
        ts.battery_mv = tag.get("batteryMv")
        ts.temperature = tag.get("temperature")
        ts.hw_type = tag.get("hwType")
        ts.fw_version = tag.get("ver")
        ts.channel = tag.get("ch")
        if not first:
            ts.checkins += 1
        if self.on_checkin:
            try:
                self.on_checkin(ts)
            except Exception:
                log.exception("on_checkin hook failed")

    def _upload(self, key: str, picture):
        body, ctype = _multipart({"mac": key, "dither": "1" if self.dither else "0"},
                                 "file", f"{key}.jpg", jpeg_bytes(picture), "image/jpeg")
        self._request("POST", "/imgupload", body, {"Content-Type": ctype})

    def _get(self, path: str) -> str:
        return self._request("GET", path)

    def _request(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None) -> str:
        req = urllib.request.Request(self.base_url + path, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            retry = e.headers.get("Retry-After") if e.headers else None
            raise HttpError(e.code, e.read().decode("utf-8", "replace"),
                            float(retry) if retry and retry.isdigit() else None) from None
