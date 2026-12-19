import base64
import re
import time

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from oepl_dongle_ap import config as configmod, render, tagtypes  # noqa: E402
from oepl_dongle_ap.display import DisplayManager  # noqa: E402
from oepl_dongle_ap.fakeap import FakeAP  # noqa: E402
from oepl_dongle_ap.station import create_app  # noqa: E402
from oepl_dongle_ap.store import Store  # noqa: E402

MAC = "D4:FE:28:FF:FE:01:03:8F"
PW = "correct horse"


@pytest.fixture
def env(tmp_path):
    cfg = configmod.Config(tag_mac=MAC, data_dir=tmp_path, admin_password_hash=configmod.hash_password(PW),
                           per_ip_cooldown_s=60, min_update_interval_s=180)
    store = Store(tmp_path / "notes.db")
    ap = FakeAP(MAC)
    display = DisplayManager(cfg, store, ap)
    ap.on_complete = display.on_complete
    client = TestClient(create_app(cfg, store, display, b"salt" * 8))
    return cfg, store, ap, display, client


def deliver(ap, display):
    """Simulate the tag downloading whatever is pending."""
    p = ap.pending_for(MAC)
    assert p is not None
    ap.cancel(MAC)
    display.on_complete(MAC, p.ver, 1.0)


def auth():
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{PW}".encode()).decode()}


def test_index_and_preview(env):
    *_, client = env
    r = client.get("/")
    assert r.status_code == 200 and "Leave a note" in r.text
    assert "Content-Security-Policy" in r.headers
    r = client.get("/preview.png", params={"text": "hello", "name": "x"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


def test_note_flow_and_throttle(env):
    cfg, store, ap, display, client = env
    display.tick()                     # nothing shown yet -> idle screen queued
    deliver(ap, display)
    assert (store.get("displayed") or {})["kind"] == "idle"

    r = client.post("/note", data={"text": "first note", "name": "Ana"}, follow_redirects=False)
    assert r.status_code == 303 and "sent=1" in r.headers["location"]
    display.tick()
    assert ap.pending_for(MAC) is None          # throttled: idle was shown just now
    assert display.next_update_at is not None

    store.set("displayed_at", time.time() - 999)  # pretend the window has passed
    display.tick()
    p = ap.pending_for(MAC)
    assert p is not None
    deliver(ap, display)
    shown = store.get("displayed")
    assert shown["kind"] == "note" and store.get_note(shown["note_id"])["text"] == "first note"


def test_rate_limit(env):
    *_, client = env
    client.post("/note", data={"text": "one"}, follow_redirects=False)
    r = client.post("/note", data={"text": "two"}, follow_redirects=False)
    assert "error=" in r.headers["location"]


def test_honeypot_and_validation(env):
    _, store, *_, client = env
    client.post("/note", data={"text": "spam", "website": "http://x"}, follow_redirects=False)
    assert store.latest_note() is None
    r = client.post("/note", data={"text": "🎉🎉"}, follow_redirects=False)
    assert "error=" in r.headers["location"]
    r = client.post("/note", data={"text": "x" * 500}, follow_redirects=False)
    assert "error=" in r.headers["location"]


def test_forwarded_for_only_from_trusted(env):
    _, store, *_, client = env
    # TestClient's peer is "testclient", not trusted: X-Forwarded-For must be ignored,
    # so two different spoofed addresses still hit the same rate limit
    client.post("/note", data={"text": "a"}, headers={"X-Forwarded-For": "1.1.1.1"}, follow_redirects=False)
    r = client.post("/note", data={"text": "b"}, headers={"X-Forwarded-For": "2.2.2.2"}, follow_redirects=False)
    assert "error=" in r.headers["location"]


def test_admin_requires_password(env):
    *_, client = env
    assert client.get("/admin").status_code == 401
    bad = {"Authorization": "Basic " + base64.b64encode(b"admin:nope").decode()}
    assert client.get("/admin", headers=bad).status_code == 401
    assert client.get("/admin", headers=auth()).status_code == 200


def test_admin_delete_brings_back_previous(env):
    cfg, store, ap, display, client = env
    a = store.add_note("", "older", "c1")
    b = store.add_note("", "newer", "c2")
    page = client.get("/admin", headers=auth()).text
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)
    assert client.post(f"/admin/delete/{b}", data={"csrf": "wrong"}, headers=auth()).status_code == 403
    client.post(f"/admin/delete/{b}", data={"csrf": csrf}, headers=auth(), follow_redirects=False)
    assert store.latest_note()["id"] == a


def test_render_strips_emoji():
    assert render.clean_text("hi 🎉 there\n\tyou") == "hi there you"
    img = render.render_note("x" * 300, "n" * 50, None, tagtypes.get(0x2B))
    assert img.size == (384, 168)


def test_head_requests(env):
    *_, client = env
    assert client.head("/").status_code == 200
    assert client.head("/api/status").status_code == 200


def test_api_current(env):
    cfg, store, ap, display, client = env
    assert client.get("/api/current").json() == {"id": None, "text": "", "name": "", "at": None}
    client.post("/note", data={"text": "Grüße aus Wien", "name": "Anna"}, follow_redirects=False)
    cur = client.get("/api/current").json()
    assert cur["text"] == "Grüße aus Wien" and cur["name"] == "Anna" and cur["id"]
    assert "client" not in cur
    # an admin deleting the note removes it from the feed as well
    store.delete_note(cur["id"])
    assert client.get("/api/current").json()["id"] is None
    # an idle override newer than the latest note hides it
    store.add_note("", "later", "c9")
    assert client.get("/api/current").json()["text"] == "later"
    display.set_override_idle()
    assert client.get("/api/current").json()["id"] is None
    assert client.head("/api/current").status_code == 200
