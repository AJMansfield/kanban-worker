#!/usr/bin/env python3
"""Validate the task-worker distribution against Hermes' own code. No live writes."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

import hermes_yaml as yaml  # noqa: E402  (Hermes' own YAML front end)
_spec = importlib.util.spec_from_file_location("agp", ROOT / "scripts" / "apply-guidance-patch.py")
_agp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_agp)
OLD, NEW, REL = _agp.OLD, _agp.NEW, _agp.REL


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
        self.assertFalse(plan.preserves_config)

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

    def test_soul_is_minimal_and_assumes_injected_context(self):
        soul = (ROOT / "SOUL.md").read_text(encoding="utf-8")
        self.assertLess(len(soul), 1200, "SOUL.md must stay minimal")
        self.assertNotIn("call kanban_show", soul.lower())
        self.assertIn("injected into your first message", soul)
        self.assertIn("kanban comments", soul)

    def test_patch_applies(self):
        patch = (ROOT / "patches" / "kanban-guidance.patch").read_text(encoding="utf-8")
        source = Path("/home/hermes/hermes-agent") / REL
        if not source.is_file():  # installed-workspace fallback
            import hermes_cli
            source = Path(hermes_cli.__file__).resolve().parent / REL
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / REL
            staged.parent.mkdir(parents=True)
            shutil.copyfile(source, staged)
            check = subprocess.run(["git", "apply", "--check", "-"], input=patch, text=True,
                                  capture_output=True, cwd=tmp)
            self.assertEqual(check.returncode, 0, check.stderr)
            applied = subprocess.run(["git", "apply", "-"], input=patch, text=True,
                                     capture_output=True, cwd=tmp)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            result = staged.read_text(encoding="utf-8")
            self.assertIn(NEW, result)
            self.assertNotIn(OLD, result)


if __name__ == "__main__":
    unittest.main(verbosity=2)
