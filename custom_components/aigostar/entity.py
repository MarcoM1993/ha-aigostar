"""Base entity shared by every Aigostar platform."""
from __future__ import annotations

from collections.abc import Callable
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    COMMAND_SHADOW_GRACE_SECONDS,
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_KETTLE,
    DOMAIN,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import device_name

_LOGGER = logging.getLogger(__name__)

DEFAULT_MODELS = {
    DEVICE_TYPE_FAN: "Smart Fan",
    DEVICE_TYPE_KETTLE: "Smart Kettle",
}


def build_device_info(dev_data: AigostarDeviceData) -> DeviceInfo:
    """Device registry entry shared by all entities of one device."""
    raw = dev_data.raw_device or {}
    model = (
        raw.get("productName")
        or raw.get("categoryName")
        or DEFAULT_MODELS.get(dev_data.device_type, "Smart Bulb")
    )
    return DeviceInfo(
        identifiers={(DOMAIN, dev_data.iot_id)},
        name=device_name(raw, dev_data.iot_id),
        manufacturer="Aigostar",
        model=str(model).strip(),
        sw_version=raw.get("firmwareVersion") or raw.get("moduleVersion") or None,
    )


@callback
def async_setup_device_entities(
    entry: ConfigEntry,
    coordinator: AigostarCoordinator,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[AigostarDeviceData], list[Any]],
) -> None:
    """Add entities for current and future devices of the account.

    The factory returns the entities a device needs on this platform, or an
    empty list when the device does not belong here. A device that got no
    entities is asked again on the next refresh, because its type can still
    change once it reports its properties for the first time.
    """
    known_ids: set[str] = set()

    @callback
    def _async_discover() -> None:
        new_entities: list[Any] = []
        for iot_id, dev_data in (coordinator.data or {}).items():
            if iot_id in known_ids:
                continue
            entities = factory(dev_data)
            if entities:
                known_ids.add(iot_id)
                new_entities.extend(entities)
        if new_entities:
            async_add_entities(new_entities)

    _async_discover()
    entry.async_on_unload(coordinator.async_add_listener(_async_discover))


@callback
def async_remove_entity(hass: HomeAssistant, domain: str, unique_id: str) -> None:
    """Drop a registry entry this integration no longer provides."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(domain, DOMAIN, unique_id)
    if entity_id is not None:
        _LOGGER.info("Aigostar: removing %s, its device is not a %s", entity_id, domain)
        registry.async_remove(entity_id)


class AigostarEntity(CoordinatorEntity[AigostarCoordinator]):
    """Entity backed by one device of the coordinator.

    Holds what every platform needs: real online state from the coordinator,
    commands sent through it, and a short grace window after a command during
    which the cloud shadow (still showing the old value) is not applied.
    """

    _attr_has_entity_name = True
    _command_grace_seconds: float = COMMAND_SHADOW_GRACE_SECONDS

    def __init__(
        self,
        coordinator: AigostarCoordinator,
        dev_data: AigostarDeviceData,
        unique_id_suffix: str | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._iot_id = dev_data.iot_id
        self._attr_unique_id = (
            dev_data.iot_id
            if unique_id_suffix is None
            else f"{dev_data.iot_id}_{unique_id_suffix}"
        )
        self._attr_device_info = build_device_info(dev_data)
        self._online: bool = dev_data.online
        self._last_command_mono: float | None = None
        self._last_offline_mono: float | None = None

    def _apply_initial_props(self, dev_data: AigostarDeviceData) -> None:
        """Call at the end of a subclass __init__, once its state exists."""
        if dev_data.online and dev_data.properties:
            self._apply_props(dev_data.properties)

    def _apply_props(self, props: dict[str, Any]) -> None:
        """Copy the TSL properties this entity shows into its state."""
        raise NotImplementedError

    @property
    def available(self) -> bool:
        return super().available and self._online

    # ------------------------------------------------------------------
    # Coordinator updates
    # ------------------------------------------------------------------

    @callback
    def _handle_coordinator_update(self) -> None:
        dev_data = (self.coordinator.data or {}).get(self._iot_id)
        if dev_data is None:
            self._online = False
            self.async_write_ha_state()
            return

        # Ignore an overlapping poll that started before a command detected offline state
        if (
            self._last_offline_mono is not None
            and self._last_offline_mono > dev_data.poll_started_mono
        ):
            self._online = False
            self.async_write_ha_state()
            return

        self._online = dev_data.online

        # Only apply cloud shadow when online and after recent command shadow propagation
        if dev_data.online and dev_data.properties:
            if (
                self._last_command_mono is None
                or dev_data.poll_started_mono
                >= self._last_command_mono + self._command_grace_seconds
            ):
                self._apply_props(dev_data.properties)

        self.async_write_ha_state()

    @callback
    def _mark_offline_from_command(self) -> None:
        self._last_offline_mono = time.monotonic()
        self._online = False
        self.async_write_ha_state()

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def _async_send(self, items: dict[str, Any]) -> bool:
        """Send TSL properties; on failure the entity turns unavailable.

        On success the caller updates its optimistic state and writes it.
        """
        _LOGGER.debug("Aigostar [%s] set %s", self._iot_id, items)
        ok = await self.coordinator.async_set_device_properties(self._iot_id, items)
        if not ok:
            self._mark_offline_from_command()
            return False

        self._last_command_mono = time.monotonic()
        self._last_offline_mono = None
        self._online = True
        return True
