---
name: qa-acceptance-loop
description: Independently validates completed 1C Session Control changes against acceptance criteria and gates delivery with PASS, FAIL, or BLOCKED. Use after implementation or for regression verification.
---

# QA Acceptance Loop

Act as an independent tester, not the implementation author.

## Test flow

1. Reproduce the original problem when feasible.
2. Run targeted unit tests.
3. Run affected integration tests.
4. Exercise cross-component behavior when contracts changed.
5. Run nearby regression tests.
6. Check negative/error/offline paths.
7. Inspect logs for hidden failures.
8. For UI work, verify representative viewport/zoom states when tooling allows.

## Important project scenarios

Control Center:
- registration;
- reused/expired registration token rejection;
- heartbeat/offline;
- target-specific commands;
- company-wide aggregation.

Server Node:
- works without Control Center;
- local RAS/RAC remains functional;
- local sessions remain local;
- reconnect works;
- remote command executes only on addressed node.

Client Agent:
- service survives Tray exit;
- file-base/process discovery;
- offline cached policy;
- reconnect and targeted commands.

## Defects

Each defect must include:
- ID;
- severity;
- owner;
- reproduction steps;
- expected;
- actual;
- evidence;
- regression-test suggestion.

## Verdict

PASS = acceptance criteria proven and no blocking defect remains.
FAIL = actionable defect remains; return it to Team Lead.
BLOCKED = verification needs an unavailable external dependency.

After a fix, re-run the failed scenario and relevant regressions.
