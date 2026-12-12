# Flashing the tag with OpenEPaperLink firmware

This is a summary of how a **Solum Newton M3 2.9" BWRY (EL029F5C4C, EFR32BG22)** was converted.
Other EFR32-based Solum M3 tags are similar. The authoritative guide is the
[Tag_FW_EFR32xG22](https://github.com/OpenEPaperLink/Tag_FW_EFR32xG22) README and the
[OpenEPaperLink wiki](https://github.com/OpenEPaperLink/OpenEPaperLink/wiki).

> ⚠️ **This is one-way.** The factory firmware is read-protected and gets erased. The tag will
> only work with OpenEPaperLink afterwards.
>
> ⚠️ **3.3 V only.** Never connect 5 V. Take the batteries out while the programmer powers the tag.

## You need

- an ST-Link V2 (clones work), or a Raspberry Pi's GPIO
- fine wires or pogo pins for the test pads: **CLK (SWCLK), DIO (SWDIO), VD (3.3 V), GND**
  (optional: TX for debug output at 115200 8N1)
- OpenOCD with EFM32 Series 2 support:
  [knieriem/openocd-efm32-series2](https://github.com/knieriem/openocd-efm32-series2)

## Steps

1. **Build OpenOCD** from the fork above:
   ```sh
   ./configure --enable-stlink --disable-werror --prefix=$HOME/oocd && make && make install
   ```
2. **Connect** ST-Link SWCLK→CLK, SWDIO→DIO, 3.3V→VD, GND→GND, then start OpenOCD:
   ```sh
   ~/oocd/bin/openocd -f interface/stlink-dap.cfg -c "transport select dapdirect_swd" -f target/efm32s2.cfg
   ```
3. **Unlock** (wipes the factory firmware). In `telnet localhost 4444`:
   ```
   efm32s2_dci_device_erase
   ```
   Then power-cycle the tag.
4. **Back up the user data page.** It holds the tag's calibration/model info. Keep this file:
   ```
   dump_image userdata.bin 0x0FE00000 1024
   ```
5. **Flash** the latest `SOLUM_AUTODETECT_FULL_*.s37` from the
   [Tag_FW_EFR32xG22 releases](https://github.com/OpenEPaperLink/Tag_FW_EFR32xG22/releases):
   ```
   program SOLUM_AUTODETECT_FULL_xxx.s37 verify reset
   ```

When it works, the display shows **"NO AP found"**. Start `oepl-ap listen` and it changes to
"AP Found" within a minute or so.

### Troubleshooting

- If the ST-Link can't connect, try wiring the **RESETn** pad to the ST-Link's RST.
  On this board the pad marked MP may be reset: check continuity against the EFR32BG22 QFN32
  pinout.
- A Raspberry Pi with OpenOCD's `linuxgpiod` driver also works (see Tag_FW_EFR32xG22 issue #27).
- Debug output: tag **TX** pad → a 3.3 V USB-UART's RX, plus GND, at 115200 baud.

## Tag facts (EL029F5C4C)

| | |
|---|---|
| OEPL hwType | `0x2B` (`SOLUM_M3_BWRY_29`) |
| Display | 384 × 168, black / white / red / yellow |
| Firmware tested | `0x002B` |
| Check-in interval | ~40 s when connected |
| Full refresh | ~20–30 s |
