# Using an existing OpenEPaperLink access point

If you already run an official [OpenEPaperLink](https://github.com/OpenEPaperLink/OpenEPaperLink)
access point (an ESP32-S3 + C6 board such as the Mini AP), the note board can send its pictures
through it. You don't need the dongle then.

```
phone / browser ──https──► note board (Pi / PC) ──HTTP, your LAN──► OEPL AP (ESP32) ~~802.15.4~~► tag
```

## Setup

1. Pair the tag with your AP as usual. It must show up in the AP's web interface.
2. In `config.toml`:
   ```toml
   [radio]
   backend = "http"
   ap_url = "http://192.168.1.50"     # your AP's address

   [tag]
   mac = "0000021E7A6B3C2D"           # as the AP shows it; colons are optional
   hw_type = 0x2B                     # still needed: the note board renders for this panel
   ```
   `OEPL_AP_URL` in the environment overrides `ap_url`.
3. `oepl-station run -c config.toml`. The serial port settings are ignored.

## How it works

- **Sending:** the station renders the note, then uploads it to `POST /imgupload` as a JPEG with
  `dither=0`. The AP converts it for the tag, compresses it and delivers it at the next check-in.
  The upload sets the tag's content mode on the AP to "image upload" (as with any `/imgupload`).
- **Status:** the station polls `GET /get_db?mac=…` every 5 s. Battery, temperature, signal and
  last check-in on the admin page come from there.
- **Delivery:** the AP counts finished transfers in `updatecount`. When it goes up, the note is
  marked as shown. If the AP sees that the picture is identical to what the tag already shows, it
  skips the update; after 60 s with nothing pending the station treats it as shown too.

## Differences from the dongle backend

- **No take-backs.** Once a picture is uploaded, the AP owns it. If a note is deleted after its
  upload but before the tag fetched it, it still appears briefly. The next update (after
  `min_update_interval_s`) replaces it.
- **Timing:** the AP waits for the tag's next check-in. That's about as long as with the dongle.
- **Any tag the AP supports** can be driven, but the note board still needs the panel's size and
  colours in `tagtypes.py` to render for it.
- **The AP's web API has no password.** Keep it on your local network; the note board is the only
  thing that should be public.

Tested against a fake of the AP's API (`tests/test_httpap.py`), not yet against real hardware.
Please report back if you try it.
