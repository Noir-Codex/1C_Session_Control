---
name: shared-protocol-contracts
description: Owns Pydantic wire contracts between Control Center, Server Node, and Client Agent. Use whenever registration, heartbeat, snapshots, commands, results, capabilities, or shared enums change.
---

# Shared Protocol Contracts

Treat shared wire models as public interfaces between separately deployable components.

Before parallel implementation:
1. define semantics;
2. define stable IDs/ownership;
3. define errors;
4. define compatibility expectations;
5. add/update schema tests.

Use explicit Pydantic models/enums.
Avoid durable arbitrary dictionaries.
Never silently change field meaning.
Prefer additive backward-compatible changes.
Do not use display labels as stable IDs.
Version the protocol when compatibility requires it.

Commands must be traceable with:
- command_id;
- target_id;
- command_type;
- created_at;
- payload;
- lifecycle status.

Results correlate to the same command and target.

Test serialization, invalid fields, enums, compatibility, and target correlation.
