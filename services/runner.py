import asyncio
import os
import signal


class CommandError(RuntimeError):
    """Raised when a CLI command exits non-zero.

    stderr is kept on the exception object only. Callers decide whether it is
    safe to log; the message itself never includes it.
    """

    def __init__(self, command, returncode, stderr):
        super().__init__(f"{command} failed (exit {returncode})")
        self.command = command
        self.returncode = returncode
        self.stderr = stderr


async def run(*args, cwd=None, payload=None, timeout=60):
    # Do not expose Slack credentials to CLI subprocesses.
    env = {k: v for k, v in os.environ.items() if not k.startswith("SLACK_")}
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=env,
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(payload), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.communicate()
        raise
    if process.returncode:
        # Avoid logging private source, tokens or ticket data from stderr.
        raise CommandError(
            args[0], process.returncode, stderr.decode("utf-8", "replace")
        )
    return stdout.decode("utf-8")
