#!/usr/bin/env python3
"""
Volkano Chroma (JieLi) BLE reconnaissance.

Pass 1: scan for all advertising BLE devices and print name, address (a
        CoreBluetooth UUID on macOS, not a real MAC), RSSI, advertised
        service UUIDs and manufacturer data.
Pass 2: connect to a chosen device and enumerate its GATT services and
        characteristics, flagging the JieLi RCSP/Qix OTA signatures.

Usage:
    python scan.py                 # discover only
    python scan.py --connect AUTO  # discover, then connect to the best watch guess
    python scan.py --connect <ADDRESS>   # connect to a specific device
    python scan.py --seconds 12    # longer discovery window
"""
import argparse
import asyncio
import sys

from bleak import BleakClient, BleakScanner

# JieLi reference-design BLE services that the Electronic Cats OTA hijack targets.
# Seeing these on the watch is a strong signal the same toolchain has a way in.
JIELI_SIGNATURES = {
    "ae00": "JieLi RCSP service (auth, sysinfo, filesystem, file upload)",
    "ae01": "JieLi RCSP auth/control characteristic",
    "ae02": "JieLi RCSP notify characteristic",
    "fd00": "JieLi Qix service (control + OTA, opcode 0xC0 starts an app update)",
    "d0": "JieLi raw-flash service (0xD0-0xD4)",
}
# Common names budget JieLi watches advertise under.
NAME_HINTS = ("volkano", "chroma", "vk-", "jl-", "watch", "band", "fit", "r8", "chip")


def looks_like_watch(name: str, service_uuids) -> int:
    """Heuristic score: higher = more likely to be the watch."""
    score = 0
    n = (name or "").lower()
    for hint in NAME_HINTS:
        if hint in n:
            score += 5
    for u in service_uuids or []:
        short = short_uuid(u)
        if short in JIELI_SIGNATURES:
            score += 10
    return score


def short_uuid(u: str) -> str:
    """Return the 16-bit short form (e.g. 'ae00') when it is a standard base UUID."""
    u = u.lower()
    if u.endswith("-0000-1000-8000-00805f9b34fb") and u.startswith("0000"):
        return u[4:8]
    return u


async def discover(seconds: float):
    print(f"Scanning for {seconds:.0f}s ...\n")
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    rows = []
    for address, (device, adv) in found.items():
        rows.append((adv.rssi if adv else -999, address, device, adv))
    rows.sort(key=lambda r: r[0], reverse=True)

    print(f"{'RSSI':>5}  {'SCORE':>5}  {'ADDRESS':38}  NAME")
    print("-" * 90)
    best = None
    for rssi, address, device, adv in rows:
        name = (adv.local_name if adv and adv.local_name else device.name) or "(no name)"
        svc = adv.service_uuids if adv else []
        score = looks_like_watch(name, svc)
        if best is None or score > best[0]:
            if score > 0:
                best = (score, address, name)
        print(f"{rssi:>5}  {score:>5}  {address:38}  {name}")
        if svc:
            for u in svc:
                s = short_uuid(u)
                tag = f"   <-- {JIELI_SIGNATURES[s]}" if s in JIELI_SIGNATURES else ""
                print(f"{'':>13}  service {u}{tag}")
        if adv and adv.manufacturer_data:
            for cid, data in adv.manufacturer_data.items():
                print(f"{'':>13}  mfr 0x{cid:04x}: {data.hex()}")
    print()
    if best:
        print(f"Best watch guess: {best[2]}  [{best[1]}]  (score {best[0]})")
    else:
        print("No obvious watch. It may not be advertising, or may need to be woken.")
    return best[1] if best else None


async def dump_gatt(address: str):
    print(f"\nConnecting to {address} ...")
    try:
        async with BleakClient(address, timeout=20.0) as client:
            print(f"Connected: {client.is_connected}\n")
            hits = []
            for service in client.services:
                s_short = short_uuid(service.uuid)
                s_tag = f"   <-- {JIELI_SIGNATURES[s_short]}" if s_short in JIELI_SIGNATURES else ""
                print(f"[service] {service.uuid}  {service.description}{s_tag}")
                if s_short in JIELI_SIGNATURES:
                    hits.append(service.uuid)
                for ch in service.characteristics:
                    props = ",".join(ch.properties)
                    c_short = short_uuid(ch.uuid)
                    c_tag = f"   <-- {JIELI_SIGNATURES[c_short]}" if c_short in JIELI_SIGNATURES else ""
                    print(f"    [char] {ch.uuid}  ({props})  {ch.description}{c_tag}")
                    if c_short in JIELI_SIGNATURES:
                        hits.append(ch.uuid)
            # Read standard, safe, read-only characteristics to fingerprint the unit.
            READABLE = {
                "00002a29-0000-1000-8000-00805f9b34fb": "Manufacturer",
                "00002a25-0000-1000-8000-00805f9b34fb": "Serial number",
                "00002a26-0000-1000-8000-00805f9b34fb": "Firmware revision",
                "00002a27-0000-1000-8000-00805f9b34fb": "Hardware revision",
                "00002a28-0000-1000-8000-00805f9b34fb": "Software revision",
                "00002a24-0000-1000-8000-00805f9b34fb": "Model number",
                "00002a19-0000-1000-8000-00805f9b34fb": "Battery level",
                "00002a38-0000-1000-8000-00805f9b34fb": "Body sensor location",
            }
            print("Device fingerprint (read-only):")
            for service in client.services:
                for ch in service.characteristics:
                    if "read" in ch.properties and ch.uuid.lower() in READABLE:
                        label = READABLE[ch.uuid.lower()]
                        try:
                            val = await client.read_gatt_char(ch)
                            txt = val.decode("utf-8", "replace").strip("\x00").strip()
                            shown = txt if txt and txt.isprintable() else val.hex()
                            if label == "Battery level" and len(val) == 1:
                                shown = f"{val[0]}%"
                            print(f"  {label:22}: {shown}")
                        except Exception as e:
                            print(f"  {label:22}: <read failed: {e}>")
            print()
            if hits:
                print("JieLi OTA signature(s) present:")
                for h in hits:
                    print(f"  - {h}  ({JIELI_SIGNATURES[short_uuid(h)]})")
                print("\n=> Strong lead: the Electronic Cats OTA path likely has a foothold here.")
            else:
                print("No JieLi RCSP/Qix (ae00/fd00) services seen on this connection.")
                print("The watch may hide them until bonded, or use a different OTA scheme.")
    except Exception as e:
        print(f"Connect/enumerate failed: {e!r}")
        print("Common causes: the watch is bonded to the phone (turn the phone's BT fully")
        print("off), it stopped advertising, or it rejects a second central. Retry close by.")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--connect", default=None,
                    help="AUTO for the best guess, or a specific address/UUID")
    args = ap.parse_args()

    target = await discover(args.seconds)
    if args.connect:
        addr = target if args.connect == "AUTO" else args.connect
        if not addr:
            print("\nNothing to connect to.")
            return
        await dump_gatt(addr)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(130)
