---
id: decision-01
title: Adopt a lightweight local development harness
date: '2026-12-26'
status: accepted
---

## Decision

Adopt a lightweight project-local harness for computer-use-kit:

- one canonical check command: `python3 scripts/check.py`;
- OpenCode commands for read-only startup, handoff, checks and exact-range
  review;
- primary `orchestrator` as the default project agent, delegating approved
  implementation to `implementer` and independent review/checks to read-only
  `reviewer` and `verifier`;
- `docs/README.md` as the artifact map and `docs/STATE.md` as an ignored
  local recovery snapshot;
- harness surface tests in `tests/test_harness.py` that guard artifact
  presence, command/agent contracts, ignore rules and ASCII scanning.

Do not copy model pins, provider choices, personal absolute paths, MCP server
configuration, plugin telemetry or product-specific constraints from other
projects. Project agents inherit the session model unless a user explicitly
configures otherwise.

## Consequences

Development checks become one reproducible command with exact result lines.
Automated review and verification can be delegated to fresh-context agents
without editing rights. The above-surface tests catch stale workflow
documentation and accidental commit of local state.
