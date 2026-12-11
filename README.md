# AI PR Reviewer

![AI PR Reviewer social preview](pr-review-agent-social-preview.jpg)

A lightweight Python agent that reviews GitHub pull requests using Claude Code whenever someone tags the configured reviewer in Slack with `Review PR`.

The agent retrieves the PR metadata and exact source code, checks the implementation and impacted areas, verifies Linear tickets when provided, and submits the appropriate GitHub review. Slack receives a short status in the original thread, mentioning the requester.

## 1. How it works

1. A developer tags the configured reviewer in an allowed Slack channel with `Review PR` and one or more PR links.
2. The agent acknowledges the request with an 👀 reaction using the reviewer's Slack account.
3. Python retrieves PR metadata and existing review comments using GitHub CLI.
4. Python discovers the local repository recursively, fetches missing commits and prepares a temporary source snapshot at the exact PR head commit. If the repository is not available locally, it uses a temporary bare repository.
5. Claude Code reviews the diff, related files, impacted functionality and relevant Linear tickets using read-only tools.
6. Python validates the findings and submits the GitHub review (if writes are enabled).
7. The agent replies in the original Slack thread using the reviewer's authorized Slack account and tags the requester.
8. Temporary source snapshots are removed.

No Redis, database, Docker, web server or public webhook is required. Requests are processed one at a time using an in-memory queue.

> This README describes the v2 project plus the subsequent changes for personal Slack reactions/replies, requester mentions, natural GitHub review summaries, impact analysis and re-reviews. If you are installing the original v2 ZIP, apply those changes first.

## 2. Prerequisites

- macOS or Linux.
- Python 3.12+ (3.13 was used locally; the project uses modern tar extraction APIs).
- Git and GitHub CLI (`gh`).
- Claude Code CLI and an authorized Claude account or supported API authentication.
- Access to the relevant GitHub organizations and repositories.
- Linear access if ticket verification is needed.
- Permission to create and install an app in the Slack workspace.
- Company authorization for automated reviews, personal-account posting and sending source code/ticket information to Claude.

## 3. Prepare the project

Open a terminal and navigate to the project folder. Replace example paths with your own.

```bash
cd /Users/user/Desktop/work/pr-review-agent
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Create the environment file if it does not already exist:

```bash
cp .env.example .env
chmod 600 .env
```

Do not overwrite an existing `.env` containing working credentials. Keep `.env` and `.venv/` in `.gitignore`.

## 4. Create the Slack app

1. Open https://api.slack.com/apps.
2. Select **Create New App → Paste a manifest** (or the equivalent manifest option).
3. Select your workspace and choose YAML.
4. Paste the following configuration:

```yaml
display_information:
  name: AI PR Reviewer
  description: Pull request review assistant
features:
  bot_user:
    display_name: AI PR Reviewer
    always_online: false
oauth_config:
  scopes:
    bot:
      - channels:history
      - groups:history
      - chat:write
    user:
      - chat:write
      - reactions:write
settings:
  event_subscriptions:
    bot_events:
      - message.channels
      - message.groups
  org_deploy_enabled: false
  socket_mode_enabled: true
  token_rotation_enabled: false
```

5. Review the configuration and create the app.

For an existing app, add the user scopes under **OAuth & Permissions → User Token Scopes**, then reinstall the app. The bot listens for messages; the user token performs visible Slack actions. The bot's `chat:write` scope is retained for compatibility but is not needed by the final user-client-only posting implementation.

### 4.1 App-level token

- Open **Basic Information → App-Level Tokens**.
- Select **Generate Token and Scopes**.
- Enter a token name, add `connections:write`, and generate it.
- Copy the `xapp-` token into `SLACK_APP_TOKEN`.

### 4.2 Bot and user tokens

- Open **OAuth & Permissions**.
- Install or reinstall the application to the workspace and authorize it as the intended reviewer.
- Copy the Bot User OAuth Token (`xoxb-`) into `SLACK_BOT_TOKEN`.
- Copy the User OAuth Token (`xoxp-`) into `SLACK_USER_TOKEN`.
- If the user token is not available, verify the user scopes and workspace administrator approval.

The user token must belong to the same account as `SLACK_USER_ID`. The updated `start()` method checks this via `auth.test`. Never share tokens in Slack, logs, screenshots or source control.

### 4.3 Personal Slack ID and allowed channels

Open your Slack profile, select the three-dot menu and choose **Copy member ID**. It usually starts with `U` or `W`. This is not the application's Client ID.

Open each intended Slack channel, click the channel name and copy the channel ID from its details. Add the app to each channel using:

```text
/invite @AI PR Reviewer
```

Use comma-separated channel IDs in `SLACK_ALLOWED_CHANNELS`. Both the bot and the user account must have access to the relevant channels. The bot does not monitor arbitrary personal DMs.

## 5. Set up GitHub

On macOS, if required:

```bash
brew install git gh
```

Check installation and authentication:

```bash
git --version
gh --version
gh auth status
```

If not authenticated:

```bash
gh auth login
gh auth setup-git
```

Use your authorized GitHub identity and complete any organization SSO requirements. `gh auth setup-git` configures Git to use GitHub CLI credentials for HTTPS; existing SSH remotes need their own working SSH authentication.

Test a real PR (replace the example URL):

```bash
gh pr view https://github.com/ORG/REPO/pull/123
gh pr diff https://github.com/ORG/REPO/pull/123
```

Python uses `gh` and `git` directly; a GitHub MCP server is not required. The authenticated identity must have appropriate review permissions if writes are enabled. GitHub does not allow approving your own PR.

## 6. Set up Claude Code

If `claude` is not installed, use the official installer or Homebrew on macOS:

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

Check the official documentation at https://code.claude.com/docs/en/setup if your installation method differs. If the executable exists in `~/.local/bin` but is not found, add that directory to your shell PATH.

```bash
which claude
claude --version
claude
```

Complete authentication and exit the interactive session. Test non-interactive execution:

```bash
claude -p "Reply with OK" --output-format json
```

The project invokes Claude Code directly, not a separate Python Claude SDK. Ensure the authentication method is authorized for unattended use and that usage limits or billing are suitable for the workload.

## 7. Set up Linear (for ticket-based reviews)

Check existing MCP connections:

```bash
claude mcp list
```

If Linear is missing or not authenticated, add a user-scoped server named `linear`:

```bash
claude mcp add --transport http --scope user linear https://mcp.linear.app/mcp
claude
```

Inside Claude Code, enter `/mcp`, select `linear`, authenticate and complete browser authorization. Exit and run `claude mcp list` again.

The project includes `mcp.json`:

```json
{"mcpServers":{"linear":{"type":"http","url":"https://mcp.linear.app/mcp"}}}
```

Claude runs with this dedicated MCP configuration to exclude unrelated connectors. Test the same configuration used by the application (replace `ENG-123` with a real ticket):

```bash
claude -p "Read Linear ticket ENG-123 without modifying it" \
  --strict-mcp-config --mcp-config "$PWD/mcp.json" \
  --permission-mode dontAsk \
  --allowedTools "mcp__linear__get_issue,mcp__linear__list_issues" \
  --output-format json
```

Tool names must match your installed Linear MCP tools. If the test fails, inspect `/mcp` and permission denials. Only authorize necessary read-only tools in `services/claude_service.py`. A PR-only review does not require a Linear ticket.

## 8. Configure the environment

Update `.env` with your actual values:

```dotenv
# Slack
SLACK_BOT_TOKEN=xoxb-replace-me
SLACK_APP_TOKEN=xapp-replace-me
SLACK_USER_TOKEN=xoxp-replace-me
SLACK_USER_ID=U_REPLACE_ME
SLACK_ALLOWED_CHANNELS=C_REPLACE_ME

# Claude
CLAUDE_EXECUTABLE=claude
CLAUDE_WORKSPACE=/Users/user/Desktop/work
CLAUDE_TIMEOUT=900

# GitHub
GITHUB_ALLOWED_ORGS=allhenry,allhenry-elixir
GITHUB_WRITE_ENABLED=false

# Application
REVIEW_TRIGGER=Review PR
LOG_LEVEL=INFO
```

| Variable | Description |
| --- | --- |
| `SLACK_BOT_TOKEN` | Bot authentication for listening to Slack events. |
| `SLACK_APP_TOKEN` | Socket Mode connection. |
| `SLACK_USER_TOKEN` | Personal-account reactions and thread replies. |
| `SLACK_USER_ID` | Personal member ID required in the mention. |
| `SLACK_ALLOWED_CHANNELS` | Comma-separated permitted channel IDs. |
| `CLAUDE_EXECUTABLE` | Claude executable name or absolute path. |
| `CLAUDE_WORKSPACE` | Existing parent directory to search recursively for repositories. |
| `CLAUDE_TIMEOUT` | Review timeout in seconds. |
| `GITHUB_ALLOWED_ORGS` | Comma-separated permitted repository owners. |
| `GITHUB_WRITE_ENABLED` | `false` for dry runs; `true` for live GitHub reviews. |
| `REVIEW_TRIGGER` | Case-insensitive review request phrase. |
| `LOG_LEVEL` | Python logging level. |

The old `CLAUDE_ALLOWED_TOOLS` variable is no longer used in v2. There are no sender allowlists. Anyone in an allowed channel who tags the reviewer with the trigger phrase can request a review. This is a trusted-channel workflow, not proof of the reviewer's personal authorization for each approval.

## 9. Run tests and start the agent

```bash
source .venv/bin/activate
python -m unittest discover -s tests -v
python main.py
```

The original test suite has six tests covering review decisions, notes, PR URLs, unexpected PRs, fetching missing commits and exact source snapshots. All should pass before running the agent. On macOS, if the snapshot test compares `/var` with `/private/var`, update its expected `repo` path to `repo.resolve()`.

Keep the terminal running. Stop the agent with `Ctrl+C`.

## 10. Request a review

In an allowed Slack channel, select the actual personal mention from Slack's mention picker (not plain text).

### PR only

```text
@Harish Review PR
PR: https://github.com/ORG/REPO/pull/123
```

### One ticket, multiple PRs

```text
@Harish Review PR
Ticket: https://linear.app/WORKSPACE/issue/ENG-123/example
Backend: https://github.com/ORG/backend/pull/123
Frontend: https://github.com/ORG/frontend/pull/456
```

### One PR, multiple tickets

```text
@Harish Review PR
PR: https://github.com/ORG/REPO/pull/123
Tickets: ENG-123, ENG-124
```

### Custom notes

Put notes after the PR and ticket links:

```text
Notes: Don't post comments. Share them directly on Slack.
```

This performs a Slack-only review, without GitHub writes.

```text
Notes: Don't approve. Add comments only.
```

This submits a comment-only review without approval or a change request.

```text
Notes: I have already reviewed the PR manually. Review it for formality and approve it to unblock.
```

The agent still independently reviews the code. Blocking findings or incomplete evidence prevent approval.

```text
Notes: Focus on database performance and backward compatibility.
```

The agent prioritizes the requested areas without ignoring significant defects. The v2 notes parser recognizes predefined phrases; unknown notes default to Slack-only. It is not a general natural-language permission system.

## 11. Review results

| Status | GitHub action |
| --- | --- |
| Approved | Approve when the review is complete and there are no actionable findings. |
| Approved with comments | Post non-blocking findings and approve. |
| Changes requested | Post blocking findings and request changes. |
| Review incomplete | Do not approve; explain the missing evidence briefly on Slack. |
| Review completed — approval pending | Comment-only mode. |
| Dry run | Recommendation only; nothing is submitted to GitHub. |

The default Slack response is short and tags the requester. Findings and a specific, natural review summary are posted on GitHub. Slack-only notes send findings to the thread instead. The team should be informed that these actions are performed by an agent on the reviewer's behalf.

After verifying dry-run behavior in a test repository, set `GITHUB_WRITE_ENABLED=true` and restart the application to enable actual GitHub submissions. Do not enable writes until company permissions and the workflow have been verified.

## 12. Re-review after fixes

After fixing comments, the developer pushes a new commit to the same PR and sends another message containing the actual reviewer mention and `Review PR`.

The agent fetches the latest head, reads previous review comments and reviews the current code. With the updated re-review prompt, it checks previous findings against the new source and looks for new regressions.

Same-commit duplicate submissions are skipped, including prior comment-only reviews. A new commit permits another review. The agent does not automatically resolve GitHub conversation threads. The phrase `Please Re-review PR` is not supported by the default trigger unless the trigger logic is extended.

## 13. Repository handling

Repositories can be nested under the workspace, for example:

```text
work/
├── elixir/
│   └── xcs-web-app/
├── exchange/
│   └── exchange-api-portfolio/
└── pr-review-agent/
```

Python matches repositories using their Git origin and fetches missing commits without switching the active branch or changing working files. Git fetch can update the Git object database and FETCH_HEAD.

The review uses a temporary directory containing the exact committed source, merge-base diff and prior review comments. If a repository is not present, a temporary bare repository is created and removed after use. There is no requirement to clone every repository locally.

## 14. Troubleshooting

| Issue | What to check |
| --- | --- |
| `claude not found` | Install Claude or configure its absolute executable path and PATH. |
| `Claude workspace directory does not exist` | Verify `CLAUDE_WORKSPACE` points to an existing directory. |
| No Slack response | Check Socket Mode, tokens, bot channel membership, allowed channel ID, real personal mention and trigger text. |
| `missing_scope` on reaction/reply | Add `reactions:write` and `chat:write` under User Token Scopes; reinstall and update user token. |
| Slack identity mismatch | Authorize using the configured reviewer's personal account. |
| `already_reacted` | Expected when the same user already added 👀; the reaction handler ignores it. |
| Git fetch fails | Check `gh auth status`, Git HTTPS/SSH credentials, SSO and repository permissions. |
| Linear permission denied | Check authentication, dedicated MCP configuration and exact read-only tool names. |
| Review incomplete | Check local logs for missing source, ticket context or denied tools. Do not bypass the safety check. |
| GitHub submission failed | Verify write flag, GitHub permissions, current head/base, comment positions and PR state. Check the PR before retrying. |

For local logs, temporarily set `LOG_LEVEL=DEBUG` if necessary. Avoid logging or sharing private source code, tickets, tokens or full CLI responses.

## 15. Project structure

```text
pr-review-agent/
├── main.py
├── config.py
├── requirements.txt
├── mcp.json
├── .env.example
├── .gitignore
├── README.md
├── prompts/
│   ├── pr_review.txt
│   └── review_schema.json
├── services/
│   ├── __init__.py
│   ├── slack_service.py
│   ├── claude_service.py
│   ├── github_service.py
│   ├── repository_service.py
│   ├── review_policy.py
│   └── runner.py
└── tests/
    ├── test_policy.py
    └── test_repository.py
```

## 16. Security and known limitations

- Keep Claude read-only; Python controls GitHub writes. Do not use `--dangerously-skip-permissions`.
- `runner.py` excludes all `SLACK_` environment variables from subprocesses, including the personal Slack user token. CLI permissions are not a full operating-system sandbox; use a dedicated account and restrict access to unrelated files.
- Slack messages, tickets, PR descriptions and repository files are untrusted inputs. Custom notes must never override blocking findings.
- All members of allowed channels can trigger reviews under the configured GitHub identity. Inform the team about automated actions and obtain explicit organizational approval.
- A restart loses queued requests and in-memory Slack deduplication state.
- Submodules, symlinks and archive-excluded/substituted files can be omitted; missing essential context must prevent approval.
- Static impact analysis cannot guarantee detection of every regression or cross-repository dependency. The agent does not execute application tests.
- GitHub head/base checks reduce stale reviews but are not atomic with submission. Keep branch protection and stale-approval dismissal enabled.
- Review submission failures are not automatically retried; check GitHub first to avoid duplicate submissions.
- Local unit tests do not verify live Slack, GitHub, Linear or Claude integration. Validate the personal-token changes and local application with a test channel and repository before enabling writes.
