"""Switch platform — writable booleans, plus per-bit switches for known bitfields."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.restore_state import RestoreEntity

from .bespoke import BITFIELD_SWITCHES, NVR_DETECTION_GROUPS
from .camera import h264_live_default
from .entity import (
    EufySdkDeviceEntity,
    EufySdkPropertyEntity,
    EufySolixEntity,
    classify,
    has_capability,
    is_setting,
    solix_devices_with,
)
from .light import LIGHT_OWNED_PROPS
from .lock import LOCK_OWNED_PROPS
from .preload import on_battery_power

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import EufySdkDataUpdateCoordinator
    from .data import EufySdkConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001
    entry: EufySdkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create a switch per writable bool, and per-bit switches for known bitfields."""
    coordinator = entry.runtime_data.coordinator
    entities: list[SwitchEntity] = []
    for sn in coordinator.data:
        is_smart_light = has_capability(coordinator.data[sn], "smart_light")
        is_lock = has_capability(coordinator.data[sn], "lock")
        for spec in entry.runtime_data.properties.get(sn, []):
            # The light platform owns lightPower/lightBrightness for smart_light — don't
            # also surface them as a bare switch/number (would double the control).
            if is_smart_light and spec["name"] in LIGHT_OWNED_PROPS:
                continue
            # The lock platform owns the 'locked' — don't also surface it as a switch.
            if is_lock and spec["name"] in LOCK_OWNED_PROPS:
                continue
            kind = classify(spec)
            if kind == "switch":
                entities.append(EufySdkSwitch(coordinator, sn, spec))
            elif kind == "bitfield" and spec["name"] in BITFIELD_SWITCHES:
                bf = BITFIELD_SWITCHES[spec["name"]]
                entities.extend(
                    EufyBitmaskSwitch(
                        coordinator,
                        sn,
                        spec,
                        {"key": key, "bit": bit, "base": bf["base"]},
                    )
                    for key, bit in bf["bits"].items()
                )

    # A battery camera's live view, converted to H.264 for browsers without H.265.
    entities.extend(
        EufyH264LiveSwitch(coordinator, sn)
        for sn, dev in coordinator.data.items()
        if dev.get("stream") and on_battery_power(dev)
    )

    # Anker Solix (separate account): a Solarbank's ambient light — a standalone switch
    # that reflects the device state (ambientLightOn, decoded from the ff09 telemetry).
    entities.extend(
        EufySolixLightSwitch(coordinator, sn)
        for sn, _ in solix_devices_with(coordinator, "battery")
    )

    async_add_entities(entities)


class EufyH264LiveSwitch(EufySdkDeviceEntity, SwitchEntity, RestoreEntity):
    """
    Convert this battery camera's live view to H.264 in Home Assistant's go2rtc.

    A setting of this integration, never sent to the camera: on, the camera entity
    hands go2rtc its feed as an ``ffmpeg:`` source encoding H.264, which every browser
    plays; the Home Assistant host pays the encode while someone watches. Takes effect
    on the next live view. Starts on where the bridge lists the camera in
    TRANSCODE_H264, otherwise off.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:video-switch"
    _attr_translation_key = "h264_live"

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind to one battery camera."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_h264_live"
        self._attr_is_on = h264_live_default(coordinator.data.get(sn))

    async def async_added_to_hass(self) -> None:
        """Restore the last choice, else start from the bridge's listing."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in ("on", "off"):
            self._attr_is_on = last.state == "on"
        self._publish()

    async def async_turn_on(self, **_: Any) -> None:
        """Convert the next live view."""
        self._attr_is_on = True
        self._publish()
        self.async_write_ha_state()

    async def async_turn_off(self, **_: Any) -> None:
        """Pass the camera's own codec through again."""
        self._attr_is_on = False
        self._publish()
        self.async_write_ha_state()

    def _publish(self) -> None:
        """Make the choice available to this entry's camera entity."""
        self.coordinator.config_entry.runtime_data.h264_live[self._sn] = bool(
            self._attr_is_on
        )


class EufySolixLightSwitch(EufySolixEntity, SwitchEntity):
    """
    A Solarbank's ambient light as a switch — reflects the DEVICE state.

    Toggling issues an encrypted `set_device_attrs` write through the bridge. The state
    is read back from the `ff09` telemetry: the SDK decodes `ambientLightOn` (1/0) from
    tag `0xba` bit 0x20 (inverted), live-confirmed on an AE103 across app + HA toggles.
    So a change made outside HA (the app / physical button) is reflected within a few
    seconds via `solixReading` events, and this is NOT assumed-state. The value seeds
    from the bridge's `solix.devices` snapshot and updates on live events. To avoid a UI
    flicker while the ~seconds-late telemetry catches up, a toggle we issue sets the
    shown state optimistically; the next reading confirms it. Device is `solix:<sn>`.
    """

    _attr_name = "Ambient Light"
    _attr_icon = "mdi:led-strip-variant"

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind to a Solix Solarbank's ambient light."""
        super().__init__(coordinator, sn, "ambient_light", watch=("ambientLightOn",))

    @property
    def is_on(self) -> bool | None:
        """The light's state from telemetry (None until a reading arrives)."""
        v = self.solix_value("ambientLightOn")
        return None if v is None else bool(v)

    async def async_turn_on(self, **_: Any) -> None:
        """Turn the ambient light on (optimistic; telemetry confirms shortly)."""
        await self.client.set_solix_light(self._sn, on=True)
        self._solix_values["ambientLightOn"] = True
        self.async_write_ha_state()

    async def async_turn_off(self, **_: Any) -> None:
        """Turn the ambient light off (optimistic; telemetry confirms shortly)."""
        await self.client.set_solix_light(self._sn, on=False)
        self._solix_values["ambientLightOn"] = False
        self.async_write_ha_state()


class EufySdkSwitch(EufySdkPropertyEntity, SwitchEntity, RestoreEntity):
    """
    A writable boolean property as a switch.

    A write-only setting (the device never reports it, e.g. motion tracking kept off
    the params) shows what Home Assistant last set, flagged as assumed (separate on
    and off controls) and kept across restarts.
    """

    def __init__(
        self,
        coordinator: EufySdkDataUpdateCoordinator,
        sn: str,
        spec: dict[str, Any],
    ) -> None:
        """Put a setting toggle under Configuration; leave a primary control up top."""
        super().__init__(coordinator, sn, spec)
        if is_setting(self._prop):
            self._attr_entity_category = EntityCategory.CONFIG
        if self._prop == "light" and not spec.get("writeOnly"):
            self._attr_entity_registry_visible_default = False
        if self.write_only:
            self._attr_assumed_state = True

    async def async_added_to_hass(self) -> None:
        """Restore a write-only setting's last value: nothing reads it back."""
        await super().async_added_to_hass()
        if not self.write_only or self._assumed_value is not None:
            return
        last = await self.async_get_last_state()
        if last is not None and last.state in ("on", "off"):
            self._assumed_value = last.state == "on"

    @property
    def is_on(self) -> bool | None:
        """On when the property's live value is truthy."""
        v = self.prop_value
        return None if v is None else bool(v)

    async def async_turn_on(self, **_: Any) -> None:
        """Set the property true."""
        await self.write(value=True)

    async def async_turn_off(self, **_: Any) -> None:
        """Set the property false."""
        await self.write(value=False)


class EufyBitmaskSwitch(EufySdkPropertyEntity, SwitchEntity):
    """One selection of a bitfield property, read-only for grouped NVR rules."""

    # Each bit is its own control ("Detect human"), not the parent property, so the
    # generic property label must not be applied over the per-bit name.
    _named_by_translation = True

    def __init__(
        self,
        coordinator: EufySdkDataUpdateCoordinator,
        sn: str,
        spec: dict[str, Any],
        bitdef: dict[str, Any],
    ) -> None:
        """Bind to a single bit of the parent bitfield property ({key, bit})."""
        super().__init__(coordinator, sn, spec)
        self._bound_station = self.device.get("stationSn")
        self._bit: int = bitdef["bit"]
        self._attr_unique_id = f"{sn}_{self._prop}_{self._bit}"
        self._attr_translation_key = bitdef["key"]
        self._attr_entity_category = EntityCategory.CONFIG

    def _nvr_detection(self) -> bool | None:
        """Return None if a recorder camera's binding is uncertain."""
        if self._prop != "aiDetectType":
            return False
        models = ("T8E00", "T8P10")
        device = (self.coordinator.data or {}).get(self._sn)
        if not isinstance(device, dict):
            return None
        if not self._sn.startswith(models) and device.get("model") not in models:
            return False
        parent = device.get("stationSn")
        if (
            not self.coordinator.last_update_success
            or device.get("sn") != self._sn
            or device.get("model") != self._sn[:5]
            or not isinstance(parent, str)
            or len(parent) < len("T8N00")
            or parent == self._sn
            or parent != self._bound_station
        ):
            return None
        station = self.coordinator.data.get(parent)
        if (
            not isinstance(station, dict)
            or station.get("sn") != parent
            or station.get("model") != parent[:5]
        ):
            return None
        return parent.startswith("T8N00")

    def _mask(self) -> int:
        """
        Return the full mask only if one bit can be changed independently.

        Refuses when the value is unknown: the write replaces the whole mask, so a
        guessed one would reset every other bit. Refuses too when the device reports
        the value in a shape that isn't a bitmask (a JSON object on some families):
        writing a bare number back would replace the fields that object carries.
        """
        if self._nvr_detection() is not False:
            msg = (
                "NVR detection classes are read-only. Change them in the eufy app "
                "to preserve notification settings."
            )
            raise HomeAssistantError(msg)
        v = self.prop_value
        if v is None:
            msg = f"{self._prop} has not been reported yet; not overwriting it"
            raise HomeAssistantError(msg)
        mask = _as_mask(v)
        if mask is None:
            msg = (
                f"{self._prop} is reported as {v!r}, not a bitmask; not overwriting it"
            )
            raise HomeAssistantError(msg)
        return mask

    @property
    def is_on(self) -> bool | None:
        """On when this bit is set in the current mask; unknown if it isn't one."""
        grouped = self._nvr_detection()
        if grouped is None:
            return None
        if grouped:
            state = self.device.get("state")
            value = state.get(self._prop) if isinstance(state, dict) else None
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                return None
            if (
                sum(
                    bits
                    for bits in NVR_DETECTION_GROUPS.values()
                    if value & bits == bits
                )
                != value
            ):
                return None
            return bool(value & NVR_DETECTION_GROUPS[self._bit])
        mask = _as_mask(self.prop_value)
        return None if mask is None else bool(mask & self._bit)

    async def async_turn_on(self, **_: Any) -> None:
        """Set this bit while preserving every other reported bit."""
        await self.write(self._mask() | self._bit)

    async def async_turn_off(self, **_: Any) -> None:
        """Clear this bit while preserving every other reported bit."""
        await self.write(self._mask() & ~self._bit)


def _as_mask(value: Any) -> int | None:
    """Return a reported bitmask as an int, or None for a value that isn't one."""
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None
