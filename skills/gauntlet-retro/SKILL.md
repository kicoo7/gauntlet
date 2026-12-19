---
name: gauntlet-retro
description: Tag a confirmed review bug with the lint rule that would have caught it, and close a review by asking the user which lint-rule candidates of the retro to adopt. Preloaded for the Code Reviewer, and the close-out step of gauntlet-run.
---

# Turn review bugs into lint rules

A bug a linter could have caught should be caught by the linter the next time. The Code Reviewer names the rule, Metric 11 of the retro ranks the rules that keep coming back, and only the user decides which one to adopt.

## Tag a finding

The Code Reviewer follows this section. The ratchet tag is `<tool>:<rule>`, in one of three forms:

- `ruff:<code>`: 1 to 6 capital letters, then 3 or 4 digits, as in `ratchet: ruff:E722`.
- `oxlint:<plugin>/<rule>`: two lower-case kebab names, as the key stands in `.oxlintrc.json`, as in `ratchet: oxlint:eslint/no-console`.
- `ast-grep:gauntlet-<slug>`: the id of the rule that would ban the pattern, `gauntlet-` and a lower-case kebab slug, as in `ratchet: ast-grep:gauntlet-no-raw-fetch`.

1. Review: add `"ratchet": "<tool>:<rule>"` to a bug in `.gauntlet/review.json` only when an existing or writable rule would have caught that bug mechanically.
2. The tag hangs on a logic bug you report anyway. It is no third kind of finding, and a missing scenario gets none.
3. Verify: end the receipt summary line of each confirmed bug that has the key with the word ratchet, a colon, one space and the tag, as the examples show.
4. Only the Verifier writes the tag in a receipt summary; the Review receipt names no rule code and no tag.

For `ast-grep`, Reuse an id that exists before you coin one: an id Metric 11 already knows (`gauntlet-no-sleep-in-tests`, `gauntlet-no-skipped-tests`), the name of a rule file in `rules/`, or an id the last retro output listed. A new slug names the banned thing, as `gauntlet-no-<thing>`, so fresh reviewers land on the same id.

## Close the review

The orchestrator follows this section, at step 6 of `gauntlet-run`:

1. Take the output of `gauntlet-next retro --part <n>` from that step and do not run it a second time. Used on its own, run it once with `--json` and read `lintCandidates` and `lintCandidateNotes`.
2. Run `gauntlet-next episode list --part <n> --json` and read the ratchet tags in the `summary` of each item with role `code-reviewer` and verdict `changes`: they are this part's fresh evidence.
3. Show the user the ranked candidates with rank, tool, rule, score and stories, then each tag of this part that is no ranked candidate, as seen once, then each note on a config that could not be read.
4. Ask the user which candidates to adopt, if any.
5. Adopt only the candidates the user names, as the next section says.

## Adopt an approved rule

Never adopt a rule in the running story: its plan is frozen. After the delivery, offer the user a follow-up story with `gauntlet-run`. Its plan lists the config file in the `Change` of a task:

- `ruff`: the code in `select` of `ruff.toml`.
- `oxlint`: `"<plugin>/<rule>": "error"` under `rules` of `.oxlintrc.json`.
- `ast-grep`: `rules/<id>.yml` plus `rules/__tests__/<id>-test.yml`, checked with `gauntlet-next rule verify <id>`.

The gate's `checks-unchanged` check stops on each of those paths until the user types `gauntlet-next approve protected-path:<path>` in their own terminal. The `rules` check then keeps the hits that exist and refuses new ones.

## Rules

- Never edit a linter config or rule file yourself.
- A declined candidate stays listed until the user has it put under `ignore` (`ruff`) or `"off"` (`oxlint`) by the same follow-up path.
- A subagent never asks the user; only the orchestrator does.
- The Code Reviewer never runs `gauntlet-next retro`: it writes the trend ledger, and the reviewer stays read-only.
