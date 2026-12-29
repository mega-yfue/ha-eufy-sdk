"""The motion-activated light service on a camera light."""

# ruff: noqa: FBT003, INP001, S101, SLF001

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError

from custom_components.eufy_sdk.light import MOTION_LIGHT_SCHEMA, EufySdkCameraLight

SN = "T8425T0000000001"


def _light(actions: dict | None) -> EufySdkCameraLight:
    entity = EufySdkCameraLight.__new__(EufySdkCameraLight)
    entity._sn = SN
    entity.entity_id = "light.backyard_light"
    record = {"model": "T8425"}
    if actions is not None:
        record["actions"] = actions
    entity.coordinator = Mock(data={SN: record})
    client = Mock(action=AsyncMock())
    entity.coordinator.config_entry.runtime_data.client = client
    entity._client = client
    return entity


class TestMotionActivatedLight(IsolatedAsyncioTestCase):
    """Send the whole setting, and only where the bridge offers it."""

    async def test_sends_the_whole_setting(self) -> None:
        """Enabled, brightness and duration go out as one setAutoSpotlight call."""
        entity = _light({"light": ["setAutoSpotlight"]})
        client = entity._client
        await entity.async_set_motion_activated_light(
            enabled=True, brightness=80, duration=60
        )
        client.action.assert_awaited_once_with(
            SN,
            "setAutoSpotlight",
            True,
            {"brightness": 80, "time": 60},
        )

    async def test_refuses_where_the_bridge_offers_no_action(self) -> None:
        """An older bridge, or a light without the action, gets a clear error."""
        for actions in (None, {"light": ["on", "off"]}):
            with self.subTest(actions=actions):
                entity = _light(actions)
                with pytest.raises(ServiceValidationError):
                    await entity.async_set_motion_activated_light(
                        enabled=False, brightness=50, duration=30
                    )
                entity._client.action.assert_not_awaited()


def test_schema_defaults_and_bounds() -> None:
    """Left-out fields take the device defaults; out-of-range values are refused."""
    schema = vol.Schema(MOTION_LIGHT_SCHEMA)
    assert schema({"enabled": True}) == {
        "enabled": True,
        "brightness": 50,
        "duration": 30,
    }
    with pytest.raises(vol.Invalid):
        schema({"enabled": True, "brightness": 0})
    with pytest.raises(vol.Invalid):
        schema({"brightness": 50})
