# oepl-dongle-ap

An [OpenEPaperLink](https://github.com/OpenEPaperLink) access point written in Python, that uses a
cheap Silicon Labs Zigbee USB dongle as its radio. No ESP32 needed.

On top of it sits a small **note board**: a web page where visitors leave short notes that
appear on an e-paper price tag. It runs nicely on a Raspberry Pi.

```
 phone / browser ──https──► your server ──WireGuard/SSH──► Raspberry Pi ──USB──► ZBDongle-E ~~802.15.4~~► e-paper tag
                                                     oepl-station            (OpenThread RCP)          (OEPL firmware)
```

## What you get

- `oepl-station`: web page + admin page + access point in one service.
  - Visitors write a note (≤140 characters) and see a live preview of the display.
  - The tag shows the newest note. It refreshes at most every few minutes to save battery.
  - Admin page: delete notes, see battery, temperature and signal, upload an image.
  - Rate limits and a honeypot field against spam. Client IPs are only stored as salted hashes.
- `oepl-ap`: the access point on the command line (`listen`, or `send <MAC> picture.png`).
- `oepl-radio`: talk to the dongle directly (`info`, or `sniff` to watch 802.15.4 traffic).
- `oepl-image`: convert any picture to the tag's raw format, with a preview PNG.

## Hardware

| Part | Tested with | Notes |
|------|-------------|-------|
| Radio | **Sonoff ZBDongle-E** (EFR32MG21) | Flashed with OpenThread RCP firmware. Other EFR32 RCP dongles should work. |
| Tag | **Solum Newton M3 2.9" BWRY** (EL029F5C4C, OEPL hwType `0x2B`) | Needs [OEPL firmware](https://github.com/OpenEPaperLink/Tag_FW_EFR32xG22) |
| Host | Arch Linux laptop, Raspberry Pi | Anything with Python 3.10+ and USB |

Other OEPL tags should work if you add their display parameters to
[`tagtypes.py`](src/oepl_dongle_ap/tagtypes.py). Only `0x2B` has been tested. Please open an issue
or PR if you try another one.

## Quick start

1. **Flash the tag** with OpenEPaperLink firmware: [docs/hardware.md](docs/hardware.md).
2. **Flash the dongle** with OpenThread RCP firmware: [docs/dongle.md](docs/dongle.md).
3. **Install:**
   ```sh
   git clone <this repo> && cd oepl-dongle-ap
   python3 -m venv .venv && . .venv/bin/activate
   pip install -e ".[station]"
   ```
4. **Find your tag.** With the tag powered, run this and wait up to a minute for a `check-in from …` line:
   ```sh
   oepl-ap --port /dev/serial/by-id/usb-Itead_* listen
   ```
5. **Send a picture:** `oepl-ap --port … send 00:00:00:00:00:00:00:00 picture.png`
6. **Run the note board:**
   ```sh
   cp config.example.toml config.toml        # set port, tag MAC, site name
   oepl-station hash-password                # paste the output into [admin] password_hash
   oepl-station run -c config.toml           # open http://127.0.0.1:8080
   ```
   No hardware yet? `oepl-station run --demo` simulates a tag.

**Already have an OpenEPaperLink access point (ESP32)?** The note board can use it instead of a
dongle: set `backend = "http"` and `ap_url` in `[radio]`. See [docs/http-ap.md](docs/http-ap.md).

To run it 24/7 on a Raspberry Pi and make it public, see [docs/raspberry-pi.md](docs/raspberry-pi.md)
and [docs/exposing.md](docs/exposing.md).

## How it works

The dongle runs Silicon Labs' OpenThread **RCP** firmware, which is just a radio behind a serial
protocol (Spinel). `radio_spinel.py` uses it to send and receive raw IEEE 802.15.4 frames. The
radio's hardware address filter and auto-ACK do the low-level work. `ap.py` speaks the OEPL
protocol on top:
- answers tag pings
- answers check-ins
- delivers images as 4 KB blocks in 99-byte parts, timed to the tag's receive windows

A 16 KB image takes about 3 seconds. Details are in [docs/protocol.md](docs/protocol.md).

With `backend = "http"`, `httpap.py` replaces both: pictures go to an OpenEPaperLink AP's web API,
and the AP handles the radio.

### Reading the current note

`GET /api/current` returns the note the board is showing (or about to show) as JSON, for other
displays such as LED panels:

```json
{"id": 42, "text": "Grüße aus Wien", "name": "Anna", "at": 1797611283.5}
```

It follows the same rules as the tag: deleted notes and newer admin overrides give
`{"id": null, "text": "", ...}`.

## Development

```sh
pip install -e ".[station,dev]"
pytest
oepl-station run --demo -v      # web UI with a simulated tag
```

## Credits

The OEPL protocol and image formats were reimplemented from the reference firmware of the
[OpenEPaperLink](https://github.com/OpenEPaperLink) project: the ESP32-C6 AP, the
[EFR32 tag firmware](https://github.com/OpenEPaperLink/Tag_FW_EFR32xG22) and
[Shared_OEPL_Definitions](https://github.com/OpenEPaperLink/Shared_OEPL_Definitions). All the
hard work of making these tags hackable is theirs. This project is not affiliated with
OpenEPaperLink, Solum or Sonoff/ITEAD.

## License

MIT, see [LICENSE](LICENSE).
