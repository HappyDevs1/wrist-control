#!/usr/bin/env python3
"""
Voice -> agent-cli bridge. Speak "agent <prompt>" into Looped Whisper and the words
after the wake word are sent to a agent-cli agent as a prompt.

How it works (no changes to Looped Whisper — read-only):
  Looped Whisper appends every dictation to
  ~/Library/Application Support/Looped Whisper/history.json
  (array of {id, date, text}, newest first). This watches that file and, for each
  NEW dictation that starts with a wake word, dispatches the remainder to agent-cli
  via agent_bridge (agent send + Enter). Whisper still pastes the raw transcript
  at your cursor, so when routing hands-free keep the cursor out of the target
  session (a scratch note is fine).

  Voice carries the CONTENT (prompts, answers to a plan's open questions); the
  watch's music-remote buttons carry CONTROL (REFINE / ACCEPT / NEXT).

Run as a normal process (full PATH, reaches the agent-cli socket — no Bluetooth):
  .venv/bin/python voice.py --agent <pane_id>
  .venv/bin/python voice.py --wake agent --wake factory --no-submit
"""
import argparse
import json
import os
import time

import agent_bridge
import wristq

HISTORY = os.path.expanduser(
    "~/Library/Application Support/Looped Whisper/history.json")
SWIFT_EPOCH = 978307200.0  # 2001-01-01 UTC in Unix seconds


def load_entries(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        return []
    out = []
    for e in data:
        if not isinstance(e, dict) or "text" not in e:
            continue
        date = e.get("date")
        unix = (date + SWIFT_EPOCH) if isinstance(date, (int, float)) else 0.0
        out.append({"id": e.get("id", ""), "text": e["text"], "unix": unix})
    out.sort(key=lambda x: x["unix"], reverse=True)
    return out


def normalize(text):
    return text.strip().strip(".,!?;:").strip().lower()


def match_wake(text, wakes):
    """Return the prompt after a leading wake word (original case preserved), or
    None if no wake word leads. Whisper often inserts punctuation right after the
    wake word ("Agent, refactor…"), so any non-letter counts as the boundary."""
    raw = text.strip()
    low = raw.lower()
    for w in wakes:
        w = w.lower().strip()
        if not w:
            continue
        if low == w or normalize(raw) == w:
            return ""  # wake word alone, no prompt
        # Must be the wake word followed by a boundary (space/punctuation), not
        # the start of a longer word like "agentic".
        if low.startswith(w) and len(raw) > len(w) and not raw[len(w)].isalnum():
            return raw[len(w):].lstrip(" ,:.-\t").strip()
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default=None, help="agent-cli target (pane id/name); default = focused")
    ap.add_argument("--wake", action="append", default=None, help="wake word (repeatable); default: agent, factory")
    ap.add_argument("--submit", action="store_true", default=True, help="press Enter after sending")
    ap.add_argument("--no-submit", dest="submit", action="store_false")
    ap.add_argument("--poll", type=float, default=0.5, help="history poll interval (s)")
    ap.add_argument("--history", default=HISTORY)
    ap.add_argument("--wrist", action="store_true", default=True, help="show the transcript on the watch (via the controller's outbox)")
    ap.add_argument("--no-wrist", dest="wrist", action="store_false")
    ap.add_argument("--outbox", default=wristq.DEFAULT_OUTBOX, help="outbox file the running controller watches")
    args = ap.parse_args()
    wakes = args.wake or ["agent", "factory"]

    print(f"Voice->agent-cli bridge. wake words: {wakes}  target: "
          f"{'agent ' + args.agent if args.agent else 'focused agent'}  submit: {args.submit}")
    print(f"Watching: {args.history}")
    if not os.path.exists(args.history):
        print("(history.json not found yet — dictate once in Looped Whisper to create it.)")

    # Only act on dictations that arrive AFTER we start; ignore the backlog.
    seen = {e["id"] for e in load_entries(args.history)}
    start = time.time()
    last_mtime = os.path.getmtime(args.history) if os.path.exists(args.history) else 0

    while True:
        time.sleep(args.poll)
        try:
            mtime = os.path.getmtime(args.history)
        except OSError:
            continue
        if mtime == last_mtime:
            continue
        last_mtime = mtime
        for e in load_entries(args.history):
            if e["id"] in seen or e["unix"] < start - 2:
                continue
            seen.add(e["id"])
            prompt = match_wake(e["text"], wakes)
            if prompt is None:
                continue  # ordinary dictation, not for us
            ts = time.strftime("%H:%M:%S")
            if not prompt:
                print(f"[{ts}] wake word heard but no prompt after it — ignored.", flush=True)
                continue
            print(f"[{ts}] VOICE -> agent-cli: {prompt!r}", flush=True)
            if args.wrist:
                try:
                    wristq.enqueue("Heard", prompt, outbox=args.outbox)
                except Exception as e:
                    print(f"          (wrist enqueue failed: {e})", flush=True)
            ok, detail = agent_bridge.send_prompt(prompt, args.agent, submit=args.submit)
            print(f"          agent-cli: {'OK  ' if ok else 'FAIL'} {detail}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
