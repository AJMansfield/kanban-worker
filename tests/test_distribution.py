#!/usr/bin/env python3
"""Validate the task-worker distribution against Hermes' own code. No live writes."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

import hermes_yaml as yaml  # noqa: E402  (Hermes' own YAML front end)

GATE_PATCH = ROOT / "patches" / "kanban-guidance-gate.patch"
CORE_FILES = ("agent/agent_init.py", "hermes_cli/config_defaults.py")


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
        self.assertEqual(set(m.distribution_owned), {"SOUL.md", "config.yaml", "plugins/worker-guidance"})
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
        self.assertIs(cfg["agent"]["kanban_guidance"], False,
                     "profile must disable the default KANBAN_GUIDANCE block")
        self.assertIn("worker-guidance", cfg["plugins"]["enabled"],
                      "the profile-owned guidance plugin must be enabled")
        names = ts._select_tool_names(sorted(ts._get_platform_tools(cfg, "cli")), None, quiet_mode=True)
        print(f"\nresolved tool surface ({len(names)}): {', '.join(sorted(names))}")
        for needed in ("kanban_show", "kanban_comment", "kanban_complete", "kanban_block", "kanban_heartbeat"):
            self.assertIn(needed, names)
        for heavy in ("web_search", "browser_cdp", "session_search", "image_gen", "computer_use"):
            self.assertNotIn(heavy, names)

    def test_config_pins_model_provider(self):
        """Provider selection is per profile (#39398): a frozen config without
        model.provider makes the spawned worker's route_runtime raise
        AuthError(no_provider_configured) before any prompt is assembled.
        --force installs replace config.yaml, so this must live in the
        distribution file, not in the installed profile.
        """
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        model = cfg.get("model")
        self.assertIsInstance(model, dict, "config.yaml needs a model block")
        self.assertEqual(model.get("provider"), "nous")
        self.assertTrue(model.get("default"), "a default model keeps cards without --model working")
        self.assertIn("inference-api.nousresearch.com", str(model.get("base_url")))
        self.assertEqual(model.get("api_mode"), "chat_completions")

    def test_config_opts_out_of_core_prompt_bloat(self):
        """Config-only trims plus opt-outs for the core gates shipped in the patch."""
        agent = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))["agent"]
        for key in ("kanban_guidance", "task_completion_guidance",
                    "parallel_tool_call_guidance", "environment_probe",
                    "hermes_agent_help_guidance", "wsl_environment_hint"):
            self.assertIs(agent.get(key), False, f"agent.{key} should be false for this worker")

    def test_core_trim_patch_is_shipped(self):
        patch = (ROOT / "patches" / "worker-prompt-trim.patch").read_text(encoding="utf-8")
        for marker in ('"cron", "kanban"', '"hermes_agent_help_guidance": True',
                       '"wsl_environment_hint": True', 'def build_environment_hints(*, wsl_hint',
                       '_help_guidance_slot is not None'):
            self.assertIn(marker, patch, "core trim patch is missing a gate")

    def test_config_gates_the_prefill_provider(self):
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(cfg["agent"]["kanban_prefill_provider"], "worker-guidance")

    def test_core_prefill_patch_is_shipped(self):
        patch = (ROOT / "patches" / "kanban-prefill.patch").read_text(encoding="utf-8")
        for marker in ("def _kanban_prefill(task, cwd):",
                       "kanban_prefill_provider",
                       "config['prefill_messages_file'] = prefill_path",
                       "prefill_messages(task.id, cwd)",
                       "policy = kanban_launch_policy(task, cwd, config, private)"):
            self.assertIn(marker, patch, "prefill patch is missing its claim-time hook")
        self.assertNotIn("prompt_builder", patch, "the hook must not edit prompt text")

    def test_dispatcher_owns_cwd(self):
        # Guard: deleting the cd instruction is only safe while code still sets it.
        root = _source_root()
        dispatch = (root / "gateway/session_kanban.py").read_text(encoding="utf-8")
        policy = (root / "gateway/session_policy.py").read_text(encoding="utf-8")
        self.assertIn("cwd = task.workspace_path", dispatch)
        self.assertIn("params = {'source': 'cli', 'cwd': cwd}", dispatch)
        self.assertIn("terminal['TERMINAL_CWD'] = cwd", policy)

    def test_soul_carries_the_feature_branch_workflow(self):
        """The integrated git workflow rules live in SOUL.md, not a plugin section."""
        soul = (ROOT / "SOUL.md").read_text(encoding="utf-8")
        for phrase in ("micro-commits", "Test commits before implementation commits",
                       "isolated `git worktree`", "fixups", "`rebase -i --autosquash`",
                       "LKML-style messages", "honest trailers"):
            self.assertIn(phrase, soul, "SOUL.md lost the feature-branch workflow guidance")
        self.assertLess(len(soul), 1200)

    def test_soul_is_minimal_and_silent_about_setup(self):
        soul = (ROOT / "SOUL.md").read_text(encoding="utf-8").lower()
        self.assertLess(len(soul), 1200, "SOUL.md must stay minimal")
        for forbidden in ("kanban_show", "injected", "ground truth", "lookup", "orient",
                          "first message", "$hermes_kanban_workspace", "work inside", "cd "):
            self.assertTrue(forbidden not in soul, f"SOUL.md must not explain setup ({forbidden})")
        self.assertTrue("kanban comments" in soul)

    def test_core_gate_patch(self):
        """A config gate, not prompt-text surgery: the profile can opt out of core guidance."""
        self.assertTrue(GATE_PATCH.is_file(), "core gate patch is missing")
        patch = GATE_PATCH.read_text(encoding="utf-8")
        self.assertNotIn("prompt_builder.py", patch, "the gate must not edit guidance text")
        root = _source_root()
        # Baseline from HEAD, not the working tree: applying the gate to the live
        # source tree must not change what this test asserts.
        baseline = {}
        for rel in CORE_FILES:
            shown = subprocess.run(["git", "-C", str(root), "show", f"HEAD:{rel}"],
                                   text=True, capture_output=True)
            self.assertEqual(shown.returncode, 0, shown.stderr)
            baseline[rel] = shown.stdout
        if 'if not bool(_agent_section.get("kanban_guidance", True))' in baseline[CORE_FILES[0]]:
            self.skipTest("core gate is already committed upstream")
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp)
            for rel in CORE_FILES:
                dest = staged / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(baseline[rel], encoding="utf-8")
            check = subprocess.run(["git", "apply", "--check", "-"], input=patch, text=True,
                                   capture_output=True, cwd=tmp)
            self.assertEqual(check.returncode, 0, check.stderr)
            applied = subprocess.run(["git", "apply", "-"], input=patch, text=True,
                                     capture_output=True, cwd=tmp)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            init = (staged / "agent/agent_init.py").read_text(encoding="utf-8")
            defaults = (staged / "hermes_cli/config_defaults.py").read_text(encoding="utf-8")
            self.assertIn('_agent_section.get("kanban_guidance", True)', init)
            self.assertIn('agent._kanban_worker_guidance = ""', init)
            self.assertIn('"kanban_guidance": True,', defaults)


if __name__ == "__main__":
    unittest.main(verbosity=2)
