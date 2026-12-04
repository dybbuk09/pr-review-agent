import asyncio
import logging
import tempfile
import json
from pathlib import Path
from collections import deque
from slack_bolt.async_app import AsyncApp
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.errors import SlackApiError
from config import Config
from services.repository_service import RepositoryService
from services.claude_service import ClaudeService
from services.github_service import GitHubService
from services.review_policy import extract_prs, get_mode, validate_reviews, decision

logger = logging.getLogger(__name__)
STATUS = {
    "APPROVED": "Approved",
    "APPROVED_WITH_COMMENTS": "Approved with comments",
    "CHANGES_REQUESTED": "Changes requested",
    "REVIEW_INCOMPLETE": "Review incomplete",
    "COMMENTED": "Review completed — approval pending",
    "PR_UPDATED": "PR updated — review again",
    "ALREADY_REVIEWED": "Automated review already submitted for this commit",
    "SELF_REVIEW_BLOCKED": "Self-review blocked",
    "NOT_REVIEWABLE": "PR closed or draft",
    "SUBMISSION_FAILED": "GitHub submission not confirmed",
}


def escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackService:
    def __init__(self):
        self.app = AsyncApp(token=Config.SLACK_BOT_TOKEN)
        self.user_client = AsyncWebClient(token=Config.SLACK_USER_TOKEN)
        self.claude = ClaudeService()
        self.github = GitHubService()
        self.repositories = RepositoryService()
        self.queue = asyncio.Queue(maxsize=50)
        self.seen = set()
        self.history = deque()
        self.app.event("message")(self.handle_message)

    async def handle_message(self, event, body):
        # Ignore bots, edits and other unsupported events.
        if event.get("bot_id") or event.get("subtype") or not event.get("user"):
            return
        # Only listen to configured channels.
        if event.get("channel") not in Config.SLACK_ALLOWED_CHANNELS:
            return
        text = event.get("text", "")
        # Trigger only when your personal account is tagged.
        if f"<@{Config.SLACK_USER_ID}>" not in text:
            return
        # Verify the review trigger.
        normalized_trigger = " ".join(Config.REVIEW_TRIGGER.lower().split())
        normalized_text = " ".join(text.lower().split())
        if normalized_trigger not in normalized_text:
            return
        # Prevent duplicate Slack events.
        key = body.get("event_id") or (event["channel"], event["ts"])
        if key in self.seen:
            return
        channel = event["channel"]
        thread = event.get("thread_ts") or event["ts"]
        try:
            self.queue.put_nowait((channel, thread, text, event["user"]))
        except asyncio.QueueFull:
            await self.send(channel, thread, "Review queue is full. Please retry.")
            return
        self.seen.add(key)
        self.history.append(key)
        if len(self.history) > 1000:
            self.seen.discard(self.history.popleft())
        logger.info("Review request queued")
        await self.add_reaction(channel, event["ts"])

    async def send(self, channel, thread, text):
        while text:
            end = len(text) if len(text) <= 3500 else text.rfind("\n", 0, 3500)
            if end <= 0:
                end = 3500
            await self.user_client.chat_postMessage(
                channel=channel,
                thread_ts=thread,
                text=text[:end],
                unfurl_links=False,
                unfurl_media=False,
                link_names=False,
            )
            text = text[end:].lstrip("\n")

    async def worker(self):
        while True:
            channel, thread, text, requester_id = await self.queue.get()
            try:
                await self.process(channel, thread, text, requester_id)
            except Exception:
                logger.exception("Review failed")
                try:
                    await self.send(
                        channel,
                        thread,
                        f"<@{requester_id}> :warning: "
                        "Review failed or timed out. "
                        "Check local logs.",
                    )
                except Exception:
                    logger.exception("Slack notification failed")
            finally:
                self.queue.task_done()

    async def process(self, channel, thread, text, requester_id):
        urls = extract_prs(text)
        if not urls:
            await self.send(channel, thread, "No GitHub PR link found.")
            return
        # Validate all requested repositories.
        for url in urls:
            self.github.parse(url)
        # Identify custom review instructions.
        mode = get_mode(text)
        # Retrieve metadata directly from GitHub.
        snapshots = {url: await self.github.details(url) for url in urls}
        # Each request gets its own temporary workspace.
        # Automatically removed when the review finishes.
        with tempfile.TemporaryDirectory(prefix="pr-review-") as temp:
            workspace = Path(temp).resolve()
            prepared = {}
            for index, (url, snapshot) in enumerate(snapshots.items()):
                directory = workspace / f"pr-{index + 1}"
                directory.mkdir()
                try:
                    # Fetch missing commits and prepare the
                    # source snapshot and PR diff.
                    context = await self.repositories.prepare(url, snapshot, directory)
                    # Retrieve existing GitHub review comments.
                    comments = await self.github.context(url)
                    comments_path = directory / "existing_reviews.json"
                    comments_path.write_text(json.dumps(comments), encoding="utf-8")
                    context["existing_reviews_path"] = str(comments_path)
                    # Check if PR changed during preparation.
                    current = await self.github.details(url)
                    if any(
                        current[k] != snapshot[k] for k in ("headRefOid", "baseRefOid")
                    ):
                        raise RuntimeError("PR changed during preparation")
                    prepared[url] = context
                except Exception:
                    logger.exception("Snapshot preparation failed for %s", url)
                    prepared[url] = {
                        "error": (
                            "Exact source or review context " "could not be prepared."
                        )
                    }
            # Claude reviews the prepared snapshots.
            result = await self.claude.review_pr(
                text, snapshots, mode, prepared, workspace
            )
            # A failed snapshot cannot result in approval.
            for review in result["reviews"]:
                if prepared.get(review.get("pr_url"), {}).get("error"):
                    review["review_complete"] = False
                    review["limitations"].append(prepared[review["pr_url"]]["error"])
        # Temporary files have now been cleaned up.
        reviews = validate_reviews(result, snapshots)
        for review in reviews:
            url = review["pr_url"]
            pr_name = url.split("github.com/")[1].replace("/pull/", " #")
            link = f"<{url}|{pr_name}>"
            # Handle Slack-only review requests.
            if mode == "SLACK_ONLY":
                lines = [
                    f"<@{requester_id}> *Slack-only review:* {link}",
                    ("Recommended: " f"{STATUS[decision(review)]}"),
                    "No GitHub actions performed.",
                    escape(review["summary"]),
                ]
                lines += [
                    escape(
                        f"• [{c['severity']}] "
                        f"{c['path']}:{c['line'] or '-'} "
                        f"— {c['body']}"
                    )
                    for c in review["comments"]
                ]
                if review["limitations"]:
                    lines.append(escape("; ".join(review["limitations"])))
                await self.send(channel, thread, "\n".join(lines))
                continue
            # Submit review directly to GitHub.
            try:
                status = await self.github.submit(
                    review, mode, snapshots[url]["baseRefOid"]
                )
            except Exception:
                logger.exception("GitHub submission failed")
                status = "SUBMISSION_FAILED"
            # Format the final Slack response.
            if status.startswith("DRY_RUN:"):
                label = (
                    "Dry run — " + STATUS[status.split(":", 1)[1]] + " (not submitted)"
                )
            else:
                label = STATUS[status]
            reply = f"<@{requester_id}> *{label}* — {link}"
            if status == "REVIEW_INCOMPLETE" and review["limitations"]:
                reply += "\n" + escape("; ".join(review["limitations"]))
            await self.send(channel, thread, reply)

    async def start(self):
        identity = await self.user_client.auth_test()
        if identity["user_id"] != Config.SLACK_USER_ID:
            raise RuntimeError(
                "Slack user token does not belong to " "the configured Slack user"
            )
        logger.info("Slack user authenticated: %s", identity["user"])
        handler = AsyncSocketModeHandler(self.app, Config.SLACK_APP_TOKEN)
        worker = asyncio.create_task(self.worker())
        try:
            logger.info("Starting Slack Socket Mode")
            await handler.start_async()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await handler.close_async()

    async def add_reaction(self, channel, timestamp):
        try:
            await self.user_client.reactions_add(
                channel=channel, timestamp=timestamp, name="eyes"
            )
        except SlackApiError as error:
            if error.response.get("error") != "already_reacted":
                logger.exception("Unable to add review reaction")
