"""Review regressions against disposable Git repositories and the public CLI."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

import test_task_workspaces


class ReviewTests(unittest.TestCase):
    # Reuse the isolated Git environment and CLI helpers without inheriting other tests.
    run_command = test_task_workspaces.TaskWorkspaceTests.run_command
    ok = test_task_workspaces.TaskWorkspaceTests.ok
    refused = test_task_workspaces.TaskWorkspaceTests.refused
    git = test_task_workspaces.TaskWorkspaceTests.git
    cli = test_task_workspaces.TaskWorkspaceTests.cli
    head = test_task_workspaces.TaskWorkspaceTests.head
    commit = test_task_workspaces.TaskWorkspaceTests.commit
    init = test_task_workspaces.TaskWorkspaceTests.init
    create_args = test_task_workspaces.TaskWorkspaceTests.create_args

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo 'quoted' 工作"
        self.task = self.root / "task"
        self.repos = {"api": self.repo}
        self.repo.mkdir()
        self.task.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CEILING_DIRECTORIES=str(self.root), LC_ALL="C",
        )
        self.git(self.repo, "init", "-b", "dev")
        self.git(self.repo, "config", "user.name", "Review Test")
        self.git(self.repo, "config", "user.email", "review@example.invalid")
        self.base = self.commit(self.repo, "README", "base\n")
        self.branch = "worktree/smoke"
        self.key = f"branch.{self.branch}.workspaceBase"

    def create_repo_workspace(self):
        self.ok(self.cli(*self.create_args("smoke"), cwd=self.repo))
        return self.repo / ".workspace" / "smoke" / "worktree"

    def test_layered_evidence_is_pinned_and_read_only(self):
        # Upstream advancement must not change the committed comparison.
        tree = self.create_repo_workspace()
        tricky = "tab\tline\r\n非ASCII" + os.fsdecode(b"-\xff")
        head = self.commit(tree, tricky, "added\n")
        self.commit(self.repo, "upstream-only", "not in this review\n")
        (tree / "README").write_bytes(b"staged\n")
        (tree / "binary").write_bytes(b"\x00\xff")
        self.git(tree, "add", "README", "binary")
        (tree / "README").write_bytes(b"unstaged\n")
        untracked = os.fsdecode(b"untracked-\xff")
        (tree / untracked).write_bytes(b"not displayed\n")
        index = Path(self.git(tree, "rev-parse", "--git-path", "index"))
        before = index.read_bytes(), index.stat().st_mtime_ns

        result = json.loads(self.ok(self.cli("review", "--json", cwd=tree)))
        self.assertEqual((True, "review", self.base, head, "dev"),
                         tuple(result[k] for k in ("ok", "command", "base", "head", "upstream")))
        self.assertEqual([head], result["committed"]["commits"])
        self.assertEqual([dict(path=tricky, added=1, deleted=0, binary=False)],
                         result["committed"]["files"])
        self.assertEqual([dict(path="README", added=1, deleted=1, binary=False),
                          dict(path="binary", added=None, deleted=None, binary=True)],
                         result["staged"]["files"])
        self.assertEqual([dict(path="README", added=1, deleted=1, binary=False)],
                         result["unstaged"]["files"])
        self.assertEqual([untracked], result["untracked"])
        for layer, expected in (("committed", "+added"), ("staged", "+staged"),
                                ("unstaged", "+unstaged")):
            with self.subTest(layer=layer):
                self.assertEqual({"ok": True, "diagnostics": []}, result["checks"][layer])
                command = shlex.split(result[layer]["diff_command"])
                self.assertIn(str(tree), command)
                self.assertIn(expected, self.ok(self.run_command(self.root, *command)))
        self.assertEqual(before, (index.read_bytes(), index.stat().st_mtime_ns))

    def test_checks_report_findings_without_diff_helpers_or_source(self):
        # Whitespace in every layer is a finding, not a hard error or an inline patch.
        tree = self.create_repo_workspace()
        odd = "+odd\r\n名"
        self.commit(tree, odd, "private committed content \n")
        (tree / "staged.txt").write_bytes(b"private staged content \n\n")
        self.git(tree, "add", "staged.txt")
        (tree / "README").write_bytes(b"<<<<<<< conflict\n")
        self.git(tree, "config", "diff.external", "false")
        self.git(tree, "config", "diff.custom.textconv", "false")
        (self.repo / ".git" / "info" / "attributes").write_text("* diff=custom\n")
        response = self.cli("review", "--json", cwd=tree)
        self.assertEqual(1, response.returncode, response.stderr)
        self.assertNotIn("private ", response.stdout)
        self.assertNotIn("<<<<<<<", response.stdout)
        result = json.loads(response.stdout)
        self.assertFalse(result["ok"])
        for layer, path, message in (("committed", odd, "trailing whitespace"),
                                     ("staged", "staged.txt", "trailing whitespace"),
                                     ("unstaged", "README", "conflict marker")):
            with self.subTest(layer=layer):
                self.assertFalse(result["checks"][layer]["ok"])
                notes = result["checks"][layer]["diagnostics"]
                self.assertEqual((path, 1), (notes[0]["path"], notes[0]["line"]))
                self.assertIn(message, notes[0]["message"])
                if layer == "staged":
                    self.assertEqual(dict(path=path, line=2, message="new blank line at EOF."), notes[1])
                    self.assertEqual(2, len(notes))
                else:
                    self.assertEqual(1, len(notes))

    def test_feature_checkout_without_upstream_has_clean_evidence(self):
        self.ok(self.init())
        self.ok(self.cli(*self.create_args("smoke", self.base), "--repo", "api"))
        options = ("--repo", "api", "--workspace-name", "smoke")
        result = json.loads(self.ok(self.cli("review", *options, "--json")))
        self.assertEqual(self.base, result["head"])
        self.assertEqual(self.base, result["base"])
        self.assertIsNone(result["upstream"])
        self.assertEqual([], result["untracked"])
        for layer in ("committed", "staged", "unstaged"):
            self.assertEqual([], result[layer]["files"])
        self.assertIn("No changes", self.ok(self.cli("review", *options)))

    def test_missing_baseline_or_checkout_is_a_hard_error(self):
        # Neither the current upstream nor NOTES.md can substitute for the recorded SHA.
        tree = self.create_repo_workspace()
        self.git(self.repo, "config", "--unset", self.key)
        args = ("review", "--workspace-name", "smoke", "--json")
        self.refused(self.cli(*args, cwd=self.repo))
        self.git(self.repo, "config", self.key, "dev")
        self.refused(self.cli(*args, cwd=self.repo))
        self.git(self.repo, "config", self.key, self.base)
        self.git(self.repo, "worktree", "remove", str(tree))
        self.refused(self.cli(*args, cwd=self.repo))
