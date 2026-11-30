---
name: session-control-ui
description: Preserves and improves the distinct Control Center and Server Node administrative UIs using the project's dark compact design system. Use for navigation, tables, forms, status states, layout, responsiveness, or UI review.
---

# Session Control UI

Control Center and Server Node share a design system, not the same information architecture.

Control Center:
- fleet overview;
- companies;
- server nodes;
- client agents;
- all sessions;
- aggregate limits.

Server Node:
- local overview;
- local sessions;
- local infobases;
- local RAS/1C state;
- local journal/settings;
- optional Control Center connection page.

Never make Control Center show "connect to Control Center".
Never replace Server Node with a registration screen.

Visual language:
- dark graphite;
- blue accent;
- dense tables;
- compact controls;
- clear statuses;
- restrained shadows.

Avoid neon/cyberpunk glow, huge cards, decorative gradients, emoji icons, huge empty panels, and narrow fixed content widths.

Workflow:
1. audit current components;
2. reuse existing variables;
3. preserve data/actions;
4. make focused changes;
5. test empty/loading/error/offline states;
6. check 1366x768, 1920x1080, and 125% zoom when possible.

If $unslop is installed, use it as a design-review pass only. Project architecture overrides visual suggestions.
