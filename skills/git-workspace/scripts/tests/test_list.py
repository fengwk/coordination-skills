"""Read-only list and status regressions through the public launcher."""

import json
import os

from test_workspace_roots import WorkspaceFixture


class ListTests(WorkspaceFixture):
    def test_non_utf8_filename_does_not_hide_other_workspaces(self):
        # Git paths are bytes on POSIX; one untracked path must not break the entire list.
        self.ok(self.init())
        tree = self.create("api") / "worktree"
        self.create("web", "peer")
        (tree / os.fsdecode(b"draft-\xff")).touch()
        report = json.loads(self.ok(self.cli("list", "--json")))
        self.assertEqual({"api": True, "web": False}, {
            item["repo"]: item["dirty"] for item in report["workspaces"]
        })

    def test_stale_starting_point_reports_real_behind(self):
        # An untouched branch can still be behind its moving upstream.
        self.ok(self.init())
        root = self.create("api")
        self.commit(self.repos["api"], "advance.txt")
        (root / "worktree/draft").touch()
        status = json.loads(self.ok(self.cli("status", "--json", "--repo", "api", "--workspace-name", "smoke")))
        ws = status["workspace"]
        expected = {
            "repo": "api", "name": "smoke", "branch": self.branch(),
            "head": self.bases["api"], "base": self.bases["api"], "upstream": "dev",
            "ahead": 0, "behind": 1, "dirty": True,
            "worktree": str(root / "worktree"), "notes": str(root / "NOTES.md"),
        }
        self.assertEqual(expected, {key: ws[key] for key in expected})
        listing = json.loads(self.ok(self.cli("list", "--json", "--repo", "api")))
        self.assertEqual([ws], listing["workspaces"])
        self.assertEqual([], listing["errors"])
        text = self.ok(self.cli("list", "--repo", "api"))
        self.assertIn("dirty", text)
        self.assertIn("ahead 0, behind 1", text)

    def test_partial_repo_and_busy_worktree_keep_healthy_results(self):
        # A missing repository and in-progress operation must not hide a healthy sibling.
        self.ok(self.init())
        busy = self.create("api", "busy")
        self.create("api", "healthy")
        marker = self.git(busy / "worktree", "rev-parse", "--git-path", "MERGE_HEAD")
        (busy / "worktree" / marker).write_text(self.bases["api"] + "\n", encoding="utf-8")
        self.repos["web"].rename(self.root / "moved web")
        result = self.cli("list", "--json")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(["busy", "healthy"], [ws["name"] for ws in data["workspaces"]])
        self.assertEqual({("api", "busy"), ("web", None)}, {
            (error["repo"], error["name"]) for error in data["errors"]
        })
        result = self.cli("list")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("Needs inspection", result.stdout)
        self.assertIn("MERGE_HEAD", result.stdout)
        self.assertIn("Workspace: healthy", result.stdout)

    def test_status_does_not_trust_stale_checkout_registration(self):
        # A different repository at the registered path must not be reported as clean.
        self.ok(self.init())
        tree = self.create("api") / "worktree"
        tree.rename(self.root / "displaced checkout")
        tree.mkdir()
        self.git(tree, "init", "-b", "other")
        result = self.cli("status", "--json", "--repo", "api", "--workspace-name", "smoke")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertFalse(data["ok"])
        ws = data["workspace"]
        self.assertIsNone(ws["dirty"])
        self.assertEqual(self.bases["api"], ws["head"])
        self.assertIn("different repository", " ".join(ws["problems"]))

    def test_missing_upstream_does_not_invent_counts(self):
        # A deleted tracking ref is different from having no upstream configured.
        self.ok(self.init())
        repo = self.repos["api"]
        self.git(repo, "branch", "tracking")
        self.create("api", base="tracking")
        self.git(repo, "branch", "-d", "tracking")
        result = self.cli("list", "--json", "--repo", "api")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        ws, = json.loads(result.stdout)["workspaces"]
        self.assertEqual("tracking", ws["upstream"])
        self.assertIsNone(ws["ahead"])
        self.assertIsNone(ws["behind"])

    def test_unresolved_upstream_from_included_config(self):
        # Includes affect tracking, but must not supply a second creation baseline.
        self.ok(self.init())
        repo = self.repos["api"]
        self.create("api", base=self.bases["api"])
        branch = self.branch()
        (repo / ".git/workspace.config").write_text(
            f'[branch "{branch}"]\n'
            '\tremote = retired-remote\n\tmerge = refs/heads/dev\n\tworkspaceBase = invalid\n',
            encoding="utf-8",
        )
        self.git(repo, "config", "--local", "include.path", "workspace.config")
        self.assertEqual("refs/heads/dev", self.git(repo, "config", "--get", f"branch.{branch}.merge"))
        self.assertEqual("", self.git(repo, "for-each-ref", "--format=%(upstream)", f"refs/heads/{branch}"))

        for command, args in (("status", ("--workspace-name", "smoke")), ("list", ())):
            with self.subTest(command=command):
                result = self.cli(command, "--json", "--repo", "api", *args)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                report = json.loads(result.stdout)
                self.assertFalse(report["ok"])
                ws = report["workspace"] if command == "status" else report["workspaces"][0]
                self.assertEqual(self.bases["api"], ws["base"])
                self.assertTrue(ws["upstream_configured"])
                for key in ("upstream", "upstream_ref", "ahead", "behind"):
                    self.assertIsNone(ws[key])
                self.assertIn("Configured upstream could not be resolved", ws["problems"])

    def test_list_batches_repo_and_worktree_evidence(self):
        # Eight active workspaces should not spawn repeated per-marker or registration probes.
        self.ok(self.init())
        for i in range(8):
            self.create("api", f"item-{i}")
        trace = self.root / "git.trace"
        self.env["GIT_TRACE"] = str(trace)
        result = self.cli("list", "--json", "--repo", "api")
        self.assertEqual(8, len(json.loads(self.ok(result))["workspaces"]))
        calls = [line for line in trace.read_text().splitlines() if "built-in: git " in line]
        self.assertLessEqual(len(calls), 35, "\n".join(calls))

    def test_invalid_duplicate_and_global_workspace_base_match_review_rules(self):
        # status and list must flag duplicate or missing workspaceBase commits and ignore global overrides.
        self.ok(self.init())
        repo = self.repos["api"]
        self.create("api")
        key = f"branch.{self.branch()}.workspaceBase"

        # Duplicate local workspaceBase is a problem rather than last-value-wins.
        self.git(repo, "config", "--add", key, "0" * 40)
        dup = self.cli("status", "--json", "--repo", "api", "--workspace-name", "smoke")
        self.assertEqual(1, dup.returncode, dup.stdout + dup.stderr)
        dup_ws = json.loads(dup.stdout)["workspace"]
        self.assertIsNone(dup_ws["base"])
        self.assertTrue(any("Multiple" in problem for problem in dup_ws["problems"]))

        # A well-formed 40-hex SHA that does not name a commit in the repository is flagged.
        self.git(repo, "config", "--replace-all", key, "f" * 40)
        missing = self.cli("list", "--json", "--repo", "api")
        self.assertEqual(1, missing.returncode, missing.stdout + missing.stderr)
        missing_ws, = json.loads(missing.stdout)["workspaces"]
        self.assertIsNone(missing_ws["base"])
        self.assertTrue(any("not a commit" in problem for problem in missing_ws["problems"]))

        # Global gitconfig cannot supply a missing local workspaceBase.
        self.git(repo, "config", "--unset-all", key)
        global_cfg = self.root / "global.gitconfig"
        global_cfg.write_text(f'[branch "{self.branch()}"]\n\tworkspaceBase = {self.bases["api"]}\n', encoding="utf-8")
        previous = self.env["GIT_CONFIG_GLOBAL"]
        self.env["GIT_CONFIG_GLOBAL"] = str(global_cfg)
        try:
            res = self.cli("status", "--json", "--repo", "api", "--workspace-name", "smoke")
        finally:
            self.env["GIT_CONFIG_GLOBAL"] = previous
        self.assertEqual(0, res.returncode, res.stdout + res.stderr)
        self.assertIsNone(json.loads(res.stdout)["workspace"]["base"])

    def test_list_inside_multi_repo_checkout_notes_repository_scope(self):
        # Running list inside one repo's checkout omits peer repos and orphan dirs, so text output must say so.
        self.ok(self.init())
        api_ws = self.create("api", "api-slice")
        self.create("web", "web-slice")
        (self.workspace_root / ".workspace/orphan").mkdir()

        root_res = self.cli("list")
        self.assertEqual(1, root_res.returncode, root_res.stdout + root_res.stderr)
        self.assertIn("Repository: api", root_res.stdout)
        self.assertIn("Repository: web", root_res.stdout)
        self.assertIn("Workspace: orphan", root_res.stdout)

        scoped = self.ok(self.cli("list", cwd=api_ws / "worktree"))
        self.assertIn("Repository: api", scoped)
        self.assertNotIn("Repository: web", scoped)
        self.assertIn("Note: limited to api from inside a managed checkout", scoped)
        self.assertIn("run from the root", scoped)
        self.assertNotIn(str(self.workspace_root), scoped)

        explicit = self.ok(self.cli("list", "--repo", "api"))
        self.assertNotIn("Note: limited to", explicit)
