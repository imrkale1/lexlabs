---
name: qa-layer-test
description: How to write a test in this project. Use when adding or reviewing tests for the agents.
---

# Writing a test

1. Pick the layer: one agent, the handoff between agents, or the screen.
2. Use a plain code check when there is a clear right or wrong answer.
3. Check the steps the agent took, not only its final answer.
4. Run AI behaviour many times and report the pass rate, for example 19/20.
5. Add a bug on purpose and confirm the test catches it.
6. Use only made-up data.