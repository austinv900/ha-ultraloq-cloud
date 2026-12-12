"""ULTRALOQ Cloud integration."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import UltraloqClient
from .commands import CommandGate
from .const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_TOKEN_EXP,
    DOMAIN,
    MANUFACTURER,
)
from .coordinator import ActivityMonitor, UltraloqCoordinator, scan_interval_for
from .device_link import LockLinker, refresh_lock_entities
from .redact import install_secret_log_filter
from .services import async_setup_services
from .websocket import UltraloqWebSocket

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.LOCK, Platform.SELECT]


@dataclass
class UltraloqRuntimeData:
    """Objects kept on the config entry."""

    client: UltraloqClient
    coordinator: UltraloqCoordinator
    websocket: UltraloqWebSocket
    linker: LockLinker
    commands: CommandGate
    applied_options: dict


type UltraloqConfigEntry = ConfigEntry[UltraloqRuntimeData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services and the log redaction filter."""
    install_secret_log_filter()
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UltraloqConfigEntry) -> bool:
    """Log in, start polling, and forward sensor platforms."""
    install_secret_log_filter()

    def _on_token(token: str, expires_at: float) -> None:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_TOKEN: token, CONF_TOKEN_EXP: int(expires_at)},
        )

    client = UltraloqClient(
        async_get_clientsession(hass),
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        token=entry.data.get(CONF_TOKEN),
        token_exp=entry.data.get(CONF_TOKEN_EXP),
        on_token=_on_token,
    )
    monitor = ActivityMonitor(hass, entry.entry_id, client)
    coordinator = UltraloqCoordinator(
        hass,
        client,
        monitor,
        scan_interval=scan_interval_for(entry.options),
        config_entry=entry,
    )
    websocket = UltraloqWebSocket(hass, client, coordinator)
    linker = LockLinker(hass, entry)
    entry.runtime_data = UltraloqRuntimeData(
        client=client,
        coordinator=coordinator,
        websocket=websocket,
        linker=linker,
        commands=CommandGate(),
        applied_options=dict(entry.options),
    )
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    entry.async_on_unload(websocket.stop)
    websocket.start()
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        websocket.stop()
        raise
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        manufacturer=MANUFACTURER,
        model="ULTRALOQ Cloud",
        name=entry.title,
        configuration_url="https://air.ultraloq.com/",
    )
    if coordinator.data is not None:
        linker.rebuild(coordinator.data.locks)
        linker.migrate_linked_entity_ids()

    @callback
    def _on_coordinator() -> None:
        if coordinator.data is None or linker.busy:
            return
        linker.rebuild(coordinator.data.locks)

    @callback
    def _on_registry(_event: Event) -> None:
        if linker.busy or coordinator.data is None:
            return
        linker.busy = True
        try:
            linker.rebuild(coordinator.data.locks)
            linker.sync_entity_devices()
            linker.migrate_linked_entity_ids()
            refresh_lock_entities(hass, entry.entry_id)
            linker.remove_shadow_devices()
            linker.remove_orphaned_cloud_devices()
        finally:
            linker.busy = False

    entry.async_on_unload(coordinator.async_add_listener(_on_coordinator))
    entry.async_on_unload(
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _on_registry)
    )
    entry.async_on_unload(
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _on_registry)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    linker.sync_entity_devices()
    linker.remove_shadow_devices()
    linker.remove_orphaned_cloud_devices()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: UltraloqConfigEntry) -> bool:
    """Stop the websocket and unload sensors."""
    entry.runtime_data.websocket.stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_entry_updated(hass: HomeAssistant, entry: UltraloqConfigEntry) -> None:
    """Reload when options change. Token refreshes update data only."""
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None:
        return
    if dict(entry.options) == dict(runtime.applied_options):
        return
    await hass.config_entries.async_reload(entry.entry_id)
