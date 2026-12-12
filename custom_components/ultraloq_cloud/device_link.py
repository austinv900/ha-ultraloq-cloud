"""Attach cloud lock entities to an existing Matter (or other) lock device."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.util import slugify

from .api import LockInfo
from .const import CONF_AUTO_LINK, CONF_LOCK_OVERRIDES, DOMAIN, MANUFACTURER

MATTER_DOMAIN = "matter"


def matter_serial_identifier(serial: str) -> tuple[str, str]:
    """Identifier Matter uses for a lock serial number."""
    return (MATTER_DOMAIN, f"serial_{serial}")


@dataclass(frozen=True)
class LockAttachment:
    """Where one cloud lock's entities should be registered."""

    identifiers: frozenset[tuple[str, str]]
    linked: bool
    lock_entity_id: str | None
    device_id: str | None = None


def _lock_entity_id(registry: er.EntityRegistry, device_id: str) -> str | None:
    """Return a lock entity on this device, preferring one that is enabled."""
    entries = er.async_entries_for_device(
        registry, device_id, include_disabled_entities=True
    )
    locks = [entry for entry in entries if entry.domain == "lock"]
    for entry in locks:
        if entry.disabled_by is None:
            return entry.entity_id
    if locks:
        return locks[0].entity_id
    return None


def _device_for_identifiers(
    dev_reg: dr.DeviceRegistry, identifiers: set[tuple[str, str]]
) -> dr.DeviceEntry | None:
    matches = dev_reg.async_get_devices(identifiers=identifiers)
    return matches[0] if matches else None


def _is_our_device(device: dr.DeviceEntry) -> bool:
    return bool(device.identifiers) and all(
        domain == DOMAIN for domain, _ in device.identifiers
    )


def _identifiers_for(
    device: dr.DeviceEntry, serial: str | None
) -> frozenset[tuple[str, str]]:
    """Identifiers that attach entities to this device without renaming it.

    When the device carries Matter's serial identifier, use only that pair so
    Matter keeps its own name, manufacturer, and model.
    """
    if serial:
        matter_id = matter_serial_identifier(serial)
        if matter_id in device.identifiers:
            return frozenset({matter_id})
    return frozenset(device.identifiers)


class LockLinker:
    """Resolve cloud locks to Home Assistant devices."""

    def __init__(self, hass: HomeAssistant, entry: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.attachments: dict[str, LockAttachment] = {}
        self.busy = False

    def rebuild(self, locks: dict[str, LockInfo]) -> None:
        """Recompute attachments from options and the device registry."""
        options = self.entry.options
        auto_link = bool(options.get(CONF_AUTO_LINK, True))
        overrides = options.get(CONF_LOCK_OVERRIDES) or {}
        if not isinstance(overrides, dict):
            overrides = {}
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        self.attachments = {
            lock.uuid: self._resolve(lock, auto_link, overrides, dev_reg, ent_reg)
            for lock in locks.values()
        }

    def _resolve(
        self,
        lock: LockInfo,
        auto_link: bool,
        overrides: dict[str, Any],
        dev_reg: dr.DeviceRegistry,
        ent_reg: er.EntityRegistry,
    ) -> LockAttachment:
        override = overrides.get(lock.uuid)
        if isinstance(override, str) and override:
            attached = self._attachment_for_entity(override, lock, ent_reg, dev_reg)
            if attached is not None:
                return attached
        if auto_link:
            attached = self._attachment_by_serial(lock, dev_reg, ent_reg)
            if attached is not None:
                return attached
        return LockAttachment(
            identifiers=frozenset({(DOMAIN, lock.uuid)}),
            linked=False,
            lock_entity_id=None,
            device_id=None,
        )

    def _attachment_for_entity(
        self,
        entity_id: str,
        lock: LockInfo,
        ent_reg: er.EntityRegistry,
        dev_reg: dr.DeviceRegistry,
    ) -> LockAttachment | None:
        entity = ent_reg.async_get(entity_id)
        if entity is None or entity.domain != "lock" or not entity.device_id:
            return None
        device = dev_reg.async_get(entity.device_id)
        if device is None or _is_our_device(device):
            return None
        return LockAttachment(
            identifiers=_identifiers_for(device, lock.serial_number),
            linked=True,
            lock_entity_id=entity.entity_id,
            device_id=device.id,
        )

    def _attachment_by_serial(
        self,
        lock: LockInfo,
        dev_reg: dr.DeviceRegistry,
        ent_reg: er.EntityRegistry,
    ) -> LockAttachment | None:
        serial = (lock.serial_number or "").strip()
        if not serial:
            return None
        matter_id = matter_serial_identifier(serial)
        device = _device_for_identifiers(dev_reg, {matter_id})
        if device is not None and not _is_our_device(device):
            return LockAttachment(
                identifiers=frozenset({matter_id}),
                linked=True,
                lock_entity_id=_lock_entity_id(ent_reg, device.id),
                device_id=device.id,
            )
        matches: list[tuple[dr.DeviceEntry, str]] = []
        for candidate in dev_reg.devices:
            if str(candidate.serial_number or "").strip() != serial:
                continue
            if _is_our_device(candidate):
                continue
            lock_entity = _lock_entity_id(ent_reg, candidate.id)
            if lock_entity is None:
                continue
            matches.append((candidate, lock_entity))
        if not matches:
            return None
        matches.sort(
            key=lambda item: (
                0
                if any(domain == MATTER_DOMAIN for domain, _ in item[0].identifiers)
                else 1
            )
        )
        found, lock_entity = matches[0]
        return LockAttachment(
            identifiers=_identifiers_for(found, serial),
            linked=True,
            lock_entity_id=lock_entity,
            device_id=found.id,
        )

    def is_linked(self, lock_uuid: str) -> bool:
        attachment = self.attachments.get(lock_uuid)
        return bool(attachment and attachment.linked)

    def lock_entity_id(self, lock_uuid: str) -> str | None:
        attachment = self.attachments.get(lock_uuid)
        if attachment is None or not attachment.linked:
            return None
        return attachment.lock_entity_id

    def attached_device(self, lock_uuid: str) -> dr.DeviceEntry | None:
        """The existing device a linked lock's entities belong on.

        This is the Matter (or other) device itself. Passing only its
        identifiers into ``device_info`` makes Home Assistant create a second
        device on this config entry, named after the account.
        """
        attachment = self.attachments.get(lock_uuid)
        if attachment is None or not attachment.linked or not attachment.device_id:
            return None
        return dr.async_get(self.hass).async_get(attachment.device_id)

    def device_info(self, lock: LockInfo) -> DeviceInfo:
        """Device info for entities of this lock.

        Linked locks contribute only identifiers, so the Matter device keeps
        its name and manufacturer. Unlinked locks keep a cloud device.
        """
        attachment = self.attachments.get(lock.uuid)
        if attachment and attachment.linked:
            return DeviceInfo(identifiers=set(attachment.identifiers))
        info: dict[str, Any] = {
            "identifiers": {(DOMAIN, lock.uuid)},
            "name": lock.name,
            "manufacturer": MANUFACTURER,
        }
        hub = _device_for_identifiers(
            dr.async_get(self.hass), {(DOMAIN, self.entry.entry_id)}
        )
        if hub is not None:
            info["via_device_id"] = hub.id
        if lock.model:
            info["model"] = lock.model
        if lock.firmware:
            info["sw_version"] = lock.firmware
        if lock.serial_number:
            info["serial_number"] = lock.serial_number
        return DeviceInfo(**info)

    def sync_entity_devices(self) -> None:
        """Move existing entities onto the device selected for their lock.

        Unique IDs stay the same, so entity IDs and history stay. Only the
        device association changes. This covers installs that already created
        a standalone cloud device before Matter linking existed.
        """
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        for reg_entry in er.async_entries_for_config_entry(
            ent_reg, self.entry.entry_id
        ):
            lock_uuid = _lock_uuid_from_unique_id(
                reg_entry.unique_id, self.entry.entry_id
            )
            attachment = self.attachments.get(lock_uuid or "")
            if lock_uuid is None or attachment is None:
                continue
            if attachment.linked and attachment.device_id:
                device = dev_reg.async_get(attachment.device_id)
            else:
                device = _device_for_identifiers(dev_reg, set(attachment.identifiers))
            if device is None and not attachment.linked:
                device = dev_reg.async_get_or_create(
                    config_entry_id=self.entry.entry_id,
                    identifiers=set(attachment.identifiers),
                )
            if device is not None and reg_entry.device_id != device.id:
                ent_reg.async_update_entity(reg_entry.entity_id, device_id=device.id)

    def migrate_linked_entity_ids(self) -> None:
        """Rename account-slug entity ids onto the linked device's name.

        v1.1.0 registered linked entities on a device named after the account,
        so new ids looked like ``sensor.austin_vandersluis_club_last_user``.
        Rename those to ``<device slug>_<key>`` once, when the user has not
        set a custom name and the target id is free. The account user-count
        sensor is left alone, and so is any id the user already changed.
        """
        account_slug = slugify(self.entry.title or "")
        if not account_slug:
            return
        ent_reg = er.async_get(self.hass)
        dev_reg = dr.async_get(self.hass)
        for reg_entry in list(
            er.async_entries_for_config_entry(ent_reg, self.entry.entry_id)
        ):
            if reg_entry.name is not None:
                continue
            if reg_entry.unique_id == f"{self.entry.entry_id}_user_count":
                continue
            prefix = f"{reg_entry.domain}.{account_slug}_"
            if not reg_entry.entity_id.startswith(prefix):
                continue
            lock_uuid = _lock_uuid_from_unique_id(
                reg_entry.unique_id, self.entry.entry_id
            )
            attachment = self.attachments.get(lock_uuid or "")
            if (
                lock_uuid is None
                or attachment is None
                or not attachment.linked
                or not attachment.device_id
            ):
                continue
            key = reg_entry.unique_id[len(lock_uuid) + 1 :]
            if not key:
                continue
            object_id = reg_entry.entity_id.split(".", 1)[1]
            if not _is_account_object_id(object_id, account_slug, key):
                continue
            device = dev_reg.async_get(attachment.device_id)
            if device is None:
                continue
            device_slug = slugify(device.name_by_user or device.name or "")
            if not device_slug:
                continue
            target = f"{reg_entry.domain}.{device_slug}_{key}"
            if target == reg_entry.entity_id:
                continue
            if ent_reg.async_get(target) is not None:
                continue
            if self.hass.states.get(target) is not None:
                continue
            ent_reg.async_update_entity(reg_entry.entity_id, new_entity_id=target)

    def remove_orphaned_cloud_devices(self) -> None:
        """Drop standalone cloud devices whose entities now live elsewhere."""
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        for lock_uuid, attachment in self.attachments.items():
            if not attachment.linked:
                continue
            device = _device_for_identifiers(dev_reg, {(DOMAIN, lock_uuid)})
            if device is None:
                continue
            if er.async_entries_for_device(
                ent_reg, device.id, include_disabled_entities=True
            ):
                continue
            dev_reg.async_remove_device(device.id)

    def remove_shadow_devices(self) -> None:
        """Drop account-named devices created by copying a Matter identifier.

        Identifiers are unique per config entry, so registering a Matter
        serial on this entry created a second device named after the account.
        Once its entities have moved, that device has nothing left on it.
        """
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        for attachment in self.attachments.values():
            if not attachment.linked:
                continue
            for device in dev_reg.async_get_devices(
                identifiers=set(attachment.identifiers)
            ):
                if device.config_entry_id != self.entry.entry_id:
                    continue
                if attachment.device_id and device.id == attachment.device_id:
                    continue
                if er.async_entries_for_device(
                    ent_reg, device.id, include_disabled_entities=True
                ):
                    continue
                dev_reg.async_remove_device(device.id)


def _is_account_object_id(object_id: str, account_slug: str, key: str) -> bool:
    """True for the generated id, including Home Assistant's ``_2`` suffix."""
    base = f"{account_slug}_{key}"
    return object_id == base or re.fullmatch(re.escape(base) + r"_\d+", object_id)


def _lock_uuid_from_unique_id(unique_id: str, entry_id: str) -> str | None:
    if unique_id == f"{entry_id}_user_count":
        return None
    for suffix in (
        "_cloud_work_mode",
        "_last_activity",
        "_last_user",
        "_cloud_lock",
        "_battery",
        "_online",
    ):
        if unique_id.endswith(suffix):
            return unique_id[: -len(suffix)]
    return None


def refresh_lock_entities(hass: HomeAssistant, entry_id: str) -> None:
    """Ask entities to publish device_info again after a registry change."""
    for platform in async_get_platforms(hass, DOMAIN):
        config_entry = platform.config_entry
        if config_entry is None or config_entry.entry_id != entry_id:
            continue
        for entity in platform.entities.values():
            entity.async_write_ha_state()
