"""Base entity shared by every Aigostar platform."""
from __future__ import annotations

from collections.abc import Callable, Mapping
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
    DEVICE_TYPE_AIR_FRYER,
    DEVICE_TYPE_FAN,
    DEVICE_TYPE_KETTLE,
    DOMAIN,
)
from .coordinator import AigostarCoordinator, AigostarDeviceData
from .devices import device_name

_LOGGER = logging.getLogger(__name__)

DEFAULT_MODELS = {
    DEVICE_TYPE_AIR_FRYER: "Smart Air Fryer",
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


def device_unique_id(iot_id: str, suffix: str | None) -> str:
    """unique_id of one entity of a device: the iot_id, plus a suffix if any."""
    return iot_id if suffix is None else f"{iot_id}_{suffix}"


@callback
def async_setup_device_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: AigostarCoordinator,
    async_add_entities: AddEntitiesCallback,
    domain: str,
    unique_id_suffixes: Mapping[str, tuple[str | None, ...]],
    build: Callable[[AigostarDeviceData], list[Any]],
) -> None:
    """Keep this platform's entities in step with each device's type."""
    owned_suffixes = {s for suffixes in unique_id_suffixes.values() for s in suffixes}
    built_for: dict[str, str] = {}  # iot_id -> device type its entities were built for
    cleaned_for: dict[str, str] = {}  # iot_id -> proven type already cleaned up for

    @callback
    def _async_discover() -> None:
        current = coordinator.data or {}
        # Drop tracking for devices unbound from the account so re-binding rediscovers them
        for stale_id in list(built_for):
            if stale_id not in current:
                del built_for[stale_id]
                cleaned_for.pop(stale_id, None)

        new_entities: list[Any] = []
        for iot_id, dev_data in current.items():
            device_type = dev_data.device_type
            if dev_data.type_confirmed and cleaned_for.get(iot_id) != device_type:
                cleaned_for[iot_id] = device_type
                keep = set(unique_id_suffixes.get(device_type, ()))
                for suffix in owned_suffixes - keep:
                    async_remove_entity(hass, domain, device_unique_id(iot_id, suffix))
                if built_for.get(iot_id, device_type) != device_type:
                    del built_for[iot_id]
            if iot_id in built_for or device_type not in unique_id_suffixes:
                continue
            built_for[iot_id] = device_type
            new_entities.extend(build(dev_data))
        if new_entities:
            _LOGGER.info("Aigostar: adding %d %s entities", len(new_entities), domain)
            async_add_entities(new_entities)

    _async_discover()
    entry.async_on_unload(coordinator.async_add_listener(_async_discover))


@callback
def async_remove_entity(hass: HomeAssistant, domain: str, unique_id: str) -> None:
    """Drop a registry entry this integration no longer provides."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(domain, DOMAIN, unique_id)
    if entity_id is not None:
        _LOGGER.info("Aigostar: removing %s, its device turned out to be something else", entity_id)
        registry.async_remove(entity_id)


class AigostarEntity(CoordinatorEntity[AigostarCoordinator]):
    """Entity backed by one device of the coordinator."""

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
        self._attr_unique_id = device_unique_id(dev_data.iot_id, unique_id_suffix)
        self._attr_device_info = build_device_info(dev_data)
        self._online: bool = dev_data.online
        self._local_last_command_mono: float | None = None
        self._last_offline_mono: float | None = None
        self._command_in_flight: bool = False
        self._last_applied_available: bool | None = None
        self._last_applied_props: dict[str, Any] | None = None

    @property
    def _last_command_mono(self) -> float | None:
        dev_data = (self.coordinator.data or {}).get(self._iot_id)
        if dev_data is not None:
            return dev_data.last_command_mono
        return self._local_last_command_mono

    @_last_command_mono.setter
    def _last_command_mono(self, value: float | None) -> None:
        self._local_last_command_mono = value
        dev_data = (self.coordinator.data or {}).get(self._iot_id)
        if dev_data is not None:
            dev_data.last_command_mono = value
            if value is None:
                dev_data.optimistic_properties.clear()

    def _apply_initial_props(self, dev_data: AigostarDeviceData) -> None:
        """Call at the end of a subclass __init__, once its state exists."""
        if dev_data.online and dev_data.properties:
            self._apply_props(dev_data.properties)
            self._last_applied_props = dict(dev_data.properties)
        self._last_applied_available = self.available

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
        if self._command_in_flight:
            return

        dev_data = (self.coordinator.data or {}).get(self._iot_id)
        if dev_data is None:
            if self._online or self._last_applied_available is not False:
                self._online = False
                self._last_applied_available = False
                self.async_write_ha_state()
            return

        # Symmetric guards for overlapping polls vs recent commands
        if (
            self._last_offline_mono is not None
            and dev_data.poll_started_mono > 0
            and self._last_offline_mono > dev_data.poll_started_mono
        ):
            self._online = False
            self._last_applied_available = self.available
            self.async_write_ha_state()
            return

        if (
            self._last_command_mono is not None
            and dev_data.poll_started_mono > 0
            and self._last_command_mono > dev_data.poll_started_mono
        ):
            new_online = True
        else:
            new_online = dev_data.online

        self._online = new_online
        now_available = self.available

        props_changed = False
        if new_online and dev_data.properties:
            cmd_mono = dev_data.last_command_mono
            grace_secs = max(self._command_grace_seconds, dev_data.command_grace_seconds)
            in_command_grace = (
                cmd_mono is not None
                and dev_data.poll_started_mono > 0
                and dev_data.poll_started_mono < cmd_mono + grace_secs
            )
            # While the entity that issued the command is in its grace window,
            # preserve its exact HA-precision state; sibling entities still
            # receive dev_data.properties (which carries the coordinator's
            # optimistic property overlay throughout the grace window).
            skip_poll_overwrite = (
                in_command_grace and self._local_last_command_mono is not None
            )
            if not skip_poll_overwrite and dev_data.properties != self._last_applied_props:
                self._apply_props(dev_data.properties)
                self._last_applied_props = dict(dev_data.properties)
                props_changed = True

        if props_changed or now_available != self._last_applied_available:
            self._last_applied_available = now_available
            self.async_write_ha_state()

    @callback
    def _mark_offline_from_command(self) -> None:
        self._last_offline_mono = time.monotonic()
        self._online = False
        self._last_applied_available = False
        self.async_write_ha_state()

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def _async_send(self, items: dict[str, Any]) -> bool:
        """Send TSL properties through the coordinator.

        Returns False if the physical device reported offline (9201); raises
        HomeAssistantError on unexpected API/network command failures.
        """
        _LOGGER.debug("Aigostar [%s] set %s", self._iot_id[:8], items)
        self._command_in_flight = True
        try:
            ok = await self.coordinator.async_set_device_properties(
                self._iot_id,
                items,
                grace_seconds=self._command_grace_seconds,
                raise_on_error=True,
            )
        finally:
            self._command_in_flight = False

        if not ok:
            self._mark_offline_from_command()
            return False

        self._last_command_mono = time.monotonic()
        self._last_offline_mono = None
        self._online = True
        self._last_applied_available = self.available
        # Clear _last_applied_props so once the grace window expires, even an
        # unchanged cloud shadow that disagrees with our optimistic state is applied.
        self._last_applied_props = None
        return True
