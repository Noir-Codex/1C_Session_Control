---
name: onec-ras-rac
description: Develops and reviews Server Node integration with local 1C Enterprise RAS/RAC, including discovery, safe process execution, parsing, session monitoring, termination, and diagnostics. Use for server-mode 1C administration only.
---

# 1C RAS/RAC Integration

RAS/RAC belongs to Server Node.

Server Node -> local RAS/RAC -> local 1C cluster.

Control Center receives normalized data and sends commands; it is not the primary RAC executor.

## Before coding

- Detect installed RAC path from config or safe discovery.
- Query installed rac help/version when syntax matters.
- Do not assume command syntax/output is identical across 1C versions.
- Reuse existing parsers/fixtures.

## Process rules

- use subprocess argument arrays;
- avoid shell=True;
- explicit timeout;
- capture stdout/stderr and exit code;
- redact passwords/tokens;
- handle Windows/Russian encoding explicitly;
- make failure observable.

## Normalization

Convert RAC output to shared project models.
Keep stable source IDs needed to address cluster/session objects.
Do not use display names as sole identity.
Session counting/exclusion policy belongs above the parser.

## Termination

Validate node/session ownership before execution.
Audit command ID, target session, result, and error.
Avoid terminating a different session from a stale snapshot; refresh/validate when needed.

## Tests

Cover:
- successful list;
- empty output;
- localized encoding;
- command failure;
- timeout;
- auth failure;
- stale/missing session.

Use mocks for unit tests; live destructive termination only in an explicit safe integration environment.
