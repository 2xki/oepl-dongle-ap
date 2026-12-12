"""Decides what the tag should show and queues it on the access point, with an update throttle.

What is shown, in priority order:
  1. an admin override (uploaded image or the idle screen), until a newer note arrives
  2. the latest (not deleted) note
  3. the idle screen ("Leave me a note!" + site address)

The tag is refreshed at most once per `min_update_interval_s`. If several notes arrive in that
time, only the newest is sent. An image that is queued but not yet picked up by the tag is simply
replaced (that costs the tag nothing).
"""
import hashlib
import logging
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from PIL import Image

from . import image, render, tagtypes
from .config import Config
from .store import Store

log = logging.getLogger(__name__)


class Content:
    def __init__(self, key: str, kind: str, img: Image.Image, tt, note_id: int | None = None):
        self.key, self.kind, self.note_id = key, kind, note_id
        self.data, idx = image.encode_image(img, tt, dither=(kind == "image"))
        self.preview = image.indices_to_image(idx, tt)
        self.ver = image.data_ver(self.data)


class DisplayManager:
    def __init__(self, cfg: Config, store: Store, ap):
        self.cfg, self.store, self.ap = cfg, store, ap
        self.tt = tagtypes.get(cfg.hw_type)
        self.data_dir = Path(cfg.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache: dict[str, Content] = {}
        self._queued: dict[int, Content] = {}     # ver -> content, for on_complete
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.tag_status: dict = store.get("tag_status", {}) or {}
        self._tag_status_saved = 0.0
        self.next_update_at: float | None = None

    # ------------------------------------------------------------ content
    def _content_for(self, key: str) -> Content:
        if key in self._cache:
            return self._cache[key]
        if key.startswith("note:"):
            row = self.store.get_note(int(key[5:]))
            when = datetime.fromtimestamp(row["created_at"])
            c = Content(key, "note", render.render_note(row["text"], row["name"], when, self.tt), self.tt, row["id"])
        elif key.startswith("image:"):
            c = Content(key, "image", Image.open(self.data_dir / "override.png"), self.tt)
        else:
            c = Content(key, "idle", render.render_idle(self.cfg.idle_title, self.cfg.public_url, self.tt), self.tt)
        self._cache = {k: v for k, v in self._cache.items() if k.startswith("note:")}  # keep notes, drop stale others
        if len(self._cache) > 20:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = c
        return c

    def desired_key(self) -> str:
        note = self.store.latest_note()
        override = self.store.get("override")
        if override and (not note or note["created_at"] <= override["set_at"]):
            return f"image:{override['sha']}" if override["kind"] == "image" else f"idle:{override['set_at']}"
        if note:
            return f"note:{note['id']}"
        return f"idle:{self.cfg.public_url}"

    def preview_note(self, text: str, name: str) -> Image.Image:
        img = render.render_note(text, name, datetime.now(), self.tt)
        _, idx = image.encode_image(img, self.tt, dither=False)
        return image.indices_to_image(idx, self.tt)

    # ------------------------------------------------------------ admin actions
    def set_override_image(self, img: Image.Image):
        img = img.convert("RGB")
        img.save(self.data_dir / "override.png")
        sha = hashlib.sha1(img.tobytes()).hexdigest()[:12]
        self._cache.pop(f"image:{sha}", None)
        self.store.set("override", {"kind": "image", "sha": sha, "set_at": time.time()})
        self.poke()

    def set_override_idle(self):
        self.store.set("override", {"kind": "idle", "sha": "", "set_at": time.time()})
        self.poke()

    def clear_override(self):
        self.store.set("override", None)
        self.poke()

    def force_update(self):
        """Ignore the throttle once (admin)."""
        self.store.set("displayed_at", 0)
        self.poke()

    def poke(self):
        self._wake.set()

    # ------------------------------------------------------------ AP hooks
    def on_checkin(self, ts):
        if self.cfg.tag_mac and ts.mac.upper() != self.cfg.tag_mac.upper():
            return
        self.tag_status = asdict(ts)
        if time.time() - self._tag_status_saved > 600:   # spare the SD card
            self.store.set("tag_status", self.tag_status)
            self._tag_status_saved = time.time()

    def on_complete(self, mac: str, ver: int, seconds):
        with self._lock:
            c = self._queued.pop(ver, None)
            if not c:
                return
            c.preview.save(self.data_dir / "current.png")
            self.store.set("displayed", {"ver": ver, "key": c.key, "kind": c.kind, "note_id": c.note_id,
                                         "at": time.time(), "transfer_s": seconds})
            self.store.set("displayed_at", time.time())
            if c.note_id:
                self.store.mark_shown(c.note_id)
            log.info("tag now shows %s (%s)", c.key, f"{seconds:.1f} s transfer" if seconds else "")

    # ------------------------------------------------------------ main loop
    def tick(self):
        with self._lock:
            mac = self.cfg.tag_mac
            c = self._content_for(self.desired_key())
            displayed = self.store.get("displayed") or {}
            p = self.ap.pending_for(mac)
            self.next_update_at = None
            if displayed.get("ver") == c.ver:
                if p and p.t_start is None:
                    self.ap.cancel(mac)           # e.g. a newer note was deleted again
                return
            if p and p.ver == c.ver:
                return                            # already queued
            if p and p.t_start is not None:
                return                            # a transfer is running; wait for it
            if not p:
                last = self.store.get("displayed_at", 0) or 0
                wait = last + self.cfg.min_update_interval_s - time.time()
                if wait > 0:
                    self.next_update_at = time.time() + wait
                    return
            c.preview.save(self.data_dir / "pending.png")
            self._queued[c.ver] = c
            self.ap.queue(mac, c.data, image.data_type(self.tt), c.ver, picture=c.preview)
            log.info("queued %s for the tag", c.key)

    def status(self) -> dict:
        displayed = self.store.get("displayed") or {}
        p = self.ap.pending_for(self.cfg.tag_mac) if self.cfg.tag_mac else None
        return {
            "displayed": displayed,
            "pending": None if not p else {"queued_at": p.queued_at, "transferring": p.t_start is not None},
            "next_update_at": self.next_update_at,
            "tag": self.tag_status,
        }

    def run(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("display tick failed")
            self._wake.wait(timeout=2.0)
            self._wake.clear()

    def stop(self):
        self._stop.set()
        self._wake.set()
