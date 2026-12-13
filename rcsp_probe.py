#!/usr/bin/env python3
"""
JieLi RCSP recon probe for the Volkano Chroma — READ-ONLY, no firmware writes.

Background: the watch is a JieLi SoC and exposes the JieLi OTA/RCSP GATT service
(ae00: write ae01, notify ae02). JieLi's OTA is gated by a mutual-auth handshake
(RcspAuth) that is a Bluetooth legacy-pairing E1 function run with a *fixed* key
baked into JieLi's official Android OTA app — so it is not really a secret. This
script runs that handshake and then issues GetTargetInfo (0x03), a read-only
query that returns the chip's projectCode, firmware version and feature map.

It NEVER sends a firmware image or any write/erase command. Worst case the watch
ignores us (some JieLi devices keep RCSP on classic SPP and leave the BLE channel
inert), in which case we learn exactly that. No brick risk.

Frame format (verified, JonyBepary/OpenRCSP-SDK PROTOCOL.md):
    FE DC BA | FLAGS | OPCODE | LEN(BE16, body only) | BODY... | EF
GetTargetInfo reply BODY is LTV: [len u8][type u8][data...], len counts the type.

Run inside BLEScan.app (macOS Bluetooth entitlement):
    open ./BLEScan.app --args rcsp_probe.py
"""
import asyncio
import sys

from bleak import BleakClient, BleakScanner

SERVICE = "0000ae00-0000-1000-8000-00805f9b34fb"
CHAR_WRITE = "0000ae01-0000-1000-8000-00805f9b34fb"   # host -> device
CHAR_NOTIFY = "0000ae02-0000-1000-8000-00805f9b34fb"  # device -> host
WATCH_NAME = "chroma"

MAGIC = bytes([0xFE, 0xDC, 0xBA])
END_FLAG = 0xEF
CMD_GET_TARGET_INFO = 0x03
CMD_GET_TARGET_FEATURE_MAP = 0x02

RESET_AUTH = bytes.fromhex("fedcbac00600020001ef")
PASS = b"\x02pass"

# LTV types returned by GetTargetInfo (OpenRCSP-SDK protocol.py).
LTV_NAMES = {
    0: "protocol_version", 1: "system_info", 2: "edr_addr", 3: "platform",
    4: "function_info", 5: "firmware_info", 6: "sdk_type", 7: "uboot_version",
    8: "double_backup", 9: "mandatory_upgrade", 10: "vid_pid", 11: "auth_key",
    12: "PROJECT_CODE", 13: "protocol_mtu", 14: "allow_connect", 16: "name",
    17: "ble_info", 18: "peripherals", 19: "dev_support_func", 31: "custom_ver",
}
# projectCode fragment -> JieLi chip family (OpenRCSP-SDK reference.py)
CHIP_FAMILIES = {
    "ac692": "AC692x soundbox", "ac693": "AC693x TWS", "ac695": "AC695x sound card",
    "ac696": "AC696x soundbox", "ac697": "AC697x TWS", "ac701": "AC701x WATCH (BR28)",
    "ac707": "AC707N WATCH (BR35)",
}

# --- Bluetooth E1 (SAFER+) with JieLi's fixed OTA key ----------------------
# Vendored from JonyBepary/OpenRCSP-SDK openrcsp_sdk/jieli_auth.py (MIT), which
# itself vendors atgabara/jlab-movie-mode-keeper (MIT). Reproduces the published
# JieLi test vectors. The key below is JieLi's own, shipped in libjl_ota_auth.so.
AUTH_KEY = bytes.fromhex("06775f87918dd423005df1d8cf0c142b")
AUTH_ADDR = bytes.fromhex("112233332211")
_EXP45 = [pow(45, i, 257) % 256 for i in range(256)]
_POS = {v: i for i, v in enumerate(_EXP45)}
_MIX_POS = {0, 3, 4, 7, 8, 11, 12, 15}
_PERM = (8, 11, 12, 15, 2, 1, 6, 5, 10, 9, 14, 13, 0, 7, 4, 3)
def _add1(a, b): return bytearray((a[i] ^ b[i]) if i in _MIX_POS else ((a[i] + b[i]) & 0xFF) for i in range(16))
def _add2(a, b): return bytearray(((a[i] + b[i]) & 0xFF) if i in _MIX_POS else (a[i] ^ b[i]) for i in range(16))
def _nonlinear(a): return bytearray(_EXP45[a[i]] if i in _MIX_POS else _POS[a[i]] for i in range(16))
def _pht(a):
    out = bytearray(16)
    for i in range(0, 16, 2):
        x, y = a[i], a[i + 1]
        out[i] = (2 * x + y) & 0xFF
        out[i + 1] = (x + y) & 0xFF
    return out
def _perm(a): return bytearray(a[i] for i in _PERM)
def _biases():
    b = [None] * 18
    for n in range(2, 18):
        b[n] = bytearray(pow(45, pow(45, 17 * n + i + 1, 257), 257) % 256 for i in range(16))
    return b
def _rol3(x): return ((x << 3) & 0xFF) | (x >> 5)
def _select(n, k17):
    r = k17[n - 1:] + k17[:n - 1]
    return bytearray(r[:16])
def _add_bytes(a, b): return bytearray((x + y) & 0xFF for x, y in zip(a, b))
def _xor_bytes(a, b): return bytearray(x ^ y for x, y in zip(a, b))
def _key_schedule(key):
    keys = [None] * 18
    biases = _biases()
    parity = 0
    for x in key:
        parity ^= x
    state = bytearray(key) + bytearray([parity])
    keys[1] = _select(1, state)
    for n in range(2, 18):
        state = bytearray(_rol3(x) for x in state)
        keys[n] = _add_bytes(_select(n, state), biases[n])
    return keys
def _key_tilde(k):
    return bytearray([
        (k[0] + 233) & 0xFF, k[1] ^ 229, (k[2] + 223) & 0xFF, k[3] ^ 193,
        (k[4] + 179) & 0xFF, k[5] ^ 167, (k[6] + 149) & 0xFF, k[7] ^ 131,
        k[8] ^ 233, (k[9] + 229) & 0xFF, k[10] ^ 223, (k[11] + 193) & 0xFF,
        k[12] ^ 179, (k[13] + 167) & 0xFF, k[14] ^ 149, (k[15] + 131) & 0xFF])
def _rounds(keys, inp, prime):
    first = bytearray(inp)
    state = bytearray(inp)
    round9 = None
    for r in range(1, 9):
        if prime and r == 3:
            state = _add1(state, first)
        state = _add1(state, keys[2 * r - 1])
        state = _nonlinear(state)
        state = _add2(state, keys[2 * r])
        for stage in range(4):
            state = _pht(state)
            if stage != 3:
                state = _perm(state)
        if r == 8:
            round9 = bytearray(state)
    return _add1(round9, keys[17])
def jieli_auth(challenge: bytes) -> bytes:
    k = bytearray(AUTH_KEY)
    rand = bytearray(challenge)
    keys = _key_schedule(k)
    a = _rounds(keys, rand, False)
    pre = _xor_bytes(a, rand)
    addr16 = bytearray(AUTH_ADDR[i % 6] for i in range(16))
    out = _rounds(_key_schedule(_key_tilde(k)), _add_bytes(addr16, pre), True)
    return bytes(out)
def _selftest():
    assert jieli_auth(bytes.fromhex("abb2cdc69bb454110e827441213ddc87")) == \
        bytes.fromhex("61721f97c869523ccce093d7f849ca02"), "E1 self-test failed"
# --------------------------------------------------------------------------


def build_frame(opcode: int, body: bytes = b"", flags: int = 0xC0) -> bytes:
    return MAGIC + bytes([flags, opcode & 0xFF]) + len(body).to_bytes(2, "big") + body + bytes([END_FLAG])


def parse_frames(buf: bytes):
    """Yield (opcode, body) for each complete FE DC BA .. EF frame in buf."""
    i = 0
    while True:
        j = buf.find(MAGIC, i)
        if j < 0 or j + 8 > len(buf):
            break
        length = int.from_bytes(buf[j + 5:j + 7], "big")
        end = j + 7 + length
        if end >= len(buf) or buf[end] != END_FLAG:
            i = j + 1
            continue
        yield buf[j + 4], buf[j + 7:end]
        i = end + 1


def parse_ltv(body: bytes):
    out, i = [], 0
    while i + 2 <= len(body):
        length = body[i]
        if length < 1 or i + 1 + length > len(body):
            break
        out.append((body[i + 1], bytes(body[i + 2:i + 1 + length])))
        i += 1 + length
    return out


async def find_watch(seconds=8.0):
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


class Probe:
    def __init__(self, client):
        self.client = client
        self.q: asyncio.Queue = asyncio.Queue()

    def _on_notify(self, _c, data: bytearray):
        print(f"  <- {bytes(data).hex()}")
        self.q.put_nowait(bytes(data))

    async def write(self, data: bytes, label=""):
        if label:
            print(f"  -> {label}: {data.hex()}")
        else:
            print(f"  -> {data.hex()}")
        await self.client.write_gatt_char(CHAR_WRITE, data, response=False)

    async def wait(self, timeout=4.0):
        try:
            return await asyncio.wait_for(self.q.get(), timeout)
        except asyncio.TimeoutError:
            return None

    async def authenticate(self) -> bool:
        print("\n[auth] running RcspAuth E1 handshake ...")
        await self.write(RESET_AUTH, "auth-reset")
        host_chal = bytes(range(16))  # fixed, fine — static-key scheme
        await self.write(b"\x00" + host_chal, "host-challenge")
        r = await self.wait()
        if r is None:
            print("[auth] no reply to challenge — BLE RCSP channel looks INERT "
                  "(device likely keeps RCSP on classic SPP, like JieLi earbuds).")
            return False
        if r[:1] == b"\x01" and len(r) >= 17:
            ours = jieli_auth(host_chal)
            match = r[1:17] == ours
            print(f"[auth] device E1 response {'MATCHES' if match else 'differs from'} "
                  f"our key (theirs={r[1:17].hex()}, ours={ours.hex()})")
        await self.write(PASS, "pass")
        dev = await self.wait()
        if dev and dev[:1] == b"\x00" and len(dev) >= 17:
            await self.write(b"\x01" + jieli_auth(dev[1:17]), "our-response")
            final = await self.wait()
            ok = bool(final and final[:1] == b"\x02")
            print(f"[auth] {'UNLOCKED' if ok else 'handshake not completed'}")
            return ok
        print("[auth] device did not issue its own challenge; proceeding to query anyway")
        return True

    async def get_target_info(self):
        print("\n[query] GetTargetInfo (0x03) ...")
        await self.write(build_frame(CMD_GET_TARGET_INFO, b"\xFF\xFF\xFF\xFF\x00"), "GetTargetInfo")
        buf = b""
        for _ in range(6):
            r = await self.wait()
            if r is None:
                break
            buf += r
            if END_FLAG in r:
                break
        for opcode, body in parse_frames(buf):
            if opcode == CMD_GET_TARGET_INFO:
                return parse_ltv(body)
        if buf:
            print(f"[query] got {len(buf)} bytes but no parseable TargetInfo frame")
        return None


def report(ltv):
    print("\n================ TARGET INFO ================")
    chip = None
    for t, data in ltv:
        name = LTV_NAMES.get(t, f"type_{t}")
        ascii_ = data.decode("ascii", "replace")
        printable = "".join(c if 32 <= ord(c) < 127 else "." for c in ascii_)
        print(f"  [{t:2}] {name:16} {data.hex():<32} {printable!r}")
        if t == 12:
            chip = printable.lower()
    print("---------------------------------------------")
    if chip:
        fam = next((v for frag, v in CHIP_FAMILIES.items() if frag in chip), "UNKNOWN family")
        print(f"  CHIP: projectCode {chip!r}  ->  {fam}")
    print("=============================================")


async def main():
    _selftest()
    addr = await find_watch()
    if not addr:
        return
    print(f"Connecting to {addr} ...")
    client = BleakClient(addr, timeout=20.0)
    await client.connect()
    print(f"Connected: {client.is_connected}  (MTU {getattr(client, 'mtu_size', '?')})")
    p = Probe(client)
    try:
        svcs = client.services
        if not svcs.get_service(SERVICE):
            print("ae00 OTA service not present on this connection.")
            return
        await client.start_notify(CHAR_NOTIFY, p._on_notify)
        await p.authenticate()
        ltv = await p.get_target_info()
        if ltv:
            report(ltv)
        else:
            print("\nNo TargetInfo returned. The OTA/RCSP channel did not answer over "
                  "BLE. That is itself a finding: flashing this unit over BLE would need "
                  "the classic-SPP RCSP path or a wired UBOOT/USB route.")
    finally:
        try:
            await client.stop_notify(CHAR_NOTIFY)
        except Exception:
            pass
        await client.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(130)
