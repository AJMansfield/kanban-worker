#!/usr/bin/env python3
"""The shipped plugin supplies pre-seeded tool calls at the start of a card."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "plugins" / "worker-guidance"
CHILDREN = [{"id": "t_123456", "title": "QA the change"},
            {"id": "t_abcdef", "title": "Release notes"}]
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


def _core_kanban():
    """Load the dispatcher module from the launcher tree the runtime pins."""
    root = Path("/home/hermes/hermes-agent")
    if not (root / "gateway/session_kanban.py").is_file():
        import hermes_cli
        root = Path(hermes_cli.__file__).resolve().parent.parent
    path = root / "gateway" / "session_kanban.py"
    spec = importlib.util.spec_from_file_location("session_kanban_probe", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git_repo(tmp):
    subprocess.run(["git", "init", "-q", tmp], check=True, capture_output=True)
    subprocess.run(["git", "-C", tmp, "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True, capture_output=True)


def _fake_handlers(mod):
    return (patch.object(mod, "_show_result", return_value=SHOW),
            patch.object(mod, "_workspace_result", return_value=TERM),
            patch.object(mod, "_git_result", return_value=TERM),
            patch.object(mod, "_children", return_value=[]))


def _round(mod, task_id="task-1", cwd=""):
    a, b, c, d = _fake_handlers(mod)
    with a, b, c, d:
        return mod.prefill_messages(task_id, cwd)


class _NullContext:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, *a):
        return False


class WorkerGuidanceTests(unittest.TestCase):
    def test_register_registers_nothing(self):
        """No prompt section, no hook, no llm_request middleware: a pure provider."""
        mod = _plugin()
        calls = []
        ctx = type("Ctx", (), {
            "register_system_prompt_section": lambda self, *a, **kw: calls.append("section"),
            "register_middleware": lambda self, *a, **kw: calls.append("middleware"),
            "register_hook": lambda self, *a, **kw: calls.append("hook"),
        })()
        mod.register(ctx)
        self.assertEqual(calls, [])
        self.assertFalse(hasattr(mod, "render"), "no section renderer should ship")
        self.assertFalse(hasattr(mod, "_per_call_context"), "no PS1-style per-call injection")
        src = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("register_middleware", src)
        self.assertNotIn("apply_llm_request_middleware", src)

    def test_provider_is_called_with_task_and_cwd(self):
        """The dispatcher's claim-time contract: (task_id, cwd) -> message rows."""
        mod = _plugin()
        rows = _round(mod, "t_abc", "/w")
        self.assertIsInstance(rows, list)
        self.assertTrue(all(isinstance(r, dict) and r.get("role") for r in rows))
        self.assertEqual(rows[0]["role"], "assistant")

    def test_round_is_a_wire_valid_tool_call_round(self):
        mod = _plugin()
        rows = _round(mod)
        self.assertEqual([r["role"] for r in rows], ["assistant", "tool", "tool", "tool"])
        seed = rows[0]
        self.assertEqual(seed["content"], "")
        calls = seed["tool_calls"]
        self.assertEqual([t["function"]["name"] for t in calls],
                         ["kanban_show", "terminal", "terminal"])
        for t in calls:
            self.assertEqual(t["type"], "function")
            self.assertTrue(t["id"].startswith("call_seed_"))
            json.loads(t["function"]["arguments"])
        self.assertEqual(sorted(t["id"] for t in calls),
                         sorted(r["tool_call_id"] for r in rows[1:]))

    def test_seed_results_are_the_asif_results(self):
        mod = _plugin()
        rows = _round(mod)
        self.assertEqual([r["content"] for r in rows[1:]], [SHOW, TERM, TERM])

    def test_no_subprocess_or_tool_handler_in_workspace_result(self):
        """Efficient means: os.scandir, not terminal_tool or a shell."""
        mod = _plugin()
        src = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("terminal_tool", src)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.txt").write_text("a")
            Path(tmp, "sub").mkdir()
            result = json.loads(mod._workspace_result(tmp))
        self.assertEqual(result["exit_code"], 0)
        self.assertIsNone(result["error"])
        self.assertIn(tmp, result["output"])
        self.assertIn("a.txt", result["output"])
        self.assertIn("sub", result["output"])
        self.assertIn("(dir", result["output"])

    def test_workspace_result_is_bounded_and_fails_open(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(50):
                Path(tmp, f"f{i}.txt").write_text("x")
            result = json.loads(mod._workspace_result(tmp))
            self.assertIn("more", result["output"])
            self.assertLessEqual(len(result["output"]), 4000)
        missing = json.loads(mod._workspace_result("/no/such/workspace"))
        self.assertEqual(missing["exit_code"], 1)
        self.assertTrue(missing["error"])

    def test_show_result_is_a_compact_asif_projection(self):
        mod = _plugin()
        conn = object()
        fake_task = type("Task", (), {"id": "t_1", "title": "Hello", "status": "running",
                                      "assignee": "task-worker", "workspace_kind": "scratch",
                                      "workspace_path": "/w", "body": "LONG BODY" * 50})()
        fake_kb = type("KB", (), {"get_task": staticmethod(lambda c, tid: fake_task),
                                  "child_ids": staticmethod(lambda c, tid: [])})()
        fake_kbc = type("KBC", (), {"connect_closing": staticmethod(lambda: _NullContext(conn))})()
        with patch("hermes_cli.kanban_db", fake_kb, create=True), \
             patch("hermes_cli.kanban_db_connect", fake_kbc, create=True):
            out = json.loads(mod._show_result("t_1", "/w"))
        self.assertEqual(out["task"]["id"], "t_1")
        self.assertEqual(out["worker_context"], "in the task message above")
        self.assertNotIn("LONG BODY", json.dumps(out))
        self.assertNotIn("body", out["task"])

    def test_children_lookup_returns_ids_and_titles(self):
        mod = _plugin()
        conn = object()
        fake_kb = type("KB", (), {
            "child_ids": staticmethod(lambda c, tid: ["t_123456", "t_abcdef"]),
            "get_task": staticmethod(lambda c, tid: type("Task", (), {"title": "QA the change"} if tid == "t_123456" else {"title": "Release notes"})()),
        })()
        fake_kbc = type("KBC", (), {"connect_closing": staticmethod(lambda: _NullContext(conn))})()
        with patch("hermes_cli.kanban_db", fake_kb, create=True), \
             patch("hermes_cli.kanban_db_connect", fake_kbc, create=True):
            self.assertEqual(mod._children("parent-1"), CHILDREN)

    def test_child_guidance_only_when_children_exist(self):
        """Child IDs/titles and the conditional clause live in the seeded result."""
        mod = _plugin()
        conn = object()
        fake_task = type("Task", (), {"id": "t_1", "title": "Hello", "status": "running",
                                      "assignee": "task-worker", "workspace_kind": "scratch",
                                      "workspace_path": "/w"})()
        fake_kb = type("KB", (), {"get_task": staticmethod(lambda c, tid: fake_task),
                                  "child_ids": staticmethod(lambda c, tid: [])})()
        fake_kbc = type("KBC", (), {"connect_closing": staticmethod(lambda: _NullContext(conn))})()
        with patch("hermes_cli.kanban_db", fake_kb, create=True), \
             patch("hermes_cli.kanban_db_connect", fake_kbc, create=True):
            with patch.object(mod, "_children", return_value=[]):
                no_children = json.loads(mod._show_result("t_1", "/w"))
            with patch.object(mod, "_children", return_value=CHILDREN):
                with_children = json.loads(mod._show_result("t_1", "/w"))
        self.assertNotIn("child_guidance", no_children)
        self.assertEqual(with_children["children"], CHILDREN)
        clause = with_children["child_guidance"]
        self.assertIn("kanban_show(task_id=...)", clause)
        self.assertIn(" if ", clause, "inspection stays conditional, not an order")
        self.assertIn("review/QA/release", clause)

    def test_git_seed_is_unconditional(self):
        """The synthetic git call is always present, even on a non-repo workspace.

        Git-workflow guidance in SOUL.md makes a worker check git first on a
        scratch workspace; seeding that call (with an honest non-repo result)
        removes the reason to re-derive it.
        """
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            plain = _round(mod, cwd=tmp)
            self.assertEqual(len(plain[0]["tool_calls"]), 3)
            self.assertEqual(len(plain[1:]), 3)
            self.assertIn("git status", plain[0]["tool_calls"][2]["function"]["arguments"])
            _git_repo(tmp)
            git = _round(mod, cwd=tmp)
            calls = git[0]["tool_calls"]
            self.assertEqual(len(calls), 3)
            self.assertEqual(len(git[1:]), 3)
            self.assertIn("git status", calls[2]["function"]["arguments"])

    def test_git_result_is_efficient_and_bounded(self):
        mod = _plugin()
        with tempfile.TemporaryDirectory() as tmp:
            _git_repo(tmp)
            out = json.loads(mod._git_result(tmp))
        self.assertEqual(out["exit_code"], 0)
        self.assertIn("branch:", out["output"])
        self.assertIn("HEAD:", out["output"])
        self.assertLess(len(out["output"]), 4000)
        with tempfile.TemporaryDirectory() as plain:
            out = json.loads(mod._git_result(plain))
        self.assertEqual(out["exit_code"], 128)
        self.assertIn("not a git repository", out["output"])

    def test_result_is_bounded_and_fails_open(self):
        mod = _plugin()
        with patch.object(mod, "_show_result", return_value="x" * 20000), \
             patch.object(mod, "_workspace_result", side_effect=OSError("gone")), \
             patch.object(mod, "_children", return_value=[]):
            rows = mod.prefill_messages("task-1", "")
        self.assertIn("truncated", rows[1]["content"])
        self.assertLess(len(rows[1]["content"]), 4200)
        self.assertTrue(rows[2]["content"], "a failed result still gets a paired row")
        self.assertEqual(len(rows), 4)
        self.assertTrue(rows[3]["content"], "the git result is seeded on a non-repo workspace too")

    def test_core_claim_hook_generates_the_prefill_file(self):
        """End-to-end on the patched core: claim-time provider -> frozen file path."""
        sk = _core_kanban()
        self.assertTrue(hasattr(sk, "_kanban_prefill"))
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "profile"
            (home / "plugins" / "worker-guidance").mkdir(parents=True)
            (home / "plugins" / "worker-guidance" / "__init__.py").write_text(
                (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8"), encoding="utf-8")
            (home / "config.yaml").write_text(
                "agent:\n  kanban_prefill_provider: worker-guidance\n", encoding="utf-8")
            task = type("Task", (), {"id": "t_test", "assignee": "task-worker",
                                     "workspace_path": tmp})()
            with patch("hermes_cli.profiles.resolve_profile_env", return_value=str(home)):
                dest = sk._kanban_prefill(task, tmp)
            self.assertIsNotNone(dest)
            rows = json.loads(Path(dest).read_text(encoding="utf-8"))
            self.assertEqual(rows[0]["role"], "assistant")
            self.assertEqual(len(rows), 4)
            self.assertEqual(sorted(t["id"] for t in rows[0]["tool_calls"]),
                             sorted(r["tool_call_id"] for r in rows[1:]))

    def test_worker_facing_text_is_silent_about_setup(self):
        """SOUL.md is the only worker-facing prose; child text stays conditional."""
        mod = _plugin()
        soul = (ROOT / "SOUL.md").read_text(encoding="utf-8").lower()
        for forbidden in ("kanban_show()", "call `kanban_show`", "orient", "injected",
                          "first message", "$hermes_kanban_workspace", "cd "):
            self.assertTrue(forbidden not in soul, f"worker prompt still names {forbidden!r}")
        self.assertIn(" if ", mod._CHILD_NOTE, "inspection stays conditional")
        self.assertIn("kanban_show(task_id=...)", mod._CHILD_NOTE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
