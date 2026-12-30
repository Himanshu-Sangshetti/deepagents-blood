# Changing a skill

A skill edit lands only if it makes agents measurably better.

1. Pick 5 tasks the skill applies to, from landed commits. The base is the commit's parent. The answer is known.
2. For each task, start 2 agents on the same model and base, in separate worktrees: one with the current skill, one with
   the edited skill. Do not tell them there are two.
3. Score each result with code first: new passes from `conformance/run.py`, regressions, `blood lint` findings, tokens.
4. Have 1 agent compare the two diffs with the `blind-review` skill, in random order and without the skill's text.
5. Land the edit if it wins more tasks than it loses and adds no regressions. A tie means no: keep the shorter skill.

Put the table in the commit body: task, new passes for each side, reviewer's pick. Removing text needs only a tie.
