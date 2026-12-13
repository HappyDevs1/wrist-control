#!/usr/bin/env python3
"""
Plan-reading flow: walk a plan's open questions on your wrist, answer by voice.

A plan is a markdown file (the Looped `plans/` convention): YAML frontmatter with
`status:`, a `# Title`, and a `## Open questions` section of `-` bullets (each
bullet, possibly multi-line, is one question). This reads that file and drives:

  • a title card, then each open question as a wrist card, advanced with the
    watch's NEXT button (▶▶);
  • ACCEPT (▶⏸) and REFINE (◀◀) buttons -> a prompt to the agent-cli agent working
    the plan.

It consumes the button events the controller logs to actions.jsonl and shows
cards via the controller's outbox (so it needs `volkano.py control --no-dispatch`
running to own BLE). Voice answers go straight to agent-cli via voice.py — speak
"agent <answer>" while reading a question; the agent already has the plan in
context, so a natural answer lands.

  .venv/bin/python plan.py plans/my-plan.md --agent <pane_id>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time

import agent_bridge
import wristq


def parse_plan(text: str) -> dict:
    status, body = None, text
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if m:
        sm = re.search(r"status:\s*(\S+)", m.group(1))
        status = sm.group(1) if sm else None
        body = text[m.end():]
    tm = re.search(r"^#\s+(.+)$", body, re.M)
    title = tm.group(1).strip() if tm else "Plan"
    questions: list[str] = []
    qm = re.search(r"^##\s+Open questions\s*$", body, re.M | re.I)
    if qm:
        sec = body[qm.end():]
        nxt = re.search(r"^##\s+", sec, re.M)
        if nxt:
            sec = sec[:nxt.start()]
        for block in re.split(r"\n(?=\s*[-*]\s)", sec.strip()):
            block = block.strip()
            if block[:1] in "-*":
                q = re.sub(r"\s+", " ", block[1:].strip())
                if q:
                    questions.append(q)
    return {"title": title, "status": status, "questions": questions}


def short(q: str, n: int = 90) -> str:
    """First sentence (or a truncation) for the tiny wrist card."""
    s = re.split(r"(?<=[.?!])\s", q, 1)[0]
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


class PlanWalk:
    def __init__(self, plan, outbox, agent, accept_text, refine_text):
        self.title = plan["title"]
        self.questions = plan["questions"]
        self.outbox = outbox
        self.agent = agent
        self.accept_text = accept_text
        self.refine_text = refine_text
        self.idx = -1  # before the first question

    def card(self, title, body):
        wristq.enqueue(title, body, outbox=self.outbox)
        print(f"  wrist <- {title!r}: {short(body, 50)!r}", flush=True)

    def start(self):
        n = len(self.questions)
        self.card(f"Plan: {self.title}"[:32],
                  f"{n} open question{'s' if n != 1 else ''}. Press NEXT (>>) to read."
                  if n else "No open questions. ACCEPT to proceed.")

    def on_action(self, action):
        if action == "NEXT":
            if not self.questions:
                self.card("Plan", "No open questions.")
                return
            self.idx = (self.idx + 1) % len(self.questions)
            self.card(f"Q{self.idx + 1}/{len(self.questions)}", short(self.questions[self.idx]))
        elif action == "ACCEPT":
            ok, detail = agent_bridge.send_prompt(self.accept_text, self.agent)
            self.card("Accepted ✓", "Plan accepted — agent proceeding.")
            print(f"  agent-cli accept: {'OK' if ok else 'FAIL'} {detail}", flush=True)
        elif action == "REFINE":
            ok, detail = agent_bridge.send_prompt(self.refine_text, self.agent)
            self.card("Refining…", "Asked the agent to refine the plan.")
            print(f"  agent-cli refine: {'OK' if ok else 'FAIL'} {detail}", flush=True)


def tail_actions(path, walk, poll):
    seen = 0
    if os.path.exists(path):
        seen = sum(1 for _ in open(path))
    while True:
        time.sleep(poll)
        try:
            lines = open(path).read().splitlines()
        except OSError:
            continue
        if len(lines) < seen:
            seen = 0
        for line in lines[seen:]:
            try:
                action = json.loads(line).get("action")
            except Exception:
                continue
            if action:
                ts = time.strftime("%H:%M:%S")
                print(f"[{ts}] button {action}", flush=True)
                walk.on_action(action)
        seen = len(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan", help="path to the plan markdown file")
    ap.add_argument("--agent", default=None, help="agent-cli target for ACCEPT/REFINE")
    ap.add_argument("--actions", default="actions.jsonl", help="button-event log the controller writes")
    ap.add_argument("--outbox", default=wristq.DEFAULT_OUTBOX)
    ap.add_argument("--accept-text", default=agent_bridge.DEFAULT_ACTIONS["ACCEPT"])
    ap.add_argument("--refine-text", default=agent_bridge.DEFAULT_ACTIONS["REFINE"])
    ap.add_argument("--poll", type=float, default=0.4)
    args = ap.parse_args()

    plan = parse_plan(open(args.plan).read())
    print(f"Plan: {plan['title']!r}  status={plan['status']}  "
          f"open questions={len(plan['questions'])}")
    for i, q in enumerate(plan["questions"], 1):
        print(f"  Q{i}: {short(q, 80)}")

    walk = PlanWalk(plan, args.outbox, args.agent, args.accept_text, args.refine_text)
    walk.start()
    print("Walking the plan. On the watch: NEXT (>>) = next question, "
          "play/pause = ACCEPT, prev (<<) = REFINE. Answer questions by voice.")
    tail_actions(args.actions, walk, args.poll)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
