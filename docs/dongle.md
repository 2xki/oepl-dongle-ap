# Preparing the Sonoff ZBDongle-E

The ZBDongle-E (EFR32MG21) ships with Zigbee coordinator firmware (EmberZNet NCP). We replace it
with Silicon Labs' **OpenThread RCP** firmware, which turns the dongle into a plain 802.15.4 radio
controlled over USB serial. The Gecko bootloader is not touched, so you can always flash the
Zigbee firmware back.

> Make sure you have the **-E** model ("Sonoff Zigbee 3.0 USB Dongle Plus **V2**"). The older
> ZBDongle-P has a TI CC2652P and will not work.
>
> USB-serial chip: some batches have a CH9102F (`1a86:55d4`), others a CP2102N (`10c4:ea60`).
> Both work.

## 1. Install the flasher

```sh
pipx install universal-silabs-flasher
ls /dev/serial/by-id/          # usb-Itead_Sonoff_Zigbee_3.0_USB_Dongle_Plus_V2_...
```

On Linux your user needs access to the serial port. That means the `dialout` group on
Debian/Raspberry Pi OS, `uucp` on Arch. Log out and back in after adding it.

## 2. Note what is on it now

```sh
universal-silabs-flasher --device /dev/ttyUSB0 probe
```

A new dongle typically reports `ApplicationType.EZSP, version '7.4.x'` at 115200 baud. Keep a copy
of the matching file from
[itead/Sonoff_Zigbee_Dongle_Firmware → Dongle-E](https://github.com/itead/Sonoff_Zigbee_Dongle_Firmware/tree/master/Dongle-E)
in case you want Zigbee back.

## 3. Flash OpenThread RCP

```sh
./scripts/fetch_firmware.sh          # downloads into firmware/ and checks the SHA-256
universal-silabs-flasher --device /dev/ttyUSB0 flash \
    --firmware firmware/zbdonglee_openthread_rcp_2.5.3.0_GitHub-1fceb225b_gsdk_2024.6.3_no_flow_460800.gbl
universal-silabs-flasher --device /dev/ttyUSB0 probe
# -> Detected ApplicationType.SPINEL, version 'SL-OPENTHREAD/2.5.3.0_...' at 460800 baudrate
```

The image is built by [darkxst/silabs-firmware-builder](https://github.com/darkxst/silabs-firmware-builder)
(release `20250627`). Newer `zbdonglee_openthread_rcp_*_no_flow_460800.gbl` builds should work too.

Check that Python can talk to it:

```sh
oepl-radio --port /dev/ttyUSB0 info
oepl-radio --port /dev/ttyUSB0 sniff --channel 25 --oepl-only    # tag PINGs show up here
```

## Going back to Zigbee

```sh
universal-silabs-flasher --device /dev/ttyUSB0 flash --firmware ncp-uart-sw_EZNet7.4.4_V1.0.0.gbl
```

Older versions of the flasher need `--allow-cross-flashing` when switching firmware types. 1.3.0
doesn't have the option and doesn't need it.

## Notes

- USB hubs (including USB-C docks) worked fine in testing.
- Keep the dongle away from USB 3 ports and Wi-Fi antennas if you can: a short USB extension
  cable helps with 2.4 GHz interference.
