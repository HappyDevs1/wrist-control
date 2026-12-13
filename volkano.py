#!/usr/bin/env python3
"""
Volkano Chroma (MoYoung-V2 / JieLi) BLE client — drive the watch from the Mac.

Protocol (MoYoung V2, confirmed against Gadgetbridge's MoyoungConstants.java and
this watch's own GATT table):
  - Service 0xFEEA. Write commands to 0xFEE2 (DATA_OUT), listen on 0xFEE3 (DATA_IN).
  - Packet: FE EA  (0x20 | (len>>8))  (len & 0xFF)  cmd  payload...
    where len is the TOTAL packet length including the 5-byte header.

Subcommands:
  scan                         list BLE devices, find the watch
  info                         connect and read device-info / battery
  buzz                         CMD_FIND_MY_WATCH (97) — makes the watch vibrate
  notify --title T --body B    CMD_SEND_MESSAGE (65) — push text to the screen

Must be run inside BLEScan.app (macOS Bluetooth entitlement). The launcher there
runs this file with the args you pass to `open ... --args`.
"""
import argparse
import asyncio
import sys

from bleak import BleakClient, BleakScanner

SERVICE = "0000feea-0000-1000-8000-00805f9b34fb"
CHAR_DATA_OUT = "0000fee2-0000-1000-8000-00805f9b34fb"  # write (PC -> watch)
CHAR_DATA_IN = "0000fee3-0000-1000-8000-00805f9b34fb"   # notify (watch -> PC)

CMD_FIND_MY_WATCH = 97
CMD_SEND_MESSAGE = 65

# MoYoung CMD_SEND_MESSAGE "type" byte — picks the app icon shown, text is the
# same regardless. 0 renders as an incoming CALL ("<title> calling"); 11 is the
# generic "other message" we want for transcripts.
NOTIFICATION_TYPES = {
    "call": 0, "sms": 1, "wechat": 2, "qq": 3, "facebook": 4, "twitter": 5,
    "instagram": 6, "skype": 7, "whatsapp": 8, "line": 9, "kakao": 10, "other": 11,
}
DEFAULT_MSG_TYPE = 11  # "other" — a plain message, no app branding
# Gadgetbridge's real sender splits title and body on the first colon, UTF-8.
MSG_SEPARATOR = ":"
TITLE_MAX = 32
BODY_MAX = 512

WATCH_NAME = "chroma"


def build_packet(cmd: int, payload: bytes = b"") -> bytes:
    """MoYoung V2 framing. length = whole packet (header + cmd + payload)."""
    length = 5 + len(payload)
    if length > 0xFFFF:
        raise ValueError("payload too large")
    return bytes([0xFE, 0xEA, 0x20 | ((length >> 8) & 0xFF), length & 0xFF, cmd & 0xFF]) + payload


async def find_watch(seconds: float = 8.0) -> str | None:
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    best = None
    for address, (device, adv) in found.items():
        name = (adv.local_name if adv and adv.local_name else device.name) or ""
        if WATCH_NAME in name.lower():
            rssi = adv.rssi if adv else -999
            if best is None or rssi > best[0]:
                best = (rssi, address, name)
    if best:
        print(f"Found watch: {best[2]} [{best[1]}] RSSI {best[0]}")
        return best[1]
    print("Watch not found. Is it awake, nearby, and phone Bluetooth off?")
    return None


class Watch:
    def __init__(self, client: BleakClient):
        self.client = client

    @classmethod
    async def connect(cls, address: str):
        print(f"Connecting to {address} ...")
        client = BleakClient(address, timeout=20.0)
        await client.connect()
        print(f"Connected: {client.is_connected}  (MTU {getattr(client, 'mtu_size', '?')})")
        self = cls(client)
        try:
            await client.start_notify(CHAR_DATA_IN, self._on_notify)
        except Exception as e:
            print(f"(could not subscribe to responses: {e})")
        return self

    def _on_notify(self, _char, data: bytearray):
        print(f"  <- watch: {data.hex()}")

    async def send(self, cmd: int, payload: bytes = b""):
        pkt = build_packet(cmd, payload)
        print(f"  -> cmd {cmd} ({len(pkt)} bytes): {pkt.hex()}")
        # Fragment to the negotiated MTU (not a hardcoded 20) so a long packet goes
        # in as few writes as possible; the watch reassembles by the length field.
        chunk = max(20, getattr(self.client, "mtu_size", 23) - 3)
        for i in range(0, len(pkt), chunk):
            await self.client.write_gatt_char(CHAR_DATA_OUT, pkt[i:i + chunk], response=False)
            await asyncio.sleep(0.02)

    async def close(self):
        try:
            await self.client.disconnect()
        except Exception:
            pass


async def resolve(address: str | None) -> str | None:
    if address and address != "AUTO":
        return address
    return await find_watch()


async def cmd_scan(_args):
    found = await BleakScanner.discover(timeout=_args.seconds, return_adv=True)
    rows = sorted(
        ((adv.rssi if adv else -999, a, (adv.local_name or d.name or "(no name)"))
         for a, (d, adv) in found.items()),
        reverse=True,
    )
    for rssi, addr, name in rows:
        print(f"{rssi:>5}  {addr:38}  {name}")


async def cmd_info(args):
    addr = await resolve(args.address)
    if not addr:
        return
    w = await Watch.connect(addr)
    try:
        for uuid, label in [
            ("00002a29-0000-1000-8000-00805f9b34fb", "Manufacturer"),
            ("00002a26-0000-1000-8000-00805f9b34fb", "Firmware"),
            ("00002a28-0000-1000-8000-00805f9b34fb", "Software"),
            ("00002a19-0000-1000-8000-00805f9b34fb", "Battery"),
        ]:
            try:
                v = await w.client.read_gatt_char(uuid)
                txt = f"{v[0]}%" if label == "Battery" and len(v) == 1 else v.decode("utf-8", "replace").strip("\x00")
                print(f"  {label:14}: {txt}")
            except Exception as e:
                print(f"  {label:14}: <{e}>")
    finally:
        await w.close()


async def cmd_buzz(args):
    addr = await resolve(args.address)
    if not addr:
        return
    w = await Watch.connect(addr)
    try:
        print("Sending FIND_MY_WATCH — the watch should vibrate now.")
        await w.send(CMD_FIND_MY_WATCH)
        await asyncio.sleep(2.0)  # let any response arrive
    finally:
        await w.close()


async def cmd_notify(args):
    addr = await resolve(args.address)
    if not addr:
        return
    msg_type = NOTIFICATION_TYPES.get(args.type.lower(), None) if not args.type.lstrip("-").isdigit() else int(args.type)
    if msg_type is None:
        print(f"Unknown type {args.type!r}. Use a number or one of: {', '.join(NOTIFICATION_TYPES)}")
        return
    # The watch splits the text on the first ':' into title and body, so a colon
    # in the title would split in the wrong place — swap it for a semicolon.
    title = args.title.replace(":", ";")[:TITLE_MAX]
    text = title + MSG_SEPARATOR + args.body[:BODY_MAX]
    payload = bytes([msg_type & 0xFF]) + text.encode("utf-8")
    w = await Watch.connect(addr)
    try:
        print(f"Pushing message (type {msg_type}, {len(text)} chars): {title!r} / {args.body!r}")
        await w.send(CMD_SEND_MESSAGE, payload)
        await asyncio.sleep(2.0)
    finally:
        await w.close()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan"); s.add_argument("--seconds", type=float, default=8.0); s.set_defaults(fn=cmd_scan)
    for name, fn in [("info", cmd_info), ("buzz", cmd_buzz)]:
        p = sub.add_parser(name); p.add_argument("--address", default="AUTO"); p.set_defaults(fn=fn)
    n = sub.add_parser("notify")
    n.add_argument("--address", default="AUTO")
    n.add_argument("--title", required=True)
    n.add_argument("--body", default="")
    n.add_argument("--type", default="other", help="number or name: " + ", ".join(NOTIFICATION_TYPES))
    n.set_defaults(fn=cmd_notify)

    args = ap.parse_args()
    try:
        asyncio.run(args.fn(args))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
