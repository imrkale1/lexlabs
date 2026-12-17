# LexLabs QA plan, v1

_This file is the source of truth. If the plan changes, start a `plan_v2.md`._
_(Designed PDF: `../balance-fin-doc-intelligence/docs/LexLabs-QA-Plan-of-Action.pdf`)_

## Goal
Show **how** to test a supply-chain platform made of many AI agents that learn over time.
We do this by building a small copy, using made-up data, and testing it fully.
**The testing is what we deliver. The agents are just what we test.**

## Why this is hard to test
1. **The AI gives different answers each time.** So we run tests many times and score the
   results, instead of expecting one exact answer.
2. **Problems hide where one agent hands over to the next.** So we test the teamwork, not just
   each agent.
3. **The agents learn, so they keep changing.** So we try each change safely beside the live
   version before using it.
4. **The backend changes faster than the screen.** So a machine checks that the two still agree.

## What we are testing
`Signal -> Severity -> Decision -> Remediation`

- An **orchestrator** runs the four agents and makes a new plan when things change (v1 to v4).
- A **human approves** everything before it goes out.
- **Main test story:** a container of sesame is stuck in Singapore for about 26 days after a
  ship swap.
- **Golden rule:** normal code does anything exact (money, math, dates). The AI only reasons.

## Words we use
These match the designed PDF.

| Word | Plain meaning |
|---|---|
| **Days of cover** | How many days the stock will last |
| **Rebook** | Move the container to another sailing |
| **Stock-move** | Bring spare stock from another site |
| **Air-bridge** | Fly in enough goods to cover the shortage |
| **Forwarder** | The company that arranges the freight |
| **Drafts queue** | Messages and bookings waiting for a person to approve them |
| **Decision ledger** | The decision log: it can be added to but never changed |
| **Capability registry** | The list of backend features, built from the code |
| **Detect, Impact, Resolve, Closed** | The four stages on the screen |

## The test layers
| Layer | What it proves | How we test it |
|---|---|---|
| **L1 Each agent** | Each agent does its one job | Check the steps it took, exact checks, repeated runs |
| **L2 Teamwork** | Handovers, order and stopping all work | Tests on what each agent passes to the next |
| **L3 Screen** | The screen matches the backend and explains itself | Data format checks and full click-through tests |
| **L4 Learning** | Feedback is saved and used safely | Record human changes, test new versions beside the old one, measure the cost of worse choices |
| **C1 Screen/backend drift** | The two never disagree silently | A list of features, checked on every merge |
| **C2 Surprises** | It makes a good new plan when things go wrong | Cause problems on purpose |
| **Foundation** | Results are repeatable and honest | Made-up data, recorded AI answers, fixed random seeds, statistics |

C1 and C2 apply across all the other layers.

## How we score AI answers
- **Look at the steps, not only the final answer.** A right answer reached the wrong way is
  still a problem.
- **Use exact checks first.** Use an AI judge only when we must, and check that it agrees with
  human reviewers (measured with Cohen's kappa, κ).
- **Run each test several times.** `pass^k` means it passed all `k` runs in a row.
- **Watch how steady a test is.** Passing 85-95% of runs is acceptable. Passing 40-60% means
  redesign it.

## Keeping the screen and backend in step
- Build the list of backend features **from the code**, with version numbers.
- The screen states what it needs from the backend. **If they don't match, the merge is blocked.**
- Count the backend features the screen doesn't use yet. That count is our backlog.

## Learning
- Save every decision in a **decision log** that can be added to but never changed. It is used
  for both audits and training.
- Learn **offline** by default. Learn live, with care (bandit / Thompson sampling), only where
  it is worth it.
- Run a new version **beside the old one** first. Switch only if it does better.
- Always save **why** a human changed something. Without the reason, the system can learn the
  wrong lesson and get worse over time.

## Problems we cause on purpose
- Ship swap
- Port change
- Long customs hold
- Missing or conflicting signals
- **Supplier email with hidden instructions for the AI**
- **Someone approves an old plan just as a new one arrives**

Each time, the system must produce a valid new plan. We also run practice days with the people
who approve plans.

## Known gaps and how we test them
| Gap | What we need | How we test it |
|---|---|---|
| **1. Duplicates** | No duplicate bookings or sends | Double-click Approve, retry after a timeout, and restart halfway. Each action has its own ID, and exactly one booking or message must exist at the end. |
| **2. Old plans** | The screen never shows or approves an old plan version | Create v3 while v2 is open. The screen must move to v3, and the **backend** must reject an approval for v2 even if the screen is slow. |
| **3. Flip-flopping** | The plan doesn't keep switching between options | Send small, repeated changes, such as an arrival time moving by an hour. The plan must stay the same unless the gain is above a set amount. Count the switches. |
| **4. Time and cost** | Time and AI token cost stay within a limit | Record both for every run. Fail the test if a run goes over. Force an endless re-plan and check that it stops and asks a human. |
| **5. Approve and Edit** | Both work, and edits are saved with the reason | Approve, edit, and edit without a reason (must be refused). Check that what goes out matches the edit, and that the log has the old value, new value, person, time and reason. |
| **6. Sources** | Clicking a number shows the correct source | Click every number in the main test story. The source must exist, hold the same value, and belong to the plan version on screen. |
| **7. Screen states** | Loading, empty and error screens work, and the layout holds | Force slow, empty and failed replies. An error must never look like "no problems". Compare screenshots on small and large screens, with long names and big numbers. |
| **8. Permissions** | Only the right people can approve each thing | Test every role against every action, calling the backend directly too. Hiding a button is not enough. Log every refusal. |
| **9. Getting worse after release** | We notice when an agent gets worse | Run the same fixed tests on a schedule and after every model or prompt change. Track how often humans edit or reject plans. Alert on a drop, and keep the last good version ready to restore. |

**Pass mark:** gaps 1, 2, 5, 6 and 8 are exact, so they must pass 100% and they block a merge.
**Still to decide:** the limits for gaps 3, 4 and 9 (set them after the first measured runs), and
the list of roles for gap 8 (see the questions for Nitin).

## Phases
- **P0 (days 1-3):** Set up the simulator, the test tools and the feature list.
- **P1 (weeks 1-2):** Build one full path from start to finish, with L1 to L3 tests.
  _Done when:_ the tests catch a bug we planted.
- **P2 (weeks 3-4):** Add learning (L4) and surprises (C2).
  _Done when:_ it makes a good new plan after a port change.
- **P3 (week 5 onward):** Grow it, add the screen/backend check (C1), practice days and a
  scorecard.

## Pass marks
We set these for each type of agent, based on a measured starting point.

| What | Pass mark |
|---|---|
| Exact checks | **100%** |
| Picks the right tool | at least 95% |
| Finishes the task (`pass^k`) | at least 90% |
| Steadiness over repeated runs | 85-95% |
| AI judge agrees with humans (κ) | about 0.6 or more |

Agents whose mistakes cost more get higher marks. A **gate** blocks the merge. An **alert** only
warns.

## Growing to 150 agents
- Test by **type of agent** (about 8 sets of tests), not one set per agent.
- Test the **riskiest** agents the most.
- Create test cases automatically from **rules that must always be true**.
- **Record AI answers and replay them**, so repeat tests are cheap.
- Screen/backend checks come from the code, so they grow at no extra cost.

## Questions for Nitin
- What types of agent are there?
- Which kind of problem should we start with?
- What technology is already in use?
- How do Approve and Edit work today, and **who is allowed to approve what**?
- Is there any anonymised data?
- Where should learning be fast, and where should it be slow?
