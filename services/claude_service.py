import json
import logging
from config import Config
from services.runner import run

logger = logging.getLogger(__name__)


class ClaudeService:
    async def review_pr(self, message, snapshots, mode, prepared, workspace):
        prompt = json.dumps(
            {
                "slack_message": message,
                "pr_snapshots": snapshots,
                "prepared_sources": prepared,
                "review_mode": mode,
            }
        )
        # Python handles all Git and GitHub operations.
        allowed = [
            "Read",
            "Glob",
            "Grep",
            "mcp__linear__get_issue",
            "mcp__linear__list_issues",
            "mcp__linear__list_comments",
            "mcp__linear__extract_images",
            "mcp__linear__get_attachment",
        ]
        logger.info("Starting Claude review in prepared workspace: %s", workspace)
        raw = await run(
            Config.CLAUDE_EXECUTABLE,
            "-p",
            "--output-format",
            "json",
            "--permission-mode",
            "dontAsk",
            "--tools",
            "Read,Glob,Grep",
            "--allowedTools",
            ",".join(allowed),
            "--disallowedTools",
            (
                "Bash,Write,Edit,NotebookEdit,Agent,"
                "WebFetch,WebSearch,"
                "Read(**/.env),Read(**/.env.*)"
            ),
            "--strict-mcp-config",
            "--mcp-config",
            str(Config.MCP_PATH),
            "--append-system-prompt",
            Config.PROMPT_PATH.read_text(),
            "--json-schema",
            Config.SCHEMA_PATH.read_text(),
            "--",
            prompt,
            cwd=workspace,
            timeout=Config.CLAUDE_TIMEOUT,
        )
        envelope = json.loads(raw)
        if envelope.get("is_error"):
            raise RuntimeError("Claude review failed")
        result = envelope.get("structured_output")
        if result is None:
            text = envelope.get("result", "").strip()
            if text.startswith("```"):
                text = (
                    text.removeprefix("```json")
                    .removeprefix("```")
                    .removesuffix("```")
                    .strip()
                )
            result = json.loads(text)
        if envelope.get("permission_denials"):
            for denial in envelope["permission_denials"]:
                logger.warning(
                    "Claude permission denied: %s", denial.get("tool_name", "unknown")
                )
            for review in result["reviews"]:
                review["review_complete"] = False
                review["limitations"].append(
                    "A tool permission was denied; " "see local logs."
                )
        return result
