# ruff: noqa: ANN201, D100, D102, INP001, PT009, PT027

import unittest
from unittest.mock import AsyncMock, Mock, call

from custom_components.eufy_sdk import presets
from custom_components.eufy_sdk.api import (
    EufySdkApiClientError,
    EufySdkApiClientReplyTimeoutError,
)
from custom_components.eufy_sdk.button import EufySdkGotoPresetButton

SN = "T8W11T0000000001"


def _button(action: AsyncMock) -> EufySdkGotoPresetButton:
    coord = Mock()
    coord.data = {SN: {"name": "Living room", "capabilities": ["camera", "ptz"]}}
    runtime = coord.config_entry.runtime_data
    runtime.client.action = action
    runtime.selected_preset = {SN: 1}
    runtime.preset_slots = {SN: [presets.PresetSlot(1, occupied=True, is_default=True)]}
    return EufySdkGotoPresetButton(coord, SN)


class PtzGotoPresetTest(unittest.IsolatedAsyncioTestCase):
    """Go to preset, on a bridge before and after eufy-sdk 0.8.0."""

    async def test_older_bridge_is_only_asked_to_preview(self):
        # There `goto` saves the current position over the preset.
        action = AsyncMock(return_value=None)
        await _button(action).async_press()
        action.assert_awaited_once_with(SN, "preset.preview", 1)

    async def test_bridge_without_preview_is_asked_to_goto(self):
        refusal = EufySdkApiClientError(f"no action 'preset.preview' on {SN}")
        action = AsyncMock(side_effect=[refusal, None])
        await _button(action).async_press()
        self.assertEqual(
            action.await_args_list,
            [call(SN, "preset.preview", 1), call(SN, "preset.goto", 1)],
        )

    async def test_any_other_failure_does_not_reach_goto(self):
        for error in (
            EufySdkApiClientReplyTimeoutError("timed out"),
            EufySdkApiClientError("camera asleep"),
        ):
            with self.subTest(error=error):
                action = AsyncMock(side_effect=error)
                with self.assertRaises(EufySdkApiClientError):
                    await _button(action).async_press()
                action.assert_awaited_once_with(SN, "preset.preview", 1)


if __name__ == "__main__":
    unittest.main()
