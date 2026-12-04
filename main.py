import asyncio
import logging
from config import Config
from services.slack_service import SlackService

logging.basicConfig(
    level=Config.LOG_LEVEL,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)


async def main():
    Config.validate()
    logging.info(
        "Starting AI PR Reviewer (GitHub writes: %s)", Config.GITHUB_WRITE_ENABLED
    )
    await SlackService().start()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Stopped")
    except Exception:
        logging.exception("Application failed")
        raise SystemExit(1)
