# Handoff: state on 2026-12-17

For the next Claude session. Read `claude.md` first (rules, words, commands), then this file, then
`plan_v1.md` (the full plan). This file holds what those two don't: decisions, results and traps.

## Goal
The user is proving a QA method on a small supply-chain agent system. The testing is what gets
delivered; the system exists to be tested. Explain things in simple language.

## State
- Built: backend, four agents, orchestrator, approvals, screen, tests for L1 to L3.
- Git: the first commit is on `main`, pushed to the private GitHub repo `imrkale1/lexlabs`.
  Commit or push again only when the user asks.
- Last full test run (2026-12-16): 756 passed, offline, without the OpenAI key.
- `python -m lexlabs.capabilities`: 8 live, 8 wired, 0 breaking.

## Real AI results (saved in `tests/recordings/`)
- Agents: 860 of 860 runs correct. Signal 10 cases, severity 12, decision 12, remediation 9, 20 runs each.
- Full stories through the orchestrator: 40 of 40 (sesame, sesame all approved, noisy, critical all
  approved, 10 runs each).
- An earlier round, before the wording change, had 799 of 800 for agents: remediation once wrote no
  messages. The orchestrator now stops with `bad_drafts` if that happens.

## Decisions the user made
- OpenAI, not Claude, for the agents. The model is set in `rules.toml`.
- Real AI from the start, with replies recorded and replayed in tests.
- Severity uses delay plus stock; the more serious one wins.
- Bookings had to be fixed before anything else: a new booking is refused until the old one is
  cancelled, and the cancel fee counts in the cost.
- Every agent and the orchestrator must be tested thoroughly.
- Wording follows the user's PDF, "LexLabs-QA-Plan-of-Action.pdf". It is not in this folder; ask for it
  if needed. The word list is in `plan_v1.md`.

## Traps
- OpenAI spend is $7.49 of the $10 limit, counted in `runs/spend.json` (not in git). Recording
  everything again costs about $3, so it would pass the limit. Ask before changing prompts or cases.
- Recordings are tied to the exact request. Changing a prompt, tool or case makes replay stop with
  "no saved reply". So can typing a new stock number on the screen.
- The screen tests use stand-in agents, not the real AI.
- "Acting as" on the screen is not a real sign-in. The screen's database resets at each start.
- Six planted bugs are switched on by `LEXLABS_BUG` in `tests/conftest.py`. Each must make a test fail.
- Screen fields must be listed in `lexlabs/screen/contract.json`.

## Next, if the user agrees
1. Port diversion with the customs-broker finder (C2 in the plan).
2. Learning (L4).

## Check you are ready
Run `.venv/bin/pytest -q` and `.venv/bin/python -m lexlabs.capabilities`, compare with the numbers
above, then tell the user where things stand before changing anything.
