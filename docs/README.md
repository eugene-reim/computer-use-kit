# computer-use-kit development artifacts

| Artifact | Role |
| --- | --- |
| `AGENTS.md` | Shared project rules, safety constraints and workflow router |
| `skill/SKILL.md` | Operational computer-use playbook and helper reference |
| `skill/scripts/` | Runtime helpers (primary `shot.py`, compatible `look.py` wrapper, `ui.py`, `element_map.py` pure map module, `cursorctl.py`, `vsession.py` virtual session manager, `doctor.py`, OCR/input helpers), compiled protocol bindings and daemon source |
| `tests/` | Unit tests (including `test_element_map.py` for the pure element map and virtual session tests) and harness surface tests |
| `scripts/check.py` | Canonical local verification command |
| `.opencode/commands/` | OpenCode commands: `/start`, `/handoff`, `/check`, `/review` |
| `.opencode/agents/` | Project agents: primary `orchestrator`; subagents `implementer`, `reviewer`, `verifier` |
| `.opencode/opencode.json` | Default agent and project-local permissions; no model or personal path pins |
| `docs/decisions/` | Durable architecture and workflow rationale |
| `docs/superpowers/` | Design specs and implementation plans for tracked work |
| `docs/STATE.md` (ignored) | Compact local recovery snapshot for a fresh session |
| `.superpowers/` (ignored) | Temporary local workflow scratch, never published |

`docs/STATE.md` is local recovery state, not a tracked ledger or roadmap.
Do not commit personal paths, credentials, raw logs or machine-specific state.
Read `AGENTS.md` first; load only the artifacts and skills needed for the task.

Agent-launched GUI work uses `skill/scripts/vsession.py` virtual sessions by
default; `skill/SKILL.md` documents the lifecycle, target precedence,
`COMPUTER_USE_TARGET=real` opt-in and keyboard transport.
