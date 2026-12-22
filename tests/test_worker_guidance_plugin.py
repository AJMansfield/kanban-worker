#!/usr/bin/env python3
"""The shipped plugin owns the decision about which guidance a worker sees."""
from __future__ import annotations

import importlib.util
import os
import tempfile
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
            with patch.object(mod, "_children", return_value=[]):
                text = mod.render(dict(INFO, session_id="local-a1b2c3", conversation_id="local-a1b2c3"))
        self.assertIn("kanban comments", text)
        self.assertTrue("kanban_show" not in text)

    def test_workspace_snapshot_is_injected_unconditionally(self):
        # A predictable knowledge gap: `pwd && ls -la` cost a whole tool call
        # in the hello-world transcript. Code should answer it at assembly time.
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "hello.py").write_text("print('hi')")
            Path(tmp, "src").mkdir()
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
                with patch.object(mod, "_children", return_value=[]):
                    text = mod.render(dict(INFO, cwd=tmp))
        self.assertIn("# Workspace", text)
        self.assertIn(tmp, text)
        self.assertIn("`hello.py`", text)
        self.assertIn("`src`", text)
        self.assertIn("dir", text)
        self.assertTrue("kanban_show" not in text)
        for forbidden in ("pwd", "ls -la", "cd "):
            self.assertTrue(forbidden not in text, f"snapshot must be data, not a command ({forbidden})")

    def test_empty_workspace_snapshot(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
                with patch.object(mod, "_children", return_value=[]):
                    text = mod.render(dict(INFO, cwd=tmp))
        self.assertIn("empty", text)

    def test_workspace_snapshot_is_bounded(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(60):
                Path(tmp, f"file{i:03d}.txt").write_text("x")
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
                with patch.object(mod, "_children", return_value=[]):
                    text = mod.render(dict(INFO, cwd=tmp))
        self.assertIn("more", text)
        self.assertLess(len(text), 2600)

    def test_children_lookup_returns_ids_and_titles(self):
        mod = _plugin()
        conn = object()
        fake_kb = type("KB", (), {
            "child_ids": staticmethod(lambda c, tid: ["t_123456", "t_abcdef"]),
            "get_task": staticmethod(lambda c, tid: type("Task", (), {"title": "QA the change"} if tid == "t_123456" else {"title": "Release notes"})()),
        })
        fake_kbc = type("KBC", (), {"connect_closing": staticmethod(lambda: _NullContext(conn))})
        with patch.dict("sys.modules", {"hermes_cli.kanban_db": fake_kb,
                                       "hermes_cli.kanban_db_connect": fake_kbc}):
            result = mod._children("parent-1")
        self.assertEqual(result, [("t_123456", "QA the change"), ("t_abcdef", "Release notes")])

    def test_child_guidance_lists_children_and_is_conditional(self):
        mod = _plugin()
        children = [("t_123456", "QA the change"), ("t_abcdef", "Release notes")]
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            with patch.object(mod, "_children", return_value=[]):
                no_children = mod.render(INFO)
            with patch.object(mod, "_children", return_value=children):
                with_children = mod.render(INFO)
        for text in (no_children, with_children):
            self.assertIn("kanban comments", text)
            self.assertIn("kanban_complete", text)
            self.assertIn("fixup", text)
        self.assertTrue("kanban_show" not in no_children,
                        "no-children prompt must not mention kanban_show at all")
        self.assertIn("This task has child cards:", with_children)
        self.assertIn("- t_123456: QA the change", with_children)
        self.assertIn("- t_abcdef: Release notes", with_children)
        self.assertIn("kanban_show(task_id=...)", with_children)
        self.assertIn(" if ", with_children, "inspection must be conditional, not an order")
        self.assertTrue("inspect them" not in with_children)
        self.assertTrue("before choosing the terminal action" not in with_children)
        self.assertIn("review/QA/release", with_children)
        self.assertLess(len(no_children), 2000)
        self.assertGreater(len(with_children), len(no_children))

    def test_worker_facing_text_is_silent_about_setup(self):
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            with patch.object(mod, "_children", return_value=[]):
                text = mod.render(INFO)
        combined = ((ROOT / "SOUL.md").read_text(encoding="utf-8") + "\n" + text).lower()
        for forbidden in ("kanban_show()", "call `kanban_show`", "orient", "injected",
                          "first message", "$hermes_kanban_workspace", "cd "):
            self.assertTrue(forbidden not in combined, f"worker prompt still names {forbidden!r}")


class _NullContext:
    def __init__(self, value):
        self.value = value
    def __enter__(self):
        return self.value
    def __exit__(self, *a):
        return False


if __name__ == "__main__":
    unittest.main(verbosity=2)
