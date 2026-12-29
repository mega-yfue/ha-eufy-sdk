# ruff: noqa: ANN201, D100, D101, D102, INP001, PT009, PT027

import unittest
from unittest.mock import AsyncMock, Mock

from custom_components.eufy_sdk.api import EufySdkApiClientError
from custom_components.eufy_sdk.button import EufySdkGotoPresetButton

SN = "T8416P0000000001"


def _button(action: AsyncMock) -> EufySdkGotoPresetButton:
    coordinator = Mock()
    coordinator.data = {SN: {"name": "Lounge", "capabilities": ["camera", "ptz"]}}
    runtime = coordinator.config_entry.runtime_data
    runtime.preset_slots = {}
    runtime.selected_preset = {SN: 2}
    runtime.client.action = action
    return EufySdkGotoPresetButton(coordinator, SN)


class GotoPresetTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_older_bridge_moves_with_preset_preview_and_never_sends_goto(self):
        action = AsyncMock(return_value=None)
        await _button(action).async_press()
        action.assert_awaited_once_with(SN, "preset.preview", 2)

    async def test_a_bridge_without_preview_moves_with_preset_goto(self):
        # eufy-sdk 0.8.0 (bridge 0.10.0) folded preview() into goto(), which moves.
        action = AsyncMock(
            side_effect=[EufySdkApiClientError("no action 'preset.preview'"), None]
        )
        await _button(action).async_press()
        self.assertEqual(
            [c.args for c in action.await_args_list],
            [(SN, "preset.preview", 2), (SN, "preset.goto", 2)],
        )

    async def test_any_other_failure_is_raised_and_goto_is_not_sent(self):
        action = AsyncMock(side_effect=EufySdkApiClientError("device timed out"))
        with self.assertRaises(EufySdkApiClientError):
            await _button(action).async_press()
        action.assert_awaited_once_with(SN, "preset.preview", 2)
