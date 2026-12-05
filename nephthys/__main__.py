import asyncio
import contextlib
import logging

import matplotlib
import uvicorn
from aiohttp import ClientSession
from dotenv import load_dotenv
from starlette.applications import Starlette

from nephthys import runtime
from nephthys.config.legacy import load_settings
from nephthys.utils.env import env
from piccolo_conf import DB

load_dotenv()

try:
    import uvloop

    asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
except ImportError:
    pass

runtime.setup_logging()

# Prevent matplotlib from trying to open a window when generating graphs
matplotlib.use("agg")


@contextlib.asynccontextmanager
async def main(_app: Starlette):
    async with ClientSession() as session:
        env.session = session
        await DB.start_connection_pool()
        mode = await load_settings()
        await runtime.start(mode)
        logging.info(f"Nephthys started mode={mode} configured={env.configured}")

        yield

        await runtime.stop()
        await DB.close_connection_pool()


def start():
    uvicorn.run(
        "nephthys.utils.starlette:app",
        host="0.0.0.0",
        port=env.port,
        log_level="info" if env.environment != "production" else "warning",
        reload=env.environment == "development",
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    start()
