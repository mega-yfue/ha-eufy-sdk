"""The "Convert live view to H.264" switch on battery cameras."""

# ruff: noqa: D102, INP001, S101, SLF001

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from custom_components.eufy_sdk import switch
from custom_components.eufy_sdk.data import EufySdkData
from custom_components.eufy_sdk.switch import EufyH264LiveSwitch

BATTERY = "T8170P0000000001"
MAINS = "T8425P0000000001"


def _coordinator(transcode: object = None) -> Mock:
    battery = {"power": "battery", "stream": "/s", "capabilities": ["camera"]}
    if transcode is not None:
        battery["transcodeH264"] = transcode
    coordinator = Mock(
        data={
            BATTERY: battery,
            MAINS: {"power": "wired", "stream": "/m", "capabilities": ["camera"]},
        },
        solix_devices={},
    )
    coordinator.config_entry.runtime_data = EufySdkData(
        client=Mock(), coordinator=coordinator, integration=Mock()
    )
    return coordinator


class H264LiveSwitchTests(IsolatedAsyncioTestCase):
    """Offered on battery cameras, restored, and published to the camera."""

    async def test_offered_on_battery_cameras_only(self) -> None:
        coordinator = _coordinator()
        entry = SimpleNamespace(
            runtime_data=SimpleNamespace(coordinator=coordinator, properties={})
        )
        added: list = []
        await switch.async_setup_entry(Mock(), entry, added.extend)
        serials = [e._sn for e in added if isinstance(e, EufyH264LiveSwitch)]
        assert serials == [BATTERY]

    async def _added(self, coordinator: Mock, last: object) -> EufyH264LiveSwitch:
        entity = EufyH264LiveSwitch(coordinator, BATTERY)
        with (
            patch.object(
                switch.RestoreEntity,
                "async_get_last_state",
                AsyncMock(return_value=last),
            ),
            patch.object(switch.SwitchEntity, "async_added_to_hass", AsyncMock()),
        ):
            await entity.async_added_to_hass()
        return entity

    async def test_starts_from_the_bridge_listing(self) -> None:
        for transcode, expected in (({"width": 1280}, True), (None, False)):
            coordinator = _coordinator(transcode)
            entity = await self._added(coordinator, None)
            assert entity.is_on is expected
            assert coordinator.config_entry.runtime_data.h264_live[BATTERY] is expected

    async def test_a_restored_choice_wins_and_toggles_publish(self) -> None:
        coordinator = _coordinator({"width": 1280})
        entity = await self._added(coordinator, SimpleNamespace(state="off"))
        h264_live = coordinator.config_entry.runtime_data.h264_live
        assert h264_live[BATTERY] is False
        entity.async_write_ha_state = Mock()
        await entity.async_turn_on()
        assert h264_live[BATTERY] is True
        await entity.async_turn_off()
        assert h264_live[BATTERY] is False
