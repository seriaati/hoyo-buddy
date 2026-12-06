from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import orjson
from fastapi import FastAPI, Request, Response
from loguru import logger
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

if TYPE_CHECKING:
    from hoyo_buddy.bot.bot import HoyoBuddy

PING_TYPE = 1
PONG_BODY = b'{"type":1}'
DRAIN_TIMEOUT = 15 * 60  # Interaction tokens expire after 15 minutes, so nothing can respond later


class InteractionsServer:
    def __init__(self, bot: HoyoBuddy, public_key: str) -> None:
        self.bot = bot
        self.verify_key = VerifyKey(bytes.fromhex(public_key))
        self.in_flight: set[asyncio.Task[Any]] = set()

        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.app.add_api_route("/interactions", self.receive, methods=["POST"])
        self.app.add_api_route("/health", self.health, methods=["GET"])

    def _is_signed_by_discord(self, request: Request, body: bytes) -> bool:
        signature = request.headers.get("X-Signature-Ed25519")
        timestamp = request.headers.get("X-Signature-Timestamp")
        if signature is None or timestamp is None:
            return False

        try:
            self.verify_key.verify(timestamp.encode() + body, bytes.fromhex(signature))
        except (BadSignatureError, ValueError):
            return False
        return True

    async def receive(self, request: Request) -> Response:
        body = await request.body()
        # Discord removes the endpoint URL if it ever accepts a request with a bad signature
        if not self._is_signed_by_discord(request, body):
            return Response(status_code=401)

        data = orjson.loads(body)
        if data["type"] == PING_TYPE:
            # PING is the one type that can't be answered through the callback endpoint
            return Response(PONG_BODY, media_type="application/json")

        tasks_before = asyncio.all_tasks()
        self.bot._connection.parse_interaction_create(data)
        # discord.py starts every handler for the interaction as a task during the call above
        handler_tasks = asyncio.all_tasks() - tasks_before
        self.in_flight.update(handler_tasks)
        for task in handler_tasks:
            task.add_done_callback(self.in_flight.discard)

        # Handlers respond through the callback endpoint, after which Discord wants a bodiless 202
        return Response(status_code=202)

    async def health(self) -> Response:
        return Response(status_code=200)

    async def drain(self) -> None:
        if not self.in_flight:
            return

        logger.info(f"Waiting for {len(self.in_flight)} interaction tasks to finish")
        _, pending = await asyncio.wait(self.in_flight, timeout=DRAIN_TIMEOUT)
        if pending:
            logger.warning(f"{len(pending)} interaction tasks still running after drain timeout")
