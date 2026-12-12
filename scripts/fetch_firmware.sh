#!/bin/sh
# Download the OpenThread RCP firmware for the Sonoff ZBDongle-E into firmware/ and verify it.
# Firmware files are not stored in this repository.
set -eu

DIR="$(cd "$(dirname "$0")/.." && pwd)/firmware"
mkdir -p "$DIR"
cd "$DIR"

fetch() {
    name="$1"; url="$2"; sha="$3"
    if [ ! -f "$name" ]; then
        echo "downloading $name"
        curl -fsSL -o "$name.part" "$url"
        mv "$name.part" "$name"
    fi
    echo "$sha  $name" | sha256sum -c -
}

# OpenThread RCP, darkxst/silabs-firmware-builder release 20250627
fetch zbdonglee_openthread_rcp_2.5.3.0_GitHub-1fceb225b_gsdk_2024.6.3_no_flow_460800.gbl \
    https://github.com/darkxst/silabs-firmware-builder/releases/download/20250627/zbdonglee_openthread_rcp_2.5.3.0_GitHub-1fceb225b_gsdk_2024.6.3_no_flow_460800.gbl \
    c949a49bea6a989a1998e19d9dc9e34c1cd8438ed6722a1228169d539350cf4e

# Original Zigbee coordinator firmware (EmberZNet 7.4.4), to go back later
fetch ncp-uart-sw_EZNet7.4.4_V1.0.0.gbl \
    https://raw.githubusercontent.com/itead/Sonoff_Zigbee_Dongle_Firmware/master/Dongle-E/NCP_7.4.4/ncp-uart-sw_EZNet7.4.4_V1.0.0.gbl \
    bbf283917286feaa8a06b99a531cd436c03c2149d6c008ac9586a6b023b8d85f

echo "firmware ready in $DIR"
