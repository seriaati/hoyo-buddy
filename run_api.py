import asyncio
import contextlib

import uvicorn

from hoyo_buddy.api.app import app
from hoyo_buddy.config import CONFIG
from hoyo_buddy.l10n import translator
from hoyo_buddy.utils import setup_async_event_loop, setup_logging, setup_sentry, wrap_task_factory

GRACEFUL_SHUTDOWN_TIMEOUT = 30


async def main() -> None:
    port = CONFIG.api_port
    if port is None:
        msg = "API port is not set, pass --api_port or set API_PORT."
        raise RuntimeError(msg)

    wrap_task_factory()
    # One file per port, because both replicas run side by side
    setup_logging(f"logs/api_{port}.log")
    setup_async_event_loop()
    setup_sentry(CONFIG.api_sentry_dsn)
    await translator.load()

    config = uvicorn.Config(
        app,
        host="localhost",
        port=port,
        log_config=None,
        log_level=None,
        # Must stay below pm2's kill_timeout for hb-api-* in pm2.json
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_TIMEOUT,
    )
    server = uvicorn.Server(config)
    await server.serve()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
        try:
            import uvloop
        except ImportError:
            asyncio.run(main())
        else:
            uvloop.run(main())
