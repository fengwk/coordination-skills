"""Lifecycle tests use disposable repositories, never the caller's Git state."""

from __future__ import annotations

import errno
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

CLI = Path(__file__).parents[1] / "git-workspace-cli"
IMPLEMENTATION = CLI.with_name("git_workspace.py")
spec = importlib.util.spec_from_file_location("workspace_cli", IMPLEMENTATION)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


@unittest.skipIf(os.name == "nt", "Launcher tests require a POSIX shell")
class StartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def link_uv(self):
        # uv may pick its own managed Python; the linked interpreter keeps the tests offline.
        uv = shutil.which("uv")
        self.assertIsNotNone(uv, "uv is required to run the CLI")
        (self.bin / "uv").symlink_to(uv)
        (self.bin / "python3").symlink_to(sys.executable)

    def invoke(self, *args, cli=CLI):
        return subprocess.run(
            [str(cli), *args],
            cwd=self.root,
            env=dict(os.environ, PATH=str(self.bin), PYTHONDONTWRITEBYTECODE="1"),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_launcher_reports_missing_uv(self):
        # Without uv the shell entrypoint must report an actionable error itself.
        result = self.invoke("list")
        self.assertEqual(2, result.returncode)
        self.assertEqual(
            "Error: uv is required; install it from https://docs.astral.sh/uv/ and ensure uv is on PATH.\n",
            result.stderr,
        )
        self.assertEqual("", result.stdout)
        self.assertFalse((self.root / ".workspace").exists())

    def test_launcher_reports_missing_git_before_repository_access(self):
        # An available runtime but absent Git must not produce a raw OS exception.
        self.link_uv()
        result = self.invoke("list")
        self.assertEqual(2, result.returncode)
        self.assertEqual(
            "Error: Git is required; install it and ensure git is on PATH.\n",
            result.stderr,
        )
        self.assertEqual("", result.stdout)
        self.assertFalse((self.root / ".workspace").exists())

    def test_help_works_without_git_from_skill_path_with_spaces(self):
        # Help is available without a repository or Git; launcher paths must stay quoted.
        self.link_uv()
        scripts = self.root / "skill with spaces" / "scripts"
        scripts.mkdir(parents=True)
        launcher = scripts / CLI.name
        shutil.copy2(CLI, launcher)
        shutil.copy2(IMPLEMENTATION, scripts / IMPLEMENTATION.name)
        result = self.invoke("integrate", "--help", cli=launcher)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("--expected-target", result.stdout)
        self.assertIn("--expected-head", result.stdout)
        self.assertEqual("", result.stderr)

    def test_help_uses_public_entrypoint_name(self):
        # Root and subcommand help must name the supported CLI, not its implementation.
        self.link_uv()
        for command in ((), ("integrate",), ("release",)):
            with self.subTest(command=command):
                result = self.invoke(*command, "--help")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertTrue(
                    result.stdout.startswith("usage: git-workspace-cli "), result.stdout
                )
                self.assertNotIn("git_workspace.py", result.stdout)

    def test_launcher_ignores_caller_python_setup(self):
        # Caller modules, PYTHONPATH and a Python pin must not change the CLI's runtime.
        self.link_uv()
        (self.root / "json.py").write_text(
            "raise RuntimeError('Caller module must not be imported')\n"
        )
        (self.root / ".python-version").write_text("3.1\n")
        with patch.dict(os.environ, PYTHONPATH=str(self.root), UV_PYTHON_DOWNLOADS="never"):
            result = self.invoke("--help")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(result.stdout.startswith("usage: git-workspace-cli "))
        self.assertEqual("", result.stderr)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / "repo with spaces"
        self.repo.mkdir()
        # Never inherit Git redirection that could send a test to the caller's repository.
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("GIT_")
        }
        environment.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_TERMINAL_PROMPT="0",
        )
        self.env = patch.dict(os.environ, environment, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git("init", "-b", "dev")
        self.git("config", "user.name", "Workspace Test")
        self.git("config", "user.email", "workspace@example.invalid")
        self.git("config", "gc.auto", "0")
        self.git("config", "maintenance.auto", "false")
        (self.repo / "README.md").write_text("base\n")
        self.git("add", "README.md")
        self.git("commit", "-m", "base")
        self.base = self.head()

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    def head(self, ref="HEAD"):
        return self.git("rev-parse", ref)

    def cli(self, *args, cwd=None):
        # In-process calls permit deterministic failure injection and coverage.
        previous = Path.cwd()
        out, err = io.StringIO(), io.StringIO()
        try:
            os.chdir(cwd or self.repo)
            with redirect_stdout(out), redirect_stderr(err):
                code = module.main(list(args))
        finally:
            os.chdir(previous)
        return subprocess.CompletedProcess(args, code, out.getvalue(), err.getvalue())

    def ok(self, result):
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def create(self, name="task", base="dev"):
        result = self.cli(
            "create",
            "--workspace-name",
            name,
            "--base-ref",
            base,
            "--goal",
            "Implement a bounded task",
            "--acceptance",
            "Behavior verified",
            "--context",
            "Known fact",
        )
        self.ok(result)
        return self.repo / ".workspace" / name

    def commit(self, tree, name="feature.txt", content="feature\n"):
        (tree / name).write_text(content)
        self.git("add", "--", name, cwd=tree)
        self.git("commit", "-m", f"add {name}", cwd=tree)
        return self.git("rev-parse", "HEAD", cwd=tree)

    def integrate(self, name="task", target="dev", base=None, head=None):
        return self.cli(
            "integrate",
            "--workspace-name",
            name,
            "--target",
            target,
            "--expected-target",
            base or self.base,
            "--expected-head",
            head or self.head(f"worktree/{name}"),
        )

    def plan(self, name="task", target=None):
        args = ["release", "--workspace-name", name]
        if target:
            args.extend(["--merged-into", target])
        result = self.cli(*args)
        self.ok(result)
        return shlex.split(result.stdout.splitlines()[-1])[1:], result.stdout

    def release(self, name="task", target=None):
        args, _ = self.plan(name, target)
        result = self.cli(*args)
        self.ok(result)
        return result

    def archive(self, name="task"):
        paths = list((self.repo / ".workspace" / ".archives").glob(f"*-{name}"))
        self.assertEqual(1, len(paths))
        return paths[0]

    def assert_branch(self, branch, exists=True):
        code = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
            cwd=self.repo,
            check=False,
        ).returncode
        self.assertEqual(0 if exists else 1, code)

    def test_create_is_local_and_records_exact_baseline(self):
        # Local exclusion must not dirty the main checkout.
        root = self.create()
        self.assertEqual("", self.git("status", "--porcelain"))
        self.assertFalse((self.repo / ".gitignore").exists())
        text = (root / "NOTES.md").read_text()
        self.assertIn(f"- Baseline: `dev` at `{self.base}`, branch `worktree/task`", text)
        self.assertIn("## Context\n\n- Known fact", text)
        self.assertIn("## Progress\n\n- (not started)", text)
        self.assertIn("## Delivery\n\n- (not delivered)", text)
        self.assertNotIn("Shared context", text)
        self.assertEqual(["NOTES.md", "worktree"], sorted(path.name for path in root.iterdir()))
        self.assertEqual(self.base, self.head("worktree/task"))
        self.assertEqual("dev", self.git("rev-parse", "--abbrev-ref", "worktree/task@{upstream}"))
        self.assertEqual(self.base, self.git("config", "--get", "branch.worktree/task.workspaceBase"))

    def test_create_reuses_existing_ignore_without_edit(self):
        # Existing repository conventions remain untouched.
        ignore = self.repo / ".gitignore"
        ignore.write_text(".workspace/\n")
        self.git("add", ".gitignore")
        self.git("commit", "-m", "ignore workspaces")
        self.create()
        self.assertEqual(".workspace/\n", ignore.read_text())
        self.assertNotIn("/.workspace/", (self.repo / ".git/info/exclude").read_text())

    def test_create_excludes_storage_even_when_one_child_is_unignored(self):
        # Ignoring most children is not enough: the real workspace may be an exception.
        rules = "/.workspace/*\n!/.workspace/task/\n"
        self.commit(self.repo, ".gitignore", rules)
        root = self.create()
        self.assertTrue((root / "NOTES.md").is_file())
        self.assertEqual("", self.git("status", "--porcelain", "--untracked-files=all"))
        self.assertEqual(rules, (self.repo / ".gitignore").read_text())

    def test_init_rejects_visible_storage_without_removing_existing_directory(self):
        # A higher-priority negation must stop init before it writes locks or bindings.
        self.commit(self.repo, ".gitignore", "!/.workspace/\n/.workspace/*\n!/.workspace/config.json\n")
        storage = self.repo / ".workspace"
        storage.mkdir()
        peer = self.repo.parent / "peer"
        peer.mkdir()
        self.git("init", "-b", "dev", cwd=peer)
        result = self.cli("init", "--repo", str(peer))
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertIn("override /.workspace/", result.stderr)
        self.assertEqual([], list(storage.iterdir()))

    def test_create_ignores_workspace_when_gitignore_hides_dotfiles_only(self):
        # Dotfile ignore patterns must not trick ignore_workspace into leaving .workspace/ untracked.
        exclude = self.repo / ".git/info/exclude"
        original_exclude = exclude.read_bytes()
        ignore = self.repo / ".gitignore"
        ignore.write_text(".*\n!*/\n!.gitignore\n")
        self.git("add", ".gitignore")
        self.git("commit", "-m", "unignore directories over dotfiles")
        blocked = self.cli(
            "create", "--workspace-name", "blocked", "--base-ref", "dev",
            "--goal", "task", "--acceptance", "verified",
        )
        self.assertEqual(2, blocked.returncode, blocked.stdout + blocked.stderr)
        self.assertIn("override /.workspace/", blocked.stderr)
        self.assertFalse((self.repo / ".workspace").exists())
        self.assertEqual("", self.git("status", "--porcelain"))

        # Start from a clean exclude file: a dotfile pattern without !*/ must still add /.workspace/.
        exclude.write_bytes(original_exclude)
        self.assertNotIn("/.workspace/", exclude.read_text())
        ignore.write_text(".ignore*\n")
        self.git("add", ".gitignore")
        self.git("commit", "-m", "ignore dot-ignore files")
        self.base = self.head()
        root = self.create()
        self.assertEqual("", self.git("status", "--porcelain"))
        self.assertIn("/.workspace/", exclude.read_text())
        commit = self.commit(root / "worktree")
        self.ok(self.integrate(head=commit))
        self.assertEqual(commit, self.head("dev"))

    def test_create_clears_leftover_branch_config_on_reuse(self):
        # Stale branch config from a manually deleted branch must not break or misconfigure a fresh workspace.
        self.git("config", "branch.worktree/reused.remote", ".")
        self.git("config", "branch.worktree/reused.merge", "refs/heads/dev")
        self.git("config", "--add", "branch.worktree/reused.workspaceBase", "0" * 40)
        self.git("config", "--add", "branch.worktree/reused.workspaceBase", "1" * 40)
        self.create("reused", base=self.base)
        status = self.cli("status", "--workspace-name", "reused", "--json")
        self.ok(status)
        ws = json.loads(status.stdout)["workspace"]
        self.assertEqual(self.base, ws["base"])
        self.assertIsNone(ws["upstream"])
        self.assertFalse(ws["upstream_configured"])
        self.assertEqual([], ws["problems"])
        self.ok(self.cli("review", "--workspace-name", "reused", "--json"))

    def test_create_rejects_invalid_names_and_empty_contract(self):
        # Path and ref validation must precede workspace creation.
        for name in (
            "../outside",
            ".archives",
            "config.json",
            "a..b",
            "a/b",
            "a.lock",
            "bad.",
        ):
            with self.subTest(name=name):
                result = self.cli(
                    "create",
                    "--workspace-name",
                    name,
                    "--base-ref",
                    "dev",
                    "--goal",
                    "task",
                    "--acceptance",
                    "verified",
                )
                self.assertEqual(2, result.returncode)
        for option in ("--goal", "--acceptance"):
            args = [
                "create",
                "--workspace-name",
                "empty",
                "--base-ref",
                "dev",
                "--goal",
                "task",
                "--acceptance",
                "verified",
            ]
            args[args.index(option) + 1] = " "
            self.assertEqual(2, self.cli(*args).returncode)
        self.assertFalse((self.repo / ".workspace").exists())

    def test_create_refuses_existing_workspace_and_branch(self):
        # A collision must not reset code or persistent records.
        root = self.create()
        (root / "extra.txt").write_text("keep")
        args = [
            "create",
            "--workspace-name",
            "task",
            "--base-ref",
            "dev",
            "--goal",
            "other",
            "--acceptance",
            "other",
        ]
        self.assertEqual(2, self.cli(*args).returncode)
        self.assertEqual("keep", (root / "extra.txt").read_text())
        # On case-insensitive filesystems Task and task refer to the same path.
        entries = {p.name for p in root.parent.iterdir()}
        branches = self.git("for-each-ref", "refs/heads")
        args[2] = "Task"
        self.assertEqual(2, self.cli(*args).returncode)
        self.assertEqual(entries, {p.name for p in root.parent.iterdir()})
        self.assertEqual(branches, self.git("for-each-ref", "refs/heads"))
        self.assertEqual("keep", (root / "extra.txt").read_text())
        self.git("branch", "worktree/Reserved")
        for colliding in ("Reserved", "reserved"):
            args[2] = colliding
            self.assertEqual(2, self.cli(*args).returncode)
            self.assertFalse((root.parent / colliding).exists())
        # A ref-namespace conflict must leave nothing that blocks a later retry.
        self.git("branch", "worktree/Nested/child")
        for colliding in ("Nested", "nested"):
            args[2] = colliding
            self.assertEqual(2, self.cli(*args).returncode)
            self.assertFalse((root.parent / colliding).exists())

    def test_create_rejects_tracked_workspace(self):
        # Local excludes must not hide already tracked task state.
        root = self.repo / ".workspace"
        root.mkdir()
        (root / "tracked").write_text("keep")
        self.git("add", ".workspace/tracked")
        self.git("commit", "-m", "tracked workspace")
        result = self.cli(
            "create",
            "--workspace-name",
            "task",
            "--base-ref",
            "dev",
            "--goal",
            "task",
            "--acceptance",
            "verified",
        )
        self.assertEqual(2, result.returncode)
        self.assertIn("tracked files", result.stderr)
        self.assertFalse((root / "task").exists())

    def test_create_failure_preserves_partial_workspace(self):
        # A failed metadata write must not force-delete an acquired worktree.
        with patch.object(module, "write_records", side_effect=OSError("disk full")):
            result = self.cli(
                "create",
                "--workspace-name",
                "partial",
                "--base-ref",
                "dev",
                "--goal",
                "task",
                "--acceptance",
                "verified",
            )
        self.assertEqual(2, result.returncode)
        self.assertIn("Creation incomplete", result.stderr)
        self.assertTrue((self.repo / ".workspace/partial/worktree").exists())
        self.assert_branch("worktree/partial")

    def test_list_and_status_do_not_judge_task_completion(self):
        # Arbitrary Markdown is a record, not an acceptance gate.
        self.assertIn("No active workspaces", self.cli("list").stdout)
        root = self.create()
        (root / "NOTES.md").write_text("Cancelled; original acceptance not met.\n")
        self.ok(self.cli("status", "--workspace-name", "task"))
        self.ok(self.cli("status", cwd=root / "worktree"))
        listing = self.cli("list").stdout
        self.assertIn(f"Workspace: task (worktree/task) {self.base[:12]} clean", listing)
        self.assertNotIn(str(root / "worktree"), listing)
        self.assertEqual(2, self.cli("status").returncode)

    def test_list_reports_broken_workspace_without_hiding_others(self):
        # Discovery remains useful when one directory is incomplete.
        self.create()
        (self.repo / ".workspace/broken").mkdir()
        result = self.cli("list")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("Needs inspection", result.stdout)
        self.assertIn("Workspace: broken", result.stdout)
        self.assertIn("Workspace: task", result.stdout)

    def test_nested_workspace_links_shared_context_and_lists_tree(self):
        # A workspace based on another workspace's branch inherits its shared context.
        self.create("line")
        child = self.create("line.a", base="worktree/line")
        self.assertIn(
            "- Shared context: read only the Context section of `../line/NOTES.md`",
            (child / "NOTES.md").read_text(),
        )
        listing = self.cli("list").stdout
        parent, nested = [line for line in listing.splitlines() if line.lstrip().startswith("Workspace: ")]
        self.assertTrue(parent.startswith("Workspace: line ("), parent)
        self.assertTrue(nested.startswith("  Workspace: line.a ("), nested)
        self.assertTrue(nested.endswith("clean | at base"), nested)
        self.assertNotIn("Upstream:", nested)
        status = self.cli("status", "--workspace-name", "line.a", "--json")
        self.ok(status)
        item = json.loads(status.stdout)["workspace"]
        self.assertEqual(("worktree/line", 0, 0), (item["upstream"], item["ahead"], item["behind"]))
        commit = self.commit(child / "worktree")
        self.assertIn("Upstream: worktree/line; ahead 1, behind 0", self.cli("status", "--workspace-name", "line.a").stdout)
        self.git("merge", "--ff-only", commit, cwd=self.repo / ".workspace/line/worktree")
        self.assertIn(
            "Upstream: worktree/line; ahead 0, behind 0; merged",
            self.cli("status", "--workspace-name", "line.a").stdout,
        )

    def test_release_follows_live_upstreams_not_workspace_names(self):
        # A split after preview must not let the parent disappear under a live child.
        parent = self.create("orders")
        args, _ = self.plan("orders", target="dev")
        child = self.create("csv", base="worktree/orders")
        blocked = self.cli(*args)
        self.assertEqual(2, blocked.returncode)
        self.assertIn("csv", blocked.stderr)
        self.assertTrue((parent / "NOTES.md").is_file())
        self.assertFalse((parent.parent / ".archives").exists())
        self.release("csv", target="worktree/orders")
        self.assertFalse(child.exists())
        self.release("orders", target="dev")
        self.assertFalse(parent.exists())

    def test_commit_base_records_no_upstream(self):
        # Only a local branch can serve as the base a workspace merges back into.
        root = self.create(base=self.base)
        self.assertNotIn("Shared context", (root / "NOTES.md").read_text())
        self.assertIn("Upstream: none configured", self.cli("status", "--workspace-name", "task").stdout)

    def test_release_of_merged_branch_leaves_no_branch_config(self):
        # Released workspaces must not accumulate stale branch settings.
        root = self.create()
        self.commit(root / "worktree")
        self.ok(self.integrate())
        self.release(target="dev")
        self.assert_branch("worktree/task", False)
        leftover = subprocess.run(
            ["git", "config", "--get-regexp", r"^branch\.worktree/task\."],
            cwd=self.repo, capture_output=True, text=True, check=False,
        )
        self.assertEqual("", leftover.stdout)

    def test_release_cancelled_task_keeps_original_records(self):
        # Cancellation must not require inventing completed todos or successful tests.
        root = self.create()
        (root / "report.md").write_text("Cancelled before delivery.\n")
        notes = (root / "NOTES.md").read_bytes()
        self.release()
        records = self.archive() / "records"
        self.assertEqual(notes, (records / "NOTES.md").read_bytes())
        self.assertEqual("Cancelled before delivery.\n", (records / "report.md").read_text())
        self.assertFalse(root.exists())
        self.assert_branch("worktree/task")

    def test_release_archives_every_record_and_verifies_manifest(self):
        # Extra contracts, hidden records and nested reports cannot disappear silently.
        root = self.create()
        (root / "CONTRACT.md").write_text("contract")
        (root / "verification").mkdir()
        (root / "verification/result.bin").write_bytes(b"\0test\xff")
        (root / ".hidden").write_text("hidden")
        (root / "archive.json").write_text("user record, not CLI metadata")
        _, plan = self.plan()
        self.assertIn("CONTRACT.md", plan)
        self.assertIn("verification", plan)
        self.release()
        archive = self.archive()
        metadata = json.loads((archive / "archive.json").read_text())
        self.assertEqual(
            metadata["records"], module.record_manifest(archive / "records")
        )
        self.assertEqual(
            b"\0test\xff", (archive / "records/verification/result.bin").read_bytes()
        )
        self.assertEqual(
            "user record, not CLI metadata",
            (archive / "records/archive.json").read_text(),
        )

    def test_release_plan_lists_ignored_outputs_not_saved(self):
        # Ignored products may be discarded only with explicit plan visibility.
        root = self.create()
        self.commit(root / "worktree", ".gitignore", "reports/\n")
        reports = root / "worktree/reports"
        reports.mkdir()
        (reports / "run.log").write_text("generated")
        _, plan = self.plan()
        self.assertIn("reports/", plan)
        self.assertIn("not archived", plan)
        self.release()
        self.assertFalse((self.archive() / "records/worktree").exists())

    def test_release_requires_exact_current_plan(self):
        # Confirmation covers code, records, target and the discard list.
        root = self.create()
        for change in ("records", "head", "ignored"):
            args, _ = self.plan()
            if change == "records":
                (root / "CONTRACT.md").write_text("new fact")
            elif change == "head":
                self.commit(root / "worktree")
            else:
                self.git(
                    "config", "core.excludesfile", str(self.repo / ".git/test-excludes")
                )
                (self.repo / ".git/test-excludes").write_text("cache/\n")
                (root / "worktree/cache").mkdir()
                (root / "worktree/cache/value").write_text("cache")
            result = self.cli(*args)
            self.assertEqual(2, result.returncode)
            self.assertIn("plan changed", result.stderr)
            self.assertTrue(root.exists())
        self.assertFalse((root.parent / ".archives").exists())

    def test_release_refuses_dirty_worktree_even_with_hidden_untracked_config(self):
        # User Git settings must not conceal untracked source from destructive checks.
        root = self.create()
        self.git("config", "status.showUntrackedFiles", "no")
        (root / "worktree/new-source").write_text("keep")
        result = self.cli("release", "--workspace-name", "task")
        self.assertEqual(2, result.returncode)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertTrue(root.exists())

    def test_missing_registration_preserves_records_and_branch(self):
        # A name and a matching branch alone cannot prove ownership of the records.
        root = self.create()
        notes = (root / "NOTES.md").read_bytes()
        self.git("worktree", "remove", str(root / "worktree"))
        report = self.cli("status", "--workspace-name", "task")
        self.assertEqual(1, report.returncode)
        self.assertIn("Worktree is missing", report.stdout)
        self.assertEqual(2, self.cli("release", "--workspace-name", "task").returncode)
        self.assertEqual(notes, (root / "NOTES.md").read_bytes())
        self.assert_branch("worktree/task")

    def test_release_rejects_relocated_and_wrong_branch_worktrees(self):
        # Never delete a differently owned checkout.
        root = self.create()
        moved = self.repo / "moved"
        self.git("worktree", "move", str(root / "worktree"), str(moved))
        result = self.cli("release", "--workspace-name", "task")
        self.assertEqual(2, result.returncode)
        self.assertIn("checked out at", result.stderr)
        self.git("worktree", "move", str(moved), str(root / "worktree"))
        self.git("switch", "-c", "other", cwd=root / "worktree")
        result = self.cli("release", "--workspace-name", "task")
        self.assertEqual(2, result.returncode)
        self.assertIn("branch must be", result.stderr)
        self.assertTrue(root.exists())

    def test_release_rejects_unregistered_nested_repository(self):
        # A standalone .git is not a linked worktree of this repository.
        root = self.repo / ".workspace/task"
        tree = root / "worktree"
        tree.mkdir(parents=True)
        self.git("init", cwd=tree)
        self.assertEqual(2, self.cli("release", "--workspace-name", "task").returncode)
        self.assertTrue(tree.exists())

    def test_release_rejects_symlink_records_and_roots(self):
        # Archives must not follow links to unrelated or private data.
        root = self.create()
        outside = Path(self.temp.name) / "outside"
        outside.write_text("private")
        link = root / "linked"
        link.symlink_to(outside)
        self.assertEqual(2, self.cli("release", "--workspace-name", "task").returncode)
        self.assertEqual("private", outside.read_text())
        link.unlink()
        alias = root.parent / "alias"
        alias.symlink_to(root, target_is_directory=True)
        self.assertEqual(2, self.cli("release", "--workspace-name", "alias").returncode)
        alias.unlink()

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO requires POSIX")
    def test_release_refuses_special_files_without_blocking(self):
        # Reading a FIFO while hashing would otherwise wait indefinitely.
        root = self.create()
        os.mkfifo(root / "pipe")
        result = self.cli("release", "--workspace-name", "task")
        self.assertEqual(2, result.returncode)
        self.assertIn("special file", result.stderr)

    def test_archive_copy_failure_keeps_source_and_branch(self):
        # Copy failure must occur before any worktree removal.
        root = self.create()
        (root / "evidence").mkdir()
        (root / "evidence/log.txt").write_text("kept\n")
        args, _ = self.plan()
        with patch.object(module.shutil, "copytree", side_effect=OSError("disk full")):
            result = self.cli(*args)
        self.assertEqual(2, result.returncode)
        self.assertIn("source workspace preserved", result.stderr)
        self.assertTrue((root / "worktree").exists())
        self.assert_branch("worktree/task")

    def test_archive_verification_failure_keeps_source(self):
        # Successful copy calls are insufficient; content must match.
        root = self.create()
        args, _ = self.plan()
        original = module.shutil.copy2

        def corrupt(src, dst, **kwargs):
            result = original(src, dst, **kwargs)
            Path(dst).write_bytes(b"corrupt")
            return result

        with patch.object(module.shutil, "copy2", side_effect=corrupt):
            result = self.cli(*args)
        self.assertEqual(2, result.returncode)
        self.assertIn("differs from the release plan", result.stderr)
        self.assertTrue((root / "worktree").exists())

    def test_archive_publish_failure_does_not_remove_worktree(self):
        # Publication must precede removal.
        root = self.create()
        args, _ = self.plan()
        with patch.object(Path, "rename", side_effect=OSError("publish failed")):
            result = self.cli(*args)
        self.assertEqual(2, result.returncode)
        self.assertTrue((root / "worktree").exists())
        self.assert_branch("worktree/task")

    def test_source_mutation_during_archive_keeps_workspace(self):
        # A verified copy is not enough if the source changed after its file was copied.
        root = self.create()
        args, _ = self.plan()
        original = module.shutil.copy2

        def copy_then_mutate(src, dst, **kwargs):
            result = original(src, dst, **kwargs)
            if Path(src).name == "NOTES.md":
                Path(src).write_text("new unarchived fact")
            return result

        with patch.object(module.shutil, "copy2", side_effect=copy_then_mutate):
            result = self.cli(*args)
        self.assertEqual(2, result.returncode)
        self.assertIn("changed while archiving", result.stderr)
        self.assertEqual("new unarchived fact", (root / "NOTES.md").read_text())
        self.assertTrue((root / "worktree").exists())

    def test_new_record_after_worktree_removal_is_preserved(self):
        # Late metadata writes must not be swept up by final directory removal.
        root = self.create()
        args, _ = self.plan()
        original = module.git

        def remove_then_write(repo, *command, **kwargs):
            result = original(repo, *command, **kwargs)
            if command[:2] == ("worktree", "remove"):
                (root / "late.txt").write_text("keep")
            return result

        with patch.object(module, "git", side_effect=remove_then_write):
            result = self.cli(*args)
        self.assertEqual(2, result.returncode)
        self.assertIn("records changed after archiving", result.stderr)
        self.assertEqual("keep", (root / "late.txt").read_text())
        self.assertTrue((self.archive() / "archive.json").exists())
        self.assert_branch("worktree/task")

    def test_locked_worktree_removal_failure_retains_published_archive(self):
        # Git's refusal must keep both source and verified evidence.
        root = self.create()
        self.git("worktree", "lock", str(root / "worktree"))
        args, _ = self.plan()
        result = self.cli(*args)
        self.assertEqual(2, result.returncode)
        self.assertIn("Release incomplete", result.stderr)
        self.assertTrue((root / "worktree").exists())
        self.assertTrue((self.archive() / "archive.json").exists())
        self.git("worktree", "unlock", str(root / "worktree"))

    def test_release_deletes_only_branch_contained_in_named_target(self):
        # Check the explicit target, not the caller's current HEAD.
        root = self.create()
        commit = self.commit(root / "worktree")
        result = self.cli("release", "--workspace-name", "task", "--merged-into", "dev")
        self.assertEqual(2, result.returncode)
        self.ok(self.integrate(head=commit))
        self.release(target="dev")
        self.assertFalse(root.exists())
        self.assert_branch("worktree/task", False)
        self.assertEqual(commit, self.head("dev"))
        self.assertEqual(
            "dev",
            json.loads((self.archive() / "archive.json").read_text())["merged_into"],
        )

    def test_release_rejects_same_target_and_target_drift(self):
        # A ref cannot be its own recovery anchor; drift invalidates confirmation.
        self.create()
        result = self.cli(
            "release", "--workspace-name", "task", "--merged-into", "worktree/task"
        )
        self.assertEqual(2, result.returncode)
        args, _ = self.plan(target="dev")
        self.commit(self.repo, "other.txt")
        self.assertEqual(2, self.cli(*args).returncode)
        self.assert_branch("worktree/task")

    def test_branch_deletion_transaction_detects_changed_recovery_ref(self):
        # A non-cooperating target update must leave the source branch intact.
        root = self.create()
        ws = module.Workspace(module.open_root(self.repo).repository(self.repo.name), "task")
        snapshot = module.release_snapshot(ws, "dev")
        self.git("worktree", "remove", str(root / "worktree"))
        self.commit(self.repo, "other.txt")
        with self.assertRaises(subprocess.CalledProcessError):
            module.delete_merged_branch(ws, snapshot)
        self.assert_branch("worktree/task")

    def test_branch_deletion_refuses_new_checkout_or_changed_source_tip(self):
        # Recovery proofs apply to the exact source tip and only to an unowned branch.
        root = self.create()
        ws = module.Workspace(module.open_root(self.repo).repository(self.repo.name), "task")
        snapshot = module.release_snapshot(ws, "dev")
        with self.assertRaisesRegex(module.CliError, "checked out again"):
            module.delete_merged_branch(ws, snapshot)
        new = self.commit(root / "worktree")
        self.git("worktree", "remove", str(root / "worktree"))
        with self.assertRaises(subprocess.CalledProcessError):
            module.delete_merged_branch(ws, snapshot)
        self.assertEqual(new, self.head("worktree/task"))

    def test_integrate_checked_out_target_updates_files_and_index(self):
        # A checked-out target cannot be advanced with a bare ref update.
        root = self.create()
        commit = self.commit(root / "worktree")
        self.ok(self.integrate(head=commit))
        self.assertEqual(commit, self.head("dev"))
        self.assertEqual("feature\n", (self.repo / "feature.txt").read_text())
        self.assertEqual("", self.git("status", "--porcelain"))
        self.assert_branch("worktree/task")
        self.assertTrue(root.exists())

    def test_integrate_unchecked_target_uses_expected_ref_update(self):
        # An unowned target needs no checkout or main-tree switch.
        root = self.create()
        self.git("branch", "integration")
        commit = self.commit(root / "worktree")
        self.ok(self.integrate(target="integration", head=commit))
        self.assertEqual(commit, self.head("integration"))
        self.assertEqual(self.base, self.head("dev"))
        self.assertFalse((self.repo / "feature.txt").exists())

    def test_integrate_target_checked_out_elsewhere(self):
        # Update the actual target checkout, not the main worktree.
        root = self.create()
        self.git("branch", "integration")
        target_tree = self.repo / "target tree"
        self.git("worktree", "add", str(target_tree), "integration")
        commit = self.commit(root / "worktree")
        self.ok(self.integrate(target="integration", head=commit))
        self.assertEqual("feature\n", (target_tree / "feature.txt").read_text())
        self.assertEqual(self.base, self.head("dev"))
        self.git("worktree", "remove", str(target_tree))

    def test_integrate_rejects_stale_candidate_and_target(self):
        # Test results belong to exact commits, not mutable branch names.
        root = self.create()
        first = self.commit(root / "worktree")
        self.commit(root / "worktree", "second.txt")
        result = self.integrate(head=first)
        self.assertEqual(2, result.returncode)
        self.assertIn("Candidate HEAD changed", result.stderr)
        target = self.commit(self.repo, "parallel.txt")
        result = self.integrate()
        self.assertEqual(2, result.returncode)
        self.assertIn("Target advanced", result.stderr)
        result = self.integrate(base=target)
        self.assertEqual(2, result.returncode)
        self.assertIn("Target dev is not an ancestor of worktree/task", result.stderr)
        self.assertIn("merge dev into worktree/task", result.stderr)
        self.assertNotIn("destination", result.stderr)
        plan = self.cli("integrate", "--workspace-name", "task", "--target", "dev", "--plan")
        self.assertEqual(2, plan.returncode)
        self.assertIn("Target dev is not an ancestor of worktree/task", plan.stderr)
        unmerged_release = self.cli("release", "--workspace-name", "task", "--merged-into", "dev")
        self.assertEqual(2, unmerged_release.returncode)
        self.assertIn("not contained in dev", unmerged_release.stderr)
        self.assertIn("--merged-into", unmerged_release.stderr)
        self.assertEqual(target, self.head("dev"))

    def test_integrate_rejects_dirty_candidate_or_target(self):
        # Never stash, overwrite or include another writer's changes.
        root = self.create()
        self.commit(root / "worktree")
        untracked = root / "worktree/pending"
        untracked.write_text("keep")
        self.assertEqual(2, self.integrate().returncode)
        untracked.unlink()
        self.git("config", "merge.autoStash", "true")
        (self.repo / "README.md").write_text("other writer")
        self.assertEqual(2, self.integrate().returncode)
        self.assertEqual("other writer", (self.repo / "README.md").read_text())
        self.assertEqual(self.base, self.head("dev"))

    def test_integrate_does_not_overwrite_ignored_target_files(self):
        # Git defaults would overwrite ignored local data during fast-forward.
        (self.repo / ".git/info/exclude").write_text("feature.txt\n")
        root = self.create()
        (root / "worktree/feature.txt").write_text("new")
        self.git("add", "-f", "feature.txt", cwd=root / "worktree")
        self.git("commit", "-m", "new", cwd=root / "worktree")
        (self.repo / "feature.txt").write_text("private local")
        result = self.integrate()
        self.assertEqual(2, result.returncode)
        self.assertEqual(self.base, self.head("dev"))
        self.assertEqual("private local", (self.repo / "feature.txt").read_text())

    def test_integrate_requires_full_commits_and_different_local_target(self):
        # Explicit IDs and local refs prevent branch ambiguity and stale evidence.
        self.create()
        self.git("update-ref", "refs/remotes/origin/dev", self.base)
        bad_head = self.integrate(head="dev")
        self.assertEqual(2, bad_head.returncode)
        self.assertIn("--expected-head", bad_head.stderr)
        self.assertEqual(2, self.integrate(target="worktree/task").returncode)
        for label, result, expected in (
            ("full-ref target", self.integrate(target="refs/heads/dev"), "without 'refs/heads/'"),
            ("remote target", self.integrate(target="origin/dev"), "remote-tracking branch"),
            ("missing target", self.integrate(target="missing"), "Local branch not found"),
            ("invalid target", self.integrate(target="../bad"), "Invalid local branch"),
            ("missing commit", self.integrate(base="a" * 40), "--expected-target"),
            (
                "full-ref merged-into",
                self.cli("release", "--workspace-name", "task", "--merged-into", "refs/heads/dev"),
                "without 'refs/heads/'",
            ),
        ):
            with self.subTest(case=label):
                self.assertEqual(2, result.returncode)
                self.assertIn(expected, result.stderr)
                self.assertNotIn("Needed a single revision", result.stderr)

    def test_integrate_rejects_in_progress_git_operation(self):
        # A clean index does not imply that merge/rebase has finished.
        root = self.create()
        self.commit(root / "worktree")
        path = self.repo / ".git/MERGE_HEAD"
        path.write_text(self.base + "\n")
        self.assertEqual(2, self.integrate().returncode)
        path.unlink()
        candidate_git = Path(
            self.git("rev-parse", "--absolute-git-dir", cwd=root / "worktree")
        )
        (candidate_git / "CHERRY_PICK_HEAD").write_text(self.base + "\n")
        self.assertEqual(2, self.integrate().returncode)
        self.assertEqual(self.base, self.head("dev"))

    def test_missing_or_duplicate_target_checkout_is_not_treated_as_unowned(self):
        # Stale or forced duplicate registrations must not permit a bare ref update.
        root = self.create()
        self.commit(root / "worktree")
        self.git("branch", "target")
        target_tree = self.repo / "target"
        self.git("worktree", "add", str(target_tree), "target")
        renamed = self.repo / "temporarily-missing"
        target_tree.rename(renamed)
        self.assertEqual(2, self.integrate(target="target").returncode)
        renamed.rename(target_tree)
        duplicate = self.repo / "duplicate"
        self.git("worktree", "add", "--force", str(duplicate), "target")
        result = self.integrate(target="target")
        self.assertEqual(2, result.returncode)
        self.assertIn("multiple worktrees", result.stderr)
        self.assertEqual(self.base, self.head("target"))

    def test_hook_changes_after_fast_forward_are_reported(self):
        # A post-merge hook may create modifications even when Git exits successfully.
        root = self.create()
        commit = self.commit(root / "worktree")
        original = module.git

        def merge_then_modify(repo, *command, **kwargs):
            result = original(repo, *command, **kwargs)
            if "merge" in command:
                (repo / "README.md").write_text("hook modification")
            return result

        with patch.object(module, "git", side_effect=merge_then_modify):
            result = self.integrate()
        self.assertEqual(2, result.returncode)
        self.assertIn("after fast-forward", result.stderr)
        self.assertEqual(commit, self.head("dev"))
        self.assertTrue(root.exists())

    def test_integrate_ignores_branch_mergeoptions(self):
        # Custom branch mergeoptions such as --squash must not turn fast-forward into a dirty index.
        root = self.create()
        commit = self.commit(root / "worktree")
        self.git("config", "branch.dev.mergeoptions", "--squash --no-commit")
        self.ok(self.integrate(head=commit))
        self.assertEqual(commit, self.head("dev"))
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_integrate_never_uses_a_strategy_that_forces_a_merge_commit(self):
        # Git's 'ours' strategy can disable fast-forwarding even in the presence of --ff-only.
        root = self.create()
        commit = self.commit(root / "worktree")
        for target, key, options in (
            ("release=stable", "branch.release=stable.mergeoptions", "--strategy=ours --no-commit"),
            ("integration", "pull.twohead", "ours"),
        ):
            with self.subTest(target=target):
                self.git("switch", "-c", target, self.base)
                self.git("config", key, options)
                result = self.integrate(target=target, head=commit)
                self.assertEqual(commit, self.head(target), result.stdout + result.stderr)
                self.ok(result)
                self.assertEqual("feature\n", (self.repo / "feature.txt").read_text())
                self.assertEqual("", self.git("status", "--porcelain"))
                self.assertFalse((self.repo / ".git/MERGE_HEAD").exists())
                self.assertEqual(options, self.git("config", key))

    def test_checkout_rejects_symlinked_or_cross_wired_gitfile(self):
        # A worktree .git symlink or another checkout's gitfile must not bypass ownership or operation checks.
        root = self.create("smoke")
        peer = self.create("peer")
        tree = root / "worktree"
        commit = self.commit(tree)
        real_gitdir = Path(self.git("rev-parse", "--absolute-git-dir", cwd=tree))
        (real_gitdir / "MERGE_HEAD").write_text(self.base + "\n")
        peer_gitfile = (peer / "worktree/.git").read_bytes()
        for kind in ("symlink_primary", "cross_wired_peer"):
            with self.subTest(kind=kind):
                dotgit = tree / ".git"
                if dotgit.is_symlink() or dotgit.exists():
                    dotgit.unlink()
                if kind == "symlink_primary":
                    dotgit.symlink_to(self.repo / ".git")
                else:
                    dotgit.write_bytes(peer_gitfile)
                if (tree / "feature.txt").exists():
                    (tree / "feature.txt").unlink()
                status = self.cli("status", "--workspace-name", "smoke", "--json")
                self.assertEqual(1, status.returncode, status.stdout + status.stderr)
                ws = json.loads(status.stdout)["workspace"]
                self.assertIsNone(ws["dirty"])
                self.assertIn("different repository", " ".join(ws["problems"]))
                self.assertEqual(2, self.cli("review", "--workspace-name", "smoke").returncode)
                self.assertEqual(2, self.integrate("smoke", head=commit).returncode)
                self.assertEqual(2, self.cli("release", "--workspace-name", "smoke").returncode)
                self.assertEqual(self.base, self.head("dev"))
                self.assertFalse((self.repo / ".workspace/.archives").exists())

    def test_competing_integrators_require_new_verification(self):
        # A second candidate cannot reuse validation against a superseded base.
        a, b = self.create("a"), self.create("b")
        first = self.commit(a / "worktree", "a.txt")
        second = self.commit(b / "worktree", "b.txt")
        self.ok(self.integrate("a", head=first))
        result = self.integrate("b", head=second)
        self.assertEqual(2, result.returncode)
        self.assertEqual(first, self.head("dev"))
        self.git("merge", "--no-edit", "dev", cwd=b / "worktree")
        verified = self.head("worktree/b")
        self.ok(self.integrate("b", base=first, head=verified))
        self.assertTrue((self.repo / "a.txt").exists())
        self.assertTrue((self.repo / "b.txt").exists())
        self.release("a", target="dev")
        self.release("b", target="dev")
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_repository_lock_is_shared_across_worktrees(self):
        # A writer started from a worktree waits for the holder instead of failing,
        # writes nothing while waiting, and completes once the lock is released.
        root = self.create()
        self.commit(root / "worktree")
        args = [
            str(CLI),
            "integrate",
            "--target",
            "dev",
            "--expected-target",
            self.base,
            "--expected-head",
            self.head("worktree/task"),
        ]
        process = None
        try:
            with module.repository_lock(self.repo):
                process = subprocess.Popen(
                    args, cwd=root / "worktree", stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
                )
                # Long enough for a fail-fast writer to have exited already.
                time.sleep(1.5)
                self.assertIsNone(process.poll())
                self.assertEqual(self.base, self.head("dev"))
            _, stderr = process.communicate(timeout=30)
            self.assertEqual(0, process.returncode, stderr)
            self.assertEqual(self.head("worktree/task"), self.head("dev"))
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.communicate()

    def test_repository_lock_gives_up_after_bounded_wait(self):
        # A hung holder must not block writers forever; the waiter fails with the busy error.
        with module.repository_lock(self.repo):
            with patch.object(module, "LOCK_WAIT_SECONDS", 0.3):
                with self.assertRaisesRegex(module.CliError, "writer is busy"):
                    with module.repository_lock(self.repo):
                        pass

    def test_windows_lock_only_retries_lock_contention(self):
        # An invalid descriptor must surface immediately rather than wait and report a busy writer.
        windows_api = Mock(LK_NBLCK=2)
        with tempfile.TemporaryFile() as handle:
            with patch.dict(sys.modules, {"msvcrt": windows_api}), patch.object(module.os, "name", "nt"):
                self.assertTrue(module.try_lock(handle))
                windows_api.locking.side_effect = OSError(errno.EACCES, "already locked")
                self.assertFalse(module.try_lock(handle))
                error = OSError(errno.EBADF, "invalid descriptor")
                windows_api.locking.side_effect = error
                with self.assertRaises(OSError) as raised:
                    module.try_lock(handle)
                self.assertIs(error, raised.exception)

    def test_complete_lifecycle_through_subprocess_entrypoint(self):
        # The documented commands must work together without importing implementation code.
        def invoke(*args, cwd=None):
            result = subprocess.run(
                [str(CLI), *args],
                cwd=cwd or self.repo,
                capture_output=True,
                text=True,
                check=False,
            )
            self.ok(result)
            return result

        invoke(
            "create",
            "--workspace-name",
            "smoke",
            "--base-ref",
            "dev",
            "--goal",
            "CLI smoke",
            "--acceptance",
            "integrated and released",
        )
        root = self.repo / ".workspace/smoke"
        self.assertIn("CLI smoke", (root / "NOTES.md").read_text())
        commit = self.commit(root / "worktree")
        invoke(
            "integrate",
            "--target",
            "dev",
            "--expected-target",
            self.base,
            "--expected-head",
            commit,
            cwd=root / "worktree",
        )
        plan = invoke("release", "--workspace-name", "smoke", "--merged-into", "dev")
        confirmation = shlex.split(plan.stdout.splitlines()[-1])
        self.assertEqual(str(CLI.resolve()), confirmation[0])
        invoke(*confirmation[1:])
        self.assertEqual(commit, self.head("dev"))
        self.assert_branch("worktree/smoke", False)
        self.assertFalse(root.exists())
        self.assertIn("No active workspaces", invoke("list").stdout)

    def test_help_exposes_all_safety_parameters(self):
        # Help and skill must describe the same safety contract.
        for command, expected in (
            ("list", ("--repo", "Run from the root", "Exit status: 0")),
            ("status", ("--workspace-name", "Inspect one workspace", "Exit status: 0", "1 when workspace problems")),
            ("integrate", ("--expected-target", "--expected-head", "--target", "--plan", "without 'refs/heads/'", "Exit status: 0")),
            ("release", ("--confirm", "--merged-into", "without 'refs/heads/'", "Exit status: 0")),
            ("create", ("--acceptance", "--context", "--boundary", "--batch")),
            ("review", ("--json", "--workspace-name", "--repo", "Exit status: 0", "1 when diff checks")),
            ("", ("Exit status: 0 on success", "1 on incomplete results or review findings", "2 on error")),
        ):
            result = subprocess.run(
                [str(CLI), *filter(None, [command]), "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.ok(result)
            # argparse wraps the same help text differently at different terminal widths.
            help_text = " ".join(result.stdout.split())
            for term in expected:
                self.assertIn(term, help_text)


if __name__ == "__main__":
    unittest.main()
