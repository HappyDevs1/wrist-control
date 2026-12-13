---
status: draft
---
# Wrist Factory — next decisions

A short sample plan so `plan.py` has something to walk. It also happens to hold
the real open questions for this project — answer them by voice from the watch.

## Summary

The watch now does output (cards), control (buttons → agent-cli), voice (speak →
agent-cli), and transcript confirmation. The questions below decide the next slice.

## Open questions

- Should the watch buttons always target the focused agent-cli session, or should
  there be a wrist-side way to pick which session REFINE/ACCEPT/NEXT drive?
  Auto-focus is simplest but ambiguous when several sessions are open at once.
- Should voice answers be tagged with the open question they answer, or sent as
  plain prompts? Tagging gives the agent context but means plan.py has to
  intercept the voice stream instead of leaving it to voice.py.
- Is the music remote the right long-term input surface, given it needs the
  Music app open and primed? We could also map the camera shutter and
  reject-call keys as extra buttons for more actions.

## Next

- [ ] Decide the session-targeting model
- [ ] Decide voice-answer tagging
