# Proof story 01

The first end-to-end run of the approach: a coding agent follows the three first-draft skills, and `gauntlet-next gate` judges the result. It was run before the rest of the tool was built, to learn early whether the approach holds.

## Setup

- **Story:** a feature in a production Next.js and TypeScript application with about 12,000 Jest tests. The feature opens an existing offer automatically when a usage limit is reached, once per limit period, and never over work in progress.
- **Why this story:** an earlier, orchestrator-based toolkit had already run it, so its figures and the answers the product owner gave to its clarifying questions were on record. Those recorded answers stood in for the user during planning.
- **Where:** a local copy of the application at the story's base commit, with no remote and nothing newer than the base in its history. Nothing was pushed and no pull request was opened.
- **Host:** Claude Code. The main agent followed `gauntlet-run`. Each step ran in a fresh subagent on the model of its role: planning and review on the strongest model at high effort, coding on the balanced model at medium effort.
- **Gate:** the five checks of the first gate: `clean-tree`, `lint`, `types`, `test` (the tests related to the changed files, about 7,000) and `scenarios` (every scenario test fails on the base commit and passes now).

## What happened

| Step | Result | Time | Tokens |
|---|---|---|---|
| Plan | 15 scenarios, 5 tasks, 2 open questions | 6 min | 202k |
| Code | 5 commits, scenario tests first; 16 tests failed on assertions before any product change | 12 min | 132k |
| Gate | 4 checks passed; `scenarios` failed on a defect in the gate itself (see below) | 1.5 min | none |
| Review 1 + verify | 3 logic bugs and 1 hollow test found, all 4 confirmed | 6 min | 202k |
| Code, return 1 | 3 failing tests added first, then the fix | 3 min | 18k |
| Gate | all 5 checks passed | 1.5 min | none |
| Review 2 + verify | 1 race in the previous fix found and confirmed | 6 min | 208k |
| Code, return 2 | failing test added first, then the fix | 5 min | 18k |
| Gate | all 5 checks passed, after one run that failed on an unrelated flaky test | 3 min | none |
| Review 3 + verify | 1 stale-state bug found, confirmed, rated rare | 6 min | 191k |
| **Stop** | third return from review: the run stops and asks the user | | |

Totals: about 50 minutes of agent and gate time and about 970k tokens. The Coder used 167k tokens and 20 working minutes of its caps of 1,000,000 tokens and 60 minutes. The change is 13 files and about 1,060 added lines.

The earlier toolkit's recorded run of the same story used 416k tokens and about 6.8 hours of stage time, and stopped in its hardening stage on a tooling problem. The two token counts are not measured the same way, so compare them loosely.

## Verdict

The run did not meet the pass rule set for it: a green gate within the caps and a review that confirms zero bugs. It stopped at the cap with one confirmed bug open, rated rare.

What held:

- **The flow runs unsteered.** Three skills of 60 lines or fewer were enough for the agents to plan, write tests first, code, and react to failures.
- **The plan matched the owner's decisions.** It covered 7 of the 8 scenarios the owner had approved for the earlier run, and its recommended answer to both open questions matched what the owner had approved then.
- **The gate judged deterministically.** It proved that 13 scenarios fail on the base commit and pass now, in about 90 seconds.
- **Review found what the checks could not.** Lint, types and 7,000 passing tests were green on code with five real logic bugs. All five were reproduced by a second agent with a test. No finding was rejected.
- **The caps worked.** The run stopped at the third return and left the decision to the user.

What did not hold:

- **Review did not converge in three rounds** on a story with complex state. Each round found fewer and narrower bugs (3, then 1, then 1), but not zero.
- **Review is the main cost.** Three rounds of review and verification used about 600k of the 970k tokens.
- **The gate was flaky on a large suite.** Three of six runs failed on a different unrelated test each time, and each of those tests passes alone.

## What the run changed

Fixed in this change:

- **Throwaway trees moved out of the git directory.** Jest ignores every path under `.git`, so the base-commit run found no tests. Unit tests with a fake runner had passed; only the real project showed it.
- **The verifier leaves no file in the checkout.** Its proof test was picked up by the next gate run and failed against the fix.
- **The verifier rates each confirmed bug** as common, rare or contrived, so the user can decide at the cap.
- **At the cap the user gets three choices:** fix, ship without, or restart with a fresh Coder.

Still to build (updated as later changes land):

- **Re-run failed test files once, alone.** *(Implemented in PR `#8` / T-08.)* A file that passes alone is reported as flaky and does not fail the gate.
- **Generated, ignored files in throwaway trees.** *(Implemented via `linkPaths` in PR `#7` / `#8`.)* The type check needed a generated file (`next-env.d.ts`) that a fresh tree does not have.
- **A way to end review sooner.** *(Open.)* Candidates: return to the Coder only for bugs rated common, and list rare ones on the pull request for the human reviewer.
