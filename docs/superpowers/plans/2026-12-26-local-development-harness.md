# Local development harness implementation plan

**Goal:** Add a lightweight project-local development harness adapted from S2MM patterns: canonical checks, OpenCode commands, review/verifier subagents, artifact map, ignored local state, and harness surface tests.

**Scope:** Development workflow only. No changes to runtime helpers or screenshot tool in this task. No S2MM-specific model routing, MCP config, plugin telemetry, or personal paths.

**Tasks:**
1. Add `tests/test_harness.py` covering required harness files, command contracts, agent contracts, ignore rules, artifact map, and the ASCII scanner helper.
2. Implement `scripts/check.py` with canonical compile/test/ASCII/diff checks and optional `--build` and `--gui`.
3. Add `.opencode/commands/{start,handoff,check,review}.md`, `.opencode/agents/{orchestrator,implementer,reviewer,verifier}.md`, and minimal `.opencode/opencode.json` with primary orchestrator, delegation permissions and read-only review/verifier roles.
4. Add `docs/README.md`, a decision record, ignored `docs/STATE.md`/`.superpowers/`, and update `AGENTS.md` routing.
5. Run `python3 scripts/check.py` and verify the harness tests fail first where appropriate, then pass.
