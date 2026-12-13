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
import json
import time
import sys

from bleak import BleakClient, BleakScanner

import agent_bridge

SERVICE = "0000feea-0000-1000-8000-00805f9b34fb"
CHAR_DATA_OUT = "0000fee2-0000-1000-8000-00805f9b34fb"  # write (PC -> watch)
CHAR_DATA_IN = "0000fee3-0000-1000-8000-00805f9b34fb"   # notify (watch -> PC)

CMD_FIND_MY_WATCH = 97
CMD_SEND_MESSAGE = 65

# Commands the WATCH sends to us (on fee3) when you use its built-in screens.
# These are our free input buttons — no firmware needed. From MoyoungConstants.
INCOMING_CMDS = {
    103: "PHONE_OPERATION", 102: "CAMERA_SHUTTER", 98: "FIND_MY_PHONE",
    100: "WEATHER_CHANGE", 52: "TRAINING_HR", 55: "MOVEMENT_HR",
    104: "MEASURE_DYNAMIC_HR", 105: "MEASURE_BP", 107: "MEASURE_SPO2",
    109: "MEASURE_HR",
}
# Sub-argument for PHONE_OPERATION (cmd 103) — these are the music-remote keys.
PHONE_OP_ARGS = {
    0: "play/pause", 1: "prev", 2: "next", 3: "reject-call", 4: "vol-up",
    5: "vol-down", 6: "play", 7: "pause", 12: "send-volume",
}
# Map each music-remote key to a factory action. prev/play-pause/next are the
# three always-visible buttons; play and pause are the same physical key.
ACTION_MAP = {
    1: "REFINE", 2: "NEXT", 3: "STOP", 4: "VOL_UP", 5: "VOL_DOWN",
    6: "ACCEPT", 7: "ACCEPT",
}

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


def decode_frames(buf: bytes):
    """Yield (cmd, payload) for each MoYoung V2 frame in buf (watch -> PC)."""
    i = 0
    while i + 5 <= len(buf):
        if buf[i] != 0xFE or buf[i + 1] != 0xEA:
            i += 1
            continue
        length = ((buf[i + 2] & 0x1F) << 8) | buf[i + 3]
        if length < 5 or i + length > len(buf):
            break
        yield buf[i + 4], bytes(buf[i + 5:i + length])
        i += length


def describe_frame(cmd: int, payload: bytes) -> str:
    name = INCOMING_CMDS.get(cmd, f"cmd {cmd}")
    if cmd == 103 and payload:
        key = PHONE_OP_ARGS.get(payload[0], f"arg {payload[0]}")
        return f"{name} -> {key}"
    extra = f" payload={payload.hex()}" if payload else ""
    return f"{name}{extra}"


async def cmd_listen(args):
    addr = await resolve(args.address)
    if not addr:
        return
    buf = bytearray()

    def on_notify(_c, data: bytearray):
        buf.extend(data)
        frames = list(decode_frames(bytes(buf)))
        if frames:
            buf.clear()
        for cmd, payload in frames:
            print(f"  BUTTON  {describe_frame(cmd, payload)}   (raw fe ea.. cmd={cmd} {payload.hex()})", flush=True)

    client = BleakClient(addr, timeout=20.0)
    await client.connect()
    print(f"Connected: {client.is_connected}  (MTU {getattr(client, 'mtu_size', '?')})")
    await client.start_notify(CHAR_DATA_IN, on_notify)

    async def out(cmd, payload=b""):
        await client.write_gatt_char(CHAR_DATA_OUT, build_packet(cmd, payload), response=False)
        await asyncio.sleep(0.05)

    # Prime a now-playing session so the watch's music-remote keys go live.
    # CMD_SET_MUSIC_INFO (68): {0=track|1=artist, utf8}. CMD_SET_MUSIC_STATE (123): {playing?1:0}.
    await out(68, bytes([0]) + b"Claude Factory")
    await out(68, bytes([1]) + b"agent-cli")
    await out(123, bytes([1]))
    print("Primed music = playing.")
    print(f"Listening {args.seconds:.0f}s — on the watch open the MUSIC remote and press "
          f"play/pause, next, prev; also try the CAMERA shutter. Every press prints below.")
    try:
        await asyncio.sleep(args.seconds)
    finally:
        try:
            await client.stop_notify(CHAR_DATA_IN)
        except Exception:
            pass
        await client.disconnect()
    print("Done listening.")


async def cmd_control(args):
    """Turn the watch's music-remote keys into factory actions (prev/play/next)."""
    addr = await resolve(args.address)
    if not addr:
        return
    actions: asyncio.Queue = asyncio.Queue()
    last = {"arg": None, "t": 0.0}
    buf = bytearray()

    def on_notify(_c, data: bytearray):
        buf.extend(data)
        frames = list(decode_frames(bytes(buf)))
        if frames:
            buf.clear()
        for cmd, payload in frames:
            if cmd == 103 and payload:
                arg = payload[0]
                now = time.monotonic()
                if arg == last["arg"] and now - last["t"] < args.debounce:
                    last["t"] = now
                    continue
                last["arg"], last["t"] = arg, now
                actions.put_nowait((ACTION_MAP.get(arg, f"KEY_{arg}"), arg))

    client = BleakClient(addr, timeout=20.0)
    await client.connect()
    print(f"Connected: {client.is_connected}  (MTU {getattr(client, 'mtu_size', '?')})")
    await client.start_notify(CHAR_DATA_IN, on_notify)

    async def out(cmd, payload=b""):
        pkt = build_packet(cmd, payload)
        chunk = max(20, getattr(client, "mtu_size", 23) - 3)
        for i in range(0, len(pkt), chunk):
            await client.write_gatt_char(CHAR_DATA_OUT, pkt[i:i + chunk], response=False)
            await asyncio.sleep(0.02)

    state = {"quiet_until": 0.0}  # pause repriming briefly so a card isn't redrawn away

    async def prime():
        await out(68, bytes([0]) + b"Claude Factory")
        await out(68, bytes([1]) + b"agent-cli")
        await out(123, bytes([1]))

    await prime()

    async def reprime():
        # Re-send now-playing every few seconds so the music remote stays live
        # whenever the watch's Music app is opened, regardless of timing — but
        # hold off right after a notification so the card stays on screen.
        while True:
            await asyncio.sleep(3.0)
            if time.monotonic() < state["quiet_until"]:
                continue
            try:
                await prime()
            except Exception:
                pass

    print("Music primed (kept fresh). CONTROLLER LIVE. Open the watch's MUSIC app and press:")
    print("   |<<  prev = REFINE      >||  play/pause = ACCEPT      >>|  next = NEXT")
    print(f"Actions log: {args.log}")

    logf = open(args.log, "a")
    actions_map = agent_bridge.load_actions(args.actions) if args.dispatch else None
    if args.dispatch:
        print(f"agent-cli wiring ON (bin {agent_bridge.AGENT_CLI}, "
              f"target {'agent ' + args.agent if args.agent else 'focused agent'}).")

    async def worker():
        while True:
            action, arg = await actions.get()
            ts = time.strftime("%H:%M:%S")
            print(f"[{ts}] ACTION: {action}   (music key arg {arg})", flush=True)
            logf.write(json.dumps({"ts": time.time(), "action": action, "arg": arg}) + "\n")
            logf.flush()
            if args.dispatch:
                try:
                    ok, detail = await asyncio.to_thread(
                        agent_bridge.dispatch, action, args.agent, actions_map)
                    print(f"          agent-cli: {'OK  ' if ok else 'FAIL'} {detail}", flush=True)
                except Exception as e:
                    print(f"          agent-cli error: {e}", flush=True)
            if args.haptic:
                try:
                    await out(CMD_FIND_MY_WATCH)  # short buzz = "got it"
                except Exception:
                    pass

    async def outbox_watcher():
        # The controller owns the single BLE link, so other tools (voice.py) ask
        # it to show text on the watch by appending JSON lines to args.outbox.
        import os
        path = args.outbox
        seen = 0
        if os.path.exists(path):  # ignore the backlog; only show new lines
            seen = sum(1 for _ in open(path))
        while True:
            await asyncio.sleep(0.4)
            try:
                lines = open(path).read().splitlines()
            except OSError:
                continue
            if len(lines) < seen:  # file was truncated/rotated
                seen = 0
            for line in lines[seen:]:
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                title = str(msg.get("title", "Heard")).replace(":", ";")[:TITLE_MAX]
                body = str(msg.get("body", ""))[:BODY_MAX]
                mtype = NOTIFICATION_TYPES.get(str(msg.get("type", "other")).lower(), DEFAULT_MSG_TYPE)
                state["quiet_until"] = time.monotonic() + 8.0  # keep the card up
                await out(CMD_SEND_MESSAGE, bytes([mtype]) + (title + MSG_SEPARATOR + body).encode("utf-8"))
                print(f"          wrist <- {title!r}: {body[:40]!r}", flush=True)
            seen = len(lines)

    w = asyncio.create_task(worker())
    rp = asyncio.create_task(reprime())
    ob = asyncio.create_task(outbox_watcher())
    try:
        await asyncio.sleep(args.seconds)
    finally:
        w.cancel()
        rp.cancel()
        ob.cancel()
        logf.close()
        try:
            await client.stop_notify(CHAR_DATA_IN)
        except Exception:
            pass
        await client.disconnect()
    print("Controller stopped.")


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
    l = sub.add_parser("listen")
    l.add_argument("--address", default="AUTO")
    l.add_argument("--seconds", type=float, default=60.0)
    l.set_defaults(fn=cmd_listen)
    c = sub.add_parser("control")
    c.add_argument("--address", default="AUTO")
    c.add_argument("--seconds", type=float, default=180.0)
    c.add_argument("--debounce", type=float, default=0.5)
    c.add_argument("--log", default="actions.jsonl")
    c.add_argument("--haptic", action="store_true", default=True)
    c.add_argument("--no-haptic", dest="haptic", action="store_false")
    c.add_argument("--dispatch", action="store_true", default=True, help="dispatch actions to agent-cli")
    c.add_argument("--no-dispatch", dest="dispatch", action="store_false")
    c.add_argument("--agent", default=None, help="agent-cli target (pane id / name); default = focused agent")
    c.add_argument("--actions", default=None, help="JSON file overriding per-action prompt text")
    c.add_argument("--outbox", default="notify-queue.jsonl", help="JSONL file of {title,body} to show on the watch")
    c.set_defaults(fn=cmd_control)

    args = ap.parse_args()
    try:
        asyncio.run(args.fn(args))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
