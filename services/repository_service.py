import asyncio
import hashlib
import logging
import os
import re
import tarfile
from pathlib import Path
from config import Config
from services.runner import run
from services.review_policy import PR_PATTERN

logger = logging.getLogger(__name__)
SHA = re.compile(r"[0-9a-f]{40}")
SKIP = {".git", "node_modules", ".venv", "__pycache__", "dist", "build", "target"}


class RepositoryService:
    async def find_repository(self, url):
        match = PR_PATTERN.fullmatch(url)
        owner, repo, _ = match.groups()
        expected = f"{owner}/{repo}".lower()
        for root, dirs, files in os.walk(Config.CLAUDE_WORKSPACE, followlinks=False):
            dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".")]
            if ".git" not in files and not (Path(root) / ".git").is_dir():
                continue
            dirs[:] = []
            try:
                remote = (
                    (await run("git", "remote", "get-url", "origin", cwd=root))
                    .strip()
                    .lower()
                    .removesuffix(".git")
                )
            except RuntimeError:
                continue
            if remote in {
                f"https://github.com/{expected}",
                f"git@github.com:{expected}",
                f"ssh://git@github.com/{expected}",
            }:
                return Path(root).resolve()
        return None

    async def prepare(self, url, snapshot, directory):
        owner, repo, number = PR_PATTERN.fullmatch(url).groups()
        head = snapshot["headRefOid"]
        base = snapshot["baseRefOid"]
        if not SHA.fullmatch(head) or not SHA.fullmatch(base):
            raise ValueError("Invalid Git commit SHA")
        local = await self.find_repository(url)
        if local is None:
            # No checkout, hooks, or working-tree filters.
            # Temporary bare Git object store.
            local = directory / "objects.git"
            await run("git", "init", "--bare", str(local))
        remote = f"https://github.com/{owner}/{repo}.git"
        # Use authenticated origin for existing repositories.
        if local != directory / "objects.git":
            remote = "origin"
        # Ensure both head and base commits exist locally.
        for sha, ref in (
            (head, f"refs/pull/{number}/head"),
            (base, f"refs/heads/{snapshot['baseRefName']}"),
        ):
            try:
                await run("git", "cat-file", "-e", sha + "^{commit}", cwd=local)
            except RuntimeError:
                await run(
                    "git",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "fetch",
                    "--no-tags",
                    "--no-recurse-submodules",
                    "--refmap=",
                    remote,
                    ref,
                    cwd=local,
                    timeout=300,
                )
                await run("git", "cat-file", "-e", sha + "^{commit}", cwd=local)
        # Find the common ancestor of the base and head.
        merge_base = (await run("git", "merge-base", base, head, cwd=local)).strip()
        if not SHA.fullmatch(merge_base):
            raise RuntimeError("Could not establish PR merge base")
        # Generate the exact PR diff.
        diff = await run(
            "git",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--find-renames",
            merge_base,
            head,
            "--",
            cwd=local,
            timeout=120,
        )
        if not diff.strip():
            raise RuntimeError("Empty PR diff")
        (directory / "pr.diff").write_text(diff, encoding="utf-8")
        # Create an archive of the exact PR head.
        archive = directory / "source.tar"
        await run(
            "git",
            "archive",
            "--format=tar",
            f"--output={archive}",
            head,
            cwd=local,
            timeout=180,
        )
        source = directory / "source"
        source.mkdir()
        # Never extract links or special files.
        omitted = await asyncio.to_thread(self.extract, archive, source)
        archive.unlink()
        # Detect tracked files omitted by git archive.
        tree = await run("git", "ls-tree", "-r", "-z", head, cwd=local, timeout=120)
        for entry in tree.split("\0"):
            if not entry:
                continue
            meta, path = entry.split("\t", 1)
            mode, kind, oid = meta.split()
            file_path = source / path
            if mode not in {"100644", "100755"} or not file_path.is_file():
                omitted.append(path)
                continue
            # Verify archived bytes against the Git blob.
            # export-subst may change archived content.
            digest = hashlib.sha1(usedforsecurity=False)
            digest.update(f"blob {file_path.stat().st_size}\0".encode())
            with file_path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != oid:
                file_path.unlink()
                omitted.append(path)
        # Remove the temporary bare repository.
        if local == directory / "objects.git":
            import shutil

            await asyncio.to_thread(shutil.rmtree, local)
        logger.info("Prepared exact PR snapshot %s at %s", url, head)
        return {
            "source_path": str(source),
            "diff_path": str(directory / "pr.diff"),
            "head_sha": head,
            "merge_base": merge_base,
            "omitted_paths": sorted(set(omitted)),
        }

    @staticmethod
    def extract(archive, destination):
        omitted = []
        with tarfile.open(archive) as tar:
            for member in tar:
                if not (member.isfile() or member.isdir()):
                    omitted.append(member.name)
                    continue
                tar.extract(member, destination, filter="data")
        return omitted
