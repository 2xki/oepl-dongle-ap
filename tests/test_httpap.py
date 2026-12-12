"""HttpAP against a small fake of the OpenEPaperLink ESP32 AP's web API."""
import email.parser
import email.policy
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from oepl_dongle_ap import config as configmod
from oepl_dongle_ap.httpap import HttpAP, jpeg_bytes, mac_to_hex

MAC = "D4:FE:28:FF:FE:01:03:8F"
HEX = "D4FE28FFFE01038F"


class FakeOEPL:
    """Mimics /imgupload and /get_db of ESP32_AP-Flasher/src/web.cpp."""

    def __init__(self):
        self.tags = {HEX: {"mac": HEX, "lastseen": 1765500000, "pending": 0, "updatecount": 7, "RSSI": -60,
                           "batteryMv": 2900, "temperature": 21, "hwType": 0x2B, "ver": 0x2B, "ch": 25}}
        self.uploads = []
        self.busy = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if not self.path.startswith("/get_db"):
                    return self.send_error(404)
                mac = self.path.partition("mac=")[2]
                tags = [fake.tags[mac]] if mac in fake.tags else []
                self._reply(200, json.dumps({"tags": tags}), "application/json")

            def do_POST(self):
                if self.path != "/imgupload":
                    return self.send_error(404)
                if fake.busy:
                    fake.busy -= 1
                    self.send_response(409)
                    self.send_header("Retry-After", "5")
                    self.end_headers()
                    return self.wfile.write(b"Busy, come back later")
                body = self.rfile.read(int(self.headers["Content-Length"]))
                msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                    b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + body)
                parts = {p.get_param("name", header="content-disposition"): p for p in msg.iter_parts()}
                mac = parts["mac"].get_content().strip()
                if mac not in fake.tags:
                    return self._reply(400, "mac not found")
                fake.uploads.append({"mac": mac, "dither": parts["dither"].get_content().strip(),
                                     "file": parts["file"].get_content(),
                                     "ctype": parts["file"].get_content_type()})
                self._reply(200, "Ok, saved")

            def _reply(self, code, text, ctype="text/plain"):
                data = text.encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()


@pytest.fixture
def fake():
    f = FakeOEPL()
    yield f
    f.close()


def picture():
    img = Image.new("RGB", (384, 168), (255, 255, 255))
    img.paste((255, 0, 0), (10, 10, 100, 60))
    return img


def make_ap(fake, **kw):
    events = {"checkins": [], "complete": []}
    ap = HttpAP(fake.url, poll_s=0.01, settle_s=30, watch=[MAC],
                on_checkin=lambda ts: events["checkins"].append(ts),
                on_complete=lambda mac, ver, secs: events["complete"].append((mac, ver, secs)), **kw)
    return ap, events


def test_mac_format():
    assert mac_to_hex(MAC) == HEX
    assert mac_to_hex(MAC.lower()) == HEX


def test_jpeg_is_baseline_and_keeps_size():
    img = Image.open(io.BytesIO(jpeg_bytes(picture())))
    assert img.format == "JPEG" and img.size == (384, 168)
    assert not img.info.get("progressive")
    r, g, b = img.getpixel((50, 30))
    assert r > 200 and g < 60 and b < 60   # red survives without chroma subsampling


def test_upload_then_delivery(fake):
    ap, ev = make_ap(fake)
    ap.queue(MAC, b"raw", 0x21, 0x1234, picture=picture())
    assert ap.pending_for(MAC).t_start is None

    ap.step(now=1000.0)
    assert len(fake.uploads) == 1
    up = fake.uploads[0]
    assert up["mac"] == HEX and up["dither"] == "0" and up["ctype"] == "image/jpeg"
    assert Image.open(io.BytesIO(up["file"])).size == (384, 168)
    assert ap.pending_for(MAC).t_start is not None      # with the AP now: counts as transferring

    fake.tags[HEX]["pending"] = 1                       # AP prepared it, tag hasn't fetched it yet
    ap.step(now=1010.0)
    assert ev["complete"] == []

    fake.tags[HEX].update(pending=0, updatecount=8, lastseen=1765500040)   # tag downloaded it
    ap.step(now=1045.0)
    assert ev["complete"] == [(MAC, 0x1234, 45.0)]
    assert ap.pending_for(MAC) is None
    assert ev["checkins"][-1].battery_mv == 2900 and ev["checkins"][-1].hw_type == 0x2B


def test_identical_picture_is_treated_as_delivered(fake):
    ap, ev = make_ap(fake)
    ap.queue(MAC, b"raw", 0x21, 0x99, picture=picture())
    ap.step(now=1000.0)
    ap.step(now=1020.0)            # AP skipped it: pending never went up
    assert ev["complete"] == []
    ap.step(now=1031.0)            # after settle_s
    assert ev["complete"] == [(MAC, 0x99, None)]


def test_cancel_only_before_upload(fake):
    ap, _ = make_ap(fake)
    ap.queue(MAC, b"raw", 0x21, 1, picture=picture())
    ap.cancel(MAC)
    assert ap.pending_for(MAC) is None
    ap.step(now=1000.0)
    assert fake.uploads == []

    ap.queue(MAC, b"raw", 0x21, 2, picture=picture())
    ap.step(now=1000.0)
    ap.cancel(MAC)                 # too late: the AP has it
    assert ap.pending_for(MAC).ver == 2


def test_busy_ap_is_retried(fake):
    fake.busy = 1
    ap, _ = make_ap(fake)
    ap.queue(MAC, b"raw", 0x21, 3, picture=picture())
    with pytest.raises(Exception):
        ap.step(now=1000.0)        # 409 + Retry-After: 5
    ap.step(now=1002.0)
    assert fake.uploads == []      # still waiting
    ap.step(now=1006.0)
    assert len(fake.uploads) == 1


def test_unknown_tag_waits(fake):
    ap, _ = make_ap(fake)
    other = "00:00:00:00:00:00:00:42"
    ap.queue(other, b"raw", 0x21, 4, picture=picture())
    ap.step(now=1000.0)
    assert fake.uploads == [] and ap.pending_for(other).t_start is None


def test_checkins_reported_without_uploads(fake):
    ap, ev = make_ap(fake)
    ap.step(now=1000.0)
    assert len(ev["checkins"]) == 1 and ev["checkins"][0].checkins == 0
    ap.step(now=1005.0)            # same lastseen: no new check-in
    fake.tags[HEX]["lastseen"] += 40
    ap.step(now=1045.0)
    assert len(ev["checkins"]) == 2 and ev["checkins"][-1].checkins == 1


def test_queue_needs_picture(fake):
    ap, _ = make_ap(fake)
    with pytest.raises(ValueError):
        ap.queue(MAC, b"raw", 0x21, 5)


def test_run_survives_unreachable_ap():
    ap = HttpAP("http://127.0.0.1:9", poll_s=0.01, timeout_s=0.2, watch=[MAC])
    t = threading.Thread(target=ap.run, daemon=True)
    t.start()
    t.join(0.3)
    assert t.is_alive()
    ap.stop()
    t.join(2)
    assert not t.is_alive()


def test_config(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[radio]\nbackend = "http"\nap_url = "http://192.168.1.50"\n[tag]\nmac = "d4fe28fffe01038f"\n')
    cfg = configmod.load(p)
    assert cfg.backend == "http" and cfg.ap_url == "http://192.168.1.50"
    assert cfg.tag_mac == MAC
    p.write_text('[radio]\nbackend = "http"\n')
    with pytest.raises(ValueError):
        configmod.load(p)
    p.write_text('[radio]\nbackend = "wifi"\n')
    with pytest.raises(ValueError):
        configmod.load(p)


def test_station_display_through_http_ap(fake, tmp_path):
    """A note goes from the display manager through the HTTP AP to 'displayed'."""
    from oepl_dongle_ap.display import DisplayManager
    from oepl_dongle_ap.store import Store

    cfg = configmod.Config(tag_mac=MAC, data_dir=tmp_path, backend="http", ap_url=fake.url)
    store = Store(tmp_path / "notes.db")
    ap, _ = make_ap(fake)
    display = DisplayManager(cfg, store, ap)
    ap.on_complete, ap.on_checkin = display.on_complete, display.on_checkin

    store.add_note("Ana", "Hello from the HTTP backend", "client")
    display.tick()
    ap.step(now=1000.0)
    assert len(fake.uploads) == 1
    assert display.status()["pending"]["transferring"] is True

    fake.tags[HEX].update(updatecount=8, lastseen=1765500040)
    ap.step(now=1040.0)
    shown = store.get("displayed")
    assert shown["kind"] == "note" and shown["transfer_s"] == 40.0
    assert (tmp_path / "current.png").exists()
    assert display.status()["tag"]["battery_mv"] == 2900


def test_dropped_update_is_uploaded_again(fake):
    ap, ev = make_ap(fake)
    ap.queue(MAC, b"raw", 0x21, 0x77, picture=picture())
    ap.step(now=1000.0)
    fake.tags[HEX]["pending"] = 1
    ap.step(now=1010.0)
    fake.tags[HEX]["pending"] = 0              # AP lost it (expired / rebooted); updatecount unchanged
    ap.step(now=1020.0)
    assert ev["complete"] == [] and ap.pending_for(MAC).t_start is None   # replaceable again
    ap.step(now=1025.0)
    assert len(fake.uploads) == 2 and ap.pending_for(MAC).t_start is not None
    fake.tags[HEX].update(updatecount=8)
    ap.step(now=1060.0)
    assert ev["complete"] == [(MAC, 0x77, 35.0)]


def test_cancel_during_upload_is_refused(fake):
    ap, _ = make_ap(fake)
    ap.queue(MAC, b"raw", 0x21, 0x55, picture=picture())
    real_upload = ap._upload

    def upload_while_cancelling(key, pic):
        ap.cancel(MAC)                         # DisplayManager.tick racing the POST
        real_upload(key, pic)

    ap._upload = upload_while_cancelling
    ap.step(now=1000.0)
    assert len(fake.uploads) == 1
    p = ap.pending_for(MAC)
    assert p is not None and p.ver == 0x55 and p.t_start is not None


def test_failed_upload_can_still_be_cancelled(fake):
    fake.busy = 1
    ap, _ = make_ap(fake)
    ap.queue(MAC, b"raw", 0x21, 0x56, picture=picture())
    with pytest.raises(Exception):
        ap.step(now=1000.0)
    assert ap.pending_for(MAC).t_start is None
    ap.cancel(MAC)
    assert ap.pending_for(MAC) is None


@pytest.mark.parametrize("error", ["incomplete", "badjson"])
def test_run_survives_bad_responses(error):
    import http.client

    ap = HttpAP("http://127.0.0.1:9", poll_s=0.01, watch=[MAC])
    calls = []

    def bad_get(path):
        calls.append(path)
        if error == "incomplete":
            raise http.client.IncompleteRead(b"{")
        return "[1, 2]"

    ap._get = bad_get
    t = threading.Thread(target=ap.run, daemon=True)
    t.start()
    t.join(0.3)
    assert t.is_alive() and calls
    ap.stop()
    t.join(2)
    assert not t.is_alive()
