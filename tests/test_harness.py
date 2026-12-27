import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_FILES = [
    "scripts/check.py",
    "docs/README.md",
    "docs/decisions/decision-01 - Adopt the local development harness.md",
    ".opencode/commands/start.md",
    ".opencode/commands/handoff.md",
    ".opencode/commands/check.md",
    ".opencode/commands/review.md",
    ".opencode/agents/orchestrator.md",
    ".opencode/agents/implementer.md",
    ".opencode/agents/reviewer.md",
    ".opencode/agents/verifier.md",
    ".opencode/opencode.json",
    "docs/superpowers/plans/2026-12-26-local-development-harness.md",
]


def load_check():
    path = ROOT / "scripts" / "check.py"
    spec = importlib.util.spec_from_file_location("harness_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class HarnessSurfaceTests(unittest.TestCase):
    def test_required_harness_files_exist(self):
        for rel in REQUIRED_FILES:
            with self.subTest(path=rel):
                self.assertTrue((ROOT / rel).is_file(), rel)

    def test_check_script_is_executable_and_scans_non_ascii(self):
        check_path = ROOT / "scripts" / "check.py"
        self.assertTrue(os.access(check_path, os.X_OK))
        mod = load_check()
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.txt"
            bad = Path(tmp) / "bad.txt"
            good.write_text("plain ascii\n", encoding="ascii")
            bad.write_text("a\u2014b\n", encoding="utf-8")
            violations = mod.non_ascii_violations([good, bad])
        self.assertEqual(len(violations), 1)
        path, line, col, codepoint = violations[0]
        self.assertEqual(Path(path), bad)
        self.assertEqual((line, col, codepoint), (1, 2, 0x2014))

    def test_commands_express_project_workflow(self):
        start = (ROOT / ".opencode/commands/start.md").read_text()
        handoff = (ROOT / ".opencode/commands/handoff.md").read_text()
        check = (ROOT / ".opencode/commands/check.md").read_text()
        review = (ROOT / ".opencode/commands/review.md").read_text()
        self.assertIn("Read-only startup", start)
        self.assertIn("docs/STATE.md", start)
        self.assertIn("Do not modify files", start)
        self.assertIn("docs/STATE.md", handoff)
        self.assertIn("Do not stage, commit, push or merge", handoff)
        self.assertIn("scripts/check.py", check)
        self.assertIn("exact result lines", check)
        self.assertIn("base..head", review)
        self.assertIn("Do not review your own implementation", review)

    def test_agents_are_scoped_without_model_pins(self):
        for rel in (".opencode/agents/orchestrator.md",
                    ".opencode/agents/implementer.md",
                    ".opencode/agents/reviewer.md",
                    ".opencode/agents/verifier.md"):
            text = (ROOT / rel).read_text()
            self.assertNotIn("\nmodel:", text, rel)
        orchestrator = (ROOT / ".opencode/agents/orchestrator.md").read_text()
        implementer = (ROOT / ".opencode/agents/implementer.md").read_text()
        reviewer = (ROOT / ".opencode/agents/reviewer.md").read_text()
        verifier = (ROOT / ".opencode/agents/verifier.md").read_text()
        self.assertIn("mode: primary\n", orchestrator)
        for role in ("implementer", "reviewer", "verifier", "explore"):
            self.assertIn(role, orchestrator)
        self.assertIn("not an implementer", orchestrator)
        self.assertIn("Never implement source changes yourself",
                      orchestrator)
        self.assertIn("Never silently switch to inline implementation",
                      orchestrator)
        self.assertIn("subagent-driven-development", orchestrator)
        self.assertIn("docs/STATE.md", orchestrator)
        self.assertIn("mode: subagent\n", implementer)
        self.assertIn("Follow AGENTS.md", implementer)
        self.assertIn("test-driven-development", implementer)
        self.assertIn("scripts/check.py", implementer)
        self.assertIn("Do not push or merge independently", implementer)
        self.assertIn("read-only", reviewer)
        for verdict in ("Ready to merge: Yes", "Ready to merge: With fixes",
                        "Ready to merge: No"):
            self.assertIn(verdict, reviewer)
        self.assertIn("Do not modify the repository or commit", reviewer)
        self.assertIn("scripts/check.py", verifier)
        self.assertIn("Never claim success without evidence", verifier)
        self.assertIn("Do not modify implementation files", verifier)

        config = json.loads(
            (ROOT / ".opencode/opencode.json").read_text())
        self.assertEqual(config["default_agent"], "orchestrator")
        for role in ("orchestrator", "implementer", "reviewer", "verifier"):
            self.assertNotIn("model", config["agents"][role])
        orch = config["agents"]["orchestrator"]["permissions"]
        self.assertIn(
            {"action": "edit", "resource": "*", "effect": "deny"}, orch)
        self.assertIn(
            {"action": "subagent", "resource": "implementer",
             "effect": "allow"}, orch)
        self.assertIn(
            {"action": "subagent", "resource": "reviewer",
             "effect": "allow"}, orch)
        self.assertIn(
            {"action": "subagent", "resource": "verifier",
             "effect": "allow"}, orch)
        for role in ("reviewer", "verifier"):
            perms = config["agents"][role]["permissions"]
            self.assertIn(
                {"action": "edit", "resource": "*", "effect": "deny"},
                perms)
            self.assertIn(
                {"action": "subagent", "resource": "*", "effect": "deny"},
                perms)

    def test_agents_routes_to_harness_and_ignored_state(self):
        agents = (ROOT / "AGENTS.md").read_text()
        for token in ("scripts/check.py", "docs/README.md",
                      ".opencode/commands/", "docs/STATE.md"):
            self.assertIn(token, agents)
        ignored = set(
            (ROOT / ".gitignore").read_text().splitlines())
        self.assertIn("docs/STATE.md", ignored)
        self.assertIn(".superpowers/", ignored)

    def test_artifact_map_lists_harness_and_workflow_files(self):
        doc = (ROOT / "docs/README.md").read_text()
        for token in ("AGENTS.md", "skill/SKILL.md", "scripts/check.py",
                      ".opencode/commands/", ".opencode/agents/",
                      "docs/STATE.md", "docs/superpowers/", "tests/"):
            self.assertIn(token, doc)
        self.assertIn("vsession.py", doc)

    def test_docs_document_virtual_sessions_default(self):
        for rel in ("AGENTS.md", "skill/SKILL.md", "README.md"):
            text = (ROOT / rel).read_text()
            for token in ("vsession.py", "COMPUTER_USE_TARGET=real"):
                self.assertIn(token, text, "%s missing %s" % (rel, token))
        agents = (ROOT / "AGENTS.md").read_text()
        skill = (ROOT / "skill/SKILL.md").read_text()
        self.assertIn("virtual by default", agents)
        self.assertIn("Virtual sessions are the default", skill)
        self.assertIn("kwinpointer keys", agents)
        self.assertIn("kwinpointer keys", skill)

    def test_harness_files_have_no_personal_paths_or_foreign_project_names(self):
        paths = list(REQUIRED_FILES) + [".opencode/opencode.json"]
        for rel in paths:
            text = (ROOT / rel).read_text()
            for forbidden in ("/home/", "/Users/", "Stalker2ModManager"):
                self.assertNotIn(forbidden, text, "%s in %s" % (forbidden, rel))


if __name__ == "__main__":
    unittest.main()
