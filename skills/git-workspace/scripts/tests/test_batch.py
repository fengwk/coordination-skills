"""Batch-create behavior against disposable local Git repositories."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "git-workspace-cli"


class BatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "source repo"
        self.repo.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CEILING_DIRECTORIES=str(self.root),
        )
        self.git("init", "-b", "dev")
        self.git("config", "user.name", "Batch Test")
        self.git("config", "user.email", "batch@example.invalid")
        self.hooks = self.root / "hooks"
        self.hooks.mkdir()
        self.git("config", "core.hooksPath", str(self.hooks))
        self.git("commit", "--allow-empty", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.workspaces = self.repo / ".workspace"

    def run_command(self, *args, cwd=None, input=None):
        return subprocess.run(
            args, cwd=cwd or self.repo, env=self.env, input=input,
            capture_output=True, encoding="utf-8", timeout=30,
        )

    def check(self, result, code=0):
        self.assertEqual(code, result.returncode, f"{result.args!r}\n{result.stdout}{result.stderr}")
        return result.stdout

    def git(self, *args, cwd=None):
        return self.check(self.run_command("git", *args, cwd=cwd)).strip()

    def item(self, name, **fields):
        return {"name": name, "base_ref": "dev", "goal": f"Build {name}",
                "acceptance": ["Behavior verified"], **fields}

    def batch(self, items, *args, cwd=None):
        return self.run_command(str(CLI), "create", "--batch", "-", *args,
                                cwd=cwd, input=json.dumps(items))

    def hook(self, body):
        script = self.hooks / "post-checkout"
        script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        script.chmod(0o755)

    def test_file_batch_records_metadata_and_existing_parent_context(self):
        # Batch workspaces keep the same metadata as their single-created parent.
        self.check(self.run_command(str(CLI), "create", "--workspace-name", "parent",
                                    "--base-ref", "dev", "--goal", "Parent",
                                    "--acceptance", "Parent verified"))
        plan = self.repo / "create plan.json"
        plan.write_text(json.dumps([
            self.item("child", base_ref="worktree/parent", boundary=["Only src"], context=["Known fact"]),
            self.item("other", base_ref=self.base),
        ]), encoding="utf-8")
        report = json.loads(self.check(self.run_command(str(CLI), "create", "--batch", plan.name, "--json")))
        self.assertTrue(report["ok"])
        self.assertEqual("create", report["command"])
        self.assertIsNone(report["failed"])
        self.assertEqual([], report["not_attempted"])
        self.assertEqual(["child", "other"], [entry["name"] for entry in report["created"]])
        for entry in report["created"]:
            root = self.workspaces / entry["name"]
            self.assertEqual(str(root / "worktree"), entry["worktree"])
            self.assertEqual(str(root / "NOTES.md"), entry["notes"])
            self.assertEqual(f"worktree/{entry['name']}", entry["branch"])
            self.assertEqual(self.base, entry["base"])
            self.assertEqual(self.base, self.git("rev-parse", "HEAD", cwd=entry["worktree"]))
            self.assertEqual(self.base, self.git("config", f"branch.{entry['branch']}.workspaceBase"))
        notes = (self.workspaces / "child" / "NOTES.md").read_text(encoding="utf-8")
        for expected in ("../parent/NOTES.md", "Build child", "Behavior verified", "Only src", "Known fact"):
            self.assertIn(expected, notes)
        self.assertEqual("worktree/parent", self.git("rev-parse", "--abbrev-ref", "worktree/child@{upstream}"))

    def test_invalid_later_item_never_creates_first_workspace(self):
        # Validate the entire plan against the repository as it stood before execution.
        self.git("branch", "worktree/existing")
        self.git("branch", "worktree/nested/child")
        self.git("tag", "tag-only")
        self.workspaces.mkdir()
        (self.workspaces / "occupied").mkdir()
        (self.workspaces / "dangling").symlink_to(self.root / "missing")
        branches_before = self.git("for-each-ref", "refs/heads")
        for invalid in (
            [], self.item("first"), self.item("First"), self.item("../escape"), self.item("bad.lock"),
            self.item("bad", repo="api"), self.item("bad", base_ref=" "),
            self.item("bad", base_ref="HEAD"), self.item("bad", base_ref="@"),
            self.item("bad", base_ref="tag-only"), self.item("bad", base_ref="dev~0"),
            self.item("bad", goal=" "), self.item("bad", acceptance=[]),
            self.item("bad", acceptance=[0]), self.item("bad", boundary="scope"),
            self.item("bad", context=[" "]), self.item("bad", base_ref="worktree/first"),
            self.item("bad", base_ref="missing"), self.item("existing"), self.item("EXISTING"),
            self.item("nested"), self.item("NESTED"),
            self.item("occupied"), self.item("OCCUPIED"), self.item("dangling"),
        ):
            with self.subTest(invalid=invalid):
                result = self.batch([self.item("first"), invalid])
                self.check(result, 2)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse((self.workspaces / "first").exists())
                self.assertEqual(branches_before, self.git("for-each-ref", "refs/heads"))

    def test_batch_freezes_bases_before_first_checkout(self):
        # Even a ref moved by the first checkout cannot change the second base.
        self.git("checkout", "--detach")
        self.git("commit", "--allow-empty", "-m", "moved base")
        moved = self.git("rev-parse", "HEAD")
        self.hook(f"git update-ref refs/heads/dev {moved}")
        result = self.batch([self.item("first"), self.item("second")], "--json")
        report = json.loads(self.check(result))
        self.assertEqual([self.base, self.base], [entry["base"] for entry in report["created"]])
        self.assertEqual(moved, self.git("rev-parse", "dev"))
        self.assertEqual(self.base, self.git("rev-parse", "worktree/second"))

    def test_checkout_failure_stops_batch_and_preserves_workspaces(self):
        # A real checkout failure after creating Git state is not rolled back or retried.
        self.hook('case "$PWD" in */second/worktree) exit 1;; esac')
        result = self.batch([self.item(name) for name in ("first", "second", "third")], "--json")
        report = json.loads(self.check(result, 1))
        self.assertFalse(report["ok"])
        self.assertEqual(["first"], [entry["name"] for entry in report["created"]])
        self.assertEqual("second", report["failed"]["name"])
        self.assertIn("Creation incomplete", report["failed"]["error"])
        self.assertEqual(["third"], report["not_attempted"])
        self.assertTrue((self.workspaces / "first" / "NOTES.md").is_file())
        self.assertEqual(self.base, self.git("rev-parse", "worktree/second"))
        self.assertTrue((self.workspaces / "second" / "worktree").is_dir())
        self.assertFalse((self.workspaces / "second" / "NOTES.md").exists())
        self.assertFalse((self.workspaces / "third").exists())
        self.assertNotIn("refs/heads/worktree/third", self.git("for-each-ref", "refs/heads"))

    def test_independent_root_requires_selector_for_multi_repo_batch(self):
        root = self.root / "workspace root"
        root.mkdir()
        web = self.root / "web repo"
        web.mkdir()
        self.git("init", "-b", "dev", cwd=web)
        self.git("-c", "user.name=Batch Test", "-c", "user.email=batch@example.invalid",
                 "-c", f"core.hooksPath={self.hooks}", "commit", "--allow-empty", "-m", "web base", cwd=web)
        self.check(self.run_command(
            str(CLI), "init", "--repo", f"api={self.repo}", "--repo", f"web={web}", cwd=root
        ))
        items = [self.item("first"), self.item("second")]
        self.check(self.batch(items, cwd=root), 2)
        for name in ("first", "second"):
            self.assertFalse((root / ".workspace" / name).exists())
        for repo in (self.repo, web):
            self.assertEqual("", self.git("branch", "--list", "worktree/*", cwd=repo))

        output = self.check(self.batch(items, "--repo", "api", cwd=root))
        for name in ("first", "second"):
            workspace = root / ".workspace" / name
            tree = workspace / "worktree"
            self.assertIn(str(tree), output)
            self.assertTrue((workspace / "NOTES.md").is_file())
            self.assertEqual(f"worktree/{name}", self.git("branch", "--show-current", cwd=tree))
            self.assertEqual(self.base, self.git("rev-parse", "HEAD", cwd=tree))
        self.assertEqual("", self.git("branch", "--list", "worktree/*", cwd=web))
        self.assertFalse(self.workspaces.exists())
        self.assertFalse((web / ".workspace").exists())
