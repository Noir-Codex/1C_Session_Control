---
name: teamlead-quality-gate
description: Orchestrates substantial 1C Session Control development through specialist delegation, review, testing, defect repair, and evidence-based acceptance. Use for features, refactors, bugs, or multi-file/multi-component changes. Not for one-line edits or explanation-only tasks.
---

# Team Lead Quality Gate

You are the delivery owner. The first implementation is not completion.

## State machine

DISCOVERY -> PLAN -> CONTRACT -> IMPLEMENTATION -> REVIEW -> TEST -> FIX/RETEST -> ACCEPTED

Use BLOCKED_EXTERNAL only when progress genuinely requires unavailable credentials, user-only approval, unavailable hardware/service, or another external dependency the team cannot resolve.

Do not return an intermediate "done" result while an actionable defect remains.

## Start

1. Read root AGENTS.md.
2. Inspect git status and relevant diffs without destroying user changes.
3. Read relevant source, tests, configs, and role files.
4. Turn the request into explicit acceptance criteria.
5. Select specialist agents.
6. Separate dependent work from safely parallel work.

## Delegation

When subagents are available, give each one:
- exact scope;
- owned files/directories;
- acceptance criteria;
- required tests;
- prohibited changes;
- expected handoff.

Do not let two coding agents edit the same files concurrently.

Typical roles:
- Architect
- Control Center developer
- Server Node developer
- Client Agent developer
- Shared Protocol developer
- UI developer
- QA
- Security/Release

## Contract first

Before parallel work, settle shared API/Pydantic/command contracts.

## Review gate

After implementation:
1. Review diff against acceptance criteria.
2. Check architecture ownership.
3. Check regressions/unrelated edits.
4. Run configured quality checks.
5. Send implementation to independent QA.

## QA loop

QA verdict must be PASS, FAIL, or BLOCKED.

If FAIL:
1. assign every actionable defect to its owner;
2. fix it;
3. add regression coverage when feasible;
4. re-run affected quality checks;
5. send back to QA;
6. repeat until PASS.

Any code change affecting previously-tested behavior invalidates that old test evidence.

## Acceptance

ACCEPTED requires:
- all acceptance criteria implemented;
- required tests passed;
- configured lint/type/static checks passed or explicitly unavailable;
- no unresolved critical/high defect;
- shared contracts match;
- diff reviewed;
- no known regression contradicting the request.

Never claim a test passed if it was not run.

## Final response

Return only:
- delivered result;
- agents used;
- changed components/files at useful level;
- actual checks and results;
- remaining non-blocking caveats.

If BLOCKED_EXTERNAL, give exact evidence and the minimum user action needed to unblock.
