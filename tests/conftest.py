"""Pytest setup for the ULTRALOQ Cloud integration."""

from __future__ import annotations

import pytest

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load the custom component under test."""
    return


@pytest.fixture(autouse=True)
def block_ultraloq_websocket(monkeypatch, enable_custom_integrations):
    """Keep polling tests off the network websocket."""

    def _start(self) -> None:
        return None

    monkeypatch.setattr(
        "custom_components.ultraloq_cloud.websocket.UltraloqWebSocket.start",
        _start,
    )
