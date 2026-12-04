import asyncio
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from services.repository_service import RepositoryService

URL = "https://github.com/example/demo/pull/7"


class RepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_is_exact_and_does_not_change_working_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "nested" / "demo"
            repo.mkdir(parents=True)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    stderr=subprocess.DEVNULL,
                    text=True,
                ).strip()

            git("init", "-b", "release")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Test")
            git("remote", "add", "origin", "https://github.com/example/demo.git")
            (repo / "code.txt").write_text("base\n")
            git("add", ".")
            git("commit", "-m", "base")
            base = git("rev-parse", "HEAD")
            git("checkout", "-b", "feature")
            (repo / "code.txt").write_text("feature\n")
            (repo / ".gitattributes").write_text(
                "excluded.txt export-ignore\n" "substituted.txt export-subst\n"
            )
            (repo / "excluded.txt").write_text("excluded")
            (repo / "substituted.txt").write_text("$Format:%H$")
            (repo / "link").symlink_to("/etc/passwd")
            git("add", ".")
            git("commit", "-m", "feature")
            head = git("rev-parse", "HEAD")
            git("checkout", "release")
            (repo / "code.txt").write_text("uncommitted\n")
            directory = root / "review"
            directory.mkdir()
            service = RepositoryService()
            with patch("services.repository_service.Config.CLAUDE_WORKSPACE", root):
                self.assertEqual(await service.find_repository(URL), repo.resolve())
                context = await service.prepare(
                    URL,
                    {"headRefOid": head, "baseRefOid": base, "baseRefName": "release"},
                    directory,
                )
            self.assertEqual(
                (Path(context["source_path"]) / "code.txt").read_text(), "feature\n"
            )
            self.assertIn("+feature", Path(context["diff_path"]).read_text())
            self.assertEqual(git("branch", "--show-current"), "release")
            self.assertEqual((repo / "code.txt").read_text(), "uncommitted\n")
            self.assertEqual(
                set(context["omitted_paths"]),
                {"excluded.txt", "substituted.txt", "link"},
            )
            self.assertFalse((Path(context["source_path"]) / "link").exists())

    async def test_fetch_missing_pr_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root / "remote"
            remote.mkdir()

            def git(path, *args):
                return subprocess.check_output(
                    ["git", "-C", str(path), *args],
                    stderr=subprocess.DEVNULL,
                    text=True,
                ).strip()

            git(remote, "init", "-b", "release")
            git(remote, "config", "user.email", "test@example.invalid")
            git(remote, "config", "user.name", "Test")
            (remote / "code.txt").write_text("base\n")
            git(remote, "add", ".")
            git(remote, "commit", "-m", "base")
            base = git(remote, "rev-parse", "HEAD")
            local = root / "local"
            git(root, "clone", str(remote), str(local))
            git(remote, "checkout", "-b", "feature")
            (remote / "code.txt").write_text("new PR\n")
            git(remote, "add", ".")
            git(remote, "commit", "-m", "feature")
            head = git(remote, "rev-parse", "HEAD")
            git(remote, "update-ref", "refs/pull/7/head", head)
            directory = root / "review"
            directory.mkdir()
            service = RepositoryService()
            from unittest.mock import AsyncMock

            with patch.object(
                service, "find_repository", AsyncMock(return_value=local)
            ):
                context = await service.prepare(
                    URL,
                    {"headRefOid": head, "baseRefOid": base, "baseRefName": "release"},
                    directory,
                )
            self.assertEqual(
                (Path(context["source_path"]) / "code.txt").read_text(), "new PR\n"
            )
            self.assertEqual(git(local, "branch", "--show-current"), "release")
            self.assertEqual((local / "code.txt").read_text(), "base\n")
