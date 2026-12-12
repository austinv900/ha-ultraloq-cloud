"""Best-effort ULTRALOQ websocket.

The capture showed ``report.device.status`` pushes and no acknowledgement of
``login`` or ``ping``. Log rows are not pushed; ``report.event.new`` is only a
count, so it triggers a poll. Polling works when this socket is down.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import aiohttp

from .api import UltraloqClient
from .const import WS_URL
from .coordinator import UltraloqCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class WsUpdate:
    """One parsed push."""

    kind: str
    uuid: str | None = None
    status: dict[str, Any] | None = None
    online: int | None = None


def parse_ws_message(payload: dict[str, Any]) -> list[WsUpdate]:
    """Parse a server push. ``cmd`` is case-insensitive."""
    command = str(payload.get("cmd") or "").lower()
    data = payload.get("data")
    updates: list[WsUpdate] = []
    if command == "report.device.status" and isinstance(data, list):
        for item in data:
            if not isinstance(item, dict) or not item.get("uuid"):
                continue
            status = item.get("status") if isinstance(item.get("status"), dict) else {}
            updates.append(
                WsUpdate(kind="status", uuid=str(item["uuid"]), status=status)
            )
    elif command == "report.device.online" and isinstance(data, list):
        for item in data:
            if not isinstance(item, dict) or not item.get("uuid"):
                continue
            online = item.get("online")
            try:
                online_int = None if online is None else int(online)
            except TypeError, ValueError:
                online_int = None
            updates.append(
                WsUpdate(kind="online", uuid=str(item["uuid"]), online=online_int)
            )
    elif command == "report.event.new":
        updates.append(WsUpdate(kind="event"))
    return updates


class UltraloqWebSocket:
    """Maintain one socket per config entry. Failures are not fatal."""

    def __init__(
        self,
        hass,
        client: UltraloqClient,
        coordinator: UltraloqCoordinator,
    ) -> None:
        self._hass = hass
        self._client = client
        self._coordinator = coordinator
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._sleep = asyncio.sleep

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done() and not self._stopping

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stopping = False
        self._task = self._hass.async_create_background_task(
            self._run(),
            name="ultraloq_cloud_websocket",
        )

    def stop(self) -> None:
        self._stopping = True
        if self._task and not self._task.done():
            self._task.cancel()

    async def _run(self) -> None:
        backoff = 3
        while not self._stopping:
            try:
                await self._connect_once()
                backoff = 3
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOGGER.debug(
                    "ULTRALOQ websocket unavailable (%s)",
                    type(err).__name__,
                )
            if self._stopping:
                break
            try:
                await self._sleep(backoff)
            except asyncio.CancelledError:
                raise
            backoff = min(backoff * 2, 60)

    async def _connect_once(self) -> None:
        token = self._client.token
        if not token:
            return
        session = self._client_session()
        async with session.ws_connect(WS_URL, heartbeat=30) as websocket:
            await websocket.send_json({"cmd": "login", "data": {"x-token": token}})
            ping = asyncio.create_task(self._ping(websocket))
            try:
                async for message in websocket:
                    if self._stopping:
                        break
                    if message.type == aiohttp.WSMsgType.TEXT:
                        self._handle_text(message.data)
                    elif message.type in (
                        aiohttp.WSMsgType.CLOSED,
                        aiohttp.WSMsgType.CLOSING,
                        aiohttp.WSMsgType.ERROR,
                    ):
                        break
            finally:
                ping.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await ping

    def _client_session(self) -> aiohttp.ClientSession:
        return self._client.session

    async def _ping(self, websocket: aiohttp.ClientWebSocketResponse) -> None:
        while True:
            await self._sleep(30)
            await websocket.send_json({"cmd": "ping", "data": {"ts": int(time.time())}})

    def _handle_text(self, raw: str) -> None:
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict):
                self._coordinator.apply_ws_payload(payload)
        except Exception as err:
            _LOGGER.debug("ULTRALOQ websocket message ignored (%s)", type(err).__name__)
