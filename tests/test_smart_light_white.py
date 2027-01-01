"""Smart lights: colour temperature and RGBWW where the bridge offers direct white."""

# ruff: noqa: INP001, S101, SLF001

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.light import ColorMode

from custom_components.eufy_sdk.light import (
    COLD_KELVIN,
    WARM_KELVIN,
    EufySdkSmartLight,
)

SN = "T8L02P0000000001"


def _light(actions: list[str] | None) -> EufySdkSmartLight:
    record = {"name": "Eaves", "capabilities": ["smart_light"], "state": {}}
    if actions is not None:
        record["actions"] = {"smartLight": actions}
    coordinator = Mock()
    coordinator.data = {SN: record}
    client = coordinator.config_entry.runtime_data.client
    client.action = AsyncMock()
    client.set_property = AsyncMock()
    entity = EufySdkSmartLight(coordinator, SN, [])
    entity.hass = Mock()
    entity.async_write_ha_state = Mock()
    entity._schedule_reconcile = Mock()
    return entity


def _sent(entity: EufySdkSmartLight) -> tuple:
    """Return the one action sent: its name, then R, G, B, warm white, cold white."""
    entity.client.action.assert_awaited_once()
    _, name, color = entity.client.action.await_args.args
    return name, *color.values()


class TestSmartLightWhite(IsolatedAsyncioTestCase):
    """The warm and cold white LEDs are set directly, not mixed from RGB."""

    def setUp(self) -> None:
        """Make a light whose bridge lists the five-channel action."""
        self.light = _light(["setColor", "setColorRgbcw"])

    async def test_offers_colour_temperature_and_rgbww(self) -> None:
        """Both modes are offered, over the white LEDs' own range."""
        assert self.light.supported_color_modes == {
            ColorMode.COLOR_TEMP,
            ColorMode.RGBWW,
        }
        assert self.light.color_mode in self.light.supported_color_modes
        assert self.light.min_color_temp_kelvin == WARM_KELVIN
        assert self.light.max_color_temp_kelvin == COLD_KELVIN

    async def test_warmest_lights_only_the_warm_led(self) -> None:
        """The warm end uses warm white alone; lower requests are clamped to it."""
        await self.light.async_turn_on(color_temp_kelvin=2000)
        assert _sent(self.light) == ("setColorRgbcw", 0, 0, 0, 255, 0)
        assert self.light.color_mode == ColorMode.COLOR_TEMP
        assert self.light.color_temp_kelvin == WARM_KELVIN

    async def test_coolest_lights_only_the_cold_led(self) -> None:
        """The cold end uses cold white alone."""
        await self.light.async_turn_on(color_temp_kelvin=COLD_KELVIN)
        assert _sent(self.light) == ("setColorRgbcw", 0, 0, 0, 0, 255)

    async def test_rgbww_keeps_warm_and_cold_apart(self) -> None:
        """HA gives cold before warm; each reaches its own LED."""
        await self.light.async_turn_on(rgbww_color=(1, 2, 3, 40, 50))
        assert _sent(self.light) == ("setColorRgbcw", 1, 2, 3, 50, 40)
        assert self.light.color_mode == ColorMode.RGBWW
        assert self.light.rgbww_color == (1, 2, 3, 40, 50)
        assert self.light.color_temp_kelvin is None

    async def test_a_refused_write_keeps_the_shown_colour(self) -> None:
        """A colour that was not sent is not shown."""
        before = self.light.rgbww_color
        self.light.client.action.side_effect = RuntimeError
        with pytest.raises(RuntimeError):
            await self.light.async_turn_on(rgbww_color=(1, 2, 3, 40, 50))
        assert self.light.rgbww_color == before
        assert self.light.color_mode == ColorMode.COLOR_TEMP

    async def test_without_the_action_the_light_stays_rgb(self) -> None:
        """An older bridge, or a light without these channels, works as before."""
        for actions in (["setColor"], None):
            entity = _light(actions)
            assert entity.supported_color_modes == {ColorMode.RGB}
            assert entity.color_mode == ColorMode.RGB
            await entity.async_turn_on(rgb_color=(9, 8, 7))
            assert _sent(entity) == ("setColor", 9, 8, 7)
