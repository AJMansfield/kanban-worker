#!/usr/bin/env python3
"""The shipped plugin owns the decision about which context a worker sees."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "plugins" / "worker-guidance"

CHILDREN = [("t_123456", "QA the change"), ("t_abcdef", "Release notes")]
DATA_ONLY_FORBIDDEN = ("pwd", "ls -la", "cd ", "git status", "git -C")
SHOW = "SHOW_RESULT_SENTINEL"
TERM = "TERMINAL_RESULT_SENTINEL"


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


def _fake_handlers(mod, *, term=None):
    """Replace only the two real tool-handler adapters; keep the assembly logic real."""
    return (patch.object(mod, "_show_result", return_value=SHOW),
            patch.object(mod, "_terminal_result", side_effect=term or (lambda cmd, cwd: TERM)),
            patch.object(mod, "_children", return_value=[]))


def _seed_rows(msgs):
    """(assistant turn, tool results) from the injected seed round."""
    assistant = [m for m in msgs if m.get("role") == "assistant" and m.get("tool_calls")]
    return assistant, [m for m in msgs if m.get("role") == "tool" and
                       str(m.get("tool_call_id", "")).startswith("call_seed_")]


class WorkerGuidanceTests(unittest.TestCase):
    def test_register_only_per_call_middleware(self):
        """No frozen plugin section: SOUL.md owns worker identity and lifecycle."""
        mod = _plugin()
        sections, middleware = [], []
        ctx = type("Ctx", (), {
            "register_system_prompt_section": lambda self, *a, **kw: sections.append((a, kw)),
            "register_middleware": lambda self, *a, **kw: middleware.append((a, kw)),
        })()
        mod.register(ctx)
        self.assertEqual(sections, [], "a frozen guidance section is redundant with SOUL.md")
        self.assertEqual(len(middleware), 1)
        self.assertEqual(middleware[0][0][0], "llm_request")
        self.assertTrue(callable(middleware[0][0][1]))
        self.assertFalse(hasattr(mod, "render"), "no section renderer should ship")

    def test_no_context_outside_a_worker(self):
        mod = _plugin()
        with patch.dict(os.environ, {"HERMES_KANBAN_TASK": ""}):
            self.assertIsNone(mod._per_call_context(**_request({"role": "user", "content": "hi"})))

    def test_worker_identity_comes_from_owned_task(self):
        # Regression: agent.session_id is a `local-...` session id; the task id
        # lives in HERMES_KANBAN_TASK. Middleware must use owned_kanban_task().
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1",
                                        "HERMES_KANBAN_WORKSPACE": tmp}):
                a, b, c = _fake_handlers(mod)
                with a, b, c:
                    result = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
        self.assertIsInstance(result, dict)
        msgs = result["request"]["messages"]
        self.assertEqual(msgs[0]["content"], "do the task")
        assistant, tools = _seed_rows(msgs)
        self.assertEqual(len(assistant), 1)
        self.assertEqual(len(tools), 2)

    def test_seed_round_is_a_valid_tool_call_round(self):
        """Every tool_call has exactly one matching result: a wire-valid pair."""
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1",
                                        "HERMES_KANBAN_WORKSPACE": tmp}):
                a, b, c = _fake_handlers(mod)
                with a, b, c:
                    result = mod._per_call_context(**_request(
                        {"role": "system", "content": "sys"},
                        {"role": "user", "content": "task"},
                        {"role": "assistant", "content": "later"},
                        {"role": "tool", "content": "real result"}))
        msgs = result["request"]["messages"]
        assistant, tools = _seed_rows(msgs)
        self.assertEqual(len(assistant), 1)
        seed = assistant[0]
        self.assertEqual(seed["content"], "")
        calls = seed["tool_calls"]
        names = [t["function"]["name"] for t in calls]
        self.assertEqual(names, ["kanban_show", "terminal"])
        for t in calls:
            self.assertEqual(t["type"], "function")
            self.assertTrue(t["id"].startswith("call_seed_"))
            json.loads(t["function"]["arguments"])
        self.assertEqual(sorted(t["id"] for t in calls),
                         sorted(m["tool_call_id"] for m in tools))
        # Seed sits immediately after the first user row; stored history after it is untouched.
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["role"], "user")
        self.assertIs(msgs[2], seed)
        self.assertEqual([m["role"] for m in msgs[3:]],
                         ["tool", "tool", "assistant", "tool"])
        self.assertEqual(msgs[-1]["content"], "real result")

    def test_seed_results_are_real_handler_outputs(self):
        """The results are genuine tool outputs, not invented summaries."""
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1",
                                        "HERMES_KANBAN_WORKSPACE": tmp}):
                a, b, c = _fake_handlers(mod)
                with a, b, c:
                    result = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
        _, tools = _seed_rows(result["request"]["messages"])
        self.assertEqual([m["content"] for m in tools], [SHOW, TERM])

    def test_adapters_call_the_real_tool_handlers(self):
        mod = _plugin()
        fake_kb = type("KBTools", (), {"_handle_show": staticmethod(
            lambda args: "REAL_SHOW " + args["task_id"])})()
        fake_term = type("TermTools", (), {"terminal_tool": staticmethod(
            lambda command, **kw: "REAL_TERM " + command)})()
        with patch.dict(sys.modules, {"tools.kanban_tools": fake_kb,
                                     "tools.terminal_tool": fake_term}):
            self.assertEqual(mod._show_result("t_1"), "REAL_SHOW t_1")
            self.assertEqual(mod._terminal_result("pwd && ls -la", "/w"),
                             "REAL_TERM pwd && ls -la")

    def test_seed_round_refreshes_each_call_without_accumulating(self):
        """The real terminal handler runs each call, so the listing is fresh."""
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.txt").write_text("a")
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1",
                                        "HERMES_KANBAN_WORKSPACE": tmp}):
                with patch.object(mod, "_show_result", return_value=SHOW), \
                     patch.object(mod, "_children", return_value=[]):
                    first = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                    _, tools = _seed_rows(first["request"]["messages"])
                    self.assertIn("a.txt", tools[1]["content"])
                    self.assertTrue("b.txt" not in tools[1]["content"])
                    Path(tmp, "b.txt").write_text("b")
                    second = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                    assistant, tools2 = _seed_rows(second["request"]["messages"])
                    self.assertIn("b.txt", tools2[1]["content"])
                    self.assertEqual(len(assistant), 1, "no accumulation")
                    self.assertEqual(len(tools2), 2, "no accumulation")
                    self.assertEqual(second["request"]["messages"][0]["content"], "do the task")

    def test_git_seed_only_for_git_workspaces(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1",
                                        "HERMES_KANBAN_WORKSPACE": tmp}):
                a, b, c = _fake_handlers(mod)
                with a, b, c:
                    plain = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                plain_calls = _seed_rows(plain["request"]["messages"])[0][0]["tool_calls"]
                self.assertEqual(len(plain_calls), 2)
                _git_repo(tmp)
                a, b, c = _fake_handlers(mod)
                with a, b, c:
                    git = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                git_calls = _seed_rows(git["request"]["messages"])[0][0]["tool_calls"]
                self.assertEqual(len(git_calls), 3)
                self.assertEqual(len(_seed_rows(git["request"]["messages"])[1]), 3)
                self.assertIn("git status", git_calls[2]["function"]["arguments"])

    def test_seed_result_is_bounded_and_fails_open(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1",
                                        "HERMES_KANBAN_WORKSPACE": tmp}):
                with patch.object(mod, "_show_result", return_value="x" * 20000), \
                     patch.object(mod, "_terminal_result", side_effect=OSError("gone")), \
                     patch.object(mod, "_children", return_value=[]):
                    result = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                _, tools = _seed_rows(result["request"]["messages"])
                self.assertIn("truncated", tools[0]["content"])
                self.assertLess(len(tools[0]["content"]), 12100)
                self.assertTrue(tools[1]["content"], "a failed handler still gets a paired result")

    def test_per_call_context_on_tool_turn(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1",
                                        "HERMES_KANBAN_WORKSPACE": tmp}):
                a, b, c = _fake_handlers(mod)
                with a, b, c:
                    result = mod._per_call_context(**_request(
                        {"role": "user", "content": "do the task"},
                        {"role": "assistant", "content": ""},
                        {"role": "tool", "content": "some output"}))
        msgs = result["request"]["messages"]
        self.assertEqual(msgs[-1]["content"], "some output", "stored tool result untouched")
        self.assertIs(_seed_rows(msgs)[0][0], msgs[1])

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
            self.assertEqual(mod._children("parent-1"), CHILDREN)

    def test_child_guidance_lists_children_and_is_conditional(self):
        """Child IDs/titles arrive as a conditional trailing data block."""
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HERMES_KANBAN_TASK": "task-1",
                                        "HERMES_KANBAN_WORKSPACE": tmp}):
                with patch.object(mod, "_show_result", return_value=SHOW), \
                     patch.object(mod, "_terminal_result", return_value=TERM), \
                     patch.object(mod, "_children", return_value=[]):
                    no_children = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
                with patch.object(mod, "_show_result", return_value=SHOW), \
                     patch.object(mod, "_terminal_result", return_value=TERM), \
                     patch.object(mod, "_children", return_value=CHILDREN):
                    with_children = mod._per_call_context(**_request({"role": "user", "content": "do the task"}))
        left = no_children["request"]["messages"]
        right = with_children["request"]["messages"]
        self.assertEqual([m["role"] for m in left], ["user", "assistant", "tool", "tool"])
        self.assertEqual(right[-1]["role"], "user")
        clause = right[-1]["content"]
        self.assertTrue("kanban_show" not in clause or "kanban_show(task_id=...)" in clause)
        self.assertIn("This task has child cards:", clause)
        self.assertIn("- t_123456: QA the change", clause)
        self.assertIn("- t_abcdef: Release notes", clause)
        self.assertIn("kanban_show(task_id=...)", clause)
        self.assertIn(" if ", clause, "inspection must be conditional, not an order")
        self.assertTrue("inspect them" not in clause)
        self.assertTrue("before choosing the terminal action" not in clause)
        self.assertIn("review/QA/release", clause)

    def test_worker_facing_text_is_silent_about_setup(self):
        """SOUL.md is the only worker-facing prose; the child block is data-only."""
        mod = _plugin()
        combined = (ROOT / "SOUL.md").read_text(encoding="utf-8").lower()
        for forbidden in ("kanban_show()", "call `kanban_show`", "orient", "injected",
                          "first message", "$hermes_kanban_workspace", "cd "):
            self.assertTrue(forbidden not in combined, f"worker prompt still names {forbidden!r}")
        clause = mod._children_clause(CHILDREN).lower()
        for forbidden in DATA_ONLY_FORBIDDEN:
            self.assertTrue(forbidden.lower() not in clause, f"child block carries {forbidden!r}")
        self.assertIn(" if ", clause, "inspection stays conditional, not an order")


class _NullContext:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, *a):
        return False


if __name__ == "__main__":
    unittest.main(verbosity=2)
