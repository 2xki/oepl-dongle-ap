"""Note board station: OEPL access point + web page where visitors leave notes for the tag.

CLI:
  oepl-station run -c config.toml          # radio + web app (what systemd runs)
  oepl-station run -c config.toml --demo   # no dongle needed: a simulated tag
  oepl-station hash-password               # make admin.password_hash for config.toml
"""
import argparse
import getpass
import hashlib
import hmac
import io
import ipaddress
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from . import __version__, config as configmod
from .config import Config
from .display import DisplayManager
from .store import Store

log = logging.getLogger("oepl_station")
HERE = Path(__file__).parent


class RateLimiter:
    """Per-client limits backed by the notes table (survives restarts)."""

    def __init__(self, cfg: Config, store: Store, salt: bytes):
        self.cfg, self.store, self.salt = cfg, store, salt

    def client_id(self, ip: str) -> str:
        # Only a salted hash is stored, never the address itself
        return hmac.new(self.salt, ip.encode(), hashlib.sha256).hexdigest()[:24]

    def check(self, client: str) -> str | None:
        """Return an error message if the client may not post now."""
        now = time.time()
        last = self.store.last_from(client)
        if last and now - last < self.cfg.per_ip_cooldown_s:
            wait = int(self.cfg.per_ip_cooldown_s - (now - last)) + 1
            return f"Slow down a little: you can leave another note in {wait} s."
        if self.store.count_since(client, now - 86400) >= self.cfg.per_ip_per_day:
            return "You have left a lot of notes today. Try again tomorrow."
        return None


def create_app(cfg: Config, store: Store, display: DisplayManager, salt: bytes):
    from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
    from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
    from fastapi.security import HTTPBasic, HTTPBasicCredentials
    from fastapi.staticfiles import StaticFiles
    from fastapi.templating import Jinja2Templates
    from PIL import Image

    app = FastAPI(title="oepl-dongle-ap station", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["ago"] = _ago
    templates.env.filters["clock"] = lambda ts: time.strftime("%d.%m. %H:%M", time.localtime(ts)) if ts else "-"
    limiter = RateLimiter(cfg, store, salt)
    basic = HTTPBasic(realm="oepl admin")
    csrf_token = hmac.new(salt, b"admin-csrf", hashlib.sha256).hexdigest()
    trusted = [ipaddress.ip_network(p, strict=False) for p in cfg.trusted_proxies]

    def client_ip(request: Request) -> str:
        peer = request.client.host if request.client else "0.0.0.0"
        try:
            is_trusted = any(ipaddress.ip_address(peer) in n for n in trusted)
        except ValueError:
            is_trusted = False
        if is_trusted:
            xff = request.headers.get("x-forwarded-for", "")
            if xff:
                return xff.split(",")[-1].strip()  # the address our own proxy saw
        return peer

    def admin(creds: HTTPBasicCredentials = Depends(basic)):
        ok_user = hmac.compare_digest(creds.username, cfg.admin_user)
        ok_pw = bool(cfg.admin_password_hash) and configmod.check_password(creds.password, cfg.admin_password_hash)
        if not (ok_user and ok_pw):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong user or password",
                                headers={"WWW-Authenticate": 'Basic realm="oepl admin"'})
        return creds.username

    def check_csrf(token: str):
        if not hmac.compare_digest(token, csrf_token):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "bad form token, reload the page")

    def png_response(img) -> Response:
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def security_headers(request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'")
        return resp

    # ------------------------------------------------------------ public
    @app.api_route("/", methods=["GET", "HEAD"])
    def index(request: Request, sent: int = 0, error: str = ""):
        return templates.TemplateResponse(request, "index.html", {
            "cfg": cfg, "status": display.status(), "sent": sent, "error": error[:200], "now": time.time(),
            "version": __version__})

    @app.get("/current.png")
    def current_png():
        path = Path(cfg.data_dir) / "current.png"
        if path.exists():
            return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-cache"})
        return png_response(display._content_for(display.desired_key()).preview)

    @app.get("/preview.png")
    def preview_png(text: str = "", name: str = ""):
        return png_response(display.preview_note(text[:cfg.max_note_chars] or "Your note here",
                                                 name[:cfg.max_name_chars]))

    @app.api_route("/api/status", methods=["GET", "HEAD"])
    def api_status():
        return JSONResponse(display.status())

    @app.api_route("/api/current", methods=["GET", "HEAD"])
    def api_current():
        """The note the board wants to show right now, as text, for other displays (LED panels...).

        Same choice as the tag (latest note unless an admin override is newer), so deleted notes and
        overrides disappear here too. Notes are public on the display anyway; no client data is exposed.
        """
        key = display.desired_key()
        body = {"id": None, "text": "", "name": "", "at": None}
        if key.startswith("note:"):
            row = store.get_note(int(key[5:]))
            if row is not None and not row["deleted"]:
                body = {"id": row["id"], "text": row["text"], "name": row["name"] or "", "at": row["created_at"]}
        return JSONResponse(body, headers={"Cache-Control": "no-cache"})

    @app.post("/note")
    def post_note(request: Request, text: str = Form(""), name: str = Form(""), website: str = Form("")):
        from .render import clean_text
        if website:  # honeypot field, hidden from humans
            return RedirectResponse("/?sent=1", status.HTTP_303_SEE_OTHER)
        text = clean_text(text)
        name = clean_text(name, cfg.max_name_chars)
        if not text:
            return RedirectResponse("/?error=Please+write+something.", status.HTTP_303_SEE_OTHER)
        if len(text) > cfg.max_note_chars:
            return RedirectResponse(f"/?error=Notes+can+be+at+most+{cfg.max_note_chars}+characters.",
                                    status.HTTP_303_SEE_OTHER)
        client = limiter.client_id(client_ip(request))
        err = limiter.check(client)
        if err:
            from urllib.parse import quote_plus
            return RedirectResponse(f"/?error={quote_plus(err)}", status.HTTP_303_SEE_OTHER)
        note_id = store.add_note(name, text, client)
        store.set("override", None)
        log.info("note %d (%d chars)", note_id, len(text))
        display.poke()
        return RedirectResponse("/?sent=1", status.HTTP_303_SEE_OTHER)

    # ------------------------------------------------------------ admin
    @app.get("/admin")
    def admin_page(request: Request, user: str = Depends(admin)):
        return templates.TemplateResponse(request, "admin.html", {
            "cfg": cfg, "status": display.status(), "notes": store.list_notes(200), "csrf": csrf_token,
            "now": time.time(), "override": store.get("override"), "version": __version__,
            "ap_mac": getattr(display.ap, "mac", "")})

    @app.post("/admin/delete/{note_id}")
    def admin_delete(note_id: int, csrf: str = Form(""), user: str = Depends(admin)):
        check_csrf(csrf)
        store.delete_note(note_id)
        display.poke()
        return RedirectResponse("/admin", status.HTTP_303_SEE_OTHER)

    @app.post("/admin/image")
    async def admin_image(file: UploadFile = File(...), csrf: str = Form(""), user: str = Depends(admin)):
        check_csrf(csrf)
        raw = await file.read(10 * 1024 * 1024 + 1)
        if len(raw) > 10 * 1024 * 1024:
            raise HTTPException(413, "image too large (max 10 MB)")
        try:
            img = Image.open(io.BytesIO(raw))
            img.load()
        except Exception:
            raise HTTPException(400, "not an image")
        display.set_override_image(img)
        return RedirectResponse("/admin", status.HTTP_303_SEE_OTHER)

    @app.post("/admin/idle")
    def admin_idle(csrf: str = Form(""), user: str = Depends(admin)):
        check_csrf(csrf)
        display.set_override_idle()
        return RedirectResponse("/admin", status.HTTP_303_SEE_OTHER)

    @app.post("/admin/resume")
    def admin_resume(csrf: str = Form(""), user: str = Depends(admin)):
        check_csrf(csrf)
        display.clear_override()
        return RedirectResponse("/admin", status.HTTP_303_SEE_OTHER)

    @app.post("/admin/now")
    def admin_now(csrf: str = Form(""), user: str = Depends(admin)):
        check_csrf(csrf)
        display.force_update()
        return RedirectResponse("/admin", status.HTTP_303_SEE_OTHER)

    return app


def _ago(ts) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    if s < 0:
        s = -s
        return f"in {s} s" if s < 90 else f"in {round(s / 60)} min"
    if s < 90:
        return f"{s} s ago"
    if s < 5400:
        return f"{round(s / 60)} min ago"
    if s < 172800:
        return f"{round(s / 3600)} h ago"
    return f"{round(s / 86400)} days ago"


def _load_salt(data_dir: Path) -> bytes:
    path = data_dir / "secret.key"
    if not path.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(secrets.token_bytes(32))
        os.chmod(path, 0o600)
    return path.read_bytes()


def run(cfg: Config, demo: bool = False):
    import uvicorn

    if not cfg.tag_mac and not demo:
        raise SystemExit("set [tag] mac in the config (run `oepl-ap listen` to see your tag's MAC)")
    if not cfg.admin_password_hash:
        log.warning("no admin password set: /admin is disabled (run `oepl-station hash-password`)")
    store = Store(Path(cfg.data_dir) / "notes.db")
    salt = _load_salt(Path(cfg.data_dir))

    hooks: dict = {}
    if demo:
        from .fakeap import FakeAP
        cfg.tag_mac = cfg.tag_mac or "00:00:00:00:00:00:00:01"
        ap = FakeAP(cfg.tag_mac, on_checkin=lambda ts: hooks["checkin"](ts),
                    on_complete=lambda *a: hooks["complete"](*a))
        radio = None
    elif cfg.backend == "http":
        from .httpap import HttpAP
        ap = HttpAP(cfg.ap_url, watch=[cfg.tag_mac], on_checkin=lambda ts: hooks["checkin"](ts),
                    on_complete=lambda *a: hooks["complete"](*a))
        radio = None
    else:
        from .ap import AccessPoint
        from .radio_spinel import SpinelRadio
        radio = SpinelRadio(cfg.port, cfg.baud)
        radio.reset()
        ap = AccessPoint(radio, cfg.channel, tx_power_dbm=cfg.tx_power_dbm,
                         on_checkin=lambda ts: hooks["checkin"](ts), on_complete=lambda *a: hooks["complete"](*a))

    display = DisplayManager(cfg, store, ap)
    hooks["checkin"], hooks["complete"] = display.on_checkin, display.on_complete

    def ap_thread():
        try:
            ap.run()
        except Exception:
            log.exception("access point stopped")
        # Without the radio the station is useless: exit and let systemd restart us
        log.critical("radio thread ended, exiting")
        os._exit(1)

    threading.Thread(target=ap_thread, name="ap", daemon=True).start()
    threading.Thread(target=display.run, name="display", daemon=True).start()

    app = create_app(cfg, store, display, salt)
    log.info("web app on http://%s:%d", cfg.host, cfg.web_port)
    try:
        uvicorn.run(app, host=cfg.host, port=cfg.web_port, log_level="warning",
                    proxy_headers=False, server_header=False)
    finally:
        display.stop()
        ap.stop()
        if radio:
            radio.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the station")
    r.add_argument("-c", "--config", default="config.toml")
    r.add_argument("--demo", action="store_true", help="simulated tag, no dongle needed")
    r.add_argument("-v", "--verbose", action="store_true")
    sub.add_parser("hash-password", help="print a password hash for config.toml")
    args = p.parse_args(argv)

    if args.cmd == "hash-password":
        pw = getpass.getpass("admin password: ")
        if pw != getpass.getpass("again: "):
            raise SystemExit("passwords differ")
        print(configmod.hash_password(pw))
        return

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("PIL").setLevel(logging.INFO)
    cfg_path = args.config if os.path.exists(args.config) else None
    if not cfg_path and not args.demo:
        raise SystemExit(f"{args.config} not found: copy config.example.toml to config.toml and edit it")
    run(configmod.load(cfg_path), demo=args.demo)


if __name__ == "__main__":
    main()
