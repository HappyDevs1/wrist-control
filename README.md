# wrist-control

Driving a **Volkano Chroma** smartwatch from a Mac over Bluetooth LE — the
groundwork for "ship code from the wrist".

## What the watch is

A rebranded **MoYoung** ODM watch on **JieLi (JL)** silicon (model VK-5088).
It reports manufacturer `MOYOUNG-V2`, so it speaks the **MoYoung V2** BLE
protocol that [Gadgetbridge](https://gadgetbridge.org/internals/specifics/moyoung-protocol/)
already documents — no sniffing from scratch required.

It also exposes the JieLi RCSP service (`ae00`), the firmware-OTA foothold the
[Electronic Cats jieli-ble-badge-research](https://github.com/ElectronicCats/jieli-ble-badge-research)
project hijacks. That custom-firmware route is a separate, riskier track; this
repo starts with the low-risk protocol route.

## macOS Bluetooth note

A bare Python aborts the moment it touches CoreBluetooth, because it has no
`NSBluetoothAlwaysUsageDescription`. So everything runs inside **`BLEScan.app`**,
a tiny bundle that declares the key and makes macOS show the one-time Bluetooth
prompt. Mac Bluetooth must be **on**; the phone's Bluetooth **off** so the watch
is connectable.

## Usage

```sh
python3 -m venv .venv && ./.venv/bin/pip install bleak

# scan / read info (run through the app so Bluetooth is allowed):
open ./BLEScan.app --args volkano.py scan
open ./BLEScan.app --args volkano.py info

# make the watch vibrate (first end-to-end protocol test):
open ./BLEScan.app --args volkano.py buzz

# push text to the watch screen:
open ./BLEScan.app --args volkano.py notify --title "Build done" --body "PR #42 ready"
```

Output goes to `run.log` in this folder (the app has no terminal window).

## Files

| File | What |
|---|---|
| `volkano.py` | MoYoung-V2 client: scan, info, buzz, notify |
| `scan.py` | Standalone GATT scanner used for the initial recon |
| `BLEScan.app` | macOS wrapper that grants Bluetooth to the Python above |
