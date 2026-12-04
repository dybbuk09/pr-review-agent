import asyncio
import os
import signal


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
        raise RuntimeError(f"{args[0]} failed (exit {process.returncode})")
    return stdout.decode("utf-8")
