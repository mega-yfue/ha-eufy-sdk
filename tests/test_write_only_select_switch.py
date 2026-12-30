"""Write-only settings as a select or switch: assumed, held and restored."""

# ruff: noqa: D101, D102, INP001, PLR2004, S101, SLF001

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from custom_components.eufy_sdk import select, switch
from custom_components.eufy_sdk.select import EufySdkSelect
from custom_components.eufy_sdk.switch import EufySdkSwitch

SN = "T8425P0000000001"
QUALITY = {
    "name": "recordingQuality",
    "type": "number",
    "kind": "enum",
    "writable": True,
    "reported": False,
    "enumValues": {"0": "Auto", "2": "Full HD(1080P)", "5": "2K HD"},
}
TRACKING = {
    "name": "motionTracking",
    "type": "bool",
    "writable": True,
    "reported": False,
}
REPORTED = {**TRACKING, "name": "statusLed", "reported": True}


def _coordinator(state: dict | None = None) -> Mock:
    return Mock(data={SN: {"state": state or {}}})


async def _added(entity: object, module: object, last: object) -> object:
    entity.async_get_last_state = AsyncMock(return_value=last)
    with patch.object(module.EufySdkPropertyEntity, "async_added_to_hass", AsyncMock()):
        await entity.async_added_to_hass()
    return entity


class WriteOnlySelectTests(IsolatedAsyncioTestCase):
    async def test_assumed_and_restored_from_the_last_option(self) -> None:
        entity = EufySdkSelect(_coordinator(), SN, QUALITY)
        assert entity.assumed_state is True
        assert entity.current_option is None
        await _added(entity, select, SimpleNamespace(state="2K HD"))
        assert entity.current_option == "2K HD"
        assert entity._assumed_value == 5

    async def test_an_unknown_restored_option_is_ignored(self) -> None:
        entity = EufySdkSelect(_coordinator(), SN, QUALITY)
        await _added(entity, select, SimpleNamespace(state="unknown"))
        assert entity.current_option is None

    async def test_a_report_wins_over_the_restored_option(self) -> None:
        entity = EufySdkSelect(_coordinator({"recordingQuality": 2}), SN, QUALITY)
        await _added(entity, select, SimpleNamespace(state="2K HD"))
        entity._assumed_value = None
        assert entity.current_option == "Full HD(1080P)"


class WriteOnlySwitchTests(IsolatedAsyncioTestCase):
    async def test_assumed_and_restored_from_the_last_state(self) -> None:
        entity = EufySdkSwitch(_coordinator(), SN, TRACKING)
        assert entity.assumed_state is True
        assert entity.is_on is None
        await _added(entity, switch, SimpleNamespace(state="on"))
        assert entity.is_on is True

    async def test_restored_over_a_default(self) -> None:
        entity = EufySdkSwitch(_coordinator({"motionTracking": True}), SN, TRACKING)
        assert entity.is_on is True
        await _added(entity, switch, SimpleNamespace(state="off"))
        assert entity.is_on is False

    async def test_a_reported_switch_is_neither_assumed_nor_restored(self) -> None:
        entity = EufySdkSwitch(_coordinator({"statusLed": False}), SN, REPORTED)
        assert entity.assumed_state is False
        await _added(entity, switch, SimpleNamespace(state="on"))
        entity.async_get_last_state.assert_not_awaited()
        assert entity.is_on is False
