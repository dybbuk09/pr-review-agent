import os
import shutil
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def csv(name, default=""):
    return {v.strip() for v in os.getenv(name, default).split(",") if v.strip()}


class Config:
    SLACK_USER_TOKEN = os.getenv("SLACK_USER_TOKEN", "")
    SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
    SLACK_APP_TOKEN = os.getenv("SLACK_APP_TOKEN", "")
    SLACK_USER_ID = os.getenv("SLACK_USER_ID", "")
    SLACK_ALLOWED_CHANNELS = csv("SLACK_ALLOWED_CHANNELS")

    CLAUDE_EXECUTABLE = os.getenv("CLAUDE_EXECUTABLE", "claude")

    CLAUDE_WORKSPACE = Path(os.getenv("CLAUDE_WORKSPACE", "")).expanduser()

    CLAUDE_TIMEOUT = int(os.getenv("CLAUDE_TIMEOUT", "900"))

    GITHUB_ALLOWED_ORGS = {v.lower() for v in csv("GITHUB_ALLOWED_ORGS")}

    GITHUB_WRITE_ENABLED = os.getenv("GITHUB_WRITE_ENABLED", "false").lower() == "true"

    REVIEW_TRIGGER = os.getenv("REVIEW_TRIGGER", "Please Review PR").strip()

    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

    PROMPT_PATH = BASE_DIR / "prompts/pr_review.txt"
    MCP_PATH = BASE_DIR / "mcp.json"
    SCHEMA_PATH = BASE_DIR / "prompts/review_schema.json"

    @classmethod
    def validate(cls):
        for name in (
            "SLACK_BOT_TOKEN",
            "SLACK_APP_TOKEN",
            "SLACK_USER_ID",
            "SLACK_ALLOWED_CHANNELS",
            "GITHUB_ALLOWED_ORGS",
            "REVIEW_TRIGGER",
        ):
            if not getattr(cls, name):
                raise ValueError(f"Missing configuration: {name}")
        if not os.getenv("CLAUDE_WORKSPACE") or not cls.CLAUDE_WORKSPACE.is_dir():
            raise ValueError("Claude workspace directory does not exist")
        if cls.CLAUDE_TIMEOUT <= 0:
            raise ValueError("CLAUDE_TIMEOUT must be positive")
        for executable in (cls.CLAUDE_EXECUTABLE, "gh", "git"):
            if not shutil.which(executable):
                raise ValueError(f"Executable not found: {executable}")
        for path in (cls.PROMPT_PATH, cls.MCP_PATH, cls.SCHEMA_PATH):
            if not path.is_file():
                raise ValueError(f"Missing file: {path}")
