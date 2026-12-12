"""Websocket frame parsing and a fake connection."""

from __future__ import annotations

import json

import aiohttp

from custom_components.ultraloq_cloud.websocket import (
    UltraloqWebSocket,
    parse_ws_message,
)


def test_status_and_event_frames_match_the_capture() -> None:
    unlock = {
        "cmd": "report.device.status",
        "data": [
            {
                "uuid": "0C:7F:ED:15:DD:61",
                "status": {
                    "is_locked": 1,
                    "battery": 3,
                    "work_mode": 0,
                    "door_sensor": 1,
                    "model": "BOLT-PRO",
                },
            }
        ],
    }
    updates = parse_ws_message(unlock)
    assert updates[0].kind == "status"
    assert updates[0].uuid == "0C:7F:ED:15:DD:61"
    assert updates[0].status["is_locked"] == 1

    online = parse_ws_message(
        {
            "cmd": "Report.Device.Online",
            "data": [{"uuid": "0C:7F:ED:15:DD:61", "online": 0}],
        }
    )
    assert online[0].kind == "online"
    assert online[0].online == 0
    assert (
        parse_ws_message({"cmd": "report.event.new", "data": {"count": 1}})[0].kind
        == "event"
    )
    assert parse_ws_message({"cmd": "ping"}) == []


async def test_socket_sends_login_and_does_not_log_the_token(hass, caplog) -> None:
    token = "test-token-value"
    sent = []

    class Message:
        def __init__(self, data: str) -> None:
            self.type = aiohttp.WSMsgType.TEXT
            self.data = data

    class Socket:
        def __init__(self) -> None:
            self._messages = [
                Message(
                    json.dumps(
                        {
                            "cmd": "report.device.status",
                            "data": [
                                {
                                    "uuid": "0C:7F:ED:15:DD:61",
                                    "status": {"is_locked": 2},
                                }
                            ],
                        }
                    )
                )
            ]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._messages:
                raise StopAsyncIteration
            return self._messages.pop(0)

        async def send_json(self, payload):
            sent.append(payload)

    class Connect:
        async def __aenter__(self):
            return Socket()

        async def __aexit__(self, *exc):
            return False

    class Session:
        def ws_connect(self, url, heartbeat=None):
            assert url == "wss://air.ultraloq.com/ws/"
            return Connect()

    class Client:
        def __init__(self) -> None:
            self.token = token
            self.session = Session()

    class Coordinator:
        def __init__(self) -> None:
            self.payloads = []

        def apply_ws_payload(self, payload):
            self.payloads.append(payload)

    coordinator = Coordinator()
    socket = UltraloqWebSocket(hass, Client(), coordinator)
    await socket._connect_once()  # noqa: SLF001
    assert sent[0]["cmd"] == "login"
    assert sent[0]["data"]["x-token"] == token
    assert token not in caplog.text
    assert coordinator.payloads[0]["cmd"] == "report.device.status"
