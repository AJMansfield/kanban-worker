#!/usr/bin/env python3
"""The shipped plugin owns the decision about which guidance a worker sees."""
from __future__ import annotations

import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "plugins" / "worker-guidance"

INFO = {
    "session_id": "task-1", "conversation_id": "task-1", "model": "model",
    "provider": "provider", "platform": "cli", "profile_name": "task-worker",
    "cwd": "/workspace", "client": "", "client_version": "",
}


def _plugin():
    path = PLUGIN_DIR / "__init__.py"
    assert path.is_file(), "profile must ship plugins/worker-guidance/__init__.py"
    spec = importlib.util.spec_from_file_location(
        "worker_guidance", path, submodule_search_locations=[str(PLUGIN_DIR)])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WorkerGuidanceTests(unittest.TestCase):
    def test_register_uses_callable_system_prompt_section(self):
        mod = _plugin()
        calls = []
        ctx = type("Ctx", (), {"register_system_prompt_section": lambda self, *a, **kw: calls.append((a, kw))})()
        mod.register(ctx)
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertEqual(args[0], "task-worker.guidance")
        self.assertTrue(callable(args[1]))
        self.assertEqual(kwargs.get("position"), "after_memory")

    def test_no_guidance_outside_a_worker(self):
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": ""}):
            self.assertEqual(mod.render(INFO), "")
        info = dict(INFO, profile_name="default")
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            self.assertEqual(mod.render(info), "")

    def test_worker_session_id_is_not_the_task_id(self):
        # Regression: agent.session_id is a `local-...` session id; the task id
        # lives in HERMES_KANBAN_TASK. Guidance must not gate on their equality.
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            with patch.object(mod, "_child_ids", return_value=[]):
                text = mod.render(dict(INFO, session_id="local-a1b2c3", conversation_id="local-a1b2c3"))
        self.assertIn("kanban comments", text)
        self.assertTrue("kanban_show" not in text)

    def test_child_guidance_only_when_children_exist(self):
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            with patch.object(mod, "_child_ids", return_value=[]):
                no_children = mod.render(INFO)
            with patch.object(mod, "_child_ids", return_value=["child-1", "child-2"]):
                with_children = mod.render(INFO)
        for text in (no_children, with_children):
            self.assertIn("kanban comments", text)
            self.assertIn("kanban_complete", text)
            self.assertIn("fixup", text)
        self.assertTrue("kanban_show" not in no_children,
                        "no-children prompt must not mention kanban_show at all")
        self.assertIn("kanban_show(task_id=...)", with_children)
        self.assertIn("inspect them", with_children)
        self.assertLess(len(no_children), 2000)
        self.assertGreater(len(with_children), len(no_children))

    def test_worker_facing_text_is_silent_about_setup(self):
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            with patch.object(mod, "_child_ids", return_value=[]):
                text = mod.render(INFO)
        combined = ((ROOT / "SOUL.md").read_text(encoding="utf-8") + "\n" + text).lower()
        for forbidden in ("kanban_show()", "call `kanban_show`", "orient", "injected",
                          "first message", "$hermes_kanban_workspace", "cd "):
            self.assertTrue(forbidden not in combined, f"worker prompt still names {forbidden!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
