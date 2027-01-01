"""
Light platform — camera lights and eufy `smart_light` devices.

A Permanent-Outdoor-Lights run is really one light, so present it as a HA `light`
with a colour wheel, not a bare switch + number. On/off + brightness go over
`device.set` (writable properties); colour goes over the new `device.action` -> the
SDK's `setColor`, wire-confirmed on this family.

Where the bridge lists `setColorRgbcw`, each pixel's warm-white and cold-white LEDs can
be set directly too. The light then offers a colour temperature, made from those two
alone, and RGBWW; Home Assistant converts plain RGB calls to RGBWW itself.

The device reports no authoritative RGB back (a colour write acknowledges publication
only), so the shown colour is held optimistically. On/off + brightness DO report back,
but only on the light's realtime push (a cloud poll won't carry them), so after a write
we hold the intended value and schedule one delayed reconcile, like the property path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

import voluptuous as vol
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ATTR_RGBWW_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.event import async_call_later
from homeassistant.util.color import color_temperature_to_rgbww

from .const import DOMAIN, LOGGER
from .entity import (
    POST_WRITE_REFRESH_SECS,
    EufySdkDeviceEntity,
    EufySdkPropertyEntity,
    classify,
    has_action,
    has_capability,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import EufySdkDataUpdateCoordinator
    from .data import EufySdkConfigEntry

# smart_light state keys owned by this entity (see the SDK `smart_light` capability).
POWER = "lightPower"
BRIGHTNESS = "lightBrightness"  # 0..100 on the wire; HA brightness is 0..255
RUNNING_EFFECT = "lightCloudEffectId"  # the effect actually playing (0 = none)
ACTION_COLOR_RGBCW = "setColorRgbcw"
# The white LEDs' own colour temperatures: about 2650 K and 6250 K by the SDK's
# calibration table for the T8L02, rounded.
WARM_KELVIN = 2700
COLD_KELVIN = 6200
# Props this platform owns, so the generic switch/number platforms skip them.
LIGHT_OWNED_PROPS = frozenset({POWER, BRIGHTNESS})
# Read-only effect internals now shown by name (effect picker + "Light Effect" sensor) —
# hidden from the generic sensor platform so smart_light gets no bare-number sensors.
LIGHT_HIDDEN_PROPS = frozenset(
    {"lightEffectId", "lightCloudEffectId", "lightEffectMode"}
)

# The motion-activated light: the camera's light comes on when it detects motion.
# The device takes the whole setting in one write and never reports it back, so the
# service sets every field each time and no entity shows its state.
SERVICE_SET_MOTION_ACTIVATED_LIGHT = "set_motion_activated_light"
ACTION_AUTO_SPOTLIGHT = "setAutoSpotlight"
ATTR_ENABLED = "enabled"
ATTR_DURATION = "duration"
MOTION_LIGHT_SCHEMA = {
    vol.Required(ATTR_ENABLED): cv.boolean,
    vol.Optional(ATTR_BRIGHTNESS, default=50): vol.All(
        vol.Coerce(int), vol.Range(min=1, max=100)
    ),
    vol.Optional(ATTR_DURATION, default=30): vol.All(
        vol.Coerce(int), vol.Range(min=1, max=900)
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001
    entry: EufySdkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create camera on/off lights and lights with the `smart_light` capability."""
    coordinator = entry.runtime_data.coordinator
    entity_platform.async_get_current_platform().async_register_entity_service(
        SERVICE_SET_MOTION_ACTIVATED_LIGHT,
        MOTION_LIGHT_SCHEMA,
        "async_set_motion_activated_light",
    )
    async_add_entities(
        EufySdkCameraLight(coordinator, sn, spec)
        for sn, dev in coordinator.data.items()
        if not has_capability(dev, "smart_light")
        for spec in entry.runtime_data.properties.get(sn, [])
        if spec["name"] == "light"
        and classify(spec) == "switch"
        and not spec.get("writeOnly")
    )
    smart_lights = [
        sn for sn, dev in coordinator.data.items() if has_capability(dev, "smart_light")
    ]
    if not smart_lights:
        return
    # Fetch the effect gallery once (account-wide, bridge-cached), shared across lights.
    # Best-effort: an old bridge without `light.effects` or a fetch error = no effects.
    effects: list[dict] = []
    try:
        effects = await entry.runtime_data.client.list_effects()
    except Exception:  # noqa: BLE001 - effects are optional; on/off/brightness/colour still work
        LOGGER.debug(
            "light effect catalogue unavailable; lights get no effect list",
            exc_info=True,
        )
    async_add_entities(
        EufySdkSmartLight(coordinator, sn, effects) for sn in smart_lights
    )


class EufySdkCameraLight(EufySdkPropertyEntity, LightEntity):
    """A camera's writable `light` property as an on/off light."""

    _attr_supported_color_modes: ClassVar[set[ColorMode]] = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF

    @property
    def is_on(self) -> bool | None:
        """Return the reported or optimistic state, or unknown before a report."""
        value = self.prop_value
        return None if value is None else bool(value)

    async def async_turn_on(self, **_: Any) -> None:
        """Turn the camera light on."""
        await self.write(value=True)

    async def async_turn_off(self, **_: Any) -> None:
        """Turn the camera light off."""
        await self.write(value=False)

    async def async_set_motion_activated_light(
        self, *, enabled: bool, brightness: int, duration: int
    ) -> None:
        """
        Set the camera's motion-activated light: on/off, brightness 1-100, seconds lit.

        The whole setting is sent every time, so fields left out go back to their
        defaults (brightness 50, 30 s) rather than keeping what the eufy app set.
        """
        record = self.coordinator.data.get(self._sn)
        if not has_action(record, "light", ACTION_AUTO_SPOTLIGHT):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="motion_light_unsupported",
                translation_placeholders={"entity_id": self.entity_id},
            )
        await self.client.action(
            self._sn,
            ACTION_AUTO_SPOTLIGHT,
            enabled,
            {"brightness": brightness, "time": duration},
        )


class EufySdkSmartLight(EufySdkDeviceEntity, LightEntity):
    """A eufy smart-lighting run as a single HA light: on/off, brightness, colour."""

    _attr_name = None  # the light IS the device
    _attr_min_color_temp_kelvin = WARM_KELVIN
    _attr_max_color_temp_kelvin = COLD_KELVIN

    def __init__(
        self,
        coordinator: EufySdkDataUpdateCoordinator,
        sn: str,
        effects: list[dict],
    ) -> None:
        """Bind to a smart-light serial; start colour at white until one is set."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_light"
        self._rgb: tuple[int, int, int] = (255, 255, 255)
        self._kelvin: int | None = 4000  # None once a colour is set
        self._rgbww = color_temperature_to_rgbww(4000, 255, WARM_KELVIN, COLD_KELVIN)
        # Effect gallery (shared, fetched once). Build both directions in one pass.
        self._effect_by_name: dict[str, int] = {}
        self._name_by_id: dict[int, str] = {}
        for e in effects:
            name = e.get("name")
            if name:
                self._effect_by_name[name] = e["id"]
                self._name_by_id[e["id"]] = name
        if self._effect_by_name:
            self._attr_supported_features = LightEntityFeature.EFFECT
            self._attr_effect_list = sorted(self._effect_by_name)
        self._assumed_effect: str | None = None
        # Optimistic holds until the delayed reconcile — the wire is push, not polled.
        self._assumed_on: bool | None = None
        self._assumed_pct: int | None = None
        self._refresh_unsub = None

    @property
    def _state(self) -> dict:
        return self.device.get("state", {})

    @property
    def is_on(self) -> bool | None:
        """On/off — the optimistic value while a write settles, else reported state."""
        if self._assumed_on is not None:
            return self._assumed_on
        v = self._state.get(POWER)
        return None if v is None else bool(v)

    @property
    def brightness(self) -> int | None:
        """Brightness 0..255, from the device's 0..100 (optimistic while settling)."""
        pct = (
            self._assumed_pct
            if self._assumed_pct is not None
            else self._state.get(BRIGHTNESS)
        )
        if not isinstance(pct, (int, float)):
            return None
        return round(max(0, min(100, pct)) * 255 / 100)

    @property
    def _has_white(self) -> bool:
        """Whether the white LEDs can be set on their own (see the module docstring)."""
        return has_action(self.device, "smartLight", ACTION_COLOR_RGBCW)

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        """Colour temperature and RGBWW with direct white control, else RGB."""
        if self._has_white:
            return {ColorMode.COLOR_TEMP, ColorMode.RGBWW}
        return {ColorMode.RGB}

    @property
    def color_mode(self) -> ColorMode:
        """White or colour, whichever was set last."""
        if not self._has_white:
            return ColorMode.RGB
        return ColorMode.RGBWW if self._kelvin is None else ColorMode.COLOR_TEMP

    @property
    def rgb_color(self) -> tuple[int, int, int]:
        """The last colour we set — the device reports none back."""
        return self._rgb

    @property
    def rgbww_color(self) -> tuple[int, int, int, int, int]:
        """The last red, green, blue, cold-white and warm-white we set."""
        return self._rgbww

    @property
    def color_temp_kelvin(self) -> int | None:
        """The last colour temperature we set, or None after a colour."""
        return self._kelvin

    async def _send_rgbww(self, rgbww: tuple[int, int, int, int, int]) -> None:
        """Set all five LEDs of every pixel. HA orders them cold white, warm white."""
        red, green, blue, cold, warm = rgbww
        self._assumed_effect = ""  # a plain colour stops any running effect
        await self.client.action(
            self._sn,
            ACTION_COLOR_RGBCW,
            {
                "red": red,
                "green": green,
                "blue": blue,
                "warmWhite": warm,
                "coldWhite": cold,
            },
        )
        self._rgbww = rgbww

    @property
    def effect(self) -> str | None:
        """The running effect's name (None when a plain colour is set, or off)."""
        if self._assumed_effect is not None:
            return self._assumed_effect or None
        rid = self._state.get(RUNNING_EFFECT)
        if isinstance(rid, (int, float)) and int(rid) in self._name_by_id:
            return self._name_by_id[int(rid)]
        return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Apply effect/colour/brightness if given, then ensure power on."""
        client = self.client
        if ATTR_EFFECT in kwargs and kwargs[ATTR_EFFECT] in self._effect_by_name:
            name = kwargs[ATTR_EFFECT]
            self._assumed_effect = name
            await client.action(self._sn, "setEffect", self._effect_by_name[name])
        if ATTR_RGB_COLOR in kwargs:
            r, g, b = (int(c) for c in kwargs[ATTR_RGB_COLOR])
            self._rgb = (r, g, b)
            self._assumed_effect = ""  # a plain colour stops any running effect
            await client.action(self._sn, "setColor", {"red": r, "green": g, "blue": b})
        elif ATTR_RGBWW_COLOR in kwargs:
            await self._send_rgbww(tuple(int(c) for c in kwargs[ATTR_RGBWW_COLOR]))
            self._kelvin = None
        elif ATTR_COLOR_TEMP_KELVIN in kwargs:
            asked = int(kwargs[ATTR_COLOR_TEMP_KELVIN])
            kelvin = max(WARM_KELVIN, min(COLD_KELVIN, asked))
            await self._send_rgbww(
                color_temperature_to_rgbww(kelvin, 255, WARM_KELVIN, COLD_KELVIN)
            )
            self._kelvin = kelvin
        if ATTR_BRIGHTNESS in kwargs:
            pct = round(kwargs[ATTR_BRIGHTNESS] * 100 / 255)
            self._assumed_pct = pct
            await client.set_property(self._sn, BRIGHTNESS, pct)
        self._assumed_on = True
        await client.set_property(self._sn, POWER, value=True)
        self.async_write_ha_state()
        self._schedule_reconcile()

    async def async_turn_off(self, **_: Any) -> None:
        """Turn the run off."""
        client = self.client
        self._assumed_on = False
        await client.set_property(self._sn, POWER, value=False)
        self.async_write_ha_state()
        self._schedule_reconcile()

    def _schedule_reconcile(self) -> None:
        """One delayed pull to reconcile the optimistic hold with reported state."""
        if self._refresh_unsub is not None:
            self._refresh_unsub()
        self._refresh_unsub = async_call_later(
            self.hass, POST_WRITE_REFRESH_SECS, self._reconcile
        )

    @callback
    def _reconcile(self, _now: Any) -> None:
        """Drop the optimistic holds and re-render to the reported state."""
        self._refresh_unsub = None
        self._assumed_on = None
        self._assumed_pct = None
        self._assumed_effect = None
        self.hass.async_create_task(self.coordinator.async_request_refresh())
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel any pending reconcile timer."""
        if self._refresh_unsub is not None:
            self._refresh_unsub()
            self._refresh_unsub = None
