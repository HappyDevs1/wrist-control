# Firmware feasibility recon — can we flash a custom UI onto the Volkano Chroma?

Goal: find out whether we can run our own code / a more flexible UI (scrollable
text, real buttons) on the watch, instead of being stuck with the stock
notification card (3 lines, no scroll, no reply). Non-destructive recon only —
nothing was written to the watch.

## Verdict: **No-go over Bluetooth.** Custom firmware is not reachable on this unit by any wireless path we have.

The idea is sound in principle (JieLi watches *can* be reflashed), but every
practical door is either shut on this unit or needs hardware + a Linux host +
acceptance of a real brick risk with no recovery. Details below.

## What the watch is

- JieLi SoC. Device-info strings: firmware `JLQFNKOM1.0`, software
  `MOY-9Z64-2.0.2`, manufacturer `MOYOUNG-V2`. These identify the firmware
  family, not the exact part number.
- It has **Bluetooth calling**, so it runs a full classic **BR/EDR** stack — it
  is a dual-mode BT-audio SoC (AC69xx-class, like the AC6958C6 a Quarkslab
  teardown found in a near-identical watch), **not** the BLE-only badge chip
  (AC707N/BR35) that the one public custom-firmware toolchain targets.

## What we proved (and what blocks the firmware route)

1. **The OTA auth is not a barrier.** JieLi's RcspAuth is a Bluetooth legacy-E1
   handshake run with a *fixed* key (`06775f…142b`) shipped inside JieLi's own
   Android OTA app. We reimplemented E1 and it passes JieLi's published test
   vector (`rcsp_probe.py` `_selftest`). So auth is effectively public.

2. **But the OTA channel is inert over BLE on this watch.** `rcsp_probe.py`
   connected, ran the handshake and issued the read-only `GetTargetInfo (0x03)`
   on the `ae00/ae01/ae02` GATT service — and got **zero replies**. This matches
   the OpenRCSP-SDK finding that JieLi keeps RCSP on **classic SPP (RFCOMM)**,
   not BLE. A watch with BT calling has the BR/EDR stack to do exactly that.
   - Consequence: to even *talk* to the OTA engine we'd need a **Linux host**
     (BlueZ `BTPROTO_RFCOMM`; macOS/CoreBluetooth can't open arbitrary SPP), with
     the watch BR/EDR-bonded. bleak on the Mac cannot reach it.

3. **Even with the channel open, flashing is the hard, unsolved part.**
   - OTA is **write-only** — "there is no way to retrieve the firmware from the
     device through OTA" (Quarkslab). So we can't dump-and-patch the stock
     firmware; we'd have to supply a *complete* image.
   - A valid image needs JieLi's **NDA-gated SDK for this exact chip**, plus a
     full **board port** (its specific display controller, touch, buttons, and
     the BT-calling audio path). The Electronic Cats badge SDK is a different,
     far simpler BLE-only chip and does not port.
   - The OpenRCSP-SDK — the most complete open RCSP implementation — **disables
     flashing by default** (`FLASHING_SUPPORTED = False`) and states the block
     CRC16 is unreproduced native code and **there is no recovery flow**.
   - Recovery from a bad flash is wired USB-ISP only (open the case, solder to
     pads) — a real brick risk. Quarkslab "almost bricked" their watch repeatedly.

## What *is* feasible (gets most of the goal without the firmware gamble)

The watch can't run our code, but we fully control the BLE link and have proven
output + input primitives. Combined, these give a real two-way loop:

- **Terse notification cards** (done) — push readable status to the wrist.
- **Watch buttons as input** (not yet built) — the watch *emits* BLE commands
  from its music-remote (play/pause/next/prev), camera shutter, and reject-call
  screens (`CMD_NOTIFY_PHONE_OPERATION`). We can catch those on `fee3` and map
  them to accept / refine / next-question. No firmware, zero risk.
- **Custom watchfaces** (not yet explored) — MoYoung supports pushing custom
  dial images. That is *custom pixels on the main screen*: we could render a
  compact status/dashboard dial and push it. Limited refresh cadence, but it is
  the closest thing to a custom UI without flashing.

## If we ever want to pursue real custom firmware

It becomes a multi-week hardware project, not a weekend one, gated on: a Linux
box, opening the case to read the exact chip marking + find USB test points, the
matching JieLi SDK, a board bring-up, and willingness to risk the watch. Out of
scope for now; revisit only if the no-risk paths above prove too limiting.

Tools used: `rcsp_probe.py` (this repo), OpenRCSP-SDK (protocol reference),
Quarkslab "A modern tale of blinkenlights" (11 Dec 2025).
