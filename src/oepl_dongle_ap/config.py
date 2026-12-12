"""Station configuration (config.toml). See config.example.toml for all options."""
import hashlib
import hmac
import os
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib


@dataclass
class Config:
    # radio
    backend: str = "dongle"         # "dongle" (Spinel RCP over USB) or "http" (an OEPL ESP32 AP)
    ap_url: str = ""                # for backend "http", e.g. "http://192.168.1.50"
    port: str = "/dev/ttyUSB0"
    baud: int = 460800
    channel: int = 25
    tx_power_dbm: int | None = None
    # tag
    tag_mac: str = ""
    hw_type: int = 0x2B
    # web
    host: str = "127.0.0.1"
    web_port: int = 8080
    title: str = "Leave a note"
    public_url: str = ""
    idle_title: str = "Leave me a note!"
    trusted_proxies: list = field(default_factory=lambda: ["127.0.0.1", "::1"])
    # limits
    max_note_chars: int = 140
    max_name_chars: int = 20
    per_ip_cooldown_s: int = 120
    per_ip_per_day: int = 20
    min_update_interval_s: int = 180
    # admin
    admin_user: str = "admin"
    admin_password_hash: str = ""
    # storage
    data_dir: Path = Path("data")


_MAP = {
    "radio": {"backend": "backend", "ap_url": "ap_url", "port": "port", "baud": "baud", "channel": "channel", "tx_power_dbm": "tx_power_dbm"},
    "tag": {"mac": "tag_mac", "hw_type": "hw_type"},
    "web": {"host": "host", "port": "web_port", "title": "title", "public_url": "public_url",
            "idle_title": "idle_title", "trusted_proxies": "trusted_proxies"},
    "limits": {k: k for k in ("max_note_chars", "max_name_chars", "per_ip_cooldown_s", "per_ip_per_day",
                              "min_update_interval_s")},
    "admin": {"username": "admin_user", "password_hash": "admin_password_hash"},
    "storage": {"data_dir": "data_dir"},
}


def load(path: str | os.PathLike | None) -> Config:
    cfg = Config()
    if path:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        for section, keys in _MAP.items():
            for k, attr in keys.items():
                if k in raw.get(section, {}):
                    setattr(cfg, attr, raw[section][k])
        base = Path(path).resolve().parent
        cfg.data_dir = Path(cfg.data_dir)
        if not cfg.data_dir.is_absolute():
            cfg.data_dir = base / cfg.data_dir
    # Environment overrides (handy for systemd / containers)
    if os.environ.get("OEPL_ADMIN_PASSWORD_HASH"):
        cfg.admin_password_hash = os.environ["OEPL_ADMIN_PASSWORD_HASH"]
    if os.environ.get("OEPL_PORT"):
        cfg.port = os.environ["OEPL_PORT"]
    if os.environ.get("OEPL_AP_URL"):
        cfg.ap_url = os.environ["OEPL_AP_URL"]
    if cfg.tag_mac:  # accept "0000021E7A6B3C2D" too; everything else compares "00:00:02:..." strings
        from .protocol import mac_from_str, mac_to_str
        cfg.tag_mac = mac_to_str(mac_from_str(cfg.tag_mac))
    if cfg.backend not in ("dongle", "http"):
        raise ValueError(f'[radio] backend must be "dongle" or "http", not {cfg.backend!r}')
    if cfg.backend == "http" and not cfg.ap_url:
        raise ValueError('[radio] backend = "http" needs ap_url, e.g. "http://192.168.1.50"')
    cfg.data_dir = Path(cfg.data_dir)
    return cfg


# ---------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return f"scrypt${salt.hex()}${dk.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, salt_hex, dk_hex = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2 ** 14, r=8, p=1)
    return hmac.compare_digest(dk.hex(), dk_hex)
