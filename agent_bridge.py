#!/usr/bin/env python3
"""
Bridge watch-button actions to an agent-workspace CLI.

The watch's music-remote keys become factory actions (REFINE / ACCEPT / NEXT) in
volkano.py. This module turns each action into a command against a live agent in
a terminal-workspace CLI (a tool that manages terminal panes of AI coding
agents): write the prompt text with `agent send`, then submit with
`pane send-keys <pane> Enter` (Claude Code needs the Enter to send).

Target resolution: an explicit agent (pane id / terminal id / name) if given,
else the focused agent, else the first working/idle one. `agent list` returns
JSON so we can see focus + status.

Set $AGENT_CLI to your CLI's binary (name or absolute path). An absolute path
helps because the macOS .app launcher runs with a minimal PATH.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

AGENT_CLI = (os.environ.get("AGENT_CLI")
             or shutil.which("agent-cli")
             or "agent-cli")

# Default prompts per action. Override at runtime with a JSON file (--actions).
DEFAULT_ACTIONS = {
    "ACCEPT": "Yes, that plan looks good — go ahead and implement it.",
    "REFINE": "Please refine the plan: tighten the scope, surface the risks and "
              "the open questions, then show it again before writing any code.",
    "NEXT": "Continue to the next step.",
    "STOP": "",  # handled specially: sends Escape, not text
}


def load_actions(path: str | None) -> dict:
    actions = dict(DEFAULT_ACTIONS)
    if path and os.path.exists(path):
        try:
            actions.update(json.load(open(path)))
        except Exception as e:
            print(f"(agent CLI: could not read actions file {path}: {e})")
    return actions


def _run(args, timeout=10):
    try:
        return subprocess.run([AGENT_CLI, *args], capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return subprocess.CompletedProcess(args, 1, "", str(e))


def list_agents() -> list:
    r = _run(["agent", "list"])
    try:
        return json.loads(r.stdout).get("result", {}).get("agents", [])
    except Exception:
        return []


def resolve_target(agent: str | None) -> str | None:
    """Return a pane_id to drive. Explicit agent wins; else focused; else first working/idle."""
    agents = list_agents()
    if agent:
        for a in agents:
            if agent in (a.get("pane_id"), a.get("terminal_id"), a.get("agent")):
                return a.get("pane_id")
        return agent  # let the CLI try to resolve it (name/label/pane id)
    for a in agents:
        if a.get("focused"):
            return a.get("pane_id")
    for want in ("working", "blocked", "idle"):
        for a in agents:
            if a.get("agent_status") == want:
                return a.get("pane_id")
    return agents[0].get("pane_id") if agents else None


def send_prompt(text: str, agent: str | None = None, submit: bool = True) -> tuple[bool, str]:
    """Send arbitrary prompt text to an agent; optionally press Enter to submit."""
    text = text.strip()
    if not text:
        return False, "empty prompt"
    target = resolve_target(agent)
    if not target:
        return False, "no agent available"
    r1 = _run(["agent", "send", target, text])
    ok = r1.returncode == 0
    if submit:
        r2 = _run(["pane", "send-keys", target, "Enter"])
        ok = ok and r2.returncode == 0
    return ok, f"{target} <- {text[:50]!r}{'…' if len(text) > 50 else ''}"


def dispatch(action: str, agent: str | None = None, actions: dict | None = None) -> tuple[bool, str]:
    actions = actions or DEFAULT_ACTIONS
    target = resolve_target(agent)
    if not target:
        return False, "no agent available"
    if action == "STOP":
        _run(["pane", "send-keys", target, "Escape"])
        return True, f"{target} <- Esc"
    text = actions.get(action)
    if not text:
        return False, f"no prompt mapped for {action}"
    r1 = _run(["agent", "send", target, text])
    r2 = _run(["pane", "send-keys", target, "Enter"])
    ok = r1.returncode == 0 and r2.returncode == 0
    detail = f"{target} <- {action!r}"
    if not ok:
        detail += f" (send rc={r1.returncode} {r1.stderr.strip()[:60]}; enter rc={r2.returncode})"
    return ok, detail


if __name__ == "__main__":
    import sys
    act = sys.argv[1] if len(sys.argv) > 1 else "ACCEPT"
    tgt = sys.argv[2] if len(sys.argv) > 2 else None
    print(f"agent CLI bin: {AGENT_CLI}")
    print("agents:", [(a.get("pane_id"), a.get("agent_status"), a.get("focused")) for a in list_agents()])
    print("dispatch:", dispatch(act, tgt))
