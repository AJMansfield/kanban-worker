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

# The worker-facing prompt must be silent about orientation: mentioning the
# tool or the injection is what makes the agent reach for the tool.
ORIENT_PHRASE = "Call `kanban_show()` first"
ORIENT_STEP = '"1. **Orient.**'
PATCHED_FIRST_STEP = '"1. **Work inside the workspace.**'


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

    def test_soul_is_minimal_and_silent_about_orientation(self):
        soul = (ROOT / "SOUL.md").read_text(encoding="utf-8").lower()
        self.assertLess(len(soul), 1200, "SOUL.md must stay minimal")
        for forbidden in ("kanban_show", "injected", "ground truth", "lookup", "orient", "first message"):
            self.assertTrue(forbidden not in soul, f"SOUL.md must not explain orientation ({forbidden})")
        self.assertTrue("kanban comments" in soul)

    def test_patch_removes_the_orientation_step(self):
        patch = (ROOT / "patches" / "kanban-guidance.patch").read_text(encoding="utf-8")
        source = Path("/home/hermes/hermes-agent") / "agent/prompt_builder.py"
        if not source.is_file():  # installed-workspace fallback
            import hermes_cli
            source = Path(hermes_cli.__file__).resolve().parent / "agent/prompt_builder.py"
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
            self.assertTrue(ORIENT_PHRASE not in result, "patched guidance still asks for the initial call")
            self.assertTrue(ORIENT_STEP not in result, "patched guidance still has an Orient step")
            self.assertTrue(PATCHED_FIRST_STEP in result, "lifecycle should start at the workspace step")
            self.assertTrue('"the task context lists child IDs' in result)
            self.assertTrue("`kanban_show()` lists child IDs" not in result)
            self.assertTrue('"6. **Flag collision hotspots' in result, "lifecycle should be renumbered")


if __name__ == "__main__":
    unittest.main(verbosity=2)
