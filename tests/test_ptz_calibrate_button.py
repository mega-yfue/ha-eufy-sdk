# ruff: noqa: ANN201, D100, D102, INP001, PT009, SLF001

import unittest
from unittest.mock import AsyncMock, Mock

from homeassistant.const import EntityCategory

from custom_components.eufy_sdk.button import EufySdkPtzButton, async_setup_entry

CALIBRATES = "T8419N0000000001"
OTHER_PTZ = "T8170N0000000001"
FIXED = "T8161P0000000001"
LISTS_CALIBRATE = "T8419N0000000002"
UNLISTED = "T8419N0000000003"


def _coordinator() -> Mock:
    coord = Mock()
    coord.data = {
        CALIBRATES: {
            "name": "Kitchen",
            "capabilities": ["camera", "ptz"],
            "canCalibrate": True,
        },
        # A pan-tilt camera whose app calibrates another way, or an older bridge.
        OTHER_PTZ: {
            "name": "Porch",
            "capabilities": ["camera", "ptz"],
            "canCalibrate": False,
        },
        FIXED: {"name": "Garden", "capabilities": ["camera"]},
        # A current bridge: the `actions` list decides, whatever the legacy flag says.
        LISTS_CALIBRATE: {
            "name": "Hall",
            "capabilities": ["camera", "ptz"],
            "actions": {"ptz": ["calibrate", "zoom"]},
            "canCalibrate": False,
        },
        UNLISTED: {
            "name": "Shed",
            "capabilities": ["camera", "ptz"],
            "actions": {"ptz": ["zoom"]},
            "canCalibrate": True,
        },
    }
    coord.config_entry.runtime_data.client.action = AsyncMock(return_value=None)
    return coord


def _calibrate_buttons(added: list) -> list:
    return [
        e for e in added if isinstance(e, EufySdkPtzButton) and e._action == "calibrate"
    ]


class PtzCalibrateButtonTest(unittest.IsolatedAsyncioTestCase):
    """The Calibrate button: where `ptz` lists `calibrate`, else `canCalibrate`."""

    async def test_only_a_camera_that_can_calibrate_gets_the_button(self):
        coord = _coordinator()
        entry = Mock()
        entry.runtime_data.coordinator = coord
        added: list = []
        await async_setup_entry(Mock(), entry, added.extend)

        buttons = _calibrate_buttons(added)
        self.assertEqual([e._sn for e in buttons], [CALIBRATES, LISTS_CALIBRATE])
        self.assertEqual(buttons[0].unique_id, f"{CALIBRATES}_ptz_calibrate")
        self.assertEqual(buttons[0].translation_key, "ptz_calibrate")
        self.assertEqual(buttons[0].entity_category, EntityCategory.CONFIG)

    async def test_press_sends_calibrate_to_the_bridge(self):
        coord = _coordinator()
        entry = Mock()
        entry.runtime_data.coordinator = coord
        added: list = []
        await async_setup_entry(Mock(), entry, added.extend)

        await _calibrate_buttons(added)[0].async_press()

        client = coord.config_entry.runtime_data.client
        client.action.assert_awaited_once_with(CALIBRATES, "calibrate")


if __name__ == "__main__":
    unittest.main()
