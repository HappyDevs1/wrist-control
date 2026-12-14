#!/usr/bin/env python3
"""
Tiny helper to show text on the watch without owning the BLE link.

The single BLE connection to the watch is held by `volkano.py control`. Any other
tool (voice.py, an agent-cli hook, a cron job) asks it to display a card by appending
one JSON line here; the controller's outbox watcher sends it over its link.

    import wristq
    wristq.enqueue("Heard", "refactor the auth module")

CLI:  python wristq.py "Title" "Body text"
"""
from __future__ import annotations

import json
import sys
import time

DEFAULT_OUTBOX = "notify-queue.jsonl"


def enqueue(title: str, body: str = "", type: str = "other", outbox: str = DEFAULT_OUTBOX) -> None:
    with open(outbox, "a") as f:
        f.write(json.dumps({"ts": time.time(), "title": title, "body": body, "type": type}) + "\n")


if __name__ == "__main__":
    t = sys.argv[1] if len(sys.argv) > 1 else "Heard"
    b = sys.argv[2] if len(sys.argv) > 2 else ""
    enqueue(t, b)
    print(f"queued for watch: {t!r}: {b!r}")
