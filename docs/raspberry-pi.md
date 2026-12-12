# Running the station on a Raspberry Pi

Any Pi that runs Raspberry Pi OS (Bookworm or newer, 32- or 64-bit) works. The station uses very
little CPU and RAM. These steps assume Raspberry Pi OS Lite with SSH enabled.

## 1. System packages

```sh
sudo apt update
sudo apt install -y python3-venv python3-dev fonts-dejavu-core git
```

Pillow comes as a prebuilt wheel on current Pi OS. If pip starts compiling it, install
`libjpeg-dev zlib1g-dev libfreetype6-dev` first. (numpy is not needed.)

### Older Raspberry Pi OS 10 (Buster), e.g. an existing RetroPie

Buster has Python 3.7 and no WireGuard tools. Reflashing is simplest, but if the Pi already does
other things, [`scripts/setup-buster.sh`](../scripts/setup-buster.sh) works around both without
upgrading the OS. It builds Python 3.11 into `/opt/python3.11` and builds `wireguard-tools`
(the 5.10 Raspberry Pi kernel already has the WireGuard module). It takes ~40 min on a Pi 3B+:

```sh
sudo apt-get install -y screen && screen -S build     # survives SSH disconnects
sh scripts/setup-buster.sh
```

Written for a Pi 3B+ running RetroPie (Buster, kernel 5.10.103). In step 2, create the venv
with `/opt/python3.11/bin/python3.11 -m venv .venv` instead of `python3 -m venv .venv`.

## 2. A user and the code

```sh
sudo useradd --system --create-home --groups dialout oepl
sudo mkdir -p /opt/oepl-dongle-ap && sudo chown oepl:oepl /opt/oepl-dongle-ap
sudo -u oepl git clone <repo url> /opt/oepl-dongle-ap      # or rsync it over from your PC
cd /opt/oepl-dongle-ap
sudo -u oepl python3 -m venv .venv
sudo -u oepl .venv/bin/pip install -e ".[station]"
```

## 3. The dongle

Plug in the (already flashed, see [dongle.md](dongle.md)) ZBDongle-E. A short USB extension cable
keeps it away from the Pi's own Wi-Fi and USB 3 noise. Then:

```sh
ls /dev/serial/by-id/
sudo -u oepl .venv/bin/oepl-radio --port /dev/serial/by-id/usb-Itead_* info
```

## 4. Configure

```sh
sudo -u oepl cp config.example.toml config.toml
sudo -u oepl .venv/bin/oepl-station hash-password     # paste into [admin] password_hash
sudo -u oepl nano config.toml                          # port (by-id path), tag mac, public_url, title
sudo chmod 600 config.toml
```

Set the Pi's time zone so notes show the right time: `sudo raspi-config` → Localisation.

If you used the station on another machine before, you can copy its `data/` folder. It holds the
notes database, the current image and the secret salt.

## 5. Try it, then install the service

```sh
sudo -u oepl .venv/bin/oepl-station run -c config.toml     # Ctrl-C after the tag checks in
sudo cp deploy/oepl-station.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now oepl-station
journalctl -u oepl-station -f
```

The station listens on `127.0.0.1:8080` by default (or on its WireGuard address, see [exposing.md](exposing.md)). From your PC you can reach it with an SSH tunnel:
`ssh -L 8080:127.0.0.1:8080 pi@raspberrypi.local`, then open http://127.0.0.1:8080.

To make it public, see [exposing.md](exposing.md).

## Notes

- If the dongle is unplugged, the station exits and systemd restarts it every 5 s until the
  dongle is back.
- The tag shows "NO AP found" after the station has been down for a while. It finds the AP again
  by itself, but may take a few minutes in its low-power scan mode. Power-cycling the tag speeds
  this up.
- SD-card friendly: the database is only written when notes arrive, and tag status at most every
  10 min.
