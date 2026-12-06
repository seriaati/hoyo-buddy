from __future__ import annotations

import concurrent.futures
import contextlib
from typing import TYPE_CHECKING

import aiohttp
import asyncpg
from aiohttp_client_cache.backends.redis import RedisBackend
from aiohttp_client_cache.backends.sqlite import SQLiteBackend
from aiohttp_client_cache.session import CachedSession

from hoyo_buddy.bot.bot import HoyoBuddy
from hoyo_buddy.config import CONFIG
from hoyo_buddy.constants import POOL_MAX_WORKERS
from hoyo_buddy.db.pgsql import Database
from hoyo_buddy.l10n import translator

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
CACHE_EXPIRE = 12 * 3600  # 12 hours


@contextlib.asynccontextmanager
async def create_bot(*, gateway: bool) -> AsyncGenerator[HoyoBuddy]:
    if CONFIG.is_dev:
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=POOL_MAX_WORKERS)
    else:
        executor = concurrent.futures.ProcessPoolExecutor(max_workers=POOL_MAX_WORKERS)

    if CONFIG.redis_url is not None:
        backend = RedisBackend(
            address=CONFIG.redis_url, cache_name="hoyo_buddy", expire_after=CACHE_EXPIRE
        )
    else:
        backend = SQLiteBackend(cache_name=".cache/hoyo_buddy", expire_after=CACHE_EXPIRE)

    with executor:
        async with (
            asyncpg.create_pool(CONFIG.db_url) as pool,
            aiohttp.ClientSession(headers={"User-Agent": USER_AGENT}) as session,
            CachedSession(cache=backend) as cache_session,
            Database(),
            translator,
            HoyoBuddy(
                session=session,
                cache_session=cache_session,
                pool=pool,
                config=CONFIG,
                executor=executor,
                gateway=gateway,
            ) as bot,
        ):
            yield bot
