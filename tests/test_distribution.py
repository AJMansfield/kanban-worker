#!/usr/bin/env python3
"""Validate the task-worker distribution against Hermes' own code. No live writes."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

import hermes_yaml as yaml  # noqa: E402  (Hermes' own YAML front end)

# The worker-facing prompt must be silent about setup: mentioning the tool,
# the injection, or the cwd is what makes the agent reach for them.
ORIENT_PHRASE = "Call `kanban_show()` first"
ORIENT_STEP = '"1. **Orient.**'
WORKSPACE_STEP = '"1. **Work inside the workspace.**'
CD_INSTRUCTION = "cd $HERMES_KANBAN_WORKSPACE"
PATCHED_FIRST_STEP = '"1. **Heartbeat on long operations.**'


def _source_root() -> Path:
    root = Path("/home/hermes/hermes-agent")
    if (root / "agent/prompt_builder.py").is_file():
        return root
    import hermes_cli  # installed-workspace fallback
    return Path(hermes_cli.__file__).resolve().parent


class DistributionTests(unittest.TestCase):
    def test_manifest(self):
        from hermes_cli.profile_distribution import read_manifest
        m = read_manifest(ROOT)
        self.assertIsNotNone(m, "distribution.yaml must parse as a distribution")
        self.assertEqual(m.name, "task-worker")
        self.assertEqual(m.distribution_owned, ["SOUL.md", "config.yaml"])
        self.assertEqual(m.env_requires, [])
        self.assertEqual(m.hermes_requires, "")

    def test_plan_install(self):
        from hermes_cli.profile_distribution import plan_install
        with tempfile.TemporaryDirectory() as tmp:
            plan = plan_install(str(ROOT), Path(tmp))
        self.assertEqual(plan.manifest.name, "task-worker")
        self.assertEqual(plan.target_dir.name, "task-worker")
        self.assertFalse(plan.has_cron)
        self.assertEqual(plan.preserves_config, plan.existing)

    def test_config_and_tool_surface(self):
        import tools.toolsets as ts
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["platform_toolsets"]["cli"], ["file", "kanban", "skills", "terminal"])
        self.assertFalse(cfg["memory"]["memory_enabled"])
        self.assertFalse(cfg["memory"]["user_profile_enabled"])
        names = ts._select_tool_names(sorted(ts._get_platform_tools(cfg, "cli")), None, quiet_mode=True)
        print(f"\nresolved tool surface ({len(names)}): {', '.join(sorted(names))}")
        for needed in ("kanban_show", "kanban_comment", "kanban_complete", "kanban_block", "kanban_heartbeat"):
            self.assertIn(needed, names)
        for heavy in ("web_search", "browser_cdp", "session_search", "image_gen", "computer_use"):
            self.assertNotIn(heavy, names)

    def test_dispatcher_owns_cwd(self):
        # Guard: deleting the cd instruction is only safe while code still sets it.
        root = _source_root()
        dispatch = (root / "gateway/session_kanban.py").read_text(encoding="utf-8")
        policy = (root / "gateway/session_policy.py").read_text(encoding="utf-8")
        self.assertIn("cwd = task.workspace_path", dispatch)
        self.assertIn("params = {'source': 'cli', 'cwd': cwd}", dispatch)
        self.assertIn("terminal['TERMINAL_CWD'] = cwd", policy)

    def test_soul_is_minimal_and_silent_about_setup(self):
        soul = (ROOT / "SOUL.md").read_text(encoding="utf-8").lower()
        self.assertLess(len(soul), 1200, "SOUL.md must stay minimal")
        for forbidden in ("kanban_show", "injected", "ground truth", "lookup", "orient",
                          "first message", "$hermes_kanban_workspace", "work inside", "cd "):
            self.assertTrue(forbidden not in soul, f"SOUL.md must not explain setup ({forbidden})")
        self.assertTrue("kanban comments" in soul)

    def test_patch_removes_setup_steps(self):
        patch = (ROOT / "patches" / "kanban-guidance.patch").read_text(encoding="utf-8")
        source = _source_root() / "agent/prompt_builder.py"
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / "agent/prompt_builder.py"
            staged.parent.mkdir(parents=True)
            shutil.copyfile(source, staged)
            check = subprocess.run(["git", "apply", "--check", "-"], input=patch, text=True,
                                  capture_output=True, cwd=tmp)
            self.assertEqual(check.returncode, 0, check.stderr)
            applied = subprocess.run(["git", "apply", "-"], input=patch, text=True,
                                     capture_output=True, cwd=tmp)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            result = staged.read_text(encoding="utf-8")
            for forbidden in (ORIENT_PHRASE, ORIENT_STEP, WORKSPACE_STEP, CD_INSTRUCTION):
                self.assertTrue(forbidden not in result, f"patched guidance still has {forbidden!r}")
            self.assertTrue(PATCHED_FIRST_STEP in result, "lifecycle should start at the heartbeat step")
            self.assertTrue('"the task context lists child IDs' in result)
            self.assertTrue("`kanban_show()` lists child IDs" not in result)
            self.assertTrue('"5. **Flag collision hotspots' in result, "lifecycle should be renumbered")


if __name__ == "__main__":
    unittest.main(verbosity=2)
