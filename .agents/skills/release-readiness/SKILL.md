---
name: release-readiness
description: Performs final release-readiness review for 1C Session Control across secrets, auth/TLS, Windows services, packaging, config paths, migrations, logs, upgrade safety, and rollback. Use after QA passes for release-bound changes.
---

# Release Readiness

Run after functional QA.

Check applicable items:
- no committed secrets;
- tokens/passwords are not logged;
- TLS/certificate behavior is safe for production;
- config paths work outside developer checkout;
- data/log locations are writable;
- services start/recover;
- packaged apps do not require Python installed;
- install/upgrade/uninstall preserve required data;
- migrations are safe;
- versions are consistent;
- logs rotate;
- rollback/recovery path is understood.

Return PASS, FAIL, or BLOCKED with evidence.
