import json
import logging
import re
from config import Config
from services.runner import CommandError, run
from services.review_policy import PR_PATTERN, decision

logger = logging.getLogger(__name__)

# Token shapes that must never reach the logs, even inside an error message.
_SECRET_PATTERN = re.compile(
    r"(gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|xox[abprs]-[A-Za-z0-9-]+)"
)
_MAX_ERROR_CHARS = 2000


def summarize_gh_error(stderr):
    """Return GitHub's error text with secrets redacted and length capped.

    gh prints the HTTP status and GitHub's JSON error body to stderr. The review
    body and source code are never echoed back in that output.
    """
    text = _SECRET_PATTERN.sub("[REDACTED]", (stderr or "").strip())
    if len(text) > _MAX_ERROR_CHARS:
        text = text[:_MAX_ERROR_CHARS] + "...[truncated]"
    return text or "(no stderr from gh)"


class GitHubService:
    def parse(self, url):
        m = PR_PATTERN.fullmatch(url)
        if not m or m[1].lower() not in Config.GITHUB_ALLOWED_ORGS:
            raise ValueError("PR URL or organization not permitted")
        return m.groups()

    async def details(self, url):
        self.parse(url)
        return json.loads(
            await run(
                "gh",
                "pr",
                "view",
                url,
                "--json",
                "headRefOid,baseRefOid,baseRefName," "state,isDraft,author,title,body",
            )
        )

    async def context(self, url):
        owner, repo, number = self.parse(url)
        endpoint = f"repos/{owner}/{repo}/pulls/{number}"
        comments = []
        for suffix in ("comments", "reviews"):
            pages = json.loads(
                await run(
                    "gh",
                    "api",
                    "--method",
                    "GET",
                    "--paginate",
                    "--slurp",
                    f"{endpoint}/{suffix}",
                    timeout=120,
                )
            )
            comments.extend(
                {
                    k: item.get(k)
                    for k in (
                        "id",
                        "body",
                        "path",
                        "line",
                        "side",
                        "state",
                        "commit_id",
                    )
                }
                for page in pages
                for item in page
            )
        return comments

    async def submit(self, review, mode, expected_base=None):
        url = review["pr_url"]
        owner, repo, number = self.parse(url)
        status = decision(review)
        if status == "REVIEW_INCOMPLETE" or mode == "SLACK_ONLY":
            return status
        if mode == "COMMENT_ONLY":
            status = "COMMENTED"
        if not Config.GITHUB_WRITE_ENABLED:
            return "DRY_RUN:" + status
        current = await self.details(url)
        if current["state"] != "OPEN" or current["isDraft"]:
            return "NOT_REVIEWABLE"
        if current["headRefOid"] != review["head_sha"] or (
            expected_base and current["baseRefOid"] != expected_base
        ):
            return "PR_UPDATED"
        login = json.loads(await run("gh", "api", "--method", "GET", "user"))["login"]
        if (
            not current.get("author", {}).get("login")
            or current["author"]["login"].lower() == login.lower()
        ):
            return "SELF_REVIEW_BLOCKED"
        endpoint = f"repos/{owner}/{repo}/pulls/{number}/reviews"
        # Prevent duplicate automated reviews
        # for the same commit.
        previous = json.loads(
            await run("gh", "api", "--method", "GET", "--paginate", "--slurp", endpoint)
        )
        if any(
            v.get("user", {}).get("login", "").lower() == login.lower()
            and v.get("commit_id") == review["head_sha"]
            and (
                "<!-- pr-review-agent -->" in (v.get("body") or "")
                or (v.get("body") or "").startswith("Automated PR review.")
            )
            and v.get("state") in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED"}
            for page in previous
            for v in page
        ):
            return "ALREADY_REVIEWED"
        event = {
            "APPROVED": "APPROVE",
            "APPROVED_WITH_COMMENTS": "APPROVE",
            "CHANGES_REQUESTED": "REQUEST_CHANGES",
            "COMMENTED": "COMMENT",
        }[status]
        inline = []
        general = []
        for c in review["comments"]:
            classification = (
                "Blocking"
                if c["blocking"] or c["severity"] in {"HIGH", "CRITICAL"}
                else "Non-blocking"
            )
            body = f"**{c['severity']} — {classification}**" f"\n\n{c['body']}"
            if c["path"] and c["line"] is not None:
                inline.append(
                    {
                        "path": c["path"],
                        "line": c["line"],
                        "side": c["side"],
                        "body": body,
                    }
                )
            else:
                general.append(f"{c['path']}\n{body}")
        review_body = review["summary"].strip()
        if general:
            review_body += "\n\n" + "\n\n".join(general)
        # Hidden identifier for duplicate review detection.
        review_body += "\n\n<!-- pr-review-agent -->"
        payload = {
            "commit_id": review["head_sha"],
            "event": event,
            "body": review_body,
            "comments": inline,
        }
        # Verify that the PR hasn't changed
        # immediately before submitting the review.
        latest = await self.details(url)
        if latest["headRefOid"] != review["head_sha"] or (
            expected_base and latest["baseRefOid"] != expected_base
        ):
            return "PR_UPDATED"
        try:
            raw = await run(
                "gh",
                "api",
                "--method",
                "POST",
                endpoint,
                "--input",
                "-",
                payload=json.dumps(payload).encode(),
            )
        except CommandError as error:
            logger.error(
                "GitHub review POST failed for %s (event=%s, inline_comments=%d): %s",
                url,
                event,
                len(inline),
                summarize_gh_error(error.stderr),
            )
            raise
        response = json.loads(raw)
        expected = {
            "APPROVE": "APPROVED",
            "REQUEST_CHANGES": "CHANGES_REQUESTED",
            "COMMENT": "COMMENTED",
        }[event]
        if (
            response.get("state") != expected
            or response.get("commit_id") != review["head_sha"]
        ):
            raise RuntimeError("GitHub submission not confirmed")
        logger.info("Submitted GitHub review %s", response.get("id"))
        return status
