#!/usr/bin/env python3
"""The shipped plugin owns the decision about which guidance a worker sees."""
from __future__ import annotations

import importlib.util
import os
import subprocess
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
CHILDREN = [("t_123456", "QA the change"), ("t_abcdef", "Release notes")]
DATA_ONLY_FORBIDDEN = ("pwd", "ls -la", "cd ", "git status", "git -C")


def _plugin():
    path = PLUGIN_DIR / "__init__.py"
    assert path.is_file(), "profile must ship plugins/worker-guidance/__init__.py"
    spec = importlib.util.spec_from_file_location(
        "worker_guidance", path, submodule_search_locations=[str(PLUGIN_DIR)])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _request(*messages):
    return {"request": {"model": "m", "messages": list(messages)}, "original_request": {}}


def _git_repo(tmp):
    subprocess.run(["git", "init", "-q", tmp], check=True, capture_output=True)
    subprocess.run(["git", "-C", tmp, "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True, capture_output=True)


class WorkerGuidanceTests(unittest.TestCase):
    def test_register_section_and_per_call_middleware(self):
        mod = _plugin()
        sections, middleware = [], []
        ctx = type("Ctx", (), {
            "register_system_prompt_section": lambda self, *a, **kw: sections.append((a, kw)),
            "register_middleware": lambda self, *a, **kw: middleware.append((a, kw)),
        })()
        mod.register(ctx)
        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0][0][0], "task-worker.guidance")
        self.assertTrue(callable(sections[0][0][1]))
        self.assertEqual(sections[0][1].get("position"), "after_memory")
        self.assertEqual(len(middleware), 1)
        self.assertEqual(middleware[0][0][0], "llm_request")
        self.assertTrue(callable(middleware[0][0][1]))

    def test_no_guidance_outside_a_worker(self):
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": ""}):
            self.assertEqual(mod.render(INFO), "")
            self.assertIsNone(mod._per_call_context(**_request({"role": "user", "content": "hi"})))
        info = dict(INFO, profile_name="default")
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            self.assertEqual(mod.render(info), "")

    def test_worker_session_id_is_not_the_task_id(self):
        # Regression: agent.session_id is a `local-...` session id; the task id
        # lives in HERMES_KANBAN_TASK. Guidance must not gate on their equality.
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            text = mod.render(dict(INFO, session_id="local-a1b2c3", conversation_id="local-a1b2c3"))
        self.assertIn("kanban comments", text)
        self.assertTrue("kanban_show" not in text)

    def test_workspace_snapshot_is_bounded_data(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "hello.py").write_text("print('hi')")
            Path(tmp, "src").mkdir()
            text = mod._workspace_snapshot(tmp)
            self.assertIn("# Workspace", text)
            self.assertIn(tmp, text)
            self.assertIn("`hello.py`", text)
            self.assertIn("`src`", text)
            self.assertIn("dir", text)
            for forbidden in (*DATA_ONLY_FORBIDDEN, "kanban_show"):
                self.assertTrue(forbidden not in text, f"snapshot must be data ({forbidden})")
        self.assertIn("empty", mod._workspace_snapshot(tempfile.mkdtemp()))
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(60):
                Path(tmp, f"file{i:03d}.txt").write_text("x")
            text = mod._workspace_snapshot(tmp)
        self.assertIn("more", text)
        self.assertLess(len(text), 1300)

    def test_git_state_is_bounded_data(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(mod._git_state(tmp), "", "non-git workspace gets no git block")
            _git_repo(tmp)
            Path(tmp, "dirty.txt").write_text("x")
            text = mod._git_state(tmp)
            self.assertIn("# Git state", text)
            self.assertIn("branch:", text)
            self.assertIn("HEAD:", text)
            self.assertIn("dirty.txt", text)
            for forbidden in DATA_ONLY_FORBIDDEN:
                self.assertTrue(forbidden not in text, f"git block must be data ({forbidden})")
        with tempfile.TemporaryDirectory() as tmp:
            _git_repo(tmp)
            for i in range(60):
                Path(tmp, f"file{i:03d}.txt").write_text("x")
            text = mod._git_state(tmp)
        self.assertIn("more", text)
        self.assertLess(len(text), 1300)

    def test_section_excludes_volatile_data(self):
        """The frozen section holds rules only; every fact is per-call."""
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
                with patch.object(mod, "_children", side_effect=AssertionError("no board read in render")):
                    text = mod.render(dict(INFO, cwd=tmp))
        self.assertIn("kanban comments", text)
        self.assertTrue("# Workspace" not in text)
        self.assertTrue("# Git state" not in text)
        self.assertTrue("This task has child cards:" not in text)
        self.assertTrue("kanban_show" not in text)

    def test_per_call_context_refreshes_each_call(self):
        """Dispatcher-style injection: fresh workspace AND git facts on every call."""
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            _git_repo(tmp)
            Path(tmp, "a.txt").write_text("a")
            env = {"HERMES_KANBAN_TASK": "task-1", "HERMES_KANBAN_WORKSPACE": tmp}
            with patch.dict(os.environ, env):
                with patch.object(mod, "_children", return_value=[]):
                    first = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                    self.assertIsInstance(first, dict)
                    tail = first["request"]["messages"][-1]
                    self.assertEqual(tail["role"], "user")
                    self.assertEqual(tail["content"].count("do the task"), 1, "no accumulation")
                    self.assertIn("# Workspace", tail["content"])
                    self.assertIn("# Git state", tail["content"])
                    self.assertIn("`a.txt`", tail["content"])
                    self.assertTrue("`b.txt`" not in tail["content"])
                    for forbidden in DATA_ONLY_FORBIDDEN:
                        self.assertTrue(forbidden not in tail["content"])
                    # A second call with the same request sees the changed workspace and git status.
                    Path(tmp, "b.txt").write_text("b")
                    second = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                    content = second["request"]["messages"][-1]["content"]
                    self.assertIn("`b.txt`", content)
                    self.assertIn("b.txt", content.split("# Git state", 1)[1])
                    self.assertEqual(content.count("# Workspace"), 1, "no accumulation")
                    self.assertEqual(content.count("# Git state"), 1, "no accumulation")

    def test_per_call_context_includes_all_three_blocks(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            _git_repo(tmp)
            Path(tmp, "file.txt").write_text("x")
            env = {"HERMES_KANBAN_TASK": "task-1", "HERMES_KANBAN_WORKSPACE": tmp}
            with patch.dict(os.environ, env):
                with patch.object(mod, "_children", return_value=CHILDREN):
                    result = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
            content = result["request"]["messages"][-1]["content"]
        for heading in ("# Workspace", "# Git state", "This task has child cards:"):
            self.assertIn(heading, content)
            self.assertEqual(content.count(heading), 1)
        for forbidden in DATA_ONLY_FORBIDDEN:
            self.assertTrue(forbidden not in content)
        self.assertLess(len(content), 4000, "aggregate context is bounded")

    def test_per_call_context_omits_absent_blocks(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.txt").write_text("a")
            env = {"HERMES_KANBAN_TASK": "task-1", "HERMES_KANBAN_WORKSPACE": tmp}
            with patch.dict(os.environ, env):
                with patch.object(mod, "_children", return_value=[]):
                    result = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
            content = result["request"]["messages"][-1]["content"]
        self.assertIn("# Workspace", content)
        self.assertTrue("# Git state" not in content)
        self.assertTrue("This task has child cards:" not in content)
        self.assertTrue("kanban_show" not in content)

    def test_per_call_context_fails_open_on_board_error(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HERMES_KANBAN_TASK": "task-1", "HERMES_KANBAN_WORKSPACE": tmp}
            with patch.dict(os.environ, env):
                with patch.object(mod, "_children", side_effect=OSError("board locked")):
                    result = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
            content = result["request"]["messages"][-1]["content"]
        self.assertIn("# Workspace", content)
        self.assertTrue("This task has child cards:" not in content)

    def test_per_call_context_on_tool_turn(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HERMES_KANBAN_TASK": "task-1", "HERMES_KANBAN_WORKSPACE": tmp}
            with patch.dict(os.environ, env):
                with patch.object(mod, "_children", return_value=[]):
                    result = mod._per_call_context(**_request(
                        {"role": "user", "content": "do the task"},
                        {"role": "assistant", "content": ""},
                        {"role": "tool", "content": "some output"}))
        msgs = result["request"]["messages"]
        self.assertEqual(msgs[-1]["role"], "user")
        self.assertIn("# Workspace", msgs[-1]["content"])
        self.assertEqual(msgs[-2]["content"], "some output", "tool result untouched")

    def test_per_call_context_skips_non_worker(self):
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "", "HERMES_KANBAN_WORKSPACE": "/tmp"}):
            self.assertIsNone(mod._per_call_context(**_request({"role": "user", "content": "hi"})))
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
            self.assertIsNone(mod._per_call_context(request={"messages": []}))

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
        self.assertEqual(result, CHILDREN)

    def test_child_guidance_lists_children_and_is_conditional(self):
        """Child IDs/titles now arrive as per-call data, not frozen guidance."""
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HERMES_KANBAN_TASK": "task-1", "HERMES_KANBAN_WORKSPACE": tmp}
            with patch.dict(os.environ, env):
                with patch.object(mod, "_children", return_value=[]):
                    no_children = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                with patch.object(mod, "_children", return_value=CHILDREN):
                    with_children = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
        left = no_children["request"]["messages"][-1]["content"]
        right = with_children["request"]["messages"][-1]["content"]
        self.assertTrue("kanban_show" not in left,
                        "a childless call must not mention kanban_show at all")
        self.assertIn("# Workspace", right)
        self.assertIn("This task has child cards:", right)
        self.assertIn("- t_123456: QA the change", right)
        self.assertIn("- t_abcdef: Release notes", right)
        self.assertIn("kanban_show(task_id=...)", right)
        self.assertIn(" if ", right, "inspection must be conditional, not an order")
        self.assertTrue("inspect them" not in right)
        self.assertTrue("before choosing the terminal action" not in right)
        self.assertIn("review/QA/release", right)
        self.assertGreater(len(right), len(left))

    def test_worker_facing_text_is_silent_about_setup(self):
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1"}):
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
